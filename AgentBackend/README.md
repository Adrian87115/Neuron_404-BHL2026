# DroNet – AgentBackend

An offline, local AI agent. Its drones fly in the **Unity scene** (`../Unity/Musca_BHL2026`), piloted by the
**fly brain** (`../drones/drone_patrol_ai/flybrain`, built on the Drosophila optic-lobe connectome). It analyses
what they find with a local vision
model (Ollama), publishes drones and incidents to the tactical dashboard and writes an action plan for emergency services. The operator
talks to it from a JetBrains IDE (Air / AI Assistant) via **ACP** (Agent Client Protocol) over stdio.

```
Unity scene ◀─TCP :5150─▶ fleet runner (fly brain + safety autopilot, 20 Hz)
                                 │ JSON lines (stdin/stdout)
                                 ▼
                            dronet/fleet.py ──(camera photo + ground point → lat/lon)──▶ queue ──▶ vision model
                                 │                                                                      │
                                 └─ telemetry ─▶ SQLite ◀── incidents (merge ≤ merge_radius_m) ◀────────┘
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

### Drones: Unity scene + fly brain

DroNet starts `dronet/fleet_runner.py` as a child process. It needs a Python with `numpy` and `torch`. The
agent's venv needs neither: by default the runner uses the first of (this venv, `python3`) that has torch; set
`fleet_python` to override. The runner imports the teammates' drone stack from `drones_dir`:

- **World:** the Unity scene `Unity/Musca_BHL2026` (scene `SampleScene`, model *narutowicza_textured*, script
  `DroneTrainingBridge`). Python listens on `unity_port` (5150).
  - **Built player (default):** DroNet starts `unity_exe` (`Builds/MuscaTraining/MuscaTraining.x86_64`) in a
    1280×720 window next to the IDE and waits up to 90 s for the city to load. Build it once (the first import
    takes several minutes; the Unity Editor must be closed):
    ```bash
    ~/Unity/Hub/Editor/6000.6.10f1/Editor/Unity -batchmode -quit -nographics -buildTarget Linux64 \
      -projectPath ../Unity/Musca_BHL2026 -executeMethod DroneTrainingMenu.BuildLinuxPlayerBatch
    ```
    Or use *Tools > Drone Training > Build Training Player* in the Editor. Rebuild after changing the scene or
    the scripts. The player's log is `logs/unity_player.log`.
  - **Warszawa (bigger city, ~900 × 820 m):** the scene `Warszawa` (teammate's map2model model of Ochota) builds
    into its own folder; point `unity_exe` at it to fly there:
    ```bash
    ... -executeMethod DroneTrainingMenu.BuildLinuxPlayerBatch \
      -buildScene Assets/Scenes/Warszawa.unity -buildOut Builds/MuscaWarszawa/MuscaTraining.x86_64
    ```
    ```toml
    unity_exe = "../Unity/Musca_BHL2026/Builds/MuscaWarszawa/MuscaTraining.x86_64"
    ```
    Both cities stand on a lower plinth; the bridge trims the reported world to the street-level area, so
    patrols do not dip over the plinth and fly into the city's edge.
  - **Editor instead:** without the player file, press **Play** in the Editor. The scene connects by itself,
    retrying every second.
  - `fleet_backend = "auto"` waits `unity_wait_s` (8 s) for Unity. If Unity doesn't connect, the drones fly in
    the stand-in scene `sim/unity_mock.py` (flat ground, one building, 6 targets). Pressing Play later switches
    the fleet to Unity on the fly.
  - `"unity"` only waits for Unity; `"mock"` never does.
- **Pilot:** `fleet_pilot = "flybrain"` loads `flybrain_checkpoint` (`checkpoints/ppo.pt`). Unity renders each
  drone's downward camera at 20 Hz; the brain turns the image, IMU and compass into velocity commands.
  - The classical controller (`drone_ai`, the expert the brain learned from) takes over as a safety supervisor
    during take-off and landing, when another drone is closer than 6 m, near the scene's edge, or when the drone
    is too low.
  - `/status` shows who flies each drone ("mózg muszki" or "autopilot klasyczny").
  - Without torch or the checkpoint, the classical controller flies everything.
- **Missions:** every drone starts on the scene's launch pad. Take-offs are staggered. Each drone covers its
  strip of the patrol area with a lawnmower route at `cruise_alt_m` above the ground (lanes ~14 m apart, so it
  passes within Unity's 8 m find radius).
  - Focus, patrol box, waypoint and recall (chat, tools, dashboard map) become new routes. Drones that share a
    box split it into strips.
  - Battery drains `battery_drain_pct_s`. Below 20 % the drone flies back to its pad, lands, charges for
    `charge_time_s` and continues.
  - A crash (a building, another drone, the edge of the scene) puts the drone back on its pad.
- **Photos from the drone cameras; the vision model decides:** DroNet asks a drone for a photo. Unity renders a
  colour JPEG (1280×720) from the drone's own photo camera, through the `'P'` message added to
  `DroneTrainingBridge.cs`.
  - The camera hangs on a gimbal under the body, tilted `photo_pitch_deg` (75°) forward and down, with a 60°
    vertical field of view.
  - It renders in HDR, through the scene's URP post-processing (Global Volume) and SMAA anti-aliasing.
  - It is a separate camera from the 128×96 grey camera the fly brain flies with.
  - Every photo goes to the vision model, and only the model decides whether it shows an incident. Nothing in
    the scene is pre-labelled as an incident.
  - The photo's position is where the image centre meets the ground.
  - Photos are rationed to what the model can handle: at most `photo_max_pending` (2) wait for it. The next
    photo comes from the flying drone that has gone farthest since its last one (at least `photo_spacing_m`).
    With ~3 s per photo the model is always busy and there is no backlog.
- **Ground truth for scoring:** with each photo, Unity lists the search targets really in the picture (objects
  named CarCrash*, Human*, male*, Emergency*, …, not hidden behind buildings).
  - The model never sees this list. It is compared with the model's answer: a hit, a false alarm, a miss, or
    correctly empty.
  - `/status` shows the score ("Model wizyjny vs prawda z Unity: …"); `output/vision_eval.jsonl` has one line
    per photo.
- **What the photos show:** the photo camera is a "person" camera of the teammate's UserViewVisuals module
  (smoke, fire, dents, painted streets, better facades). The fly brain's camera and the find renders keep the
  plain, cheap scene. `DroneTrainingBridge` › `Photo Sees User Visuals` switches it off.
- **Scene dressing:** `Tools › Drone Training › Dress Scene` (or `-executeMethod SceneDressing.DressSceneBatch`)
  adds seeded crash sites from the car pack (`CarCrash (N)`), people lying on the ground (`Human (N)`) and
  look-alikes that are not incidents: parked cars along the kerbs and people standing. Look-alikes have no target
  name, so a model that reports them scores a false alarm. Running it again replaces the previous dressing.
  Another scene and fewer objects: `-dressScene Assets/Scenes/Warszawa.unity -dressCounts 5,4,10,3` (crashes,
  people lying, parked cars, people standing). In Warszawa crash sites go on the road surfaces.
- **Ground-truth debugging:** a target inside the picture that did not count (too small, hidden) is listed
  with the reason under `targets_rejected` in `output/vision_eval.jsonl`.
- **Mock scene:** its "camera" sees only grey ground texture. It draws no objects, so it never shows an
  incident; it only tests the pipeline. Real incidents need Unity.
- **Unity's finds** (a drone flew into an `EventObject` trigger volume, HD picture + 6 renders) are off. They
  told the system that something was there before the model looked. Set `unity_finds = true` to also send them
  to the model.
- **Updating Unity:** the scene needs the new `DroneTrainingBridge.cs` (it recompiles when you switch back to
  the Editor). An older one answers `'P'` with an error: the drones still fly, but `/status` warns that the
  scene cannot take photos.
- **Georeference:** `[georef.<scene>]` in `config.toml` puts a scene on the real map. It gives the Unity point
  `x, z` that lies at `lat, lon`, `scale` (real metres per Unity metre) and `heading_deg` (compass direction of
  Unity +z). Both city models come from map2model (OpenStreetMap; the mesh name holds the centre, e.g.
  `map2model-52-221-20-986`) and were fitted to OSM roads and buildings:
  - `Warszawa`: Ochota/Wola, 52.2038-52.2379 N, 20.9553-21.0165 E (4.2 x 3.8 km), scale 4.633, heading 180;
  - `SampleScene`: around pl. Narutowicza (810 x 540 m), scale 5.4, heading 180.

  The models are imported turned by 180 degrees (+z = south). Drones, incidents and patrol boxes therefore sit
  on the right streets of the dashboard's map, which draws this part of Warsaw from OpenStreetMap. A scene
  without a section has the centre of its bounds at `world_origin_lat/lon`, 1:1, +z = north. Distances the
  agent works with in the scene (`merge_radius_m`, the smallest and the default patrol box, the 150 m waypoint
  clamp) are scene metres, multiplied by `scale` on the map. Drones fly at scene speed, so on the map they
  look `scale` times faster. On connect, the drone area (`[area]`) and the base become the scene's bounds and
  launch pad.
- Logs: `logs/fleet.log` (runner) and `logs/dronet.log`.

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

The drone fleet (Unity or the mock scene) starts as soon as the IDE launches the agent, together with the **bridge** and the **dashboard**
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
  All of it comes from SQLite and the fleet, none from the LLM.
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
| `/pause`, `/resume` | pause / resume the drones (the Unity scene stops stepping) |
| `/map` | open the dashboard; links to the report and latest plan |
| `/report [n]` | photo report in the chat: the n most severe incidents with their photos |
| `/photos [drone-2] [n]` | the latest photos sent by the drones (also those without an incident) |
| `/incident 3` | one incident with all its photos |
| `/focus drone-1 północ` | patrol only part of the area: a direction (`north`, `north_east`, …, `center`, also Polish names) |
| `/focus all #3 [60]` | patrol around incident #3 (box of ±60 m, default 40 m) |
| `/focus 2 52.23 21.01 [300]` | patrol around a point the operator gives (must be inside `[area]`) |
| `/patrol all`, `/recall drone-1` | back to the whole area / back to base (recharge, then continue) |
| `/reset` → `/reset tak` | wipe everything (database, photos, report, plan, dashboard history if DroNet started the bridge) and restart the fleet; asks for confirmation; not available to the LLM |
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
| `dronet/drones.py` | `DroneSource` interface, `PhotoEvent`, `Focus`, area geometry (directions, boxes) |
| `dronet/fleet.py` | `Fleet`: runs the fleet runner, lat/lon ↔ scene metres, telemetry, finds → photos, operator commands → routes |
| `dronet/fleet_runner.py` | standalone (numpy + torch): Unity bridge / mock scene, missions, fly-brain pilot + safety autopilot |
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
- **Battery:** 0.08 %/s, so about 17 min of flight down to 20 %, then back to the pad, 30 s charge, continue.
  While paused, the scene does not step.
- **Fly brain + safety autopilot:** in tests on the mock scene the brain alone flew into other drones during
  take-off and left the scene now and then. With the classical controller as a supervisor (take-off, landing,
  < 6 m from another drone, near the edge, low), 5 drones flew 2 minutes with 0 crashes. The brain flies most of
  the time.
- Data persists across restarts (`output/dronet.sqlite3`). Photos left unanalysed are re-queued on start;
  `--reset` wipes everything.
- **The knowledge base in `data/kb/` is sample content written for the prototype, not official PSP/PRM
  procedures.** Replace it with real procedures before any real use.
- The map position of each Unity scene is its `[georef.<scene>]` section (else `world_origin_lat/lon`).
  `[area]`, `base_lat` and `base_lon` only apply until the scene connects.

## Command-understanding eval

`eval/cases.jsonl` holds 45 natural Polish operator commands with the tool call(s) each one should produce:
directions, incidents, points, recall, pause, photos, plan, questions, two actions in one sentence,
colloquial forms and typos ("wysli dwojke na polnoc", "dron2 -> NE"), and traps ("wyślij drona 7",
"wyślij drony nad Kraków"). `scripts/eval_agent.py` runs the agent's own decision loop
(`dronet.agent.run_turn`: same prompt, state snapshot, tools and guards as in Air) against the configured
model. Tools run on a fixed fake state (3 drones, 4 incidents) and reject unknown drones and points outside
the area, like the real ones. Reading tools may be called in addition; actions must match exactly (drone,
direction, incident, point). The script prints accuracy per category, latency and correction rounds, and saves
every run in `eval/results/`.

```bash
venv/bin/python scripts/eval_agent.py --repeat 3          # model from config.toml
venv/bin/python scripts/eval_agent.py --only typo- safe-  # some cases
venv/bin/python scripts/eval_agent.py --model qwen3.5:9b-16k --think
```

Results with `qwen3.5:9b`, think off, temperature 0.3 (2026-12-05, `eval/results/`):

| Step | Accuracy | What changed |
|---|---|---|
| baseline | 41/45 = 91% (1 run) | "dwójka"/"trojka" read as "two drones"/"all"; "send drones over Kraków" went to the area centre and the reply said "centre of Kraków"; offers like "czy mam skierować…?" triggered the correction round |
| nicknames + area + claim regex | 131/135 = 97% (3 runs) | 1 in 3 runs invented the dashboard URL or the fire coordinates |
| facts in the state + fact verifier | 134/135 = 99% (3 runs) | the only miss: once the model asks which incident is "ten wypadek" instead of acting |

Median latency 1.8 s per command (max 4 s). The last run had 0 invented facts in the final answers.

**Guards in `run_turn`** (deterministic, each used at most once per message):
- *Action claim:* the reply says something was done ("skierowałem", "wysłano", "wracają"; questions don't
  count) but no tool was called, so the model gets one round to call the tool.
- *Fact verifier:* every precise number (coordinates) and link in the reply must appear in the state snapshot
  or in a tool result of this conversation. Rounding is fine; made-up values are not. Otherwise the model gets
  one round to answer again. If the reply still contains them, the operator sees "⚠️ … not found in the
  database".

The state snapshot gives each drone its Polish nickname (`drone-2 (dwójka)`), the drone area, the dashboard
URL and the incidents with their database coordinates, so the model doesn't have to guess them.

## Tested

- Headless pipeline with mock and real model (3 drones, placeholder photos), from a different working dir.
- ACP end to end via `scripts/acp_client.py` (spawns the agent over stdio like the IDE): initialize,
  session, available commands, all slash commands, free-text tool calling, `/plan` with the real model.
- Bridge + dashboard started by the agent; `/api/state` holds DroNet drones/incidents/photos (photos served
  as `image/jpeg`); the dashboard in headless Chrome shows drones, incidents and the AI ribbon. Reuse of an
  already running Vite dev server.
- Merge logic, the battery cycle and stdout protection (a stray `print` goes to stderr, not the protocol).
- JetBrains IDE (IntelliJ IDEA 2026.3 + Air) with `~/.jetbrains/acp.json`: chat, slash commands, free-text
  tool calling, alerts, `/report` photos and `/plan`, with drones flying in the Unity Warszawa scene and the
  dashboard steering them (demo recordings).
- **Not tested:** real drone photos (all photos come from the Unity simulation).
