"""Datenmodell (SQLAlchemy 2)."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, inspect, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Staff(Base):
    """Benutzerkonto. Ebene 1 Admin (is_admin), Ebene 2 Objektleitung (is_office, Rechte in perms),
    Ebene 3 MitarbeiterIn (weder noch). Anmeldung als „Vorname.Nachname“ bzw. „admin“."""
    __tablename__ = "staff"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    username: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(200), default="")  # leer = noch kein Passwort gesetzt
    must_change_pw: Mapped[bool] = mapped_column(Boolean, default=True)   # Startpasswort beim 1. Login ändern
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_office: Mapped[bool] = mapped_column(Boolean, default=False)       # Objektleitung / Disposition
    perms: Mapped[str] = mapped_column(String(200), default="")           # Rechte der Objektleitung, kommagetrennt
    photo: Mapped[str] = mapped_column(String(100), default="")           # Profilfoto (Dateiname in STAFF_DIR)


class AuthSession(Base):
    """Angemeldetes Gerät. Gespeichert wird nur der SHA-256 des Tokens aus dem Cookie."""
    __tablename__ = "auth_session"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Property(Base):
    """Liegenschaft."""
    __tablename__ = "property"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(String(300), default="")
    # Freikontingent Kleinreparaturen: none | per_month | per_visit
    free_mode: Mapped[str] = mapped_column(String(20), default="none")
    free_minutes: Mapped[int] = mapped_column(Integer, default=0)
    free_note: Mapped[str] = mapped_column(String(300), default="")
    title_image: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    segments: Mapped[list[Segment]] = relationship(back_populates="property", order_by="Segment.sort",
                                                   cascade="all, delete-orphan")
    tasks: Mapped[list[Task]] = relationship(back_populates="property", order_by="Task.sort",
                                             cascade="all, delete-orphan")
    meters: Mapped[list[Meter]] = relationship(back_populates="property", order_by="Meter.sort",
                                               cascade="all, delete-orphan")


class Segment(Base):
    """Segment / Bereich innerhalb einer Liegenschaft."""
    __tablename__ = "segment"
    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    sort: Mapped[int] = mapped_column(Integer, default=0)
    property: Mapped[Property] = relationship(back_populates="segments")


class Task(Base):
    """Hausmeister-Aufgabe mit Wiederholungslogik."""
    __tablename__ = "task"
    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"))
    segment_id: Mapped[int | None] = mapped_column(ForeignKey("segment.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    photo_required: Mapped[bool] = mapped_column(Boolean, default=False)
    # once | days | weeks | months
    rec_kind: Mapped[str] = mapped_column(String(10), default="weeks")
    rec_interval: Mapped[int] = mapped_column(Integer, default=1)
    start_date: Mapped[date] = mapped_column(Date)
    season_from: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Monat 1–12
    season_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_on: Mapped[date] = mapped_column(Date, default=date.today)

    property: Mapped[Property] = relationship(back_populates="tasks")
    segment: Mapped[Segment | None] = relationship()


class Meter(Base):
    """Zähler."""
    __tablename__ = "meter"
    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    number: Mapped[str] = mapped_column(String(100), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    property: Mapped[Property] = relationship(back_populates="meters")


class Visit(Base):
    """Einsatz. Status: open → locked (Protokoll erzeugt) → done (beendet) | aborted."""
    __tablename__ = "visit"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id"))
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("staff.id"), nullable=True)
    staff_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(10), default="open")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    tab1_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tab2_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tab3_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tab4_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meter_comment: Mapped[str] = mapped_column(Text, default="")
    truth_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pdf_filename: Mapped[str] = mapped_column(String(200), default="")
    pdf_sha256: Mapped[str] = mapped_column(String(64), default="")
    upload_status: Mapped[str] = mapped_column(Text, default="")  # Ergebnis des Nextcloud-Uploads
    # True = Nextcloud-Upload (oder Zeitstempel) fehlt noch → Hintergrund-Job versucht es erneut
    upload_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    # Snapshot der fälligen Aufgaben beim Start (JSON-Text)
    due_snapshot: Mapped[str] = mapped_column(Text, default="[]")

    property: Mapped[Property] = relationship()


class PendingCsv(Base):
    """Tages-CSV, deren Nextcloud-Upload gescheitert ist und automatisch wiederholt wird."""
    __tablename__ = "pending_csv"
    property_id: Mapped[int] = mapped_column(ForeignKey("property.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TaskResult(Base):
    __tablename__ = "task_result"
    __table_args__ = (UniqueConstraint("visit_id", "task_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    # RESTRICT: eine Aufgabe mit Ergebnissen lässt sich nicht löschen (sie wird stattdessen deaktiviert)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="RESTRICT"))
    occurrence: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10))  # done | not_done
    reason: Mapped[str] = mapped_column(Text, default="")
    carried_over: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WinterEntry(Base):
    __tablename__ = "winter_entry"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    activities: Mapped[str] = mapped_column(Text, default="")  # mit " | " getrennt
    note: Mapped[str] = mapped_column(Text, default="")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MeterReading(Base):
    __tablename__ = "meter_reading"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    meter_id: Mapped[int] = mapped_column(ForeignKey("meter.id"))
    value: Mapped[str] = mapped_column(String(50), default="")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meter: Mapped[Meter] = relationship()


class MaterialEntry(Base):
    __tablename__ = "material_entry"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    material: Mapped[str] = mapped_column(String(200), default="")
    quantity: Mapped[str] = mapped_column(String(100), default="")
    repair_minutes: Mapped[int] = mapped_column(Integer, default=0)
    repair_description: Mapped[str] = mapped_column(Text, default="")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Photo(Base):
    __tablename__ = "photo"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    tab: Mapped[int] = mapped_column(Integer)
    ref: Mapped[str] = mapped_column(String(60))  # task:<id> | <entry-uuid>
    filename: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Message(Base):
    """Kommunikationsbox (Reiter 1) – wird sofort gemailt."""
    __tablename__ = "message"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    visit_id: Mapped[str] = mapped_column(ForeignKey("visit.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MailLog(Base):
    __tablename__ = "mail_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    to_addr: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    attachment: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(40))
    error: Mapped[str] = mapped_column(Text, default="")
    visit_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    visit_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    event: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(Text, default="")
    staff_name: Mapped[str] = mapped_column(String(120), default="")
    server_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()


def _migrate() -> None:
    """Bestehende Datenbanken an das Modell anpassen (Google Drive wurde entfernt)."""
    insp = inspect(engine)
    visit_cols = {c["name"] for c in insp.get_columns("visit")}
    staff_cols = {c["name"] for c in insp.get_columns("staff")}
    prop_cols = {c["name"] for c in insp.get_columns("property")}
    with engine.begin() as c:
        if "drive_status" in visit_cols and "upload_status" not in visit_cols:
            c.execute(text("ALTER TABLE visit RENAME COLUMN drive_status TO upload_status"))
        if "drive_file_id" in visit_cols:
            c.execute(text("ALTER TABLE visit DROP COLUMN drive_file_id"))
        if "drive_folder_id" in prop_cols:
            c.execute(text("ALTER TABLE property DROP COLUMN drive_folder_id"))
        # Login (Konten statt Namensauswahl)
        for col, ddl in (("username", "VARCHAR(80)"), ("password_hash", "VARCHAR(200) NOT NULL DEFAULT ''"),
                         ("must_change_pw", "BOOLEAN NOT NULL DEFAULT true"),
                         ("is_admin", "BOOLEAN NOT NULL DEFAULT false"), ("photo", "VARCHAR(100) NOT NULL DEFAULT ''"),
                         ("is_office", "BOOLEAN NOT NULL DEFAULT false"), ("perms", "VARCHAR(200) NOT NULL DEFAULT ''")):
            if col not in staff_cols:
                c.execute(text(f"ALTER TABLE staff ADD COLUMN {col} {ddl}"))
        if "username" not in staff_cols:
            c.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_staff_username ON staff (username)"))
        # Ergebnisse nicht mehr mit der Aufgabe löschen (früher ON DELETE CASCADE)
        for (name,) in c.execute(text(
                "SELECT conname FROM pg_constraint WHERE conrelid = 'task_result'::regclass AND contype = 'f' "
                "AND confrelid = 'task'::regclass AND confdeltype = 'c'")):
            c.execute(text(f'ALTER TABLE task_result DROP CONSTRAINT "{name}"'))
            c.execute(text(f'ALTER TABLE task_result ADD CONSTRAINT "{name}" FOREIGN KEY (task_id) '
                           "REFERENCES task (id) ON DELETE RESTRICT"))
        if "upload_pending" not in visit_cols:
            c.execute(text("ALTER TABLE visit ADD COLUMN upload_pending BOOLEAN NOT NULL DEFAULT false"))
            # bisher gescheiterte Uploads einmalig für die automatische Wiederholung vormerken
            c.execute(text("UPDATE visit SET upload_pending = true WHERE pdf_filename <> '' AND "
                           "(upload_status LIKE '%FEHLER%' OR upload_status LIKE '%OHNE Zeitstempel%')"))
