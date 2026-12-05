# Tactical Dashboard (offline)

Vite + React + TypeScript + Leaflet dashboard for the local FastAPI bridge. Everything
it uses is bundled from npm: no web fonts, no CDNs, no tile servers. The basemap is drawn
procedurally on `<canvas>` tiles, so the app works with Wi-Fi off.

## Run

```bash
npm install          # once, while online
npm run dev          # http://127.0.0.1:5173
npm run build        # type-check + production bundle in dist/
npm run preview      # serve dist/ at http://127.0.0.1:4173
```

To work on the UI without Unity or Ollama, start the bundled mock bridge in a second terminal:

```bash
npm run mock:bridge  # http://127.0.0.1:8000, same endpoints as the real bridge
```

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
- **Operator actions:** `postOperatorAction(action_type, target_id, payload)` in `src/api.ts`
  sends `POST /api/operator/action`.
- **Lenses:** Medics and Engineers match `discipline_tags` against `LENS_TAGS` in
  `src/lens.ts`; edit that list if the bridge uses other tag names. Events that don't match
  are dimmed to 25% opacity.
- **Search:** filters the markers on the map live and lists results; Enter or a click opens
  the result in the drawer and pans the map to it.

## Map overlays

| Overlay | Driven by | Encoding |
| --- | --- | --- |
| Corroboration ring | `corroboration_state`, `scan_progress`, `conflict_flag` | Outer ring on each pin: dashed grey while unverified, a blue arc filling with `scan_progress` while a drone scans, solid when confirmed, dashed purple on conflict. |
| Freshness ring | `freshness_pct` | Inner arc that drains as the report ages (green → amber → red). Below 15% it turns dashed grey (stale). |
| Discovery ping | new event IDs + `discovered_by` | When an event ID appears that wasn't in the previous poll, a radar ping expands at its coordinates with a "NEW · D-01" tag for 8 s. The first poll after load is the baseline, so a reload doesn't ping everything. |
| Swarm credit | `found_history` ∪ `discovered_by` | Small drone-count badge on each pin. |
| Scan radius | `scan_radius_m`, `status` | Subtle translucent circle (default 150 m) around every active (not offline) drone. |
| Tasking links | `assigned_event_id` | Dotted line from each drone to its assigned event. |
| Compound marker | identical `coords` | Events at exactly the same `[lat, lng]` share one pin with an "N EVENTS" badge and one state dot per event. Selecting it opens a floor/event switcher at the top of the drawer, highest floor first. It is dimmed only when no member matches the lens. |
| Recon trail | `offline_replay_trail` | Drawn only for the **selected** drone: a dashed line with a breadcrumb dot per point. The first, last and two middle points, plus any point with a `note`, carry a permanent "T+44s" label; the others show it on hover. Points recorded offline are grey. |
| Link lost | `status` (offline/lost/no link…) | The drone becomes a dashed "LKP" (last known position) ghost. `REC` marks drones that have a trail. |

Use the layers button above the zoom control to toggle each overlay and see the legend. The
choice is saved in `localStorage`. Thresholds live in `src/map/overlays.ts`
(`DEFAULT_SCAN_RADIUS_M`, `STALE_BELOW_PCT`, `MAX_BREADCRUMB_LABELS`, `COLOCATION_DECIMALS`).

All the new bridge fields are optional, and `api.ts` normalizes them:
- `event.discovered_by`: a drone ID string (as `seed_mock.py` sends it) or an array of IDs; defaults to `[]`.
- `drone.scan_radius_m`: defaults to `null`, which uses the map default.
- Trail points can be `[lat, lng]`, `[lat, lng, t]` or `{coords|lat/lng, t|time, offline, note, signal_pct}`.
  When every point has a `t`, the trail is sorted oldest first.

The mock bridge plays out each overlay: a three-event compound marker (F5 / F3 / B1), a stale
hazard, Heron losing its link at T+10s, EVT-008 found by D-02 at T+12s, and Swift carrying a
10 s offline segment with "link lost" and "link restored" notes.

## AI ribbon

The bottom ribbon shows the pipeline stepper, model, confidence and a one-line thought
summary (click it for the full text). **Minimize** collapses it to a single-line pill at
bottom centre: `AI: DEPLOY · 56%`, a pulsing amber **1 Tie-Breaker** badge while one is pending,
and **Expand**. The choice is saved in `localStorage` (`tactical-dashboard.aiRibbon`). A sent
tie-breaker keeps its "SENT TO BRIDGE" state across minimize and expand.

## Layout

```
src/
  types.ts                 Bridge data shapes + UI types (Lens, Selection)
  api.ts                   fetchState / postOperatorAction + response normalization
  hooks/useBridgeState.ts  1 s polling loop with offline handling
  lens.ts                  Lens + search matching
  hooks/useDiscoveries.ts  Detects event IDs that are new since the previous poll
  map/
    overlays.ts            Floor-stack grouping, freshness tones, swarm index, trail segments
    basemapGeometry.ts     River, parks, arterials, sector grid (lat/lng)
    ProceduralTileLayer.ts L.GridLayer that paints canvas tiles offline
    icons.tsx              Hazard/unit icons, tone colours, divIcon SVG markup
  components/
    TacticalMap.tsx        Full-screen map, zoom control, marker layers
    EventMarker.tsx        Event pin: freshness ring, swarm badge, discovery ripple
    FloorStackMarker.tsx   Compound "N EVENTS" marker for identical coordinates
    DiscoveryPing.tsx      Radar ping + "NEW · D-01" tag on new events
    DroneMarker.tsx        Drone badge, LKP ghost when the link is lost
    DroneTrail.tsx         Selected drone's dashed recon trail + timestamped breadcrumbs
    SwarmOverlay.tsx       Tasking links + ~150 m scan-radius circles
    MapLayersControl.tsx   Overlay toggles + legend
    TopBar.tsx             Search, SIM TIME, connection dot, lens pills
    LeftDrawer.tsx         Drawer shell (event / drone / resources)
    drawer/EventDetails.tsx   EventPhotoPlaceholder ← replace with bbox canvas (Task 4)
    drawer/DroneDetails.tsx
    drawer/ResourcesPanel.tsx
    AiRibbon.tsx           Compact/minimizable ribbon: stepper, telemetry, tie-breaker
    ui.tsx                 Badge, ProgressBar, Metric, Section, SignalMeter
scripts/mock-bridge.mjs    Development stand-in for the FastAPI bridge
```

`api.ts` normalizes every response. A missing array becomes `[]`; `steps` and `citations`
can be strings or objects; `coords` can be `[lat, lng]` or `{lat, lng}`; `*_pct` values are
clamped to 0–100. Because of this, a change in the bridge's response shape degrades the
display instead of crashing it.
