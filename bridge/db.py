"""
SQLite storage for the offline data bridge.

This is the only module that contains SQL. The rest of the app calls the
helper functions below.

Tables
    latest_state      one row per channel: what is true right now
    snapshots         append-only history, used for timeline replay
    operator_actions  decisions from the dashboard, polled by Unity / the agent

Run `python db.py` to create the database by hand.
"""

import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("bridge.db")

# Paths are relative to this file, so it works from any working directory.
DB_PATH = Path(__file__).resolve().parent / "data" / "mission.db"

CHANNELS = ("events", "drones", "ai_stream", "resources")

# How long a writer waits for another writer to finish before giving up.
BUSY_TIMEOUT_SECONDS = 5.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS latest_state (
    channel      TEXT PRIMARY KEY,
    updated_at   REAL,
    payload_json TEXT
);

CREATE TABLE IF NOT EXISTS snapshots (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    channel       TEXT,
    sim_timestamp REAL,
    recorded_at   REAL,
    payload_json  TEXT
);

CREATE INDEX IF NOT EXISTS idx_snapshots_channel_time
    ON snapshots (channel, sim_timestamp);

CREATE TABLE IF NOT EXISTS operator_actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   REAL,
    action_type  TEXT,
    target_id    TEXT,
    payload_json TEXT,
    status       TEXT
);
"""


# ---------------------------------------------------------------------------
# Connection handling
# ---------------------------------------------------------------------------

@contextmanager
def connect():
    """
    Open a short-lived connection, commit on success, and always close it.

    A fresh connection per operation is cheap with SQLite and avoids sharing
    one connection between threads.
    """
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    try:
        # "synchronous" resets on every new connection, so set it each time.
        conn.execute("PRAGMA synchronous=NORMAL;")
        with conn:  # commits, or rolls back if an exception is raised
            yield conn
    finally:
        conn.close()


def init_db():
    """Create the data folder, tables and index. Safe to call repeatedly."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with connect() as conn:
        # WAL lets readers keep reading while one writer writes.
        # The setting is stored in the database file itself.
        mode = conn.execute("PRAGMA journal_mode=WAL;").fetchone()[0]
        conn.executescript(SCHEMA)

    log.info("Database ready at %s (journal_mode=%s)", DB_PATH, mode)


# ---------------------------------------------------------------------------
# Small internal helpers
# ---------------------------------------------------------------------------

def _check_channel(channel):
    if channel not in CHANNELS:
        raise ValueError(
            f"Unknown channel '{channel}'. Expected one of: {', '.join(CHANNELS)}"
        )


def _to_json(value):
    # allow_nan=False: NaN and Infinity are not valid JSON and would break
    # JSON.parse() in the dashboard, so reject them here.
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _pick_sim_timestamp(payload, explicit, fallback):
    """
    Choose the timeline position of a snapshot, in this order:
      1. the value passed in by the caller
      2. a numeric "sim_timestamp" field in the payload (objects only)
      3. the current wall-clock time
    """
    if explicit is not None:
        return float(explicit)

    if isinstance(payload, dict):
        value = payload.get("sim_timestamp")
        # bool is a subclass of int in Python, so exclude it explicitly.
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)

    return fallback


def _action_from_row(row):
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "action_type": row["action_type"],
        "target_id": row["target_id"],
        "payload": json.loads(row["payload_json"]),
        "status": row["status"],
    }


# ---------------------------------------------------------------------------
# Channel state and history
# ---------------------------------------------------------------------------

def save_channel(channel, payload, sim_timestamp=None):
    """
    Store a new version of a channel.

    Updates latest_state and appends to snapshots in ONE transaction, so the
    two tables can never disagree.
    """
    _check_channel(channel)

    now = time.time()
    payload_json = _to_json(payload)
    sim_ts = _pick_sim_timestamp(payload, sim_timestamp, fallback=now)

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO latest_state (channel, updated_at, payload_json)
            VALUES (?, ?, ?)
            ON CONFLICT(channel) DO UPDATE SET
                updated_at   = excluded.updated_at,
                payload_json = excluded.payload_json
            """,
            (channel, now, payload_json),
        )
        cursor = conn.execute(
            """
            INSERT INTO snapshots (channel, sim_timestamp, recorded_at, payload_json)
            VALUES (?, ?, ?, ?)
            """,
            (channel, sim_ts, now, payload_json),
        )
        snapshot_id = cursor.lastrowid

    log.debug("Saved %s (snapshot #%s, %d bytes)", channel, snapshot_id, len(payload_json))
    return {"snapshot_id": snapshot_id, "sim_timestamp": sim_ts, "recorded_at": now}


def get_latest(channel):
    """Return {"updated_at", "payload"} for a channel, or None if no data yet."""
    _check_channel(channel)

    with connect() as conn:
        row = conn.execute(
            "SELECT updated_at, payload_json FROM latest_state WHERE channel = ?",
            (channel,),
        ).fetchone()

    if row is None:
        return None
    return {"updated_at": row["updated_at"], "payload": json.loads(row["payload_json"])}


def get_all_latest():
    """Return {channel: payload or None} for all channels, from a single query."""
    with connect() as conn:
        rows = conn.execute("SELECT channel, payload_json FROM latest_state").fetchall()

    state = {channel: None for channel in CHANNELS}
    for row in rows:
        state[row["channel"]] = json.loads(row["payload_json"])
    return state


def get_history(channel, limit=50, from_ts=None, to_ts=None):
    """
    Return up to `limit` snapshots in the time range.

    If more rows match than `limit`, the NEWEST ones are kept. The result is
    ordered oldest to newest, ready to play back.
    """
    _check_channel(channel)

    # Only fixed text is added to the SQL; all values go through "?" parameters.
    sql = "SELECT * FROM snapshots WHERE channel = ?"
    params = [channel]

    if from_ts is not None:
        sql += " AND sim_timestamp >= ?"
        params.append(from_ts)
    if to_ts is not None:
        sql += " AND sim_timestamp <= ?"
        params.append(to_ts)

    sql += " ORDER BY sim_timestamp DESC, id DESC LIMIT ?"
    params.append(max(0, int(limit)))  # a negative LIMIT would mean "no limit"

    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [
        {
            "id": row["id"],
            "sim_timestamp": row["sim_timestamp"],
            "recorded_at": row["recorded_at"],
            "payload": json.loads(row["payload_json"]),
        }
        for row in reversed(rows)
    ]


# ---------------------------------------------------------------------------
# Operator actions
# ---------------------------------------------------------------------------

def add_operator_action(action_type, target_id, payload=None):
    """Log a dashboard decision as PENDING and return the stored record."""
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO operator_actions
                (created_at, action_type, target_id, payload_json, status)
            VALUES (?, ?, ?, ?, 'PENDING')
            """,
            (time.time(), action_type, target_id, _to_json(payload or {})),
        )
        row = conn.execute(
            "SELECT * FROM operator_actions WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()

    log.info("Operator action #%s: %s -> %s", row["id"], action_type, target_id)
    return _action_from_row(row)


def set_operator_action_status(action_id, status):
    """
    Close a PENDING action with a final status such as "DONE" or "FAILED".

    Returns (record, changed):
        record   the stored action, or None if the id does not exist
        changed  False if the action had already been closed earlier
    """
    with connect() as conn:
        # "AND status = 'PENDING'" makes this safe if two clients try to close
        # the same action: only the first one succeeds.
        cursor = conn.execute(
            "UPDATE operator_actions SET status = ? WHERE id = ? AND status = 'PENDING'",
            (status, action_id),
        )
        changed = cursor.rowcount == 1
        row = conn.execute(
            "SELECT * FROM operator_actions WHERE id = ?", (action_id,)
        ).fetchone()

    if row is None:
        return None, False
    if changed:
        log.info("Operator action #%s marked %s", action_id, status)
    return _action_from_row(row), changed


def get_operator_actions(status=None, limit=100):
    """Return actions oldest first, so commands are executed in the order given."""
    sql = "SELECT * FROM operator_actions"
    params = []

    if status is not None:
        sql += " WHERE status = ?"
        params.append(status)

    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(0, int(limit)))

    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [_action_from_row(row) for row in rows]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()
