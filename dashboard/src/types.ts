// Shapes returned by the local FastAPI bridge (GET /api/state).
// The bridge turns the agent's unified "mission" payload into these channels.
// Fields are normalized in api.ts, so components can rely on arrays/objects
// always being present.

import type { DangerFilter, DangerType } from './danger';

export type { DangerFilter, DangerType } from './danger';

export type LatLng = [lat: number, lng: number];

export interface Citation {
  /** e.g. "#1" */
  ref_id: string;
  /** e.g. "medrescue" */
  dataset: string | null;
  /** e.g. "Smoke & Thermal Hazard §3.1" */
  section: string;
  [extra: string]: unknown;
}

/** A danger found by the swarm (`dangers_found[]` in the mission contract). */
export interface DisasterEvent {
  /** danger_id, e.g. "DG_001" */
  id: string;
  /** The danger's description (also used as its title). */
  title: string;
  coords: LatLng;
  danger_type: DangerType;
  /** True when the bridge guessed danger_type from the description. */
  danger_type_inferred: boolean;
  /** 0–100 (the contract sends confidence as 0.0–1.0). */
  confidence_pct: number;
  /** Corroboration phase source: the bridge's state if sent, else derived from confidence. */
  corroboration_state: string;
  /** 0–100, drawn as the outer ring arc. Defaults to confidence_pct. */
  scan_progress: number;
  /** 0–100 */
  freshness_pct: number;
  /** Absolute photo URLs, already resolved against the bridge. */
  photos: string[];
  /** How many photos the drones captured (can exceed photos.length while uploading). */
  photo_count: number;
  /** Original detected_at string (ISO-8601), if any. */
  detected_at: string | null;
  /** Drone IDs that found / corroborated this danger (drone_ids). */
  discovered_by: string[];
  instructions: string[];
  citations: Citation[];
  conflict_flag: boolean | string | null;
}

export interface TrailPoint {
  coords: LatLng;
  /** Optional sim time (s) the point was recorded. */
  t?: number;
  /** Optional original time label (ISO-8601). */
  time?: string;
  /** Optional: recorded while the drone had no link to the bridge (replayed later). */
  offline?: boolean;
  /** Optional link quality at this point, 0–100. */
  signal_pct?: number;
  /** Optional free-text note from the drone (e.g. "Signal lost"). */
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
  /** assigned_danger_id */
  assigned_event_id: string | null;
  offline_replay_trail: TrailPoint[];
  /** Danger IDs this drone has found. */
  found_history: string[];
  /** Optional sensor footprint radius in metres; null = use the map default. */
  scan_radius_m: number | null;
  /** Where the drone is flying right now, if the agent reports it. */
  target: DroneTarget | null;
  /** The box the drone is told to patrol (operator / agent focus), if any. */
  patrol_area: PatrolArea | null;
}

/**
 * waypoint = patrol leg, inspect = flying over to check something, base = returning to base,
 * operator = a waypoint the operator set on this map.
 */
export interface DroneTarget {
  coords: LatLng;
  kind: 'waypoint' | 'inspect' | 'base' | 'operator';
}

/** A map tool waiting for the operator's click (waypoint) or drag (patrol area). */
export interface MapTool {
  kind: 'waypoint' | 'area';
  droneIds: string[];
}

export interface PatrolArea {
  label: string;
  /** [[south, west], [north, east]] */
  bounds: [LatLng, LatLng];
}

/** The agent's reasoning (`ai_thinking` in the mission contract). */
export interface AiThinking {
  active_model: string;
  /** Free text: whatever the agent is doing right now. */
  current_step: string;
  /** 0–100 */
  confidence_pct: number;
  thought_summary: string;
  thought_steps: string[];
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
  /** e.g. FIRE, MEDICAL, RESCUE, HAZMAT */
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
  ai_thinking: AiThinking;
  resources: Resources;
  sim_time: number;
  /** The simulation clock as the agent sent it (ISO-8601), when available. */
  sim_time_iso: string | null;
  server_time: number;
}

/** Top-bar filter: all dangers, one danger type, drones, or the resources panel. */
export type Lens = 'all' | DangerFilter | 'drones' | 'resources';

/** What the left drawer is showing. */
export type Selection =
  | { kind: 'event'; id: string }
  | { kind: 'drone'; id: string }
  | { kind: 'resources' };

// ---- Derived, map-side overlay types (computed in src/map/overlays.ts) ----

/** Dangers at exactly the same [lat, lng], shown as one numbered stack. */
export interface DangerStack {
  /** Stable key: sorted member IDs. */
  id: string;
  coords: LatLng;
  /** Sorted by danger ID. */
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
  /** Drone destinations (dashed line + target mark) and patrol areas. */
  headings: boolean;
  trails: boolean;
  swarmLinks: boolean;
  scanRadius: boolean;
  stacks: boolean;
}
