# DroNet – AgentBackend

An offline, local AI agent. It collects photos from **simulated** drones, analyses them with a local vision
model (Ollama), publishes drones and incidents to the tactical dashboard and writes an action plan for emergency services. The operator
talks to it from a JetBrains IDE (Air / AI Assistant) via **ACP** (Agent Client Protocol) over stdio.

```
drone simulator ──(photo + GPS from telemetry)──▶ queue ──▶ vision model (JSON, pydantic)
      │                                                        │
      └─ telemetry ─▶ SQLite ◀── incidents (merge ≤ 50 m) ◀────┘
                         │
                         ├─▶ mission feed ─POST─▶ ../bridge (FastAPI :8000) ◀─poll 1 s─ ../dashboard (Vite :5173)
                         ├─▶ output/report.md
                         └─▶ action plan (LLM + knowledge base data/kb/, cited) ─▶ output/plan.md
```

## Setup

```bash
cd AgentBackend
python3 -m venv venv
venv/bin/pip install -r requirements.txt
ollama pull qwen3.5:9b                    # vision + tools
cd ../dashboard && npm install            # once, for the tactical dashboard
```

The bridge runs on this venv (`fastapi` and `uvicorn` are in `requirements.txt`). The dashboard needs Node; `npm`
is found on `PATH` or in `~/.nvm`. Without it DroNet serves a prebuilt `dashboard/dist` (`npm run build`) instead.

Put drone photos (`.jpg/.jpeg/.png`, subfolders allowed) into `data/photos/`. If that folder is empty,
DroNet logs a warning and generates a few synthetic placeholder images in `output/placeholders/`.

**Simulated incidents:** the area hides `sim_incident_sites` (default 4) incident sites at fixed positions
(`sim_seed`), with the kinds fire, collapse, flood and traffic. A drone that passes within `sim_detect_radius_m`
(400 m) of a site flies over it and photographs it. The photo comes from `data/photos` (a file or folder whose
name contains the kind, e.g. `fire/…`). A repeat visit by the same drone after `sim_revisit_s` merges into the
same incident. Routine photos (`photo_interval_*`) show an empty scene: files named `*none*`, `*empty*` or
`*clear*`; without such files no routine photo is sent. So there are about as many incidents as sites, not one
per photo.

## Run

| What | Command |
|---|---|
| ACP agent (what the IDE starts) | `venv/bin/python run_dronet.py` |
| Same, wipe previous data first | `venv/bin/python run_dronet.py --reset` |
| Without a GPU (fake LLM/VLM) | `venv/bin/python run_dronet.py --mock` (or `mock_llm = true`) |
| Pipeline only, no ACP, 60 s | `venv/bin/python run_dronet.py --headless 60` |
| Test ACP without an IDE | `venv/bin/python scripts/acp_client.py --wait 30 "/status" "Co się dzieje?" "/plan"` |

`run_dronet.py` works from any working directory. Every path resolves against `DRONET_HOME`, which defaults
to this folder. Logs go to `logs/dronet.log`; stdout is reserved for ACP.

### Connecting the JetBrains IDE

Add DroNet as a custom ACP agent. For the JetBrains AI Assistant / Air, that is `~/.jetbrains/acp.json`.
`acp.json.example` has the content with this machine's paths:

```json
{
  "agent_servers": {
    "DroNet": {
      "command": "/…/AgentBackend/venv/bin/python",
      "args": ["/…/AgentBackend/run_dronet.py"],
      "env": { "DRONET_HOME": "/…/AgentBackend" }
    }
  }
}
```

The simulator starts as soon as the IDE launches the agent, together with the **bridge** and the **dashboard**
(`autostart_services = true`). Every new chat session opens the dashboard in the default browser
(`open_dashboard_on_session = true`; `/map` opens it again).

### Dashboard and bridge

The old placeholder `output/map.html` is gone; the map is now the team's tactical dashboard (`../dashboard`),
fed through the mission bridge (`../bridge`):

- `dronet/services.py` starts `bridge/main.py --port 8000 --photos-dir output/photos` and Vite in `dashboard/`
  (`node node_modules/vite/bin/vite.js --port 5173`, with `VITE_API_URL` = `bridge_url`). Their logs go to
  `logs/bridge.log` and `logs/dashboard.log`. They are stopped when the agent exits, and on Linux the kernel
  stops them too if the agent is killed (`PR_SET_PDEATHSIG`): the IDE may kill the agent right after the chat closes.
- A service that already answers at its URL is reused and never stopped by DroNet, unless it has exactly the
  command line DroNet would use (an orphan of an earlier run): that one is adopted and stopped with the agent.
- Vite 8 allows only one dev server per project. If one is already running and reads the same bridge
  (`VITE_API_URL` from its environment or `dashboard/.env*`, default `http://127.0.0.1:8000`), DroNet opens it;
  if it reads another bridge, DroNet starts its own with `--bypass-lock`.
- If you start the bridge yourself, pass `--photos-dir /…/AgentBackend/output/photos`, otherwise the dashboard
  shows no photos.
- `dronet/missionfeed.py` POSTs the whole state to `/api/ingest/mission` every `publish_interval_s` and on
  every change:
  - drones: position, battery, status (`PATROLLING`, `RETURNING_TO_BASE`, `CHARGING`, `FOCUS <AREA>`) and trail;
  - incidents as `INC-<id>`: photos, confidence, freshness, plus instructions and `[źródło: …]` citations taken
    from the lines of the latest `output/plan.md` that mention `#id`;
  - the AI ribbon: what the agent is doing now and the last 12 activity lines (photo analysed, incident merged,
    alert, focus change, plan);
  - the KB files as datasets.
  All of it comes from SQLite and the simulator, none from the LLM.
- **Steering from the map:** select a drone on the dashboard and use *Set waypoint* (click on the map) or
  *Draw patrol area* (press and drag). Drag the target circle to move a waypoint (also a patrol waypoint), and
  drag an area's corners (resize) or centre handle (move). The dashboard sends these as bridge operator actions
  (`SET_WAYPOINT`, `CLEAR_WAYPOINT`, `SET_PATROL_AREA`, `CLEAR_PATROL_AREA`). `dronet/operator_actions.py`
  polls them every `operator_poll_s`, applies them and marks them `DONE`/`FAILED`. Actions older than 30 s
  when first seen are not applied, and other action types are left for other clients. A waypoint: the drone
  flies straight there, takes a photo, then goes back to its patrol area; a new area keeps a pending
  waypoint. Low battery or `/recall` cancels it. Points outside `[area]` are refused (the result shows in
  the AI ribbon). Turn off with `operator_actions = false`.
- Type mapping: `fire`→fire, `collapsed_building`→collapse, `people_in_danger`→medical. The dashboard has no
  category for `flood`, `traffic_incident` or `unknown`; the bridge infers one from the description
  (`danger_type_inferred`).

### Operator commands (in the IDE chat)

| Command | Action |
|---|---|
| `/status` | drones (position, battery, state), analysis queue, counts |
| `/incidents` | incident table from the database |
| `/plan` | action plan for emergency services (also saved to `output/plan.md`) |
| `/pause`, `/resume` | pause / resume the simulator |
| `/map` | open the dashboard; links to the report and latest plan |
| `/report [n]` | photo report in the chat: the n most severe incidents with their photos |
| `/photos [drone-2] [n]` | the latest photos sent by the drones (also those without an incident) |
| `/incident 3` | one incident with all its photos |
| `/focus drone-1 północ` | patrol only part of the area: a direction (`north`, `north_east`, …, `center`, also Polish names) |
| `/focus all #3 [200]` | patrol around incident #3 (box of ±200 m, default 150 m) |
| `/focus 2 52.23 21.01 [300]` | patrol around a point the operator gives (must be inside `[area]`) |
| `/patrol all`, `/recall drone-1` | back to the whole area / back to base (recharge, then continue) |
| `/reset` → `/reset tak` | wipe everything (database, photos, report, plan, dashboard history if DroNet started the bridge) and restart the simulation; asks for confirmation; not available to the LLM |
| `/help` | help |

Free text goes to the text model, which acts with native tool calls. Examples: *„Skieruj drona 2 na północny
wschód”*, *„Wyślij wszystkie drony nad najpoważniejszy incydent”*, *„Pokaż zdjęcia pożarów”*, *„Niech dron 1 wróci
do bazy”*, *„Przygotuj plan”*. Tools: `get_status`, `list_incidents`, `get_incident`, `focus_drones`,
`patrol_whole_area`, `return_to_base`, `show_photo_report`, `show_incident_photos`, `show_latest_photos`,
`create_action_plan`, `pause_simulation`, `resume_simulation`, `get_output_paths`.

**Photos in the chat** are sent as ACP image blocks (JPEG, max 640 px) plus a link to the full photo. If your
IDE doesn't display them, set `chat_images = "markdown"` (or `"both"`) in `config.toml`.

**Proactive alerts:** when an incident is new or escalates and is serious (severity ≥ `alert_min_severity`, or
people visible and severity ≥ 2 when `alert_on_people = true`), the coordinator tells the operator by itself:
1. it immediately pushes one short line to every open session, even when nobody asked, e.g.
   `🚨 Nowy incydent #3 · pożar 4/5 · widoczne osoby: 3 → /incident 3` (photos: `/incident 3`);
2. because some ACP clients only show messages during a reply, the next reply starts with a short list of the
   alerts that arrived in between;
3. optionally a desktop notification (`notify-send`): off by default, `desktop_notifications = true` turns it on.

A merged photo alerts again only if the severity rises. Alerts are template text from the database (no LLM), so
they are instant and cannot invent anything.

**Drone focus:** a drone with a focus picks its random waypoints only inside that box. Directions split the area
into thirds (`north` = northern third, `north_east` = NE ninth, `center` = middle ninth). The dashboard shows a focused
drone as `FOCUS <AREA>`. Low battery still overrides the focus; after recharging the drone goes back to its focus area.

## Code map

| File | Role |
|---|---|
| `dronet/config.py` | `config.toml` → pydantic `Config`, `DRONET_HOME` paths, file-only logging |
| `dronet/sim.py` | `Simulator` (implements the small `DroneSource` interface: start/stop/pause/resume/status/photo_queue) |
| `dronet/vision.py` | one worker; resize to 1024 px, base64 data URL, JSON-only reply, pydantic validation, one retry |
| `dronet/incidents.py` | skip `none` and severity 0; merge same type within `merge_radius_m` (haversine) or create a new incident |
| `dronet/missionfeed.py` | state → bridge payload (`/api/ingest/mission`), AI-ribbon activity |
| `dronet/operator_actions.py` | waypoints / patrol areas set on the dashboard map (bridge operator actions) |
| `dronet/services.py` | start/reuse/stop the bridge and the dashboard dev server |
| `dronet/report.py` | `output/report.md` |
| `dronet/planner.py` | KB sections by heading, keyword scoring (top 5), LLM plan, citation/coordinate checks |
| `dronet/chatmedia.py` | photo reports for the chat (ACP image blocks / markdown) |
| `dronet/agent.py` | ACP agent (`agent-client-protocol` 1.1: `initialize`, `new_session`, `prompt`, `cancel`) |
| `dronet/app.py` | wires everything together; queries used by the agent |
| `dronet/llm.py` | OpenAI client → Ollama; `MockLLM` |
| `dronet/i18n.py` | operator-facing strings (`pl`, `en`) |

## Decisions and assumptions

- **The source spec was cut off** after "Every recommendation must cite [źródło:". I assumed the following:
  citations have the form `[źródło: plik.md#Nagłówek sekcji]`. The operator reaches the agent through slash
  commands plus free text with tools. The plan check reports unknown sources, uncited bullet points and
  coordinates not taken from the DB.
- **No invented data:** the planning LLM never receives coordinates and refers to incidents only as `#ID`. The
  table of incidents with positions is appended to the plan straight from SQLite.
- **Short system prompt + state snapshot:** every agent turn gets a compact snapshot of the drones and the top 8
  incidents from the DB. With a long rule list, the 9B model often *said* it had moved a drone without calling a
  tool. With the short prompt it went 6/6 on test requests. As a safety net, a reply that claims a drone action
  without any tool call gets one correction round. `temperature = 0.3` (the Modelfile default is 1.0).
- **Thinking disabled** (`think = false` → `reasoning_effort: "none"`): `qwen3.5:9b` otherwise "thinks" for
  hundreds of tokens per call. Measured here: vision ≈ 3 s per photo, plan ≈ 45 s, chat answer ≈ 2–5 s.
- **Context size:** the plain `qwen3.5:9b` runs with Ollama's default context. The plan prompt is capped (15
  incidents, 5 sections of ≤ 1500 chars). If plans get cut off, set `text_model = "qwen3.5:9b-16k"`.
- The real vision model never sees the source file name (only the mock uses it as a hint).
- **Merged incidents** keep their first position. Severity and people take the max, the description and
  photo come from the latest photo, confidence takes the max, and `needs_review = confidence < min_confidence`.
  `unknown` results (including failed analyses) do create incidents, marked for review.
- **Battery:** 0.08 %/s, so about 17 min of flight down to 20 %, then back to base, 30 s charge, continue. The
  return leg from the farthest corner costs about 16 %. While paused, drones neither move nor send photos.
  While charging, they send no photos.
- Data persists across restarts (`output/dronet.sqlite3`). Photos left unanalysed are re-queued on start;
  `--reset` wipes everything.
- **The knowledge base in `data/kb/` is sample content written for the prototype, not official PSP/PRM
  procedures.** Replace it with real procedures before any real use.
- The airspace box is central Warsaw; change `[area]`, `base_lat`, `base_lon` in `config.toml`.

## Tested

- Headless pipeline with mock and real model (3 drones, placeholder photos), from a different working dir.
- ACP end to end via `scripts/acp_client.py` (spawns the agent over stdio like the IDE): initialize,
  session, available commands, all slash commands, free-text tool calling, `/plan` with the real model.
- Bridge + dashboard started by the agent; `/api/state` holds DroNet drones/incidents/photos (photos served
  as `image/jpeg`); the dashboard in headless Chrome shows drones, incidents and the AI ribbon. Reuse of an
  already running Vite dev server.
- Merge logic, the battery cycle and stdout protection (a stray `print` goes to stderr, not the protocol).
- **Not tested:** the real JetBrains IDE connection (no IDE in this environment) and real drone photos.
