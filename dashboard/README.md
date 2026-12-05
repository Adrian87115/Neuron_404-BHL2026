# Tactical Dashboard (offline)

Vite + React + TypeScript + Leaflet dashboard for the local FastAPI bridge. Everything
it uses is bundled from npm: no web fonts, no CDNs, no tile servers. The basemap is drawn
procedurally on `<canvas>` tiles, so the app works with Wi-Fi off.

## Run

````bash
npm install          # once, while online
npm run dev          # http://127.0.0.1:5173
npm run build        # type-check + production bundle in dist/
npm run preview      # serve dist/ at http://127.0.0.1:4173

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
````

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

| Overlay          | Driven by                                        | Encoding                                                                                                                                                                                         |
| ---------------- | ------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Hazard freshness | `freshness_pct`                                  | Arc around each pin that drains as the report ages (green → amber → red). Below 15% the pin turns grey with a dashed ring (stale).                                                               |
| Swarm discovery  | `found_history` ∪ `discovered_by`                | Count badge on each pin. A blue ripple runs for 8 s when a drone newly finds an event or a new event appears. The first state after load is the baseline, so a reload doesn't ripple everything. |
| Tasking links    | `assigned_event_id`                              | Dotted line from each drone to its assigned event.                                                                                                                                               |
| Scan footprints  | `status` (scan/search/survey…) + `scan_radius_m` | Dashed circle around scanning drones (default 60 m).                                                                                                                                             |
| Floor stacks     | `coords` within 15 m                             | Co-located events merge into one card, highest floor on top. Each row opens its event and has its own lens dimming and freshness bar. The drawer lists the other floors of the structure.        |
| Recon trails     | `offline_replay_trail`                           | Line from the oldest point to the current position, fading with age. Segments with `offline: true` are dashed grey (recorded onboard and replayed after reconnecting).                           |
| Link lost        | `status` (offline/lost/no link…)                 | The drone becomes a dashed "LKP" (last known position) ghost; `REC` marks drones with offline replay data.                                                                                       |

Use the layers button above the zoom control to toggle each overlay and see the legend. The
choice is saved in `localStorage`. Thresholds live in `src/map/overlays.ts`
(`FLOOR_STACK_RADIUS_M`, `DEFAULT_SCAN_RADIUS_M`, `STALE_BELOW_PCT`, `MAX_TRAIL_SEGMENTS`).

All the new bridge fields are optional, and `api.ts` normalizes them:

- `event.discovered_by`: drone IDs; defaults to `[]`.
- `drone.scan_radius_m`: defaults to `null`, which uses the map default.
- Trail points can be `[lat, lng]`, `[lat, lng, t]` or `{coords|lat/lng, t, offline, signal_pct}`.
  When every point has a `t`, the trail is sorted oldest first.

The mock bridge plays out each overlay: a three-floor stack, a stale hazard, Heron losing
its link at T+10s, a new event found at T+12s, and Swift carrying a 10 s offline segment.

## Layout

```
src/
  types.ts                 Bridge data shapes + UI types (Lens, Selection)
  api.ts                   fetchState / postOperatorAction + response normalization
  hooks/useBridgeState.ts  1 s polling loop with offline handling
  lens.ts                  Lens + search matching
  hooks/useDiscoveries.ts  Detects new swarm discoveries between polls
  map/
    overlays.ts            Floor-stack grouping, freshness tones, swarm index, trail segments
    basemapGeometry.ts     River, parks, arterials, sector grid (lat/lng)
    ProceduralTileLayer.ts L.GridLayer that paints canvas tiles offline
    icons.tsx              Hazard/unit icons, tone colours, divIcon SVG markup
  components/
    TacticalMap.tsx        Full-screen map, zoom control, marker layers
    EventMarker.tsx        Event pin: freshness ring, swarm badge, discovery ripple
    FloorStackMarker.tsx   Co-located events as one floor stack
    DroneMarker.tsx        Drone badge, LKP ghost when the link is lost
    DroneTrail.tsx         Fading recon trail (offline segments dashed)
    SwarmOverlay.tsx       Tasking links + scan footprints
    MapLayersControl.tsx   Overlay toggles + legend
    TopBar.tsx             Search, SIM TIME, connection dot, lens pills
    LeftDrawer.tsx         Drawer shell (event / drone / resources)
    drawer/EventDetails.tsx   EventPhotoPlaceholder ← replace with bbox canvas (Task 4)
    drawer/DroneDetails.tsx
    drawer/ResourcesPanel.tsx
    AiRibbon.tsx           Pipeline stepper, telemetry, tie-breaker prompt
    ui.tsx                 Badge, ProgressBar, Metric, Section, SignalMeter
scripts/mock-bridge.mjs    Development stand-in for the FastAPI bridge
```

`api.ts` normalizes every response. A missing array becomes `[]`; `steps` and `citations`
can be strings or objects; `coords` can be `[lat, lng]` or `{lat, lng}`; `*_pct` values are
clamped to 0–100. Because of this, a change in the bridge's response shape degrades the
display instead of crashing it.
