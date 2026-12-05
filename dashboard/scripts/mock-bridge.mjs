#!/usr/bin/env node
// Minimal stand-in for the FastAPI bridge, for UI development without Unity/Ollama.
//   npm run mock:bridge            (listens on http://127.0.0.1:8000)
//   PORT=8001 npm run mock:bridge
// Serves GET /api/state and POST /api/operator/action with permissive CORS.

import http from "node:http";

const PORT = Number(process.env.PORT ?? 8000);
const HOST = "127.0.0.1";
const started = Date.now();

const events = [
  {
    id: "EVT-001",
    title: "Partial collapse – apartment block",
    coords: [52.2502, 21.0461],
    floor_level: 3,
    discipline_tags: ["engineers", "medics"],
    corroboration_state: "corroborated",
    hazard_type: "structural_collapse",
    photo_url: "mock://photos/evt-001.jpg",
    annotations: [
      { box: [0.12, 0.2, 0.3, 0.4], label: "debris" },
      [0.55, 0.35, 0.2, 0.25],
    ],
    conflict_flag: false,
    steps: [
      { text: "Establish cordon 50 m", done: true },
      { text: "Structural assessment of stairwell B", done: false },
      { text: "Search floors 3–4 for trapped occupants", done: false },
    ],
    citations: [
      { id: "c1", label: "INSARAG §4.2", source: "medrescue" },
      "Drone D-02 thermal pass",
    ],
  },
  {
    id: "EVT-002",
    title: "Gas leak near tram depot",
    coords: [52.2461, 21.0512],
    floor_level: 0,
    discipline_tags: ["engineers"],
    corroboration_state: "single_source",
    hazard_type: "gas_leak",
    photo_url: "mock://photos/evt-002.jpg",
    annotations: [],
    conflict_flag: "Citizen report says smoke, drone sees no plume",
    steps: ["Shut off district valve", "Ventilate depot hall"],
    citations: [{ label: "FirstAidQA #118" }],
  },
  {
    id: "EVT-003",
    title: "Mass casualty triage point",
    coords: [52.2528, 21.0398],
    floor_level: null,
    discipline_tags: ["medics"],
    corroboration_state: "confirmed",
    hazard_type: "casualties",
    photo_url: null,
    annotations: [[0.4, 0.4, 0.2, 0.3]],
    conflict_flag: null,
    steps: [
      { text: "Set up START triage", done: true },
      { text: "Request 2 MED units", done: true },
    ],
    citations: ["START triage protocol", "medrescue: crush syndrome"],
  },
  {
    id: "EVT-004",
    title: "Fire – warehouse roof",
    coords: [52.2443, 21.0389],
    floor_level: "Roof",
    discipline_tags: ["fire", "engineers"],
    corroboration_state: "unverified",
    hazard_type: "fire",
    photo_url: "mock://photos/evt-004.jpg",
    annotations: [],
    conflict_flag: false,
    steps: [],
    citations: [],
  },
  {
    id: "EVT-005",
    title: "Flooded underpass",
    coords: [52.2556, 21.0505],
    floor_level: -1,
    discipline_tags: ["engineers", "medics"],
    corroboration_state: "pending",
    hazard_type: "flood",
    photo_url: "mock://photos/evt-005.jpg",
    annotations: [],
    conflict_flag: false,
    steps: [{ text: "Close underpass to traffic", done: false }],
    citations: [],
  },
  // Exactly co-located with EVT-001 (same apartment block, different floors) → compound "3 EVENTS" marker.
  {
    id: "EVT-006",
    title: "Trapped occupants – stairwell B",
    coords: [52.2502, 21.0461],
    floor_level: 5,
    discipline_tags: ["medics", "engineers"],
    corroboration_state: "confirmed",
    hazard_type: "trapped_persons",
    photo_url: "mock://photos/evt-006.jpg",
    annotations: [[0.3, 0.3, 0.25, 0.4]],
    conflict_flag: false,
    steps: [{ text: "Shore stairwell B landing", done: false }],
    citations: ["INSARAG §5.1"],
    discovered_by: ["D-01"],
  },
  {
    id: "EVT-007",
    title: "Electrical fault – basement",
    coords: [52.2502, 21.0461],
    floor_level: -1,
    discipline_tags: ["engineers"],
    corroboration_state: "single_source",
    hazard_type: "electrical",
    photo_url: null,
    annotations: [],
    conflict_flag: "Thermal shows no hotspot; resident reports sparks",
    steps: ["Isolate building supply"],
    citations: [],
  },
];

/** Appears after 12 s, found autonomously by D-02 (drives the "NEW · D-02" discovery ping). */
const LATE_EVENT = {
  id: "EVT-008",
  title: "Smoke plume – rooftop",
  coords: [52.2474, 21.0428],
  floor_level: "Roof",
  discipline_tags: ["engineers"],
  corroboration_state: "pending",
  hazard_type: "fire",
  photo_url: "mock://photos/evt-008.jpg",
  annotations: [],
  conflict_flag: false,
  steps: [],
  citations: [],
  // Bridge-style string form (seed_mock.py); api.ts normalizes it to ['D-02'].
  discovered_by: "D-02",
  discovery_type: "AUTONOMOUS_SWARM",
};

/** Fixed freshness for some events (others drift so the rings visibly drain). */
const FIXED_FRESHNESS = { "EVT-004": 8, "EVT-006": 92, "EVT-007": 35 };

const drones = [
  {
    id: "D-01",
    name: "Kestrel",
    status: "scanning",
    assigned_event_id: "EVT-001",
    base: [52.2496, 21.0452],
    r: 0.0012,
  },
  {
    id: "D-02",
    name: "Osprey",
    status: "en_route",
    assigned_event_id: "EVT-002",
    base: [52.247, 21.049],
    r: 0.0018,
  },
  {
    id: "D-03",
    name: "Swift",
    status: "returning",
    assigned_event_id: null,
    base: [52.2515, 21.042],
    r: 0.0009,
  },
  {
    id: "D-04",
    name: "Heron",
    status: "scanning",
    assigned_event_id: "EVT-005",
    base: [52.2548, 21.0478],
    r: 0.0014,
  },
];

/** Heron loses its link 10 s in and freezes at its last known position. */
const HERON_DROP_AT = 10;

function orbit(d, i, t) {
  const a = t / (8 + i * 3) + i;
  return [d.base[0] + Math.sin(a) * d.r, d.base[1] + Math.cos(a) * d.r * 1.6];
}

const stages = ["BEGIN", "DEPLOY", "ANALYZE", "BRIEF"];
let tieBreaker = null;
let tieCounter = 0;
let lastTieAt = 0;

function simTime() {
  return (Date.now() - started) / 1000;
}

function state() {
  const t = simTime();
  if (!tieBreaker && t - lastTieAt > 20) {
    tieCounter += 1;
    tieBreaker = {
      id: `TB-${String(tieCounter).padStart(3, "0")}`,
      prompt:
        "EVT-002: drone and citizen reports disagree. Which source should the brief trust?",
      options: [
        "Trust drone thermal",
        "Trust citizen report",
        "Send D-03 to re-scan",
      ],
    };
  }
  return {
    events: [...events, ...(t >= 12 ? [LATE_EVENT] : [])].map((e, i) => ({
      ...e,
      scan_progress: Math.min(100, (t * (2 + i)) % 130),
      freshness_pct:
        FIXED_FRESHNESS[e.id] ?? Math.max(0, 100 - ((t * (1 + i * 0.5)) % 100)),
    })),
    drones: drones.map((d, i) => {
      const offline = d.id === "D-04" && t >= HERON_DROP_AT;
      const now = offline ? HERON_DROP_AT : t;
      // 30 trail points, one per second of sim time, oldest first.
      const trail = [];
      for (let k = 30; k >= 1; k--) {
        const tk = now - k;
        if (tk < 0) continue;
        // Swift flew through a 10 s comms gap; those points were replayed after reconnecting.
        const gap = d.id === "D-03" && now - tk > 10 && now - tk <= 20;
        const age = now - tk;
        const note =
          d.id === "D-03" && age > 19 && age <= 20
            ? "Link lost — recording onboard"
            : d.id === "D-03" && age > 10 && age <= 11
              ? "Link restored — trail replayed"
              : k === 30
                ? "Patrol leg start"
                : undefined;
        trail.push({
          coords: orbit(d, i, tk),
          t: Math.round(tk * 10) / 10,
          offline: gap || undefined,
          note,
        });
      }
      const found =
        d.id === "D-01"
          ? ["EVT-001", "EVT-003", ...(t >= 25 ? ["EVT-005"] : [])]
          : d.id === "D-02"
            ? ["EVT-002", ...(t >= 12 ? ["EVT-008"] : [])]
            : d.id === "D-04"
              ? ["EVT-007"]
              : [];
      return {
        id: d.id,
        name: d.name,
        coords: orbit(d, i, now),
        status: offline ? "offline" : d.status,
        battery_pct: Math.max(5, 96 - now * (0.1 + i * 0.08)),
        signal_pct: offline ? 0 : 55 + 40 * Math.sin(t / 10 + i),
        assigned_event_id: d.assigned_event_id,
        offline_replay_trail: trail,
        found_history: found,
        scan_radius_m: d.id === "D-01" ? 45 : undefined,
      };
    }),
    ai_stream: {
      pipeline_stage: stages[Math.floor(t / 6) % 4],
      active_model: "llama3.1:8b (ollama)",
      confidence_pct: 60 + 30 * Math.sin(t / 7),
      thought_summary:
        "Cross-referencing drone thermal signatures with citizen reports on EVT-002; structural risk at EVT-001 stairwell B remains the top priority for USAR.",
      pending_tie_breaker: tieBreaker,
    },
    resources: {
      datasets: [
        {
          id: "medrescue",
          name: "medrescue",
          record_count: 12840,
          status: "ready",
        },
        {
          id: "FirstAidQA",
          name: "FirstAidQA",
          record_count: 5372,
          status: "ready",
        },
        {
          id: "insarag",
          name: "INSARAG Guidelines",
          record_count: 412,
          status: "indexing",
        },
      ],
      field_units: [
        {
          id: "USAR-1",
          name: "USAR-1",
          type: "USAR",
          status: "on_scene",
          coords: [52.2499, 21.0466],
        },
        {
          id: "MED-2",
          name: "MED-2",
          type: "MED",
          status: "en_route",
          coords: [52.2517, 21.0371],
        },
        {
          id: "FIRE-3",
          name: "FIRE-3",
          type: "FIRE",
          status: "available",
          coords: [52.2431, 21.0412],
        },
      ],
    },
    sim_time: t,
    server_time: Date.now() / 1000,
  };
}

function send(res, status, body) {
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept",
  });
  res.end(body === undefined ? "" : JSON.stringify(body));
}

http
  .createServer((req, res) => {
    if (req.method === "OPTIONS") return send(res, 204);
    if (req.method === "GET" && req.url === "/api/state")
      return send(res, 200, state());
    if (req.method === "POST" && req.url === "/api/operator/action") {
      let raw = "";
      req.on("data", (c) => (raw += c));
      req.on("end", () => {
        let body;
        try {
          body = JSON.parse(raw || "{}");
        } catch {
          return send(res, 400, { ok: false, error: "invalid JSON" });
        }
        console.log("[operator action]", body);
        if (
          body.action_type === "TIE_BREAKER" &&
          tieBreaker &&
          body.target_id === tieBreaker.id
        ) {
          // Keep the prompt visible briefly so the "SENT TO BRIDGE" state is seen.
          setTimeout(() => {
            tieBreaker = null;
            lastTieAt = simTime();
          }, 2500);
        }
        send(res, 200, { ok: true, received: body });
      });
      return;
    }
    send(res, 404, { detail: "Not Found" });
  })
  .listen(PORT, HOST, () =>
    console.log(`Mock bridge on http://${HOST}:${PORT}`),
  );
