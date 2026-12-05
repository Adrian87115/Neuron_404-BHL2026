# Offline Mission Bridge

A small local service that connects the Unity simulation and AI agents to the
web dashboard. It runs fully offline on the same laptop as Unity and Ollama.

**Built with:** Python, FastAPI, Uvicorn and the standard-library `sqlite3`.
No database server and no ORM.

## Contents

1. [Overview](#1-overview)
2. [Setup and running](#2-setup-and-running)
3. [Interface](#3-interface)
4. [Simulation time](#4-simulation-time)
5. [Mock data](#5-mock-data)
6. [Design decisions](#6-design-decisions)
7. [Testing status](#7-testing-status)
8. [Known limitations](#8-known-limitations)

## 1. Overview

    Unity / AI agents --(HTTP POST or file drop)--> Bridge (SQLite) --(state, history)--> Dashboard
    Unity / AI agents <--(poll operator actions)--- Bridge (SQLite) <--(operator actions)-- Dashboard

What it does:

- Accepts the AI agent's unified **mission** payload (see [The mission contract](#the-mission-contract))
  and splits it into four channels: `events`, `drones`, `ai_stream`, `resources`. The four
  channels can also be sent one by one, as before.
- Keeps the latest state of each channel and a time-stamped history for replay.
- Serves drone photos from a folder chosen at start-up, at `/photos/...`.
- Stores operator decisions until Unity or the agent marks them done or failed.
- Provides mock crisis data and a live simulation for development.

| File | Role |
|---|---|
| `main.py` | web service, folder watcher, simulation clock, `/photos` |
| `mission.py` | the mission contract: parsing and normalization (no I/O) |
| `db.py` | all database code |
| `seed_mock.py` | mock mission generator and simulator |
| `placeholder_photos.py` | writes the mock's placeholder JPEGs (standard library only) |
| `smoke_test.py` | automatic end-to-end check (42 checks) |
| `requirements.txt` | the two third-party packages |
| `dropzone/` | watched folder for JSON files |
| `photos/` | default photo folder, created automatically |
| `data/mission.db` | database, created automatically |

| Database table | Holds |
|---|---|
| `latest_state` | current JSON of each channel |
| `snapshots` | every recorded update, with simulation time and laptop time |
| `operator_actions` | dashboard decisions: `PENDING`, `DONE` or `FAILED` |

## 2. Setup and running

Requires Python 3.10 or newer. From the `bridge/` folder, with a virtual
environment active:

    pip install -r requirements.txt     # once, while online
    python smoke_test.py                # automatic check, leaves your data alone
    python main.py                      # start on http://127.0.0.1:8000

| Option for `main.py` | Meaning |
|---|---|
| `--port 9000` | use another port (default 8000) |
| `--host 0.0.0.0` | allow other machines on the network (there is no authentication) |
| `--access-log` | print one line per HTTP request |
| `--photos-dir /abs/path` | folder served at `/photos` (default: `PHOTOS_DIR`, else `photos/` next to `main.py`); created if missing |

For example, to serve the agent's own capture folder:

    python main.py --photos-dir /home/me/drone_captures
    PHOTOS_DIR=/home/me/drone_captures python main.py      # same, with an environment variable

Stop with `Ctrl+C`. Run a single process only (no `--workers`).

### Installing on a machine without internet

On a connected machine with the same operating system and Python version:

    pip download -r requirements.txt -d wheels

Copy the `wheels/` folder across (for example by USB stick), then:

    pip install --no-index --find-links=wheels -r requirements.txt

`wheels/` is machine-specific and is excluded from git.

### Reset (required before each new simulation run)

Stop the server, delete the `data/` folder and the `.json` files in
`dropzone/` (including `clock.json` and `mission.json`). Back up anything you
want to keep. The photo folder is left alone.

## 3. Interface

### Sending data

- **HTTP:** `POST /api/ingest/{channel}` with a JSON body. The bridge also
  writes the matching file in `dropzone/`.
- **File drop:** write `dropzone/{channel}.json`. It is picked up within about a second.

`events` and `drones` must be JSON arrays; `ai_stream`, `resources` and
`mission` must be JSON objects.

### The mission contract

The AI agent sends the whole picture in one payload, by `POST /api/ingest/mission`
or by writing `dropzone/mission.json`:

```json
{
  "sim_time": "2026-12-05T18:20:00Z",
  "drones": [{
    "drone_id": "D_01", "name": "Hugo-1", "status": "PATROLLING",
    "battery_pct": 87, "signal_pct": 92,
    "coordinates": { "lat": 52.2297, "lon": 21.0122 },
    "assigned_danger_id": "DG_001",
    "offline_replay_trail": [
      { "time": "2026-12-05T18:16:10Z", "lat": 52.2305, "lon": 21.0090, "note": "Signal lost" }
    ]
  }],
  "dangers_found": [{
    "danger_id": "DG_001",
    "description": "Smoke detected near building roof",
    "coordinates": { "lat": 52.2319, "lon": 21.0067 },
    "photos": ["photos/DG_001_1.jpg", "photos/DG_001_2.jpg"],
    "confidence": 0.82,
    "detected_at": "2026-12-05T18:17:42Z",
    "drone_ids": ["D_01", "D_02"],
    "photo_count": 2,
    "danger_type": "fire",
    "freshness_pct": 95,
    "instructions": ["Establish 50m upwind perimeter around roof smoke plume."],
    "citations": [{ "ref_id": "#1", "dataset": "medrescue", "section": "Smoke & Thermal Hazard §3.1" }]
  }],
  "ai_thinking": {
    "active_model": "qwen2.5:7b",
    "current_step": "Cross-checking D_01 & D_02 thermal captures",
    "confidence": 0.82,
    "thought_summary": "Two drones corroborated roof smoke at DG_001.",
    "thought_steps": ["Ingested 2 frames from D_01 and D_02"]
  },
  "resources": {
    "datasets": [{ "name": "medrescue", "records": 1420, "status": "INDEXED_OFFLINE" }],
    "field_units": [{ "unit_id": "FIRE-1", "role": "fire", "status": "AVAILABLE",
                      "coordinates": { "lat": 52.2280, "lon": 21.0150 } }]
  }
}
```

`ai_thinking` and `resources` are optional. A section that is left out keeps its
last value, so partial updates work. What the bridge does with it (`mission.py`):

| Mission field | Stored as |
|---|---|
| `sim_time` (ISO-8601 or number) | Unix seconds on the timeline; the original string is kept and returned as `sim_time_iso` |
| `drones[]` | `drones` channel: `drone_id` → `id`, `coordinates` → `coords` `[lat, lon]`; trail points get `coords` and a numeric `t` |
| `dangers_found[]` | `events` channel: `danger_id` → `id`, `description` → `title`, `coordinates` → `coords`, `confidence` 0–1 → `confidence_pct` 0–100, `drone_ids` → `discovered_by`; `photo_count` defaults to the number of photos |
| missing `danger_type` | inferred from keywords in `description` (English and Polish): `fire`, `collapse`, `hazmat`, `medical`, else `unknown`; `danger_type_inferred: true` marks it |
| `ai_thinking` | `ai_stream` channel (old name kept for compatibility), plus `confidence_pct`; `/api/state` returns it under both names |
| `resources.field_units[]` | `unit_id` → `id`, `role` → `type` (upper case), `coordinates` → `coords` |
| the whole payload | `mission` history (`/api/history/mission`), for replay and debugging |

The four derived channels are also written to their dropzone files. Unknown
extra fields pass through unchanged. A malformed mission (bad `sim_time`, a
danger without `danger_id`, a non-array `drones`) is rejected with 400, or, for
a dropped file, logged while the last good state is kept.

### Photos

Photo references in `photos[]` are resolved against the photo folder:
`"photos/DG_001_1.jpg"`, `"DG_001_1.jpg"` and `"/photos/DG_001_1.jpg"` all mean
`http://127.0.0.1:8000/photos/DG_001_1.jpg`. An absolute file path inside the
photo folder is rewritten to `photos/<relative path>`; any other absolute path
is reduced to its file name.

### Endpoints

| Method and path | Purpose |
|---|---|
| `POST /api/ingest/{channel}?sim_timestamp=` | store JSON (timestamp optional) |
| `POST /api/ingest/mission?sim_timestamp=` | store a unified mission (split into the four channels) |
| `POST /api/clock` | body `{"sim_timestamp": 12.5}` or `{"sim_timestamp": "2026-12-05T18:20:00Z"}` sets the simulation clock |
| `GET /api/state` | the four channels, `ai_thinking` (same as `ai_stream`), `sim_time`, `sim_time_iso`, `server_time` |
| `GET /api/state/{channel}` | latest JSON of one channel (404 if none yet) |
| `GET /api/history/{channel}?limit=50&from_ts=&to_ts=` | history in simulation time, oldest first (limit 1-500) |
| `GET /api/query/events?danger_type=fire&min_freshness=50` | filtered latest events (`discipline=` still works for old data) |
| `GET /photos/{path}` | a file from the photo folder |
| `POST /api/operator/action` | body `{"action_type", "target_id", "payload"}`, stored as `PENDING` |
| `GET /api/operator/actions?status=PENDING` | poll actions, oldest first |
| `POST /api/operator/action/{id}/status` | body `{"status": "DONE"}` or `{"status": "FAILED"}` |

### Example operator action

macOS / Linux:

    curl -X POST http://127.0.0.1:8000/api/operator/action -H "Content-Type: application/json" -d '{"action_type":"RESCAN","target_id":"drone-1","payload":{}}'

Windows PowerShell:

    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/operator/action -ContentType "application/json" -Body '{"action_type":"RESCAN","target_id":"drone-1","payload":{}}'

## 4. Simulation time

History and replay use **simulation time**: any number that rises during a run,
for example seconds since the start, or an ISO-8601 time such as
`"2026-12-05T18:20:00Z"`, which is stored as Unix seconds (UTC). Laptop time is
stored separately as `recorded_at`.

| How to provide it | Effect |
|---|---|
| write `dropzone/clock.json`: `{"sim_timestamp": 12.5}` | sets the shared clock |
| `POST /api/clock` | sets the shared clock |
| `POST /api/ingest/{channel}?sim_timestamp=12.5` | stamps that message; can move the clock forward |
| `"sim_timestamp"` field inside `ai_stream` or `resources` | same as above |
| `"sim_time"` field of a mission | same as above; an ISO string is also kept for display |

Data without its own time gets the shared clock, or 0 if no time has arrived
yet. With file drops, write `clock.json` **before** the data files.

## 5. Mock data

In a second terminal, while the server runs:

    python seed_mock.py              # write one mock mission
    python seed_mock.py --simulate   # then update every 3 s (Ctrl+C stops)

Options: `--interval 1.5`, `--ticks 10`, `--photos-dir` (use the same folder as
the bridge; `PHOTOS_DIR` works too). Both commands **overwrite**
`dropzone/mission.json`, so do not run them while real data is being sent.

The mock is written in the mission format: three drones (`D_01` "Hugo-1",
`D_02` "Hugo-2", `D_03` "Hugo-3") patrol central Warsaw around 52.2319, 21.0067
and discover five invented dangers (`DG_001` ... `DG_005`): one of each type,
two of them stacked at the same spot. `DG_001` and `D_01` match the contract
example above. Hugo-1 loses its link over the burning roof, captures `DG_001`
onboard and uploads it with its replay trail when it reconnects; Hugo-2 later
corroborates it and adds the second photo. Confidence rises while a drone scans
and a danger counts as confirmed at 0.75. After everything is confirmed the
scenario restarts. Two dangers are sent without `danger_type`, so the bridge's
inference is exercised. `resources` is sent only at the start.

The first run writes six placeholder JPEGs (`DG_001_1.jpg` ...) into the photo
folder, procedurally drawn by `placeholder_photos.py`, so the dashboard's photo
viewer works offline. Existing files are not overwritten.

Data conventions:

- Mock time starts at `2026-12-05T18:20:00Z`; trail and detection times are ISO-8601.
- Citation sections are marked `MOCK` because they are invented.
- Operator actions do not influence the simulation.

## 6. Design decisions

### Storage

| Choice | Why |
|---|---|
| Standard-library `sqlite3`, all SQL in one file | no database server or ORM; one place to review |
| A new short-lived connection per operation | simple; nothing shared between threads |
| WAL mode, `synchronous=NORMAL` | as specified; reading continues during writes. A power cut may lose the latest writes |
| 5 s busy timeout | a second writer waits instead of failing at once |
| Latest state and history written in one transaction | the two cannot drift apart |
| History keeps the newest `limit` rows, returned oldest first | recent data, ready for playback |

### Ingestion and service

| Choice | Why |
|---|---|
| 1 s polling instead of `watchfiles` | allowed by the specification; one dependency fewer |
| Changes detected by comparing file content | no duplicate history from the bridge's own writes, identical rewrites or restarts |
| Every accepted POST is recorded, even if identical | each POST is a deliberate update |
| Files written to a temporary file, then renamed | readers never see half-written JSON from the bridge |
| Unreadable JSON is logged and the last good state kept | a partial write cannot blank the dashboard |
| Only the array / object type is validated | schemas can grow without bridge changes |
| A mission is split into the existing four channels | the dashboard, history and old senders keep working unchanged |
| Mission normalization lives in `mission.py`, with no I/O | easy to read and to test on its own |
| Missing `danger_type` inferred from keywords, and marked | the agent may leave it out; the dashboard can show it was guessed |
| Photos served by FastAPI `StaticFiles` from one folder | no extra server; the folder is chosen once at start-up |
| UTF-8 byte-order mark accepted | some Windows and C# writers add one |
| `NaN` and `Infinity` rejected | the browser cannot parse them as JSON |
| Database saved before the file is mirrored | rejected data never reaches disk; `file_synced` reports a failed mirror |
| Local access only by default (`127.0.0.1`) | everything runs on one laptop and there is no authentication |
| FastAPI documentation pages disabled | they load scripts from the internet |
| Request log off by default | polling would bury the ingestion messages |
| History and action requests capped at 500 rows | limits memory use per request |

### Simulation time

| Choice | Why |
|---|---|
| Replay uses simulation time only | mixing it with laptop time breaks replay order |
| One shared clock for all channels | `events` and `drones` are arrays with no place for a time field |
| `clock.json` and `/api/clock` set the clock exactly | one clear authority for both ingestion methods |
| Message timestamps only move it forward | a slow AI answer about an earlier moment cannot rewind it |
| Clock saved in `clock.json` | survives restarts without a fourth database table |
| A new run means a data reset, with no run IDs | keeps the three tables as specified |

### Mock data

| Choice | Why |
|---|---|
| Standard library only, writing files | runs without the server and exercises the folder watcher |
| Writes the mission format, not the four channels | the mock tests the same path as the real agent |
| Placeholder photos are real JPEGs from a tiny built-in encoder | no Pillow or downloads needed; the viewer is tested with real images |
| Invented citations marked `MOCK` | they must not be mistaken for real references |
| Drones drive confidence | status, confidence and history stay consistent |
| Dangers no drone is on lose freshness, down to 20 | "older" had to be defined; 20 is the bottom of the specified range |

### Additions beyond the original specification

| Addition | Why |
|---|---|
| Endpoint to mark actions `DONE` / `FAILED` | otherwise the same pending command is received repeatedly; a closed action cannot be closed again |
| Simulation clock, `POST /api/clock`, `sim_time` in state | needed once simulation time was confirmed |
| `smoke_test.py` | one-command check on a temporary copy |
| `--interval` and `--ticks` for the seeder | quicker demos and automated checks |
| `.gitignore` | keeps environments, downloads and runtime data out of git |

## 7. Testing status

| What | Result |
|---|---|
| `smoke_test.py`: both ingestion methods, queries, history, errors, operator actions, CORS, simulation clock, mission normalization, `--photos-dir`, mock data and photos | 42 checks, all passing, 2026-12-05 |
| Database layer, including concurrent reads and writes | passed during development |
| Mock scenario consistency over 200 randomized runs | passed during development |
| Long-duration run | not tested |
| RAM and CPU use alongside Unity and Ollama | not measured |

## 8. Known limitations

- No authentication. CORS is open (`*`) as specified, so any web page open in a browser on the laptop could call the bridge, including operator actions.
- History grows without limit.
- History from two simulation runs overlaps unless the data is reset in between.
- Several changes to one file within a second: only the last is recorded. Use HTTP if every update matters.
- A file drop and a POST to the same channel at nearly the same moment: the POST may overwrite the file before it is read.
- A dropped file is stamped when read, so its simulation time can be one step late. Use `?sim_timestamp=` when exact timing matters.
