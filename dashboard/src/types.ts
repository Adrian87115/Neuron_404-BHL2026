// Shapes returned by the local FastAPI bridge (GET /api/state).
// Fields the bridge may evolve are typed loosely and normalized in api.ts,
// so components can rely on arrays/objects always being present.

export type LatLng = [lat: number, lng: number];

/** Annotation box as `[x, y, width, height]`, each a 0–1 fraction of the photo. */
export type AnnotationBox = [x: number, y: number, width: number, height: number];

export interface Annotation {
  box: AnnotationBox;
  label?: string;
  confidence?: number;
  [extra: string]: unknown;
}

export interface EventStep {
  id?: string;
  text: string;
  done: boolean;
  [extra: string]: unknown;
}

export interface Citation {
  id?: string;
  label: string;
  source?: string;
  [extra: string]: unknown;
}

export interface DisasterEvent {
  id: string;
  title: string;
  coords: LatLng;
  floor_level: number | string | null;
  discipline_tags: string[];
  corroboration_state: string;
  /** 0–100 */
  scan_progress: number;
  /** 0–100 */
  freshness_pct: number;
  hazard_type: string;
  photo_url: string | null;
  annotations: Annotation[];
  conflict_flag: boolean | string | null;
  steps: EventStep[];
  citations: Citation[];
  /**
   * Optional: who found this event. The bridge sends one string (a drone ID such as
   * "D-02", or a source such as "RADIO_DISPATCH"); arrays are accepted too. Defaults to [].
   */
  discovered_by: string[];
}

export interface TrailPoint {
  coords: LatLng;
  /** Optional sim time (s) the point was recorded. */
  t?: number;
  /** Optional: recorded while the drone had no link to the bridge (replayed later). */
  offline?: boolean;
  /** Optional link quality at this point, 0–100. */
  signal_pct?: number;
  /** Optional free-text note from the drone (e.g. "Link lost, recording onboard"). */
  note?: string;
}

export interface Drone {
  id: string;
  name: string;
  coords: LatLng;
  status: string;
  /** 0–100 */
  battery_pct: number;
  /** 0–100 */
  signal_pct: number;
  assigned_event_id: string | null;
  offline_replay_trail: TrailPoint[];
  /** Event IDs this drone has found. */
  found_history: string[];
  /** Optional sensor footprint radius in metres; null = use the map default. */
  scan_radius_m: number | null;
}

export type PipelineStage = 'BEGIN' | 'DEPLOY' | 'ANALYZE' | 'BRIEF';
export const PIPELINE_STAGES: readonly PipelineStage[] = ['BEGIN', 'DEPLOY', 'ANALYZE', 'BRIEF'];

export interface TieBreaker {
  id: string;
  prompt: string;
  options: string[];
  [extra: string]: unknown;
}

export interface AiStream {
  pipeline_stage: PipelineStage;
  active_model: string;
  /** 0–100 */
  confidence_pct: number;
  thought_summary: string;
  pending_tie_breaker: TieBreaker | null;
}

export interface Dataset {
  id: string;
  name: string;
  record_count: number | null;
  status: string;
  [extra: string]: unknown;
}

export interface FieldUnit {
  id: string;
  name: string;
  /** e.g. USAR, MED, FIRE */
  unit_type: string;
  status: string;
  coords: LatLng | null;
  [extra: string]: unknown;
}

export interface Resources {
  datasets: Dataset[];
  field_units: FieldUnit[];
}

export interface BridgeState {
  events: DisasterEvent[];
  drones: Drone[];
  ai_stream: AiStream;
  resources: Resources;
  sim_time: number;
  server_time: number;
}

export interface OperatorActionRequest {
  action_type: string;
  target_id: string | null;
  payload: Record<string, unknown>;
}

/** Map role lens selected in the top bar. */
export type Lens = 'all' | 'medics' | 'engineers' | 'drones' | 'resources';

/** What the left drawer is showing. */
export type Selection =
  | { kind: 'event'; id: string }
  | { kind: 'drone'; id: string }
  | { kind: 'resources' };

// ---- Derived, map-side overlay types (computed in src/map/overlays.ts) ----

/** Events at exactly the same [lat, lng] (e.g. different floors of one building). */
export interface FloorStack {
  /** Stable key: sorted member event IDs. */
  id: string;
  coords: LatLng;
  /** Highest floor first. */
  events: DisasterEvent[];
}

/** A new event ID since the previous poll, shown as a radar ping for a few seconds. */
export interface DiscoveryPulse {
  eventId: string;
  coords: LatLng;
  /** Who found it: discovered_by, else the drone assigned to it / that lists it in found_history. */
  droneIds: string[];
  /** Date.now() when the discovery was first seen. */
  at: number;
}

/** Overlay layers the operator can toggle. */
export interface MapLayers {
  trails: boolean;
  swarmLinks: boolean;
  scanRadius: boolean;
  floorStacks: boolean;
}
