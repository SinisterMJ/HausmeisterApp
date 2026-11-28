"""RFC-3161-Zeitstempel für Dateien vor dem Nextcloud-Upload.

Nur der SHA-256 der Datei geht an die TSA, die Datei selbst verlässt den Server nicht.
Die TSA-Antwort (DER) wird unverändert als <dateiname>.tsr abgelegt und erst hochgeladen,
nachdem Status, Hash, Nonce und Signatur (openssl ts -verify) geprüft sind.

Konfiguration: TSA_* in config.py / .env.

Kommandozeile (im Container):
  python -m hm.timestamping stamp  datei.pdf
  python -m hm.timestamping verify datei.pdf datei.pdf.tsr
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
from asn1crypto import tsp

from . import config

log = logging.getLogger("hm.timestamping")
# Den kostenlosen Dienst schonen: Anfragen nacheinander, auch wenn mehrere Requests parallel laufen.
_tsa_lock = threading.Lock()


class TimestampError(RuntimeError):
    """Kein gültiger Zeitstempel erhalten oder Prüfung fehlgeschlagen."""


@dataclass
class TimestampResult:
    tsr_path: Path
    sha256_hex: str
    gen_time: datetime
    serial_number: int
    tsa_url: str
    reused: bool = False  # True: vorhandene, gültige .tsr wiederverwendet (nicht neu gestempelt)

    @property
    def json_path(self) -> Path:
        return self.tsr_path.with_name(self.tsr_path.name + ".json")


def sha256_file(path: Path) -> bytes:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def _build_request(digest: bytes, nonce: int) -> bytes:
    req = tsp.TimeStampReq({
        "version": "v1",
        "message_imprint": {
            "hash_algorithm": {"algorithm": "sha256"},
            "hashed_message": digest,
        },
        "nonce": nonce,
        "cert_req": True,
    })
    return req.dump()


def _post(url: str, req_der: bytes) -> bytes:
    auth = (config.TSA_USERNAME, config.TSA_PASSWORD or "") if config.TSA_USERNAME else None
    last_exc: Exception | None = None
    for attempt in range(1, config.TSA_RETRIES + 1):
        try:
            r = httpx.post(url, content=req_der, auth=auth, timeout=config.TSA_TIMEOUT_S,
                           follow_redirects=True,
                           headers={"Content-Type": "application/timestamp-query",
                                    "User-Agent": "Hausmeister-App"})
            r.raise_for_status()
            return r.content
        except httpx.HTTPError as exc:
            last_exc = exc
            log.warning("TSA %s, Versuch %d/%d fehlgeschlagen: %s", url, attempt, config.TSA_RETRIES, exc)
            if attempt < config.TSA_RETRIES:
                time.sleep(2 ** attempt)
    raise TimestampError(f"TSA {url} nicht erreichbar: {last_exc}")


def _parse_response(resp_der: bytes) -> tuple[bytes, int | None, datetime, int]:
    """Liefert (Hash, Nonce, genTime, Seriennummer) aus einer TimeStampResp."""
    try:
        resp = tsp.TimeStampResp.load(resp_der)
        status = resp["status"]["status"].native
        if status not in ("granted", "granted_with_mods"):
            text = resp["status"]["status_string"].native
            raise TimestampError(f"TSA-Status: {status}{f' ({text})' if text else ''}")
        tst_info = resp["time_stamp_token"]["content"]["encap_content_info"]["content"].parsed
        return (tst_info["message_imprint"]["hashed_message"].native, tst_info["nonce"].native,
                tst_info["gen_time"].native, tst_info["serial_number"].native)
    except TimestampError:
        raise
    except Exception as exc:  # kaputte oder unerwartete ASN.1-Struktur
        raise TimestampError(f"Antwort nicht lesbar: {exc}") from exc


def _check_response(resp_der: bytes, digest: bytes, nonce: int) -> tuple[datetime, int]:
    imprint, resp_nonce, gen_time, serial = _parse_response(resp_der)
    if imprint != digest:
        raise TimestampError("Hash im Zeitstempel passt nicht zur Datei")
    if resp_nonce != nonce:
        raise TimestampError("Nonce passt nicht, Antwort gehört nicht zu dieser Anfrage")
    return gen_time, serial


def verify_with_openssl(data_path: Path, tsr_path: Path) -> None:
    cmd = ["openssl", "ts", "-verify", "-data", str(data_path), "-in", str(tsr_path),
           "-CAfile", config.TSA_CA_FILE]
    if config.TSA_UNTRUSTED_FILE:
        cmd += ["-untrusted", config.TSA_UNTRUSTED_FILE]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TimestampError(f"openssl ts -verify nicht ausführbar: {exc}") from exc
    if res.returncode != 0 or "Verification: OK" not in res.stdout:
        raise TimestampError(f"openssl ts -verify fehlgeschlagen: {res.stdout.strip()} {res.stderr.strip()}")


def _write_json(path: Path, r: TimestampResult) -> None:
    meta = {"file": path.name, "sha256": r.sha256_hex, "gen_time": r.gen_time.isoformat(),
            "serial_number": r.serial_number, "tsa_url": r.tsa_url}
    r.json_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _log(path: Path, r: TimestampResult) -> None:
    log.info("Zeitstempel %s%s sha256=%s genTime=%s serial=%s tsa=%s", path.name,
             " (vorhanden)" if r.reused else "", r.sha256_hex, r.gen_time.isoformat(), r.serial_number,
             r.tsa_url)


def create_timestamp(path: Path, out_dir: Path | None = None) -> TimestampResult:
    """Holt einen geprüften Zeitstempel für `path` und legt `<name>.tsr` ab."""
    path = Path(path)
    out_dir = Path(out_dir) if out_dir else path.parent
    digest = sha256_file(path)
    tsr_path = out_dir / f"{path.name}.tsr"
    tmp_path = out_dir / f"{path.name}.tsr.part"
    errors: list[str] = []

    with _tsa_lock:
        for url in [config.TSA_URL, *config.TSA_FALLBACK_URLS]:
            nonce = secrets.randbits(63)
            try:
                resp_der = _post(url, _build_request(digest, nonce))
                gen_time, serial = _check_response(resp_der, digest, nonce)
                tmp_path.write_bytes(resp_der)
                verify_with_openssl(path, tmp_path)
            except TimestampError as exc:
                tmp_path.unlink(missing_ok=True)
                errors.append(f"{url}: {exc}")
                log.warning("Zeitstempel über %s fehlgeschlagen: %s", url, exc)
                continue

            tmp_path.replace(tsr_path)
            result = TimestampResult(tsr_path, digest.hex(), gen_time, serial, url)
            if config.TSA_WRITE_JSON:
                _write_json(path, result)
            _log(path, result)
            return result

    raise TimestampError("Kein gültiger Zeitstempel: " + "; ".join(errors))


def existing_timestamp(path: Path, out_dir: Path | None = None) -> TimestampResult | None:
    """Vorhandene `<name>.tsr`, sofern sie per openssl zur aktuellen Datei passt, sonst None."""
    path = Path(path)
    tsr_path = (Path(out_dir) if out_dir else path.parent) / f"{path.name}.tsr"
    if not tsr_path.is_file():
        return None
    try:
        verify_with_openssl(path, tsr_path)
        imprint, _, gen_time, serial = _parse_response(tsr_path.read_bytes())
    except TimestampError as exc:
        log.info("Vorhandene %s ungültig, wird neu gestempelt: %s", tsr_path.name, exc)
        return None
    tsa = "?"
    if tsr_path.with_name(tsr_path.name + ".json").is_file():
        try:
            tsa = json.loads(tsr_path.with_name(tsr_path.name + ".json").read_text("utf-8"))["tsa_url"]
        except (ValueError, KeyError):
            pass
    return TimestampResult(tsr_path, imprint.hex(), gen_time, serial, tsa, reused=True)


def get_or_create_timestamp(path: Path, out_dir: Path | None = None) -> TimestampResult:
    """Wiederverwendet eine gültige .tsr (z. B. wenn nur ihr Upload gescheitert war), sonst neu stempeln."""
    r = existing_timestamp(path, out_dir)
    if r is None:
        return create_timestamp(path, out_dir)
    if config.TSA_WRITE_JSON and not r.json_path.is_file():
        _write_json(Path(path), r)
    _log(Path(path), r)
    return r


def main() -> None:
    p = argparse.ArgumentParser(description="RFC-3161-Zeitstempel erzeugen oder prüfen")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stamp")
    s.add_argument("file", type=Path)
    v = sub.add_parser("verify")
    v.add_argument("file", type=Path)
    v.add_argument("tsr", type=Path)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.cmd == "stamp":
            r = create_timestamp(args.file)
            print(f"{r.tsr_path}  genTime={r.gen_time.isoformat()}  serial={r.serial_number}  tsa={r.tsa_url}")
        else:
            verify_with_openssl(args.file, args.tsr)
            print("Verification: OK")
    except TimestampError as exc:
        raise SystemExit(f"FEHLER: {exc}")


if __name__ == "__main__":
    main()
