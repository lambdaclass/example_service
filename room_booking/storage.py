"""SQLite persistence for room bookings."""

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
import threading

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id         TEXT PRIMARY KEY,
    room       TEXT NOT NULL,
    title      TEXT NOT NULL,
    start      TEXT NOT NULL,
    end        TEXT NOT NULL,
    created_at TEXT NOT NULL,
    idem_key   TEXT,
    idem_hash  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS bookings_idem ON bookings(room, idem_key)
    WHERE idem_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS bookings_room_start ON bookings(room, start);
CREATE INDEX IF NOT EXISTS bookings_room_start_id ON bookings(room, start, id);
"""


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt is not None else None


class BookingStore:
    def __init__(self, path=None):
        self.path = path or os.environ.get("DATABASE_PATH", "bookings.db")
        self._local = threading.local()
        self._conn = None
        self.init_schema()

    def _get_conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
        return conn

    def init_schema(self):
        conn = self._get_conn()
        with conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def transaction(self, exclusive=False):
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE" if exclusive else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise

    @staticmethod
    def _row_to_booking(row):
        return {
            "id": row["id"],
            "room": row["room"],
            "title": row["title"],
            "start": row["start"],
            "end": row["end"],
            "created_at": row["created_at"],
        }

    def insert(self, booking, idem_key=None, idem_hash=None):
        conn = self._get_conn()
        with conn:
            conn.execute(
                "INSERT INTO bookings (id, room, title, start, end, created_at, idem_key, idem_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    booking["id"],
                    booking["room"],
                    booking["title"],
                    booking["start"],
                    booking["end"],
                    booking["created_at"],
                    idem_key,
                    idem_hash,
                ),
            )

    def get_by_id(self, booking_id):
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM bookings WHERE id = ?", (booking_id,)
        ).fetchone()
        return self._row_to_booking(row) if row else None

    def get_by_key(self, room, idem_key):
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM bookings WHERE room = ? AND idem_key = ?",
            (room, idem_key),
        ).fetchone()
        return (self._row_to_booking(row), row["idem_hash"]) if row else (None, None)

    def overlaps(self, room, start, end, exclude_id=None):
        conn = self._get_conn()
        sql = (
            "SELECT * FROM bookings WHERE room = ? AND start < ? AND end > ?"
        )
        params = [room, _iso(end), _iso(start)]
        if exclude_id is not None:
            sql += " AND id <> ?"
            params.append(exclude_id)
        sql += " ORDER BY start, id"
        return [self._row_to_booking(r) for r in conn.execute(sql, params).fetchall()]

    def list_bookings(self, room=None, start=None, end=None, limit=None, cursor=None):
        conn = self._get_conn()
        sql = "SELECT * FROM bookings"
        where = []
        params = []
        if room is not None:
            where.append("room = ?")
            params.append(room)
        if start is not None and end is not None:
            where.append("start < ? AND end > ?")
            params.extend([_iso(end), _iso(start)])
        elif start is not None:
            where.append("end > ?")
            params.append(_iso(start))
        elif end is not None:
            where.append("start < ?")
            params.append(_iso(end))
        if cursor is not None:
            cursor_start, cursor_id = cursor
            where.append("(start > ?) OR (start = ? AND id > ?)")
            params.extend([cursor_start, cursor_start, cursor_id])
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY start, id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit + 1)
        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_booking(r) for r in rows]

    def delete(self, booking_id):
        conn = self._get_conn()
        with conn:
            cur = conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
            return cur.rowcount > 0
