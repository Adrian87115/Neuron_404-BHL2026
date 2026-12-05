"""SQLite storage. One connection, used only from the asyncio event-loop thread."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY,
    drone_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    battery REAL NOT NULL,
    state TEXT
);
CREATE INDEX IF NOT EXISTS telemetry_drone ON telemetry(drone_id, id);

CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    drone_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    path TEXT NOT NULL,            -- relative to output/, e.g. photos/drone-1_....jpg
    thumb TEXT,                    -- relative to output/
    source TEXT,                   -- what the picture shows: Unity scene object or stand-in file
    analyzed INTEGER NOT NULL DEFAULT 0,
    incident_type TEXT,
    severity INTEGER,
    visible_people INTEGER,
    description TEXT,
    confidence REAL,
    needs_review INTEGER,
    incident_id INTEGER REFERENCES incidents(id)
);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    severity INTEGER NOT NULL,
    visible_people INTEGER NOT NULL,
    description TEXT,
    confidence REAL NOT NULL,
    needs_review INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    drone_id TEXT,                 -- drone that sent the latest photo
    photo_id INTEGER,              -- latest photo
    photo_count INTEGER NOT NULL DEFAULT 1
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)  # autocommit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None
