"""Konfiguration ausschließlich über Umgebungsvariablen."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo


def _bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "ja", "on")


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://hausmeister:hausmeister@db:5432/hausmeister")
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
TZ = ZoneInfo(os.getenv("TZ_NAME", os.getenv("TZ", "Europe/Berlin")))
BASE_URL = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
# Unterpfad hinter einem Reverse Proxy, z. B. "/hausmeister" (leer = App liegt auf "/").
# Der Proxy reicht den Pfad unverändert durch (kein Abschneiden des Präfixes).
BASE_PATH = "/" + os.getenv("BASE_PATH", "").strip().strip("/") if os.getenv("BASE_PATH", "").strip("/ ") else ""
SEED_DEMO = _bool("SEED_DEMO", True)
# Name des Betriebs in Kopfzeile, Seitentitel, QR-Aushang und App-Name auf dem Handy (leer = nur „Hausmeister-App“)
COMPANY_NAME = os.getenv("COMPANY_NAME", "").strip()
APP_TITLE = f"{COMPANY_NAME} – Hausmeister-App" if COMPANY_NAME else "Hausmeister-App"


def _brand(raw: str, default: str = "#1f6f5c") -> str:
    """Hex-Farbe (#rgb oder #rrggbb, # optional) normalisieren; Ungültiges → Standardgrün."""
    v = raw.strip().lstrip("#").lower()
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    return f"#{v}" if len(v) == 6 and all(c in "0123456789abcdef" for c in v) else default


def _mix_white(hex_: str, share: float) -> str:
    """Farbe mit Weiß mischen (share = Anteil Weiß) – für helle Hintergründe."""
    rgb = [int(hex_[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(c + (255 - c) * share):02x}" for c in rgb)


def _ink_on(hex_: str) -> str:
    """Schriftfarbe auf der Markenfarbe: Weiß auf dunklen, Fast-Schwarz auf hellen Farben."""
    r, g, b = (int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return "#ffffff" if (1.05 / (lum + 0.05)) >= ((lum + 0.05) / 0.05) else "#1d2a26"


# Markenfarbe (Kopfzeile, Buttons, Links, PDF-Überschriften, Handy-Statusleiste), z. B. #1f6f5c
BRAND_COLOR = _brand(os.getenv("BRAND_COLOR", ""))
BRAND_SOFT = _mix_white(BRAND_COLOR, 0.88)   # helle Flächen (Hinweise, Badges)
BRAND_PALE = _mix_white(BRAND_COLOR, 0.94)   # sehr helle Flächen (PDF-Tabellenköpfe)
BRAND_INK = _ink_on(BRAND_COLOR)
BRAND_ACCENT = _mix_white(BRAND_COLOR, 0.6)  # Punkt im App-Icon

# Zugangsschutz: eigene Konten je MitarbeiterIn (siehe auth.py)
# Passwort des Kontos „admin“: kommt bei jedem Start aus ADMIN_PASSWORD, in der App nicht änderbar.
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "") or "180")  # so lange bleibt ein Gerät angemeldet (gleitend)

# Benachrichtigungen
NOTIFY_EMAIL = os.getenv("NOTIFY_EMAIL", "").strip()  # Empfänger der Einsatz- und Kommentar-Mails
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)
SMTP_SSL = _bool("SMTP_SSL", False)
MAIL_FROM = os.getenv("MAIL_FROM", SMTP_USER or "hausmeister-app@localhost")
MAIL_ATTACH_PDF = _bool("MAIL_ATTACH_PDF", True)

# Nextcloud (WebDAV) – Ablage für PDFs und CSVs
NEXTCLOUD_URL = os.getenv("NEXTCLOUD_URL", "").rstrip("/")          # z. B. https://host/cloud
NEXTCLOUD_USER = os.getenv("NEXTCLOUD_USER", "")
NEXTCLOUD_APP_PASSWORD = os.getenv("NEXTCLOUD_APP_PASSWORD", "")
NEXTCLOUD_FOLDER = os.getenv("NEXTCLOUD_FOLDER", "Hausmeister-App").strip("/")
NEXTCLOUD_VERIFY_TLS = _bool("NEXTCLOUD_VERIFY_TLS", True)

# RFC-3161-Zeitstempel (siehe timestamping.py) – vor jedem Nextcloud-Upload
TSA_URL = os.getenv("TSA_URL", "").strip() or "http://timestamp.digicert.com"
TSA_FALLBACK_URLS = [u.strip() for u in os.getenv("TSA_FALLBACK_URLS", "").split(",") if u.strip()]
TSA_TIMEOUT_S = float(os.getenv("TSA_TIMEOUT_S", "") or "30")
TSA_RETRIES = max(1, int(os.getenv("TSA_RETRIES", "") or "3"))
TSA_REQUIRED = _bool("TSA_REQUIRED", True)          # true: kein Upload ohne gültigen Zeitstempel
TSA_CA_FILE = os.getenv("TSA_CA_FILE", "").strip() or "/etc/ssl/certs/ca-certificates.crt"
TSA_UNTRUSTED_FILE = os.getenv("TSA_UNTRUSTED_FILE", "").strip() or None
TSA_USERNAME = os.getenv("TSA_USERNAME", "") or None
TSA_PASSWORD = os.getenv("TSA_PASSWORD", "") or None
TSA_WRITE_JSON = _bool("TSA_WRITE_JSON", False)

# Gescheiterte Nextcloud-Uploads (PDF, CSV) automatisch wiederholen: Prüfintervall in Sekunden (0 = aus)
UPLOAD_RETRY_SECONDS = int(os.getenv("UPLOAD_RETRY_SECONDS", "") or "300")

# Wöchentliche Datensicherung in die Nextcloud (siehe backup.py), gleicher Nextcloud-Benutzer.
# Eigener Ordner neben NEXTCLOUD_FOLDER, weil jener mit Lesenden geteilt wird – die Sicherung NICHT teilen.
BACKUP_ENABLED = _bool("BACKUP_ENABLED", True)
BACKUP_FOLDER = (os.getenv("BACKUP_FOLDER", "").strip().strip("/") or f"{NEXTCLOUD_FOLDER}-Backup")
BACKUP_WEEKDAY = int(os.getenv("BACKUP_WEEKDAY", "") or "6") % 7   # 0 = Montag … 6 = Sonntag
BACKUP_HOUR = int(os.getenv("BACKUP_HOUR", "") or "3") % 24        # Ortszeit (TZ_NAME)
BACKUP_KEEP = max(1, int(os.getenv("BACKUP_KEEP", "") or "8"))     # so viele Wochenstände bleiben in der Nextcloud

PHOTO_MAX_BYTES = int(os.getenv("PHOTO_MAX_BYTES", str(15 * 1024 * 1024)))

PHOTO_DIR = DATA_DIR / "photos"
TITLE_DIR = DATA_DIR / "titles"
STAFF_DIR = DATA_DIR / "staff"
EXPORT_PDF_DIR = DATA_DIR / "exports" / "pdf"
EXPORT_CSV_DIR = DATA_DIR / "exports" / "csv"
BACKUP_DIR = DATA_DIR / "backup"


def ensure_dirs() -> None:
    for d in (PHOTO_DIR, TITLE_DIR, STAFF_DIR, EXPORT_PDF_DIR, EXPORT_CSV_DIR, BACKUP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def nextcloud_enabled() -> bool:
    return bool(NEXTCLOUD_URL and NEXTCLOUD_USER and NEXTCLOUD_APP_PASSWORD)


def smtp_enabled() -> bool:
    return bool(SMTP_HOST)
