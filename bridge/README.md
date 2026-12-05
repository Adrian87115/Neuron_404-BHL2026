# Offline Mission Bridge

Local go-between for the Unity simulation / AI agents and the web dashboard.
FastAPI + Uvicorn + standard-library SQLite.

## 1. Set up (once, while online)

From the `bridge/` folder, with your virtual environment active (Python 3.10+):

    pip install -r requirements.txt

After this the bridge runs without internet.

## 2. Run

    python main.py

| Option           | Meaning                                                          |
| ---------------- | ---------------------------------------------------------------- |
| `--port 9000`    | use another port (default 8000)                                  |
| `--host 0.0.0.0` | allow other machines on the network (there is no authentication) |
| `--access-log`   | print one line per HTTP request                                  |

Stop with `Ctrl+C`. Run a single process only (no `--workers`).

## 3. Test automatically

    python smoke_test.py

Starts a temporary copy of the server, sends real requests and prints
`PASS` / `FAIL` per check. Your own data is not touched. It takes several seconds.

## 4. Mock data

In a second terminal (virtual environment active), while the server runs:

    python seed_mock.py              # write the mock files once
    python seed_mock.py --simulate   # then keep updating every 3 s (Ctrl+C stops)

Both overwrite the four JSON files in `dropzone/`, so do not run them while
teammates are sending real data. Options: `--interval 1.5`, `--ticks 10`.

During a simulation drones fly to incidents, scan and confirm them, and idle
events lose freshness. When every incident is confirmed the scenario restarts.
`resources.json` is written only once, at the start.

**Mock data conventions for the dashboard:**

- Events have `id`, `title` and `coords` (`[lat, lng]`) in addition to the specified fields.
- `bbox` is `[x, y, width, height]` as fractions (0-1) of the photo.
- `photo_url` values are placeholders; there are no image files and the bridge serves none.
- `pending_tie_breaker` is `null` when there is no open question.
- All incidents are invented, and citation sections are marked `MOCK`.

## 5. Try it by hand

Start the server, then:

**File drop:** save this as `dropzone/ai_stream.json`

    {"pipeline_stage": "BEGIN", "confidence_pct": 40}

The console should show `[file] ai_stream saved as snapshot #...`.
Open <http://127.0.0.1:8000/api/state/ai_stream> in a browser.

**Operator action, macOS / Linux:**

    curl -X POST http://127.0.0.1:8000/api/operator/action -H "Content-Type: application/json" -d '{"action_type":"RESCAN","target_id":"drone-1","payload":{}}'

**Operator action, Windows PowerShell:**

    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/operator/action -ContentType "application/json" -Body '{"action_type":"RESCAN","target_id":"drone-1","payload":{}}'

## API

| Method and path                                            | Purpose                                           |
| ---------------------------------------------------------- | ------------------------------------------------- |
| `POST /api/ingest/{channel}?sim_timestamp=`                | store raw JSON and mirror it to `dropzone/`       |
| `GET /api/state`                                           | all four channels plus `server_time`              |
| `GET /api/state/{channel}`                                 | latest JSON of one channel (404 if none yet)      |
| `GET /api/history/{channel}?limit=50&from_ts=&to_ts=`      | snapshots, oldest first (limit 1-500)             |
| `GET /api/query/events?discipline=medics&min_freshness=50` | filtered latest events                            |
| `POST /api/operator/action`                                | log a decision as `PENDING`                       |
| `GET /api/operator/actions?status=PENDING`                 | poll actions, oldest first                        |
| `POST /api/operator/action/{id}/status`                    | body `{"status":"DONE"}` or `{"status":"FAILED"}` |

Channels: `events`, `drones` (JSON arrays), `ai_stream`, `resources` (JSON objects).

## Git and offline install

`wheels/` is only needed to install on a machine with **no** internet. Do not
commit it. To create it, on a connected machine with the same OS and Python
version:

    pip download -r requirements.txt -d wheels

Then copy the folder (for example by USB stick) and run:

    pip install --no-index --find-links=wheels -r requirements.txt

## Reset

Stop the server and delete the `data/` folder. Also delete `dropzone/*.json`,
otherwise those files are loaded again at the next start.
