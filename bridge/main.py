"""
Offline data bridge: FastAPI app plus a background dropzone watcher.

Data comes in two ways, and both end up in the same SQLite database:

    Unity / agent  --- HTTP POST --->  /api/ingest/{channel}  --+
                                                                +--> SQLite --> dashboard
    Unity / agent  --- file drop --->  dropzone/*.json  --------+

The AI agent sends one unified "mission" payload (see mission.py); the bridge
splits it into the events, drones, ai_stream and resources channels.
Every snapshot is placed on the SIMULATION timeline (see Step 3).

Drone photos are served from a folder chosen at start-up (--photos-dir or
PHOTOS_DIR, default ./photos) at http://127.0.0.1:8000/photos/...

Run from the bridge/ folder:
    python main.py [--photos-dir /absolute/path/to/photos]
Then open:
    http://127.0.0.1:8000/api/state

Run only ONE process (no "--workers"), otherwise each worker starts its own
watcher and every file change is recorded several times.
"""

import argparse
import asyncio
import json
import logging
import math
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
import mission as mission_contract

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("bridge")

BRIDGE_DIR = Path(__file__).resolve().parent
DROPZONE = BRIDGE_DIR / "dropzone"
POLL_SECONDS = 1.0
MAX_ROWS = 500  # upper limit for one history or actions request
CLOCK_FILE_NAME = "clock.json"  # in the dropzone: {"sim_timestamp": 123.4}

# The expected top-level JSON type of each channel.
EXPECTED_TYPE = {
    "events": list,
    "drones": list,
    "ai_stream": dict,
    "resources": dict,
    "mission": dict,  # unified agent payload, split into the four channels above
}

# The channels the dashboard reads. "mission" is stored only as raw history.
DATA_CHANNELS = tuple(channel for channel in db.CHANNELS if channel != "mission")


def resolve_photos_dir(value=None):
    """--photos-dir / PHOTOS_DIR as an absolute path; default: photos/ next to this file."""
    if not value:
        return BRIDGE_DIR / "photos"
    return Path(value).expanduser().resolve()


PHOTOS_DIR = resolve_photos_dir(os.environ.get("PHOTOS_DIR"))


# ===========================================================================
# Step 1: Parsing and validation (shared by file drops and HTTP)
# ===========================================================================

def _reject_constant(name):
    raise ValueError(f"'{name}' is not valid JSON")


def parse_payload(channel, raw):
    """Turn raw bytes into a Python object, or raise ValueError with a reason."""
    # "utf-8-sig" also accepts files that start with a byte-order mark, which
    # some Windows and C# writers add.
    text = raw.decode("utf-8-sig")
    payload = json.loads(text, parse_constant=_reject_constant)

    # Only the top-level type is checked. Fields inside are left free so that
    # teammates can add to their schemas without changing the bridge.
    expected = EXPECTED_TYPE[channel]
    if not isinstance(payload, expected):
        name = "array" if expected is list else "object"
        raise ValueError(f"channel '{channel}' expects a JSON {name} at the top level")

    return payload


# ===========================================================================
# Step 2: Shared state and safe file writing
# ===========================================================================

# One lock for all ingestion, so a POST and the watcher never interleave.
# Every function that says "caller holds the lock" relies on it.
_ingest_lock = threading.Lock()

# channel -> the file content we have already handled.
# This is how the watcher tells a real change from something it has seen.
_last_seen = {}


def _atomic_write(target, payload):
    """
    Write a payload as JSON. Returns the bytes written, or None on failure.

    Writes to a temporary file first and then renames it over the target, so a
    reader never sees a half-written file.
    """
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temp = target.with_name(target.name + ".tmp")
    error = None

    # Windows refuses the rename while another program has the target open,
    # so try a few times before giving up.
    for _ in range(3):
        try:
            temp.write_bytes(data)
            os.replace(temp, target)
            return data
        except OSError as exc:
            error = exc
            time.sleep(0.1)

    log.warning("Could not update %s: %s", target.name, error)
    return None


# ===========================================================================
# Step 3: Simulation clock
#
# The timeline uses simulation time only, never laptop time, so that replay
# order stays correct. One clock is shared by all channels, because not every
# message can carry its own time (events and drones are plain arrays).
#
# Which time does a snapshot get?
#   1. ?sim_timestamp= on the POST
#   2. else a "sim_timestamp" field in the payload ("sim_time" for a mission)
#   3. else the shared clock
#   4. else 0, if no simulation time has been received yet
#
# What moves the shared clock?
#   clock.json or POST /api/clock   set it to exactly that value
#   a time from rule 1 or 2         moves it forward only, so a slow AI answer
#                                   about an older moment cannot rewind it
# ===========================================================================

_sim_time = None    # latest known simulation time, None until one arrives
_sim_label = None   # the original string of that time (e.g. ISO-8601), if any
_clock_seen = None  # content of clock.json already handled


def as_sim_time(value):
    """
    Return value as a float if it is a usable time, otherwise None.
    Numbers pass through; ISO-8601 strings become Unix seconds.
    """
    return mission_contract.parse_sim_time(value)[0]


def _use_clock(value, label=None):
    """Change the shared clock in memory. Caller holds the lock."""
    global _sim_time, _sim_label
    if _sim_time is not None and value < _sim_time:
        log.warning(
            "[clock] simulation time went back (%s -> %s). For a new run, reset "
            "the data so that old history does not overlap (see README).",
            _sim_time, value,
        )
    _sim_time = value
    _sim_label = label


def _refresh_clock():
    """Read clock.json if it changed. Caller holds the lock."""
    global _clock_seen
    try:
        raw = (DROPZONE / CLOCK_FILE_NAME).read_bytes()
    except OSError:
        return  # missing or busy: keep the value we have

    if raw == _clock_seen:
        return
    _clock_seen = raw

    try:
        content = json.loads(raw.decode("utf-8-sig"))
        value, label = mission_contract.parse_sim_time(content["sim_timestamp"])
        if isinstance(content.get("sim_time"), str):
            label = content["sim_time"]
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
        value = None

    if value is None:
        log.warning('[clock] ignored clock.json, expected {"sim_timestamp": number or ISO-8601}')
        return
    _use_clock(value, label)


def _set_clock(value, label=None):
    """Set the clock and save it, so it survives a restart. Caller holds the lock."""
    global _clock_seen
    _use_clock(value, label)
    content = {"sim_timestamp": value}
    if label is not None:
        content["sim_time"] = label
    data = _atomic_write(DROPZONE / CLOCK_FILE_NAME, content)
    if data is not None:
        _clock_seen = data
    return data is not None


def _save_snapshot(channel, payload, explicit_time=None, label=None):
    """Stamp a payload with simulation time and store it. Caller holds the lock."""
    _refresh_clock()  # pick up a clock.json written just before this data

    own_time = explicit_time
    if own_time is None and isinstance(payload, dict):
        own_time, label = mission_contract.parse_sim_time(payload.get("sim_timestamp"))

    if own_time is not None:
        stamp = own_time
    else:
        stamp = _sim_time if _sim_time is not None else 0.0

    result = db.save_channel(channel, payload, stamp)

    if own_time is not None and (_sim_time is None or own_time > _sim_time):
        _set_clock(own_time, label)
    return result


def set_clock_from_http(value):
    seconds, label = mission_contract.parse_sim_time(value)
    if seconds is None:
        raise ValueError("sim_timestamp must be a finite number or an ISO-8601 string")
    with _ingest_lock:
        _refresh_clock()
        synced = _set_clock(seconds, label)
    log.info("[clock] set to %s over HTTP", label or seconds)
    return {"sim_time": seconds, "sim_time_iso": label, "file_synced": synced}


def current_sim_label():
    """The clock as text for display: the original string, or ISO for Unix-like times."""
    return _sim_label or mission_contract.iso_from_seconds(_sim_time)


# ===========================================================================
# Step 4: Keeping dropzone files and the database in step
# ===========================================================================

def _file_for(channel):
    return DROPZONE / f"{channel}.json"


def _write_dropzone_file(channel, payload):
    """Mirror a payload to disk. Returns True on success. Caller holds the lock."""
    data = _atomic_write(_file_for(channel), payload)
    if data is None:
        return False
    _last_seen[channel] = data  # our own write: do not ingest it again
    return True


def _store_mission(payload, explicit_time=None):
    """
    Split a unified mission payload into the four channels and store them all
    at the mission's simulation time. The raw mission is kept as history too.
    Each derived channel is mirrored to its dropzone file, so a restart does not
    re-read an older events.json over it. Caller holds the lock.
    """
    seconds, label, channels = mission_contract.normalize_mission(payload, PHOTOS_DIR)
    if explicit_time is not None:
        seconds, label = explicit_time, None

    result = _save_snapshot("mission", payload, seconds, label)
    stamp = result["sim_timestamp"]
    result["sim_time_iso"] = label
    result["channels"] = {}
    for channel, data in channels.items():
        saved = _save_snapshot(channel, data, stamp)
        saved["file_synced"] = _write_dropzone_file(channel, data)
        result["channels"][channel] = saved
    return result


def _store(channel, payload, explicit_time=None):
    """Store one payload of any channel. Caller holds the lock."""
    if channel == "mission":
        return _store_mission(payload, explicit_time)
    return _save_snapshot(channel, payload, explicit_time)


def _describe(channel, result):
    if channel != "mission":
        return f"snapshot #{result['snapshot_id']}"
    parts = ", ".join(result["channels"]) or "no sections"
    return f"snapshot #{result['snapshot_id']} ({parts})"


def ingest_from_http(channel, raw, sim_timestamp=None):
    """Handle one POSTed body: validate, store, then mirror to the dropzone."""
    payload = parse_payload(channel, raw)

    with _ingest_lock:
        # Database first: if the payload cannot be stored, the file stays as is.
        result = _store(channel, payload, sim_timestamp)
        result["file_synced"] = _write_dropzone_file(channel, payload)

    log.info("[http] %-9s saved as %s", channel, _describe(channel, result))
    return {"channel": channel, **result}


def check_file(channel):
    """Ingest one dropzone file if its content has changed."""
    path = _file_for(channel)

    with _ingest_lock:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            _last_seen.pop(channel, None)  # keep the last good state in the DB
            return
        except OSError as exc:
            log.warning("[file] cannot read %s yet: %s", path.name, exc)
            return  # not marked as seen, so it is retried on the next poll

        if raw == _last_seen.get(channel):
            return

        first_look = channel not in _last_seen

        try:
            payload = parse_payload(channel, raw)

            # After a restart, do not record a file again if it already matches
            # what the database holds.
            if first_look:
                current = db.get_latest(channel)
                if current is not None and current["payload"] == payload:
                    _last_seen[channel] = raw
                    return

            result = _store(channel, payload)
        except ValueError as exc:
            log.warning("[file] ignored %s (last good state kept): %s", path.name, exc)
            _last_seen[channel] = raw  # warn once, retry when the file changes
            return

        # Marked only after a successful save, so database errors are retried.
        _last_seen[channel] = raw

    log.info("[file] %-9s saved as %s", channel, _describe(channel, result))


def scan_dropzone():
    """Check the clock and every channel file. One failure does not stop the others."""
    try:
        with _ingest_lock:
            _refresh_clock()  # also updates the clock when no data has changed
    except Exception:
        log.exception("[clock] unexpected error")

    # mission.json first: it rewrites the four channel files it contains.
    for channel in ("mission", *DATA_CHANNELS):
        try:
            check_file(channel)
        except Exception:
            log.exception("[file] unexpected error while processing %s", channel)


async def watch_dropzone():
    """Poll the dropzone until the server shuts down."""
    while True:
        await asyncio.sleep(POLL_SECONDS)
        # Run in a thread so that disk and database work never freezes the API.
        await asyncio.to_thread(scan_dropzone)


# ===========================================================================
# Step 5: Application setup
# ===========================================================================

@asynccontextmanager
async def lifespan(app):
    DROPZONE.mkdir(parents=True, exist_ok=True)
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    log.info("Serving photos from %s at /photos", PHOTOS_DIR)
    db.init_db()
    scan_dropzone()  # pick up existing files before serving the first request
    watcher = asyncio.create_task(watch_dropzone())
    log.info("Watching %s every %.1fs", DROPZONE, POLL_SECONDS)

    try:
        yield
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
        log.info("Bridge stopped")


app = FastAPI(
    title="Offline Mission Bridge",
    lifespan=lifespan,
    # The built-in documentation pages load scripts from the internet, so they
    # are switched off to keep the service fully offline.
    docs_url=None,
    redoc_url=None,
)

# Open CORS for local frontend development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def configure_photos(directory):
    """
    Serve `directory` at /photos (replacing an earlier mount). The folder is
    created at start-up, so a fresh machine needs no manual setup.
    """
    global PHOTOS_DIR
    PHOTOS_DIR = Path(directory)
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "name", None) != "photos"]
    app.mount("/photos", StaticFiles(directory=PHOTOS_DIR, check_dir=False), name="photos")


configure_photos(PHOTOS_DIR)


def require_channel(channel):
    if channel not in db.CHANNELS:
        raise HTTPException(
            404, f"Unknown channel '{channel}'. Use one of: {', '.join(db.CHANNELS)}"
        )


# ===========================================================================
# Step 6: Ingestion endpoints
# ===========================================================================

@app.post("/api/ingest/{channel}")
async def ingest(channel: str, request: Request, sim_timestamp: float | None = None):
    require_channel(channel)

    if sim_timestamp is not None and not math.isfinite(sim_timestamp):
        raise HTTPException(400, "sim_timestamp must be a finite number")

    raw = await request.body()
    try:
        return await asyncio.to_thread(ingest_from_http, channel, raw, sim_timestamp)
    except ValueError as exc:
        log.warning("[http] rejected %s: %s", channel, exc)
        raise HTTPException(400, f"Invalid payload: {exc}")


class ClockUpdate(BaseModel):
    sim_timestamp: float | str  # a number, or an ISO-8601 string


@app.post("/api/clock")
def update_clock(update: ClockUpdate):
    try:
        return set_clock_from_http(update.sim_timestamp)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ===========================================================================
# Step 7: Read and query endpoints
#
# These use plain "def", so FastAPI runs them in a thread pool.
# ===========================================================================

@app.get("/api/state")
def read_state():
    state = db.get_all_latest()
    state.pop("mission", None)  # raw mission history: see /api/history/mission
    return {
        **state,
        "ai_thinking": state["ai_stream"],  # the mission contract's name for ai_stream
        "sim_time": _sim_time,
        "sim_time_iso": current_sim_label(),
        "photos_url": "/photos",
        "server_time": time.time(),
    }


@app.get("/api/state/{channel}")
def read_channel(channel: str):
    require_channel(channel)

    latest = db.get_latest(channel)
    if latest is None:
        raise HTTPException(404, f"No data received yet for '{channel}'")
    return latest["payload"]


@app.get("/api/history/{channel}")
def read_history(
    channel: str,
    limit: int = Query(50, ge=1, le=MAX_ROWS),
    from_ts: float | None = None,
    to_ts: float | None = None,
):
    require_channel(channel)

    snapshots = db.get_history(channel, limit, from_ts, to_ts)
    return {"channel": channel, "count": len(snapshots), "snapshots": snapshots}


def filter_events(events, discipline=None, min_freshness=None, danger_type=None):
    """
    Keep the events that match every filter given.

    Events with a missing or wrongly typed field do not match a filter on it.
    """
    wanted = discipline.strip().lower() if discipline else None
    wanted_type = danger_type.strip().lower() if danger_type else None
    matches = []

    for event in events:
        if not isinstance(event, dict):
            continue

        if wanted_type and str(event.get("danger_type", "")).lower() != wanted_type:
            continue

        if wanted:
            tags = event.get("discipline_tags")
            if not isinstance(tags, list):
                continue
            if wanted not in [str(tag).lower() for tag in tags]:
                continue

        if min_freshness is not None:
            freshness = event.get("freshness_pct")
            if not isinstance(freshness, (int, float)) or freshness < min_freshness:
                continue

        matches.append(event)

    return matches


@app.get("/api/query/events")
def query_events(
    discipline: str | None = None,
    min_freshness: float | None = Query(None, ge=0, le=100),
    danger_type: str | None = None,
):
    latest = db.get_latest("events")
    events = latest["payload"] if latest else []
    matches = filter_events(events, discipline, min_freshness, danger_type)

    return {
        "filters": {"discipline": discipline, "min_freshness": min_freshness,
                    "danger_type": danger_type},
        "count": len(matches),
        "events": matches,
    }


# ===========================================================================
# Step 8: Operator actions (dashboard -> Unity / agent)
# ===========================================================================

class ActionRequest(BaseModel):
    action_type: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    payload: dict = Field(default_factory=dict)


class StatusUpdate(BaseModel):
    status: Literal["DONE", "FAILED"]


@app.post("/api/operator/action", status_code=201)
def create_action(action: ActionRequest):
    try:
        return db.add_operator_action(action.action_type, action.target_id, action.payload)
    except ValueError as exc:
        raise HTTPException(400, f"Invalid payload: {exc}")


@app.get("/api/operator/actions")
def list_actions(
    status: str | None = None,
    limit: int = Query(100, ge=1, le=MAX_ROWS),
):
    wanted = status.upper() if status else None
    actions = db.get_operator_actions(wanted, limit)
    return {"count": len(actions), "actions": actions}


@app.post("/api/operator/action/{action_id}/status")
def close_action(action_id: int, update: StatusUpdate):
    record, changed = db.set_operator_action_status(action_id, update.status)

    if record is None:
        raise HTTPException(404, f"No operator action with id {action_id}")
    if not changed:
        raise HTTPException(409, f"Action {action_id} is already {record['status']}")
    return record


# ===========================================================================
# Step 9: Command-line start
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(description="Run the offline data bridge.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="default 127.0.0.1 (this laptop only)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--access-log", action="store_true",
                        help="also print one line per HTTP request")
    parser.add_argument("--photos-dir", default=os.environ.get("PHOTOS_DIR"),
                        help="folder served at /photos (default: PHOTOS_DIR, else ./photos)")
    args = parser.parse_args()

    configure_photos(resolve_photos_dir(args.photos_dir))
    uvicorn.run(app, host=args.host, port=args.port, access_log=args.access_log)


if __name__ == "__main__":
    main()
