# Tactical Dashboard (offline)

Vite + React + TypeScript + Leaflet dashboard for the local FastAPI bridge. Everything
it uses is bundled from npm: no web fonts, no CDNs, no tile servers. The basemap is drawn
procedurally on `<canvas>` tiles, so the app works with Wi-Fi off. The part of Warsaw the Unity scenes
model (Ochota/Wola, 52.2005-52.2410 N, 20.9505-21.0215 E) is drawn from real OpenStreetMap data instead,
cut out once into `public/basemap/osm.json` (© OpenStreetMap contributors, ODbL); outside it the stylized
map stays, faded. To cut it again (needs internet once):

    python3 -I scripts/osm_basemap.py fetch /tmp/osm-cache     # Overpass API, 9 tiles, ~55 MB
    python3 -I scripts/osm_basemap.py build /tmp/osm-cache     # -> public/basemap/osm.json

## Run

```bash
npm install          # once, while online
npm run dev          # http://127.0.0.1:5173
npm run build        # type-check + production bundle in dist/
npm run preview      # serve dist/ at http://127.0.0.1:4173
```

To work on the UI without Unity or Ollama, start the bundled mock bridge in a second terminal:

```bash
npm run mock:bridge  # http://127.0.0.1:8000, same /api/state shape as the real bridge
```

It serves photos from `../bridge/photos` (override with `PHOTOS_DIR`); run
`python seed_mock.py` in `bridge/` once to create the placeholder JPEGs. For the full
pipeline, run the real bridge and `python seed_mock.py --simulate` instead.

### Bridge URL

The default is `http://127.0.0.1:8000`. To change it, copy `.env.example` to `.env` and set
`VITE_API_URL`. The value is read at build or dev-server start.

### CORS

The dashboard calls the bridge from another origin (port 5173 or 4173), so the FastAPI app
must allow it:

```python
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173",
                   "http://127.0.0.1:4173", "http://localhost:4173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)
```

## Behaviour

- **Polling:** `GET /api/state` once per second, and never two requests at a time. If the
  bridge is unreachable, the last known state stays on screen, a `BRIDGE OFFLINE — RETRYING`
  badge appears, and retries back off to every 3 s until the bridge answers again.
  Chrome still logs `ERR_CONNECTION_REFUSED` for each failed retry; a page cannot suppress
  those messages.
- **Read-only:** the dashboard sends nothing to the bridge. Operator approvals happen in
  JetBrains Air.
- **Danger filters:** the top bar has All, Fire / Smoke, Collapse, Hazmat / Gas and Medical
  pills (each with its icon and a count), then Drones and Resources. A type filter dims the
  pins of other types to 25% opacity. Types come from the bridge's `danger_type`; when it is
  missing or free-form, `src/danger.ts` maps it (or the description) onto the four types by
  keyword, the same way the bridge does.
- **Search:** filters the markers on the map live and lists results; Enter or a click opens
  the result in the drawer and pans the map to it.

## Map overlays

| Overlay | Driven by | Encoding |
| --- | --- | --- |
| Danger icon | `danger_type` | Fire, collapse, hazmat or medical icon inside each pin; ⚠ when unknown. A small badge shows the confidence %. |
| Corroboration ring | `confidence_pct` (or `corroboration_state` / `scan_progress` if sent), `conflict_flag` | Outer ring on each pin: dashed grey while unverified, a blue arc filling with confidence while drones corroborate, solid once confidence reaches 75%, dashed purple on conflict. |
| Freshness ring | `freshness_pct` | Inner arc that drains as the report ages (green → amber → red). Below 15% it turns dashed grey (stale). |
| Discovery ping | new event IDs + `discovered_by` | When an event ID appears that wasn't in the previous poll, a radar ping expands at its coordinates with a "NEW · D-01" tag for 8 s. The first poll after load is the baseline, so a reload doesn't ping everything. |
| Swarm credit | `drone_ids` (`discovered_by`) ∪ `found_history` | Small drone-count badge on each pin. |
| Scan radius | `scan_radius_m`, `status` | Subtle translucent circle (default 150 m) around every active (not offline) drone. |
| Tasking links | `assigned_danger_id` | Dotted line from each drone to its assigned danger. |
| Destinations & patrol areas | `target` `{lat, lon, kind}`, `patrol_area` `{label, lat_min, lat_max, lon_min, lon_max}` (optional) | Dashed line from each drone to where it is flying, with a target circle (red when `kind` is `inspect`, i.e. flying over to check a spot; `base` = returning). The box a drone was told to patrol is a dashed blue rectangle labelled with the drone names; drones sharing a box share one rectangle. |
| Drone control | operator actions | Selecting a drone shows *Control*: **Set waypoint** (then click on the map), **Draw patrol area** (press and drag), remove the waypoint, or go back to the whole area. Drag a target circle to move it (not when returning to base), and drag an area's corner handles to resize it or its centre handle to move it. Each edit is POSTed to `/api/operator/action` (`SET_WAYPOINT` `{lat, lon}`, `SET_PATROL_AREA` `{lat_min, lat_max, lon_min, lon_max}`, `CLEAR_WAYPOINT`, `CLEAR_PATROL_AREA`; `target_id` = comma-separated drone ids). The agent applies them; the edit stays drawn for 5 s so it doesn't jump back while the agent picks it up. Esc cancels a tool. |
| Danger stack | identical `coords` | Dangers at exactly the same `[lat, lng]` share one pin with an "N DANGERS" badge and one state dot per danger. Selecting it opens tabs (by danger ID and title) at the top of the drawer. It is dimmed only when no member matches the filter. |
| Recon trail | `offline_replay_trail` | Drawn only for the **selected** drone: a dashed line with a breadcrumb dot per point. The first, last and two middle points, plus any point with a `note`, carry a permanent time label ("18:16:10", or "T+44s" for relative sim time); the others show it on hover. Points between a "Signal lost" and a "restored" note, or marked `offline`, are grey. |
| Link lost | `status` (offline/lost/no link…) | The drone becomes a dashed "LKP" (last known position) ghost. `REC` marks drones that have a trail. |

Use the layers button above the zoom control to toggle each overlay and see the legend. The
choice is saved in `localStorage`. Thresholds live in `src/map/overlays.ts`
(`DEFAULT_SCAN_RADIUS_M`, `STALE_BELOW_PCT`, `MAX_BREADCRUMB_LABELS`, `COLOCATION_DECIMALS`).
On the first data the map fits itself to all dangers and drones, wherever they are.

`api.ts` accepts both the bridge's normalized names and the raw mission names:
- `id`/`danger_id`, `title`/`description`, `coords`/`coordinates`, `discovered_by`/`drone_ids`,
  `confidence_pct`/`confidence` (0–1), `assigned_danger_id`/`assigned_event_id`.
- A danger without `freshness_pct` counts as fresh (100%).
- Trail points can be `[lat, lng]`, `[lat, lng, t]` or `{coords|lat/lon, t|time (number or ISO), offline, note, signal_pct}`.
  When every point has a time, the trail is sorted oldest first.

The mock bridge plays out each overlay: a "2 DANGERS" stack, a stale danger, Hugo-3 losing its
link at T+10s, DG_005 found by D_03 at T+12s, and Hugo-1 carrying an offline segment with
"Signal lost" and "Signal restored" notes.

## Danger drawer

Clicking a pin opens the danger: type and corroboration badges, confidence and freshness bars,
then a **photo viewer** for `photos[]`. Relative paths (`photos/DG_001_1.jpg`, `DG_001_1.jpg`)
are resolved against the bridge (`VITE_API_URL` + `/photos/...`). The viewer has previous / next
buttons (and ←/→ keys), a `1 / 2 Photos` counter, a confidence badge, the `detected_at` time and
thumbnails; a photo that fails to load shows a placeholder. Below it: the corroborating drones
(`drone_ids`, clickable), the numbered `instructions`, and `citations` with their dataset and
section.

## AI ribbon

A read-only view of `ai_thinking`. The top row shows whatever `current_step` the agent sends,
the `active_model` and the confidence. The second row is the `thought_summary`; click it to
expand the numbered `thought_steps` list. **Minimize** collapses the ribbon to a one-line pill
(`AI: <current step> · 82%`) with **Expand**. The choice is saved in `localStorage`
(`tactical-dashboard.aiRibbon`).

## Layout

```
src/
  types.ts                 Bridge data shapes + UI types (Lens, Selection)
  api.ts                   fetchState, photo URL resolution, response normalization
  danger.ts                Danger types: labels, icons, keyword inference
  hooks/useBridgeState.ts  1 s polling loop with offline handling
  lens.ts                  Danger-type filter + search matching
  hooks/useDiscoveries.ts  Detects event IDs that are new since the previous poll
  map/
    overlays.ts            Danger-stack grouping, freshness tones, swarm index, time formatting
    basemapGeometry.ts     River, parks, arterials, sector grid (lat/lng)
    ProceduralTileLayer.ts L.GridLayer that paints canvas tiles offline
    osmBasemap.ts          Loads and paints the OpenStreetMap cut-out (public/basemap/osm.json)
    icons.tsx              Unit icons, tone colours, divIcon SVG markup
  components/
    TacticalMap.tsx        Full-screen map, zoom control, marker layers
    EventMarker.tsx        Danger pin: type icon, confidence, freshness ring, swarm badge
    DangerStackMarker.tsx  "N DANGERS" marker for identical coordinates
    DiscoveryPing.tsx      Radar ping + "NEW · D-01" tag on new events
    DroneMarker.tsx        Drone badge, LKP ghost when the link is lost
    DroneTrail.tsx         Selected drone's dashed recon trail + timestamped breadcrumbs
    SwarmOverlay.tsx       Tasking links + ~150 m scan-radius circles
    MapLayersControl.tsx   Overlay toggles + legend
    TopBar.tsx             Search, sim clock, connection dot, danger-type filter pills
    LeftDrawer.tsx         Drawer shell (event / drone / resources)
    drawer/EventDetails.tsx   Danger details: photo viewer, drones, instructions, citations
    drawer/DroneDetails.tsx
    drawer/ResourcesPanel.tsx
    AiRibbon.tsx           Minimizable ribbon: current step, model, confidence, thought steps
    ui.tsx                 Badge, ProgressBar, Metric, Section, SignalMeter
scripts/mock-bridge.mjs    Development stand-in for the FastAPI bridge
```

`api.ts` normalizes every response. A missing array becomes `[]`; `instructions` and
`citations` can be strings or objects; `coords` can be `[lat, lng]` or `{lat, lon}`; `*_pct`
values are clamped to 0–100. Because of this, a change in the bridge's response shape degrades the
display instead of crashing it.
