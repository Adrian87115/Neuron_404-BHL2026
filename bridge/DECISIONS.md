# Design decisions

Running record of choices and reasons, for the project documentation.

## Storage (`db.py`)

| Choice | Why |
|---|---|
| Standard-library `sqlite3`, all SQL in one file | no database server or ORM; one place to review |
| New short-lived connection per operation | simple, nothing shared between threads |
| WAL mode, `synchronous=NORMAL` | required by the spec; readers continue during a write. A power cut may lose the latest commits |
| 5 s busy timeout | writers still take turns; a second writer waits instead of failing at once |
| `latest_state` and `snapshots` written in one transaction | live view and history cannot drift apart |
| `NaN` / `Infinity` rejected | the browser's `JSON.parse()` cannot read them |
| `sim_timestamp`: caller's value, else payload field, else laptop clock | the given schemas define no timestamp |
| History keeps the newest `limit` rows, returned oldest first | recent data, ready for playback |

## Service (`main.py`)

| Choice | Why |
|---|---|
| 1 s polling instead of `watchfiles` | allowed by the spec; one dependency fewer; only four files |
| Changes detected by comparing file content | does not depend on file timestamps; rewriting identical content adds no snapshot |
| Every accepted POST adds a snapshot, even if identical | each POST is a deliberate update |
| POST writes are remembered by the watcher | prevents duplicate history |
| Files already matching the database are skipped at start | restarts add no duplicates |
| Temporary file, then rename | readers never see half-written JSON from the bridge |
| Unreadable JSON is logged once; last good state stays | a teammate's partial write cannot blank the dashboard |
| Only the top-level type (array / object) is validated | schemas can grow without bridge changes |
| UTF-8 byte-order mark accepted | some Windows / C# writers add one |
| Database saved before the file is mirrored | rejected data never reaches disk; `file_synced` reports a failed mirror |
| Added `POST /api/operator/action/{id}/status` (not in spec) | without it, pollers receive the same `PENDING` command forever |
| Only `PENDING` actions can be closed | a second acknowledgement gets 409 |
| Binds to `127.0.0.1` by default | there is no authentication |
| `/docs` and `/redoc` disabled | those pages load scripts from the internet |
| HTTP access log off by default | dashboard polling would bury the ingest messages |
| History and action requests capped at 500 rows | limits memory use per request |

## Repository

| Choice | Why |
|---|---|
| `wheels/`, virtual environment, `data/`, dropzone JSON ignored by git | machine-specific or generated at runtime |
| `smoke_test.py` runs against a temporary copy (not in spec) | one-command check that leaves real data alone |

## Known limitations

- Several file changes within one polling second: only the last is recorded. Use HTTP if every update matters.
- A file drop and a POST to the same channel at nearly the same moment: the POST may overwrite the file before it is read.
- CORS is `*` as specified, so any web page open in a browser on this laptop could call the bridge, including operator actions.
- History grows without limit.
- Mixing simulation time and clock time in one channel gives a wrong replay order. File drops of `events` and `drones` (arrays) always get clock time.
- RAM and CPU use have not been measured.

## Verification so far

| Part | State |
|---|---|
| `db.py` | tested (Python 3.13, SQLite 3.53) |
| `main.py` ingestion, watcher scan, event filter | tested with FastAPI replaced by a stand-in |
| `main.py` HTTP routes, CORS, startup / shutdown, live watcher loop | **untested** |
| `smoke_test.py` | **untested** (syntax checked only) |
| `pip install -r requirements.txt`, Python 3.12 run | **untested** (3.12 syntax checked only) |
