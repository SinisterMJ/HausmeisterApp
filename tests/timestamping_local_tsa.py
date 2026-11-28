"""Offline-Test für hm/timestamping.py gegen eine lokale Test-TSA (openssl ts -reply hinter http.server).

  cd app && pip install -r requirements.txt && cd .. && python tests/timestamping_local_tsa.py

Geprüft: Stempel + openssl-Prüfung, veränderte Datei, nicht erreichbare TSA, Fallback,
Wiederverwendung einer vorhandenen .tsr und das Upload-Verhalten mit TSA_REQUIRED true/false
(Nextcloud-Upload wird dabei durch eine Attrappe ersetzt).
"""
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="tsa-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))


def sh(*cmd: str) -> None:
    subprocess.run(cmd, check=True, capture_output=True, cwd=WORK)


# ---------------------------------------------------------------- Test-CA + TSA-Zertifikat
(WORK / "ext.cnf").write_text("[ca]\nbasicConstraints=critical,CA:true\nkeyUsage=critical,keyCertSign,cRLSign\n"
                              "[tsa]\nbasicConstraints=CA:false\nkeyUsage=critical,digitalSignature\n"
                              "extendedKeyUsage=critical,timeStamping\n")
sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
   "-days", "2", "-subj", "/CN=Test-CA", "-addext", "basicConstraints=critical,CA:true",
   "-addext", "keyUsage=critical,keyCertSign,cRLSign")
sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "tsa.key", "-out", "tsa.csr", "-subj", "/CN=Test-TSA")
sh("openssl", "x509", "-req", "-in", "tsa.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
   "-out", "tsa.pem", "-days", "2", "-extfile", "ext.cnf", "-extensions", "tsa")
(WORK / "serial").write_text("01\n")
(WORK / "tsa.cnf").write_text(f"""[tsa]
default_tsa = t
[t]
serial = {WORK}/serial
signer_cert = {WORK}/tsa.pem
certs = {WORK}/ca.pem
signer_key = {WORK}/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256
accuracy = secs:1
ordering = yes
tsa_name = yes
ess_cert_id_alg = sha256
""")
_tsa_lock = threading.Lock()


class TSA(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        req = self.rfile.read(int(self.headers["Content-Length"]))
        with _tsa_lock, tempfile.TemporaryDirectory() as d:
            (Path(d) / "q.tsq").write_bytes(req)
            subprocess.run(["openssl", "ts", "-reply", "-config", str(WORK / "tsa.cnf"),
                            "-queryfile", f"{d}/q.tsq", "-out", f"{d}/r.tsr"], check=True, capture_output=True)
            body = (Path(d) / "r.tsr").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/timestamp-reply")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), TSA)
threading.Thread(target=srv.serve_forever, daemon=True).start()
LOCAL = f"http://127.0.0.1:{srv.server_port}/tsr"
DEAD = "http://127.0.0.1:9/tsr"

os.environ.update(TSA_URL=LOCAL, TSA_CA_FILE=str(WORK / "ca.pem"), TSA_RETRIES="1", TSA_TIMEOUT_S="3",
                  TSA_WRITE_JSON="true", DATA_DIR=str(WORK / "data"))
from hm import config, nextcloud, timestamping  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    print(("OK    " if cond else "FEHLER") + "  " + what)
    if not cond:
        raise SystemExit(1)
    ok += 1


def verify(data: Path, tsr: Path) -> str:
    return subprocess.run(["openssl", "ts", "-verify", "-data", str(data), "-in", str(tsr), "-CAfile",
                           str(WORK / "ca.pem")], capture_output=True, text=True).stdout


# 1. Stempel
f = WORK / "bericht.pdf"
f.write_bytes(b"%PDF-1.4 Testinhalt\n" * 1000)
r = timestamping.create_timestamp(f)
check(r.tsr_path == WORK / "bericht.pdf.tsr" and r.tsr_path.is_file(), "Endung angehängt: bericht.pdf.tsr")
check(not (WORK / "bericht.pdf.tsr.part").exists(), "keine .part-Datei übrig")
check("Verification: OK" in verify(f, r.tsr_path), "openssl ts -verify: OK")
check(r.json_path.is_file() and r.tsa_url == LOCAL, ".tsr.json geschrieben, TSA-URL korrekt")

# 2. Wiederverwendung statt neuem Stempel
r2 = timestamping.get_or_create_timestamp(f)
check(r2.reused and r2.serial_number == r.serial_number, "gültige .tsr wird wiederverwendet")

# 3. Manipulation
data = bytearray(f.read_bytes())
data[5] ^= 1
f.write_bytes(bytes(data))
out = verify(f, r.tsr_path)
check("FAILED" in out, "veränderte Datei: Verification FAILED")
r3 = timestamping.get_or_create_timestamp(f)
check(not r3.reused and r3.serial_number != r.serial_number, "veränderte Datei wird neu gestempelt")

# 4. TSA nicht erreichbar
config.TSA_URL, config.TSA_FALLBACK_URLS = DEAD, []
g = WORK / "x.txt"
g.write_text("x")
try:
    timestamping.create_timestamp(g)
    check(False, "TimestampError erwartet")
except timestamping.TimestampError:
    check(not (WORK / "x.txt.tsr").exists(), "TSA nicht erreichbar → TimestampError, keine .tsr")

# 5. Fallback
config.TSA_FALLBACK_URLS = [LOCAL]
r5 = timestamping.create_timestamp(g)
check(r5.tsa_url == LOCAL, "Fallback-TSA liefert den Stempel")

# 6. Falscher Vertrauensanker → openssl-Prüfung scheitert → keine .tsr
config.TSA_URL, config.TSA_FALLBACK_URLS = LOCAL, []
config.TSA_CA_FILE = "/etc/ssl/certs/ca-certificates.crt"
h = WORK / "y.txt"
h.write_text("y")
try:
    timestamping.create_timestamp(h)
    check(False, "TimestampError erwartet")
except timestamping.TimestampError as e:
    check("openssl" in str(e) and not (WORK / "y.txt.tsr").exists(), "unbekannte CA → abgelehnt, keine .tsr")
config.TSA_CA_FILE = str(WORK / "ca.pem")

# 7. Upload-Reihenfolge und TSA_REQUIRED (Nextcloud-Attrappe)
uploaded: list[str] = []
nextcloud.upload = lambda p, *folder: uploaded.append(p.name) or "/".join((*folder, p.name))
k = WORK / "z.pdf"
k.write_text("z")
nextcloud.upload_stamped(k, "Protokolle", "Test")
check(uploaded == ["z.pdf", "z.pdf.tsr", "z.pdf.tsr.json"], f"Reihenfolge Original → .tsr → .json: {uploaded}")

config.TSA_URL = DEAD
uploaded.clear()
m = WORK / "m.pdf"
m.write_text("m")
config.TSA_REQUIRED = True
try:
    nextcloud.upload_stamped(m, "Protokolle")
    check(False, "NextcloudError erwartet")
except nextcloud.NextcloudError:
    check(uploaded == [], "TSA_REQUIRED=true + TSA weg → nichts hochgeladen")
config.TSA_REQUIRED = False
_, ts = nextcloud.upload_stamped(m, "Protokolle")
check(ts is None and uploaded == ["m.pdf"], "TSA_REQUIRED=false + TSA weg → nur Original")
config.TSA_URL = LOCAL
uploaded.clear()
_, ts = nextcloud.upload_stamped(m, "Protokolle")
check(ts is not None and uploaded == ["m.pdf", "m.pdf.tsr", "m.pdf.tsr.json"], "Stempel beim nächsten Lauf nachgeholt")

srv.shutdown()
print(f"\n{ok} Prüfungen bestanden ({WORK})")
