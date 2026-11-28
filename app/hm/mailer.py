"""E-Mail-Versand per SMTP. Ohne SMTP_HOST wird nur protokolliert (Admin → Mail-Log)."""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from . import config
from .models import MailLog

log = logging.getLogger("hm.mail")


def send_mail(db, subject: str, body: str, attachment: Path | None = None,
              visit_id: str | None = None, to: str | None = None) -> MailLog:
    to = to or config.NOTIFY_EMAIL
    entry = MailLog(to_addr=to, subject=subject, body=body, visit_id=visit_id,
                    attachment=attachment.name if attachment else "", status="")
    if not config.smtp_enabled() or not to:
        entry.status = "nur protokolliert (" + ("kein SMTP" if not config.smtp_enabled() else "NOTIFY_EMAIL leer") + ")"
        log.info("MAIL (nicht versendet) an %s: %s\n%s", to, subject, body)
    else:
        msg = EmailMessage()
        msg["From"] = config.MAIL_FROM
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        if attachment and attachment.is_file():
            msg.add_attachment(attachment.read_bytes(), maintype="application", subtype="pdf",
                               filename=attachment.name)
        try:
            if config.SMTP_SSL:
                with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT,
                                      context=ssl.create_default_context(), timeout=20) as s:
                    _login_send(s, msg)
            else:
                with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
                    if config.SMTP_STARTTLS:
                        s.starttls(context=ssl.create_default_context())
                    _login_send(s, msg)
            entry.status = "versendet"
        except Exception as e:  # noqa: BLE001 – Fehler landet im Log, Ablauf läuft weiter
            entry.status = "Fehler"
            entry.error = repr(e)
            log.exception("Mailversand fehlgeschlagen")
    db.add(entry)
    db.commit()
    return entry


def _login_send(s: smtplib.SMTP, msg: EmailMessage) -> None:
    if config.SMTP_USER:
        s.login(config.SMTP_USER, config.SMTP_PASSWORD)
    s.send_message(msg)
