"""Хранение записей и клиентов в SQLite (файл bookings.db создаётся сам)."""
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import config

ACTIVE = ("new", "confirmed")
STATUS_RU = {
    "new": "⏳ ждёт подтверждения",
    "confirmed": "✅ подтверждена",
    "declined": "❌ отклонена",
    "cancelled": "🚫 отменена клиентом",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER NOT NULL,
    username  TEXT,
    name      TEXT NOT NULL,
    phone     TEXT NOT NULL,
    service   TEXT NOT NULL,
    start     TEXT NOT NULL,
    "end"     TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'new',
    created   TEXT NOT NULL,
    reminded  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_start ON bookings(start);
CREATE TABLE IF NOT EXISTS clients (
    user_id INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    phone   TEXT NOT NULL
);
"""


@contextmanager
def connect():
    conn = sqlite3.connect(config.DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init() -> None:
    with connect() as c:
        c.executescript(SCHEMA)


def _row(r):
    if r is None:
        return None
    d = dict(r)
    d["start"] = datetime.fromisoformat(d["start"])
    d["end"] = datetime.fromisoformat(d["end"])
    return d


# ---------- Клиенты ----------
def get_client(user_id: int):
    with connect() as c:
        r = c.execute("SELECT * FROM clients WHERE user_id=?", (user_id,)).fetchone()
        return dict(r) if r else None


def save_client(user_id: int, name: str, phone: str) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO clients(user_id,name,phone) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, phone=excluded.phone",
            (user_id, name, phone),
        )


# ---------- Записи ----------
def busy_intervals(day: date):
    """Занятые интервалы (start, end) активных записей на день."""
    lo = datetime.combine(day, datetime.min.time())
    hi = lo + timedelta(days=1)
    with connect() as c:
        rows = c.execute(
            f'SELECT start,"end" FROM bookings WHERE status IN {ACTIVE} AND start < ? AND "end" > ?',
            (hi.isoformat(), lo.isoformat()),
        ).fetchall()
    return [(datetime.fromisoformat(r[0]), datetime.fromisoformat(r[1])) for r in rows]


def add_booking(user_id, username, name, phone, service, start: datetime, end: datetime, now: datetime):
    """Создаёт запись, если время всё ещё свободно. Возвращает id или None (слот занят)."""
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")  # блокировка от двойной записи на одно время
        clash = c.execute(
            f'SELECT 1 FROM bookings WHERE status IN {ACTIVE} AND start < ? AND "end" > ?',
            (end.isoformat(), start.isoformat()),
        ).fetchone()
        if clash:
            c.execute("ROLLBACK")
            return None
        cur = c.execute(
            'INSERT INTO bookings(user_id,username,name,phone,service,start,"end",status,created) '
            "VALUES(?,?,?,?,?,?,?,'new',?)",
            (user_id, username, name, phone, service, start.isoformat(), end.isoformat(), now.isoformat()),
        )
        c.execute("COMMIT")
        return cur.lastrowid


def get_booking(booking_id: int):
    with connect() as c:
        return _row(c.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone())


def set_status(booking_id: int, status: str, only_if=None) -> bool:
    """Меняет статус. only_if — допустимые текущие статусы. True, если изменено."""
    with connect() as c:
        if only_if:
            marks = ",".join("?" * len(only_if))
            cur = c.execute(
                f"UPDATE bookings SET status=? WHERE id=? AND status IN ({marks})",
                (status, booking_id, *only_if),
            )
        else:
            cur = c.execute("UPDATE bookings SET status=? WHERE id=?", (status, booking_id))
        return cur.rowcount > 0


def user_upcoming(user_id: int, now: datetime):
    with connect() as c:
        rows = c.execute(
            f"SELECT * FROM bookings WHERE user_id=? AND status IN {ACTIVE} AND start>=? ORDER BY start",
            (user_id, now.isoformat()),
        ).fetchall()
    return [_row(r) for r in rows]


def day_bookings(day: date):
    lo = datetime.combine(day, datetime.min.time())
    hi = lo + timedelta(days=1)
    with connect() as c:
        rows = c.execute(
            f"SELECT * FROM bookings WHERE status IN {ACTIVE} AND start>=? AND start<? ORDER BY start",
            (lo.isoformat(), hi.isoformat()),
        ).fetchall()
    return [_row(r) for r in rows]


def all_bookings():
    with connect() as c:
        rows = c.execute("SELECT * FROM bookings ORDER BY start").fetchall()
    return [_row(r) for r in rows]


def due_reminders(now: datetime, hours: int):
    """Подтверждённые записи, до которых осталось <= hours часов и которым ещё не напомнили.
    Не напоминаем тем, кто записался меньше чем за hours часов — они и так помнят."""
    edge = now + timedelta(hours=hours)
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM bookings WHERE status='confirmed' AND reminded=0 AND start>? AND start<=?",
            (now.isoformat(), edge.isoformat()),
        ).fetchall()
    result = []
    for r in map(_row, rows):
        if datetime.fromisoformat(r["created"]) <= r["start"] - timedelta(hours=hours):
            result.append(r)
    return result


def mark_reminded(booking_id: int) -> None:
    with connect() as c:
        c.execute("UPDATE bookings SET reminded=1 WHERE id=?", (booking_id,))
