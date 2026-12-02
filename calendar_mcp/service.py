"""Couche métier : agenda multi-tenant stocké dans SQLite.

Chaque requête SQL filtre sur ``tenant_id`` : un tenant ne peut jamais lire
ni modifier les rendez-vous d'un autre, même s'il connaît leur identifiant.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

SLOT_MINUTES = 30
OPENING_HOUR = 9
CLOSING_HOUR = 18
MAX_PAGE_SIZE = 50


class CalendarError(Exception):
    """Erreur métier pensée pour être lue par un LLM.

    ``code`` est stable (exploitable par programme), ``message`` explique
    le problème et ``hint`` dit à l'assistant quoi faire ensuite.
    """

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        text = f"[{self.code}] {self.message}"
        return f"{text} Suggestion : {self.hint}" if self.hint else text


@dataclass(frozen=True)
class Appointment:
    id: int
    tenant_id: str
    client_name: str
    start: datetime
    end: datetime
    status: str

    def to_summary(self) -> dict:
        """Champs projetés : seulement ce dont l'assistant a besoin (moins de tokens)."""
        return {
            "id": self.id,
            "client": self.client_name,
            "start": self.start.isoformat(timespec="minutes"),
            "end": self.end.isoformat(timespec="minutes"),
            "status": self.status,
        }


def parse_datetime(value: str, field: str = "start") -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise CalendarError(
            "INVALID_DATETIME",
            f"Le champ '{field}' ne contient pas une date valide : '{value}'.",
            "Utilise le format ISO 8601, par exemple 2027-03-15T10:30.",
        ) from None
    return dt.replace(tzinfo=None, second=0, microsecond=0)


class CalendarService:
    def __init__(self, db_path: str = ":memory:") -> None:
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS appointments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                client_name TEXT NOT NULL,
                start TEXT NOT NULL,
                end TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'confirmed'
            );
            CREATE INDEX IF NOT EXISTS idx_tenant_start ON appointments(tenant_id, start);
            """
        )

    # ---------- helpers ----------

    @staticmethod
    def _row(row: sqlite3.Row) -> Appointment:
        return Appointment(
            id=row["id"],
            tenant_id=row["tenant_id"],
            client_name=row["client_name"],
            start=datetime.fromisoformat(row["start"]),
            end=datetime.fromisoformat(row["end"]),
            status=row["status"],
        )

    @staticmethod
    def _check_slot(start: datetime) -> datetime:
        if start.minute % SLOT_MINUTES != 0:
            raise CalendarError(
                "INVALID_SLOT",
                f"Les créneaux commencent toutes les {SLOT_MINUTES} minutes.",
                "Choisis une heure en :00 ou :30, ou appelle list_available_slots.",
            )
        end = start + timedelta(minutes=SLOT_MINUTES)
        if start.weekday() >= 5 or start.hour < OPENING_HOUR or end.hour > CLOSING_HOUR or (
            end.hour == CLOSING_HOUR and end.minute > 0
        ):
            raise CalendarError(
                "OUTSIDE_OPENING_HOURS",
                f"{start.isoformat(timespec='minutes')} est hors des horaires d'ouverture "
                f"(lun.–ven., {OPENING_HOUR}h–{CLOSING_HOUR}h).",
                "Appelle list_available_slots pour obtenir des créneaux valides.",
            )
        if start < datetime.now():
            raise CalendarError("SLOT_IN_PAST", "Ce créneau est déjà passé.", "Choisis une date future.")
        return end

    def _is_taken(self, tenant_id: str, start: datetime, exclude_id: int | None = None) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM appointments WHERE tenant_id = ? AND start = ? AND status = 'confirmed' "
            "AND id IS NOT ?",
            (tenant_id, start.isoformat(), exclude_id),
        ).fetchone()
        return row is not None

    # ---------- lecture ----------

    def get(self, tenant_id: str, appointment_id: int) -> Appointment:
        row = self._db.execute(
            "SELECT * FROM appointments WHERE id = ? AND tenant_id = ?", (appointment_id, tenant_id)
        ).fetchone()
        if row is None:
            # Même message qu'un id inexistant : on ne révèle pas l'existence
            # d'un rendez-vous appartenant à un autre tenant.
            raise CalendarError(
                "APPOINTMENT_NOT_FOUND",
                f"Aucun rendez-vous avec l'id {appointment_id}.",
                "Appelle list_appointments pour retrouver le bon identifiant.",
            )
        return self._row(row)

    def list_appointments(self, tenant_id: str, date_from: str, date_to: str, page: int = 1,
                          page_size: int = 20) -> dict:
        start, end = parse_datetime(date_from, "date_from"), parse_datetime(date_to, "date_to")
        if end <= start:
            raise CalendarError("INVALID_RANGE", "date_to doit être après date_from.")
        page_size = max(1, min(page_size, MAX_PAGE_SIZE))
        page = max(1, page)
        total = self._db.execute(
            "SELECT COUNT(*) FROM appointments WHERE tenant_id = ? AND start >= ? AND start < ?",
            (tenant_id, start.isoformat(), end.isoformat()),
        ).fetchone()[0]
        rows = self._db.execute(
            "SELECT * FROM appointments WHERE tenant_id = ? AND start >= ? AND start < ? "
            "ORDER BY start LIMIT ? OFFSET ?",
            (tenant_id, start.isoformat(), end.isoformat(), page_size, (page - 1) * page_size),
        ).fetchall()
        return {
            "items": [self._row(r).to_summary() for r in rows],
            "page": page,
            "total": total,
            "has_more": page * page_size < total,
        }

    def available_slots(self, tenant_id: str, day: str, limit: int = 10) -> list[str]:
        d = parse_datetime(day if "T" in day else f"{day}T00:00", "day")
        slots = []
        cursor = d.replace(hour=OPENING_HOUR, minute=0)
        while cursor.hour < CLOSING_HOUR and len(slots) < limit:
            if d.weekday() < 5 and cursor > datetime.now() and not self._is_taken(tenant_id, cursor):
                slots.append(cursor.isoformat(timespec="minutes"))
            cursor += timedelta(minutes=SLOT_MINUTES)
        return slots

    # ---------- écriture ----------

    def book(self, tenant_id: str, client_name: str, start_iso: str) -> Appointment:
        client_name = client_name.strip()
        if not client_name or len(client_name) > 100:
            raise CalendarError("INVALID_CLIENT_NAME", "Le nom du client doit faire entre 1 et 100 caractères.")
        start = parse_datetime(start_iso)
        end = self._check_slot(start)
        with self._lock:
            if self._is_taken(tenant_id, start):
                raise CalendarError(
                    "SLOT_TAKEN",
                    f"Le créneau {start.isoformat(timespec='minutes')} est déjà réservé.",
                    "Appelle list_available_slots pour proposer un autre créneau.",
                )
            cur = self._db.execute(
                "INSERT INTO appointments (tenant_id, client_name, start, end) VALUES (?, ?, ?, ?)",
                (tenant_id, client_name, start.isoformat(), end.isoformat()),
            )
            self._db.commit()
        return self.get(tenant_id, cur.lastrowid)

    def reschedule(self, tenant_id: str, appointment_id: int, new_start_iso: str) -> Appointment:
        appt = self.get(tenant_id, appointment_id)
        if appt.status != "confirmed":
            raise CalendarError("APPOINTMENT_CANCELLED", "Ce rendez-vous est annulé et ne peut pas être déplacé.",
                                "Réserve un nouveau rendez-vous avec book_appointment.")
        start = parse_datetime(new_start_iso, "new_start")
        end = self._check_slot(start)
        with self._lock:
            if self._is_taken(tenant_id, start, exclude_id=appointment_id):
                raise CalendarError("SLOT_TAKEN", f"Le créneau {start.isoformat(timespec='minutes')} est déjà réservé.",
                                    "Appelle list_available_slots pour proposer un autre créneau.")
            self._db.execute(
                "UPDATE appointments SET start = ?, end = ? WHERE id = ? AND tenant_id = ?",
                (start.isoformat(), end.isoformat(), appointment_id, tenant_id),
            )
            self._db.commit()
        return self.get(tenant_id, appointment_id)

    def cancel(self, tenant_id: str, appointment_id: int) -> Appointment:
        self.get(tenant_id, appointment_id)
        with self._lock:
            self._db.execute(
                "UPDATE appointments SET status = 'cancelled' WHERE id = ? AND tenant_id = ?",
                (appointment_id, tenant_id),
            )
            self._db.commit()
        return self.get(tenant_id, appointment_id)
