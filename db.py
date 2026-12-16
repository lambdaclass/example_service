"""SQLite storage for the room booking API."""

import os
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY,
    room TEXT NOT NULL,
    title TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bookings_room_start ON bookings (room, start, id);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key TEXT PRIMARY KEY,
    body_hash TEXT NOT NULL,
    booking_id TEXT NOT NULL
);
"""

_write_lock = threading.Lock()


def database_path():
    return os.environ.get("DATABASE_PATH", "bookings.db")


def get_connection():
    conn = sqlite3.connect(database_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db():
    conn = get_connection()
    try:
        with conn:
            conn.executescript(SCHEMA)
    finally:
        conn.close()
