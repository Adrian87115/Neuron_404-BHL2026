import type {
  AiStream,
  Annotation,
  AnnotationBox,
  BridgeState,
  Citation,
  Dataset,
  DisasterEvent,
  Drone,
  EventStep,
  FieldUnit,
  LatLng,
  PipelineStage,
  TieBreaker,
  TrailPoint,
} from './types';
import { PIPELINE_STAGES } from './types';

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

/** POST /api/operator/action */
export async function postOperatorAction(
  action_type: string,
  target_id: string | null,
  payload: Record<string, unknown> = {},
): Promise<unknown> {
  return request<unknown>('/api/operator/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action_type, target_id, payload }),
  });
}

// ---------------------------------------------------------------------------
// Normalization: tolerate missing / differently-shaped fields from the bridge.
// ---------------------------------------------------------------------------

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown, fallback = ''): string =>
  typeof v === 'string' ? v : typeof v === 'number' ? String(v) : fallback;
const num = (v: unknown, fallback = 0): number => {
  const n = typeof v === 'number' ? v : typeof v === 'string' ? Number(v) : NaN;
  return Number.isFinite(n) ? n : fallback;
};
const pct = (v: unknown): number => Math.min(100, Math.max(0, num(v)));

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

function annotation(v: unknown): Annotation | null {
  const boxRaw = Array.isArray(v) ? v : isObj(v) ? (v.box ?? v.bbox) : null;
  if (!Array.isArray(boxRaw) || boxRaw.length < 4) return null;
  const box = boxRaw.slice(0, 4).map((n) => num(n)) as AnnotationBox;
  if (!isObj(v)) return { box };
  return { ...v, box, label: str(v.label) || undefined, confidence: v.confidence as number | undefined };
}

function step(v: unknown, i: number): EventStep {
  if (typeof v === 'string') return { id: String(i), text: v, done: false };
  if (isObj(v)) {
    const status = str(v.status).toLowerCase();
    return {
      ...v,
      id: str(v.id, String(i)),
      text: str(v.text ?? v.label ?? v.title ?? v.description, `Step ${i + 1}`),
      done: v.done === true || v.completed === true || status === 'done' || status === 'complete',
    };
  }
  return { id: String(i), text: str(v, `Step ${i + 1}`), done: false };
}

function citation(v: unknown, i: number): Citation {
  if (typeof v === 'string') return { id: String(i), label: v };
  if (isObj(v)) {
    return {
      ...v,
      id: str(v.id, String(i)),
      label: str(v.label ?? v.title ?? v.name ?? v.source ?? v.id, `Ref ${i + 1}`),
      source: str(v.source) || undefined,
    };
  }
  return { id: String(i), label: str(v, `Ref ${i + 1}`) };
}

function event(v: unknown): DisasterEvent | null {
  if (!isObj(v)) return null;
  const coords = latLng(v.coords);
  const id = str(v.id);
  if (!coords || !id) return null;
  const floor = v.floor_level;
  return {
    id,
    title: str(v.title, id),
    coords,
    floor_level: typeof floor === 'number' || typeof floor === 'string' ? floor : null,
    discipline_tags: arr(v.discipline_tags).map((t) => str(t)).filter(Boolean),
    corroboration_state: str(v.corroboration_state, 'unknown'),
    scan_progress: pct(v.scan_progress),
    freshness_pct: pct(v.freshness_pct),
    hazard_type: str(v.hazard_type, 'unknown'),
    photo_url: str(v.photo_url) || null,
    annotations: arr(v.annotations).map(annotation).filter((a): a is Annotation => a !== null),
    conflict_flag:
      typeof v.conflict_flag === 'boolean' || typeof v.conflict_flag === 'string' ? v.conflict_flag : null,
    steps: arr(v.steps).map(step),
    citations: arr(v.citations).map(citation),
    discovered_by: (typeof v.discovered_by === 'string' ? [v.discovered_by] : arr(v.discovered_by))
      .map((d) => (isObj(d) ? str(d.drone_id ?? d.id) : str(d)).trim())
      .filter(Boolean),
  };
}

const optNum = (v: unknown): number | undefined => {
  const n = num(v, NaN);
  return Number.isFinite(n) ? n : undefined;
};

/** Accepts `[lat, lng]`, `[lat, lng, t]`, `{lat, lng, ...}` or `{coords, t, offline, signal_pct}`. */
function trailPoint(v: unknown): TrailPoint | null {
  if (Array.isArray(v)) {
    const coords = latLng(v);
    return coords ? { coords, t: optNum(v[2]) } : null;
  }
  if (!isObj(v)) return null;
  const coords = latLng(v.coords) ?? latLng(v);
  if (!coords) return null;
  const signal = optNum(v.signal_pct);
  const note = str(v.note).trim() || undefined;
  // The bridge marks onboard recording only in the note text, e.g. "Offline, recording onboard".
  const noteSaysOffline = note !== undefined && /(offline|link lost|onboard)/i.test(note) && !/restored/i.test(note);
  return {
    coords,
    t: optNum(v.t ?? v.sim_time ?? v.time),
    offline:
      v.offline === true || v.link === 'offline' || v.status === 'offline' || noteSaysOffline ? true : undefined,
    signal_pct: signal === undefined ? undefined : Math.min(100, Math.max(0, signal)),
    note,
  };
}

function trail(v: unknown): TrailPoint[] {
  const points = arr(v).map(trailPoint).filter((p): p is TrailPoint => p !== null);
  // Oldest first when timestamps are present; otherwise keep bridge order.
  if (points.length > 1 && points.every((p) => p.t !== undefined)) {
    points.sort((a, b) => (a.t as number) - (b.t as number));
  }
  return points;
}

function drone(v: unknown): Drone | null {
  if (!isObj(v)) return null;
  const coords = latLng(v.coords);
  const id = str(v.id);
  if (!coords || !id) return null;
  return {
    id,
    name: str(v.name, id),
    coords,
    status: str(v.status, 'unknown'),
    battery_pct: pct(v.battery_pct),
    signal_pct: pct(v.signal_pct),
    assigned_event_id: str(v.assigned_event_id) || null,
    offline_replay_trail: trail(v.offline_replay_trail),
    found_history: arr(v.found_history)
      .map((h) => (isObj(h) ? str(h.event_id ?? h.id) : str(h)))
      .filter(Boolean),
    scan_radius_m: (() => {
      const r = optNum(v.scan_radius_m);
      return r !== undefined && r > 0 ? r : null;
    })(),
  };
}

function tieBreaker(v: unknown): TieBreaker | null {
  if (!isObj(v)) return null;
  return {
    ...v,
    id: str(v.id, 'tie-breaker'),
    prompt: str(v.prompt, 'Operator decision required'),
    options: arr(v.options).map((o) => str(o)).filter(Boolean),
  };
}

function aiStream(v: unknown): AiStream {
  const o = isObj(v) ? v : {};
  const stage = str(o.pipeline_stage).toUpperCase() as PipelineStage;
  return {
    pipeline_stage: PIPELINE_STAGES.includes(stage) ? stage : 'BEGIN',
    active_model: str(o.active_model, '—'),
    confidence_pct: pct(o.confidence_pct),
    thought_summary: str(o.thought_summary),
    pending_tie_breaker: tieBreaker(o.pending_tie_breaker),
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
  const id = str(o.id, `unit-${i}`);
  return {
    ...o,
    id,
    name: str(o.name ?? o.callsign, id),
    unit_type: str(o.unit_type ?? o.type ?? o.kind, id.split(/[-_ ]/)[0] ?? '').toUpperCase(),
    status: str(o.status, 'unknown'),
    coords: latLng(o.coords),
  };
}

export function normalizeState(raw: unknown): BridgeState {
  const o = isObj(raw) ? raw : {};
  const res = isObj(o.resources) ? o.resources : {};
  return {
    events: arr(o.events).map(event).filter((e): e is DisasterEvent => e !== null),
    drones: arr(o.drones).map(drone).filter((d): d is Drone => d !== null),
    ai_stream: aiStream(o.ai_stream),
    resources: {
      datasets: arr(res.datasets).map(dataset),
      field_units: arr(res.field_units).map(fieldUnit),
    },
    sim_time: num(o.sim_time),
    server_time: num(o.server_time),
  };
}
