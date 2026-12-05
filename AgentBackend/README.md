# DroNet – AgentBackend

An offline, local AI agent. It collects photos from **simulated** drones, analyses them with a local vision
model (Ollama), puts the incidents on a map and writes an action plan for emergency services. The operator
talks to it from a JetBrains IDE (Air / AI Assistant) via **ACP** (Agent Client Protocol) over stdio.

```
drone simulator ──(photo + GPS from telemetry)──▶ queue ──▶ vision model (JSON, pydantic)
      │                                                        │
      └─ telemetry ─▶ SQLite ◀── incidents (merge ≤ 50 m) ◀────┘
                         │
                         ├─▶ output/map.html   (Leaflet, offline, refreshes every 5 s)
                         ├─▶ output/report.md
                         └─▶ action plan (LLM + knowledge base data/kb/, cited) ─▶ output/plan.md
```

## Setup

```bash
cd AgentBackend
python3 -m venv venv
venv/bin/pip install -r requirements.txt
ollama pull qwen3.5:9b                    # vision + tools
```

Put drone photos (`.jpg/.jpeg/.png`, subfolders allowed) into `data/photos/`. If that folder is empty,
DroNet logs a warning and generates a few synthetic placeholder images in `output/placeholders/`.

Optional: put a map/orthophoto of the area in `data/map/background.png`. It is stretched over the `[area]`
box from `config.toml`. Without it, the map shows a light background with a grid.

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

The simulator starts as soon as the IDE launches the agent, and every new chat session opens `output/map.html` in the default browser (`open_map_on_session = true`; `/map` opens it again). Open `output/map.html` in a browser; it is a plain
file with no server needed, and it reloads every 5 s.

### Operator commands (in the IDE chat)

| Command | Action |
|---|---|
| `/status` | drones (position, battery, state), analysis queue, counts |
| `/incidents` | incident table from the database |
| `/plan` | action plan for emergency services (also saved to `output/plan.md`) |
| `/pause`, `/resume` | pause / resume the simulator |
| `/map` | `file://` links to the map, report and latest plan |
| `/report [n]` | photo report in the chat: the n most severe incidents with their photos |
| `/photos [drone-2] [n]` | the latest photos sent by the drones (also those without an incident) |
| `/incident 3` | one incident with all its photos |
| `/focus drone-1 północ` | patrol only part of the area: a direction (`north`, `north_east`, …, `center`, also Polish names) |
| `/focus all #3 [200]` | patrol around incident #3 (box of ±200 m, default 150 m) |
| `/focus 2 52.23 21.01 [300]` | patrol around a point the operator gives (must be inside `[area]`) |
| `/patrol all`, `/recall drone-1` | back to the whole area / back to base (recharge, then continue) |
| `/reset` → `/reset tak` | wipe everything (database, photos, map, report, plan) and restart the simulation; asks for confirmation; not available to the LLM |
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
1. it immediately pushes a chat message (with the photo) to every open session, even when nobody asked;
2. because some ACP clients only show messages during a reply, the next reply starts with a short list of the
   alerts that arrived in between;
3. it sends a desktop notification (`notify-send`; `critical`, which stays on screen, only for severity ≥
   `alert_min_severity`). Turn this off with `desktop_notifications = false`.

A merged photo alerts again only if the severity rises. Alerts are template text from the database (no LLM), so
they are instant and cannot invent anything.

**Drone focus:** a drone with a focus picks its random waypoints only inside that box. Directions split the area
into thirds (`north` = northern third, `north_east` = NE ninth, `center` = middle ninth). Focus boxes are drawn on
the map. Low battery still overrides the focus; after recharging the drone goes back to its focus area.

## Code map

| File | Role |
|---|---|
| `dronet/config.py` | `config.toml` → pydantic `Config`, `DRONET_HOME` paths, file-only logging |
| `dronet/sim.py` | `Simulator` (implements the small `DroneSource` interface: start/stop/pause/resume/status/photo_queue) |
| `dronet/vision.py` | one worker; resize to 1024 px, base64 data URL, JSON-only reply, pydantic validation, one retry |
| `dronet/incidents.py` | skip `none`; merge same type within `merge_radius_m` (haversine) or create a new incident |
| `dronet/mapgen.py` | `output/map.html` (inline JSON, relative paths, atomic write) |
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
- The map is also regenerated every 5 s (not only on incident changes), so drone positions stay current.
  The map remembers its zoom/position across the 5 s reloads (sessionStorage).
- Data persists across restarts (`output/dronet.sqlite3`). Photos left unanalysed are re-queued on start;
  `--reset` wipes everything.
- Leaflet 1.9.4 is vendored in `static/vendor/leaflet/` (it was not in the repo; downloaded once).
- **The knowledge base in `data/kb/` is sample content written for the prototype, not official PSP/PRM
  procedures.** Replace it with real procedures before any real use.
- The airspace box is central Warsaw; change `[area]`, `base_lat`, `base_lon` in `config.toml`.

## Tested

- Headless pipeline with mock and real model (3 drones, placeholder photos), from a different working dir.
- ACP end to end via `scripts/acp_client.py` (spawns the agent over stdio like the IDE): initialize,
  session, available commands, all slash commands, free-text tool calling, `/plan` with the real model.
- `map.html` opened from `file://` in headless Chrome: markers, labels, legend, popup with photo, background.
- Merge logic, the battery cycle and stdout protection (a stray `print` goes to stderr, not the protocol).
- **Not tested:** the real JetBrains IDE connection (no IDE in this environment) and real drone photos.
