import type {
  AiThinking,
  BridgeState,
  Citation,
  Dataset,
  DisasterEvent,
  Drone,
  DroneTarget,
  PatrolArea,
  FieldUnit,
  LatLng,
  TrailPoint,
} from './types';
import { canonicalDangerType } from './danger';

const DEFAULT_API_URL = 'http://127.0.0.1:8000';

/** Base URL of the bridge, configurable with VITE_API_URL. */
export const API_BASE_URL: string = (
  (import.meta.env.VITE_API_URL as string | undefined)?.trim() || DEFAULT_API_URL
).replace(/\/+$/, '');

export const POLL_INTERVAL_MS = 1000;
const REQUEST_TIMEOUT_MS = 2500;

export class BridgeError extends Error {
  readonly status?: number;
  constructor(message: string, status?: number) {
    super(message);
    this.name = 'BridgeError';
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}, signal?: AbortSignal): Promise<T> {
  const timeout = AbortSignal.timeout(REQUEST_TIMEOUT_MS);
  const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      signal: combined,
      cache: 'no-store',
      headers: { Accept: 'application/json', ...(init.headers ?? {}) },
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new BridgeError(err instanceof Error ? err.message : 'Network error');
  }
  if (!res.ok) throw new BridgeError(`Bridge responded ${res.status}`, res.status);
  const text = await res.text();
  return (text ? JSON.parse(text) : null) as T;
}

/** GET /api/state, normalized so every array/object the UI reads is present. */
export async function fetchState(signal?: AbortSignal): Promise<BridgeState> {
  const raw = await request<unknown>('/api/state', {}, signal);
  return normalizeState(raw);
}

// Dangers are read-only here (operator approvals happen in JetBrains Air). The dashboard only steers drones:
// waypoints and patrol areas go to the bridge as operator actions, which the agent polls and applies.

export type OperatorActionType = 'SET_WAYPOINT' | 'CLEAR_WAYPOINT' | 'SET_PATROL_AREA' | 'CLEAR_PATROL_AREA';

/** POST /api/operator/action. `droneIds` become the comma-separated target_id. */
export async function sendOperatorAction(
  actionType: OperatorActionType,
  droneIds: string[],
  payload: Record<string, unknown> = {},
): Promise<void> {
  await request<unknown>('/api/operator/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action_type: actionType, target_id: droneIds.join(','), payload }),
  });
}

/** [[south, west], [north, east]] in any corner order → the agent's box payload. */
export function boxPayload(bounds: [LatLng, LatLng]): Record<string, number> {
  const [[a, b], [c, d]] = bounds;
  return { lat_min: Math.min(a, c), lat_max: Math.max(a, c), lon_min: Math.min(b, d), lon_max: Math.max(b, d) };
}

/** A danger counts as confirmed at or above this confidence (matches the agent's threshold). */
export const CONFIRM_THRESHOLD_PCT = 75;

/**
 * Turn a photo reference from the bridge into a URL the browser can load.
 * "photos/DG_001_1.jpg", "DG_001_1.jpg" and "/photos/DG_001_1.jpg" all resolve to
 * `${API_BASE_URL}/photos/DG_001_1.jpg`; http(s) and data: URLs pass through.
 */
export function resolvePhotoUrl(path: string): string | null {
  const p = path.trim().replace(/\\/g, '/');
  if (!p) return null;
  if (/^(https?:|data:|blob:)/i.test(p)) return p;
  if (/^[a-z][a-z0-9+.-]*:/i.test(p)) return null; // other schemes or drive letters: not loadable
  let rel = p.replace(/^(\.\/)+/, '').replace(/^\/+/, '');
  if (!rel.startsWith('photos/')) rel = `photos/${rel}`;
  return `${API_BASE_URL}/${rel.split('/').map(encodeURIComponent).join('/')}`;
}

// ---------------------------------------------------------------------------
// Normalization: tolerate missing / differently-shaped fields from the bridge.
// Both the bridge's normalized names (id, coords, ...) and the raw mission
// contract names (danger_id, coordinates, ...) are accepted.
// ---------------------------------------------------------------------------

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown, fallback = ''): string =>
  typeof v === 'string' ? v : typeof v === 'number' ? String(v) : fallback;
const num = (v: unknown, fallback = 0): number => {
  const n = typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : NaN;
  return Number.isFinite(n) ? n : fallback;
};
const clampPct = (n: number): number => Math.min(100, Math.max(0, n));
const pct = (v: unknown, fallback = 0): number => clampPct(num(v, fallback));
const strings = (v: unknown): string[] =>
  (typeof v === 'string' ? [v] : arr(v)).map((s) => str(s).trim()).filter(Boolean);

const optNum = (v: unknown): number | undefined => {
  const n = num(v, NaN);
  return Number.isFinite(n) ? n : undefined;
};

/** Seconds from a number, a numeric string, or an ISO-8601 string. */
function seconds(v: unknown): number | undefined {
  const n = optNum(v);
  if (n !== undefined) return n;
  if (typeof v !== 'string' || !v.trim()) return undefined;
  const ms = Date.parse(v);
  return Number.isFinite(ms) ? ms / 1000 : undefined;
}

/** 0.0–1.0 → 0–100; values above 1 are taken as already being a percentage. */
function confidencePct(v: unknown): number | undefined {
  const n = optNum(v);
  if (n === undefined) return undefined;
  return clampPct(n <= 1 ? n * 100 : n);
}

function latLng(v: unknown): LatLng | null {
  if (Array.isArray(v) && v.length >= 2) {
    const lat = num(v[0], NaN);
    const lng = num(v[1], NaN);
    if (Number.isFinite(lat) && Number.isFinite(lng)) return [lat, lng];
  }
  if (isObj(v)) {
    const lat = num(v.lat, NaN);
    const lng = num(v.lng ?? v.lon, NaN);
    if (Number.isFinite(lat) && Number.isFinite(lng)) return [lat, lng];
  }
  return null;
}

function citation(v: unknown, i: number): Citation | null {
  if (typeof v === 'string') return v.trim() ? { ref_id: `#${i + 1}`, dataset: null, section: v } : null;
  if (!isObj(v)) return null;
  return {
    ...v,
    ref_id: str(v.ref_id ?? v.id, `#${i + 1}`),
    dataset: str(v.dataset ?? v.source) || null,
    section: str(v.section ?? v.label ?? v.title, ''),
  };
}

function event(v: unknown): DisasterEvent | null {
  if (!isObj(v)) return null;
  const coords = latLng(v.coords ?? v.coordinates);
  const id = str(v.id ?? v.danger_id);
  if (!coords || !id) return null;
  const title = str(v.title ?? v.description, id);
  const confidence = optNum(v.confidence_pct) ?? confidencePct(v.confidence);
  const confidence_pct = confidence === undefined ? 0 : clampPct(confidence);
  const photos = [...strings(v.photos), ...strings(v.photo_url)]
    .map(resolvePhotoUrl)
    .filter((u): u is string => u !== null);
  const givenState = str(v.corroboration_state ?? v.status);
  const derivedState =
    confidence === undefined ? 'unverified' : confidence_pct >= CONFIRM_THRESHOLD_PCT ? 'confirmed' : 'scanning';
  return {
    id,
    title,
    coords,
    danger_type: canonicalDangerType(str(v.danger_type ?? v.hazard_type), title),
    danger_type_inferred: v.danger_type_inferred === true,
    confidence_pct,
    corroboration_state: givenState || derivedState,
    scan_progress: v.scan_progress === undefined ? confidence_pct : pct(v.scan_progress),
    // A danger without freshness is treated as fresh, not stale.
    freshness_pct: pct(v.freshness_pct, 100),
    photos,
    photo_count: Math.max(photos.length, Math.round(num(v.photo_count, photos.length))),
    detected_at: str(v.detected_at) || null,
    discovered_by: strings(v.discovered_by ?? v.drone_ids),
    instructions: [...strings(v.instructions), ...arr(v.steps).map((s) => (isObj(s) ? str(s.text) : str(s)))].filter(
      Boolean,
    ),
    citations: arr(v.citations)
      .map(citation)
      .filter((c): c is Citation => c !== null),
    conflict_flag:
      typeof v.conflict_flag === 'boolean' || typeof v.conflict_flag === 'string' ? v.conflict_flag : null,
  };
}

/** Accepts `[lat, lng]`, `[lat, lng, t]`, `{lat, lon, time, note}` or `{coords, t, offline, signal_pct}`. */
function trailPoint(v: unknown): TrailPoint | null {
  if (Array.isArray(v)) {
    const coords = latLng(v);
    return coords ? { coords, t: optNum(v[2]) } : null;
  }
  if (!isObj(v)) return null;
  const coords = latLng(v.coords ?? v.coordinates) ?? latLng(v);
  if (!coords) return null;
  const signal = optNum(v.signal_pct);
  const note = str(v.note).trim() || undefined;
  // Onboard recording is often marked only in the note, e.g. "Signal lost" or "Recording onboard".
  const noteSaysOffline =
    note !== undefined && /(offline|link lost|signal lost|onboard|no link)/i.test(note) && !/restored/i.test(note);
  const time = typeof v.time === 'string' && optNum(v.time) === undefined ? v.time : undefined;
  return {
    coords,
    t: seconds(v.t ?? v.sim_time ?? v.time),
    time,
    offline:
      v.offline === true || v.link === 'offline' || v.status === 'offline' || noteSaysOffline ? true : undefined,
    signal_pct: signal === undefined ? undefined : clampPct(signal),
    note,
  };
}

function trail(v: unknown): TrailPoint[] {
  const points = arr(v).map(trailPoint).filter((p): p is TrailPoint => p !== null);
  // Oldest first when timestamps are present; otherwise keep bridge order.
  if (points.length > 1 && points.every((p) => p.t !== undefined)) {
    points.sort((a, b) => (a.t as number) - (b.t as number));
  }
  // Points between a "Signal lost" note and a "restored" note were recorded onboard.
  let offline = false;
  for (const p of points) {
    if (p.note && /(restored|reconnect)/i.test(p.note)) {
      offline = false; // the link is back at this point
      continue;
    }
    if (p.offline) offline = true;
    else if (offline) p.offline = true;
  }
  return points;
}

function drone(v: unknown): Drone | null {
  if (!isObj(v)) return null;
  const coords = latLng(v.coords ?? v.coordinates);
  const id = str(v.id ?? v.drone_id);
  if (!coords || !id) return null;
  return {
    id,
    name: str(v.name, id),
    coords,
    status: str(v.status, 'unknown'),
    battery_pct: pct(v.battery_pct),
    signal_pct: pct(v.signal_pct),
    assigned_event_id: str(v.assigned_danger_id ?? v.assigned_event_id) || null,
    offline_replay_trail: trail(v.offline_replay_trail),
    found_history: arr(v.found_history)
      .map((h) => (isObj(h) ? str(h.event_id ?? h.danger_id ?? h.id) : str(h)))
      .filter(Boolean),
    scan_radius_m: (() => {
      const r = optNum(v.scan_radius_m);
      return r !== undefined && r > 0 ? r : null;
    })(),
    target: droneTarget(v.target),
    patrol_area: patrolArea(v.patrol_area),
  };
}

function droneTarget(v: unknown): DroneTarget | null {
  if (!isObj(v)) return null;
  const coords = latLng(v.coords ?? v.coordinates ?? v);
  if (!coords) return null;
  const kind = str(v.kind);
  return { coords, kind: kind === 'inspect' || kind === 'base' || kind === 'operator' ? kind : 'waypoint' };
}

function patrolArea(v: unknown): PatrolArea | null {
  if (!isObj(v)) return null;
  const [s, n, w, e] = [optNum(v.lat_min), optNum(v.lat_max), optNum(v.lon_min), optNum(v.lon_max)];
  if (s === undefined || n === undefined || w === undefined || e === undefined) return null;
  return { label: str(v.label), bounds: [[s, w], [n, e]] };
}

function aiThinking(v: unknown): AiThinking {
  const o = isObj(v) ? v : {};
  return {
    active_model: str(o.active_model, '—'),
    current_step: str(o.current_step ?? o.pipeline_stage),
    confidence_pct: clampPct(optNum(o.confidence_pct) ?? confidencePct(o.confidence) ?? 0),
    thought_summary: str(o.thought_summary),
    thought_steps: strings(o.thought_steps),
  };
}

function dataset(v: unknown, i: number): Dataset {
  if (typeof v === 'string') return { id: v, name: v, record_count: null, status: 'unknown' };
  const o = isObj(v) ? v : {};
  const name = str(o.name ?? o.id, `dataset-${i}`);
  const count = o.record_count ?? o.records ?? o.count ?? o.rows;
  return {
    ...o,
    id: str(o.id, name),
    name,
    record_count: count === undefined || count === null ? null : num(count),
    status: str(o.status, 'unknown'),
  };
}

function fieldUnit(v: unknown, i: number): FieldUnit {
  const o = isObj(v) ? v : {};
  const id = str(o.id ?? o.unit_id, `unit-${i}`);
  return {
    ...o,
    id,
    name: str(o.name ?? o.callsign, id),
    unit_type: str(o.unit_type ?? o.type ?? o.role ?? o.kind, id.split(/[-_ ]/)[0] ?? '').toUpperCase(),
    status: str(o.status, 'unknown'),
    coords: latLng(o.coords ?? o.coordinates),
  };
}

export function normalizeState(raw: unknown): BridgeState {
  const o = isObj(raw) ? raw : {};
  const res = isObj(o.resources) ? o.resources : {};
  return {
    events: arr(o.events ?? o.dangers_found).map(event).filter((e): e is DisasterEvent => e !== null),
    drones: arr(o.drones).map(drone).filter((d): d is Drone => d !== null),
    ai_thinking: aiThinking(o.ai_thinking ?? o.ai_stream),
    resources: {
      datasets: arr(res.datasets).map(dataset),
      field_units: arr(res.field_units ?? res.units).map(fieldUnit),
    },
    sim_time: num(o.sim_time),
    sim_time_iso: str(o.sim_time_iso) || (typeof o.sim_time === 'string' ? o.sim_time : null),
    server_time: num(o.server_time),
  };
}
