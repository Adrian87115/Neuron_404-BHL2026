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

- Accepts data on four channels: `events`, `drones`, `ai_stream`, `resources`.
- Keeps the latest state of each channel and a time-stamped history for replay.
- Stores operator decisions until Unity or the agent marks them done or failed.
- Provides mock crisis data and a live simulation for development.

| File | Role |
|---|---|
| `main.py` | web service, folder watcher, simulation clock |
| `db.py` | all database code |
| `seed_mock.py` | mock data generator and simulator |
| `smoke_test.py` | automatic end-to-end check (27 checks) |
| `requirements.txt` | the two third-party packages |
| `dropzone/` | watched folder for JSON files |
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

Stop with `Ctrl+C`. Run a single process only (no `--workers`).

### Installing on a machine without internet

On a connected machine with the same operating system and Python version:

    pip download -r requirements.txt -d wheels

Copy the `wheels/` folder across (for example by USB stick), then:

    pip install --no-index --find-links=wheels -r requirements.txt

`wheels/` is machine-specific and is excluded from git.

### Reset (required before each new simulation run)

Stop the server, delete the `data/` folder and the `.json` files in
`dropzone/` (including `clock.json`). Back up anything you want to keep.

## 3. Interface

### Sending data

- **HTTP:** `POST /api/ingest/{channel}` with a JSON body. The bridge also
  writes the matching file in `dropzone/`.
- **File drop:** write `dropzone/{channel}.json`. It is picked up within about a second.

`events` and `drones` must be JSON arrays; `ai_stream` and `resources` must be
JSON objects.

### Endpoints

| Method and path | Purpose |
|---|---|
| `POST /api/ingest/{channel}?sim_timestamp=` | store JSON (timestamp optional) |
| `POST /api/clock` | body `{"sim_timestamp": 12.5}` sets the simulation clock |
| `GET /api/state` | all four channels plus `sim_time` and `server_time` |
| `GET /api/state/{channel}` | latest JSON of one channel (404 if none yet) |
| `GET /api/history/{channel}?limit=50&from_ts=&to_ts=` | history in simulation time, oldest first (limit 1-500) |
| `GET /api/query/events?discipline=medics&min_freshness=50` | filtered latest events |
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
for example seconds since the start. Laptop time is stored separately as
`recorded_at`.

| How to provide it | Effect |
|---|---|
| write `dropzone/clock.json`: `{"sim_timestamp": 12.5}` | sets the shared clock |
| `POST /api/clock` | sets the shared clock |
| `POST /api/ingest/{channel}?sim_timestamp=12.5` | stamps that message; can move the clock forward |
| `"sim_timestamp"` field inside `ai_stream` or `resources` | same as above |

Data without its own time gets the shared clock, or 0 if no time has arrived
yet. With file drops, write `clock.json` **before** the data files.

## 5. Mock data

In a second terminal, while the server runs:

    python seed_mock.py              # write the mock files once
    python seed_mock.py --simulate   # then update every 3 s (Ctrl+C stops)

Options: `--interval 1.5`, `--ticks 10`. Both commands **overwrite** the data
files and `clock.json`, so do not run them while real data is being sent.

The mock scenario is six invented incidents in Warsaw, including two stacked at
one location on different floors, and four drones. Drones fly to incidents, scan
and confirm them, and one recovers from a lost connection. After all incidents
are confirmed the scenario restarts. `resources.json` is written only at the
start. Operator actions do not influence the simulation.

Data conventions that Unity and the dashboard follow:

- Events have `id`, `title` and `coords` (`[lat, lng]`) besides the originally specified fields.
- `bbox` is `[x, y, width, height]` as fractions (0-1) of the photo.
- `photo_url` values are placeholders; there are no image files and the bridge serves none.
- `pending_tie_breaker` is `null` when there is no open question.
- `offline_replay_trail[].time` is in simulation time. Mock time starts at 60.
- Citation sections are marked `MOCK` because they are invented.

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
| Added `id`, `title`, `coords` to events | drones must refer to events and the map needs positions |
| `bbox` as fractions; `photo_url` as placeholder | independent of photo size; stays offline |
| Invented citations marked `MOCK` | they must not be mistaken for real references |
| Drones drive scan progress | status, progress and history stay consistent |
| Events not being scanned lose freshness, down to 20 | "older" had to be defined; 20 is the bottom of the specified range |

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
| `smoke_test.py`: both ingestion methods, queries, history, errors, operator actions, CORS, simulation clock, mock data | final version (27 checks) reported as passing by the developer, 2026-12-05 |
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
