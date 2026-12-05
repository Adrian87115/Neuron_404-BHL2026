#!/usr/bin/env node
// Minimal stand-in for the FastAPI bridge, for UI development without Unity/Ollama.
//   npm run mock:bridge            (listens on http://127.0.0.1:8000)
//   PORT=8001 npm run mock:bridge
// Serves GET /api/state in the shape the real bridge produces from the agent's
// unified mission payload, and GET /photos/* from ../bridge/photos (run
// `python seed_mock.py` in bridge/ once to create the placeholder JPEGs).

import http from "node:http";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const PORT = Number(process.env.PORT ?? 8000);
const HOST = "127.0.0.1";
const PHOTOS_DIR = path.resolve(
  process.env.PHOTOS_DIR ??
    path.join(path.dirname(fileURLToPath(import.meta.url)), "../../bridge/photos"),
);
const started = Date.now();
const SIM_START = Date.parse("2026-12-05T18:20:00Z") / 1000;

const FACADE = [52.2338, 21.0112];

const dangers = [
  {
    id: "DG_001",
    title: "Smoke detected near building roof",
    coords: [52.2319, 21.0067],
    danger_type: "fire",
    confidence_pct: 82,
    photos: ["photos/DG_001_1.jpg", "photos/DG_001_2.jpg"],
    photo_count: 2,
    detected_at: "2026-12-05T18:17:42Z",
    discovered_by: ["D_01", "D_02"],
    instructions: [
      "Establish 50m upwind perimeter around roof smoke plume.",
      "Check adjacent stairwell for trapped occupants before ventilation.",
    ],
    citations: [
      { ref_id: "#1", dataset: "medrescue", section: "MOCK - Smoke & Thermal Hazard §3.1" },
      { ref_id: "#2", dataset: "FirstAidQA", section: "MOCK - Inhalation Triage §1.4" },
    ],
  },
  // Same coordinates as DG_003 → "2 DANGERS" stack.
  {
    id: "DG_002",
    title: "Partial facade collapse, debris across the pavement",
    coords: FACADE,
    danger_type: "collapse",
    confidence_pct: 88,
    photos: ["photos/DG_002_1.jpg"],
    photo_count: 1,
    detected_at: "2026-12-05T18:17:30Z",
    discovered_by: ["D_02"],
    instructions: ["Keep bystanders 30m clear of the damaged facade."],
    citations: [{ ref_id: "#1", dataset: "medrescue", section: "MOCK - Structural Collapse §2.2" }],
  },
  {
    id: "DG_003",
    title: "Person trapped under facade debris, responsive",
    coords: FACADE,
    danger_type: "medical",
    confidence_pct: 64,
    photos: ["photos/DG_003_1.jpg"],
    photo_count: 2, // one capture still uploading
    detected_at: "2026-12-05T18:18:00Z",
    discovered_by: ["D_02"],
    instructions: ["Talk to the casualty and keep them still.", "Prepare for crush-injury care on release."],
    citations: [{ ref_id: "#1", dataset: "medrescue", section: "MOCK - Crush Injuries §4.3" }],
  },
  {
    id: "DG_004",
    title: "Gas leak suspected at street utility valve",
    coords: [52.2296, 21.0031],
    danger_type: "hazmat",
    danger_type_inferred: true,
    confidence_pct: 41,
    photos: ["photos/DG_004_1.jpg"],
    photo_count: 1,
    detected_at: "2026-12-05T18:18:30Z",
    discovered_by: ["D_03"],
    instructions: ["Evacuate 100m around the valve and remove ignition sources."],
    citations: [],
  },
];

/** Appears after 12 s, found by D_03 (drives the "NEW · D_03" discovery ping). */
const LATE_DANGER = {
  id: "DG_005",
  title: "Injured cyclist lying near tram stop",
  coords: [52.2283, 21.0098],
  danger_type: "medical",
  danger_type_inferred: true,
  confidence_pct: 45,
  photos: ["photos/DG_005_1.jpg"],
  photo_count: 1,
  discovered_by: ["D_03"],
  instructions: ["Check airway and breathing; do not move the neck."],
  citations: [{ ref_id: "#1", dataset: "FirstAidQA", section: "MOCK - Road Trauma §1.2" }],
};

/** Fixed freshness for some dangers (others drift so the rings visibly drain). */
const FIXED_FRESHNESS = { DG_002: 8, DG_003: 92 };

const drones = [
  { id: "D_01", name: "Hugo-1", status: "PATROLLING", assigned: "DG_001", base: [52.2305, 21.009], r: 0.0012 },
  { id: "D_02", name: "Hugo-2", status: "SCANNING", assigned: "DG_003", base: [52.2335, 21.0105], r: 0.0008 },
  { id: "D_03", name: "Hugo-3", status: "PATROLLING", assigned: null, base: [52.2285, 21.006], r: 0.0015 },
];

/** Hugo-3 loses its link 10 s in and freezes at its last known position. */
const DROP_AT = 10;

function orbit(d, i, t) {
  const a = t / (8 + i * 3) + i;
  return [d.base[0] + Math.sin(a) * d.r, d.base[1] + Math.cos(a) * d.r * 1.6];
}

const iso = (seconds) => new Date(seconds * 1000).toISOString().replace(".000Z", "Z");

const STEPS = [
  "Ingested 2 frames from D_01 and D_02 at 52.2319, 21.0067",
  "Confidence 0.82 exceeds threshold — promoted DG_001 to confirmed",
  "Queried medrescue & FirstAidQA for extraction checklist",
  "Cross-checking D_02 capture of DG_003 against DG_002 debris field",
  "Waiting for D_03 to reconnect",
];

function state() {
  const t = (Date.now() - started) / 1000;
  const now = SIM_START + t;
  const events = [...dangers, ...(t >= 12 ? [{ ...LATE_DANGER, detected_at: iso(SIM_START + 12) }] : [])];
  const stepCount = 1 + (Math.floor(t / 5) % STEPS.length);
  const thinking = {
    active_model: "qwen2.5:7b",
    current_step: STEPS[stepCount - 1],
    confidence: 0.6 + 0.3 * Math.sin(t / 7),
    confidence_pct: 100 * (0.6 + 0.3 * Math.sin(t / 7)),
    thought_summary:
      "Two drones corroborated roof smoke at DG_001; a trapped person at the facade collapse (DG_003) is the next priority.",
    thought_steps: STEPS.slice(0, stepCount),
  };
  return {
    events: events.map((e, i) => ({
      ...e,
      freshness_pct: FIXED_FRESHNESS[e.id] ?? Math.max(0, 100 - ((t * (1 + i * 0.5)) % 100)),
    })),
    drones: drones.map((d, i) => {
      const offline = d.id === "D_03" && t >= DROP_AT;
      const at = offline ? DROP_AT : t;
      // One trail point per second of sim time for the last 20 s, oldest first.
      const trail = [];
      for (let k = 20; k >= 1; k--) {
        const tk = at - k;
        if (tk < 0) continue;
        const gap = d.id === "D_01" && k > 5 && k <= 12;
        const note = d.id === "D_01" && k === 12 ? "Signal lost" : d.id === "D_01" && k === 5 ? "Signal restored, uploading" : undefined;
        const [lat, lon] = orbit(d, i, tk);
        trail.push({ time: iso(SIM_START + tk), t: SIM_START + tk, coords: [lat, lon], offline: gap || undefined, note });
      }
      return {
        id: d.id,
        name: d.name,
        coords: orbit(d, i, at),
        status: offline ? "OFFLINE" : d.status,
        battery_pct: Math.max(5, 96 - at * (0.1 + i * 0.08)),
        signal_pct: offline ? 0 : 55 + 40 * Math.sin(t / 10 + i),
        assigned_danger_id: d.assigned,
        offline_replay_trail: trail,
      };
    }),
    ai_stream: thinking,
    ai_thinking: thinking,
    resources: {
      datasets: [
        { name: "medrescue", records: 1420, status: "INDEXED_OFFLINE" },
        { name: "FirstAidQA", records: 890, status: "INDEXED_OFFLINE" },
      ],
      field_units: [
        { id: "FIRE-1", name: "FIRE-1", type: "FIRE", role: "fire", status: "AVAILABLE", coords: [52.228, 21.015] },
        { id: "MED-1", name: "MED-1", type: "MEDICAL", role: "medical", status: "AVAILABLE", coords: [52.2345, 21.016] },
        { id: "USAR-1", name: "USAR-1", type: "RESCUE", role: "rescue", status: "DEPLOYED", coords: [52.2341, 21.0119] },
      ],
    },
    sim_time: now,
    sim_time_iso: iso(Math.floor(now)),
    photos_url: "/photos",
    server_time: Date.now() / 1000,
  };
}

function send(res, status, body) {
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept",
  });
  res.end(body === undefined ? "" : JSON.stringify(body));
}

async function sendPhoto(res, urlPath) {
  const name = decodeURIComponent(urlPath.slice("/photos/".length));
  const file = path.resolve(PHOTOS_DIR, name);
  if (!file.startsWith(PHOTOS_DIR + path.sep)) return send(res, 404, { detail: "Not Found" });
  try {
    const data = await readFile(file);
    res.writeHead(200, { "Content-Type": "image/jpeg", "Access-Control-Allow-Origin": "*" });
    res.end(data);
  } catch {
    send(res, 404, { detail: `No photo ${name} in ${PHOTOS_DIR}` });
  }
}

http
  .createServer((req, res) => {
    const urlPath = (req.url ?? "/").split("?")[0];
    if (req.method === "OPTIONS") return send(res, 204);
    if (req.method === "GET" && urlPath === "/api/state") return send(res, 200, state());
    if (req.method === "GET" && urlPath.startsWith("/photos/")) return void sendPhoto(res, urlPath);
    send(res, 404, { detail: "Not Found" });
  })
  .listen(PORT, HOST, () => console.log(`Mock bridge on http://${HOST}:${PORT} (photos from ${PHOTOS_DIR})`));
