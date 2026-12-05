// Pure helpers that turn bridge state into map overlay geometry.
// No React or Leaflet here, so they're cheap to unit test and reuse.

import type { DangerStack, DisasterEvent, Drone, LatLng } from '../types';
import type { Tone } from './icons';

/** Dangers whose coords match to this many decimals (~0.1 m) form one numbered stack. */
export const COLOCATION_DECIMALS = 6;
/** Scan footprint used when a drone doesn't report scan_radius_m. */
export const DEFAULT_SCAN_RADIUS_M = 150;
/** Most breadcrumb dots on a selected drone's trail that get a permanent time label. */
export const MAX_BREADCRUMB_LABELS = 4;

// ---- Co-located dangers ---------------------------------------------------------

export function colocationKey([lat, lng]: LatLng): string {
  return `${lat.toFixed(COLOCATION_DECIMALS)},${lng.toFixed(COLOCATION_DECIMALS)}`;
}

const byId = (a: DisasterEvent, b: DisasterEvent) => a.id.localeCompare(b.id, undefined, { numeric: true });

/**
 * Groups dangers that share exactly the same [lat, lng] into numbered stacks
 * ("2 DANGERS"). Returns singletons and stacks separately; members are sorted
 * by danger ID.
 */
export function groupColocated(events: DisasterEvent[]): { singles: DisasterEvent[]; stacks: DangerStack[] } {
  const groups = new Map<string, DisasterEvent[]>();
  for (const ev of [...events].sort(byId)) {
    const key = colocationKey(ev.coords);
    const list = groups.get(key);
    if (list) list.push(ev);
    else groups.set(key, [ev]);
  }

  const singles: DisasterEvent[] = [];
  const stacks: DangerStack[] = [];
  for (const members of groups.values()) {
    if (members.length === 1) singles.push(members[0]);
    else stacks.push({ id: members.map((e) => e.id).join('|'), coords: members[0].coords, events: members });
  }
  return { singles, stacks };
}

/** All dangers at exactly the same point as `eventId`, including itself, sorted by ID. */
export function colocatedEvents(eventId: string, events: DisasterEvent[]): DisasterEvent[] {
  const self = events.find((e) => e.id === eventId);
  if (!self) return [];
  const key = colocationKey(self.coords);
  return events.filter((e) => colocationKey(e.coords) === key).sort(byId);
}

// ---- Corroboration ----------------------------------------------------------------

export type CorroborationPhase = 'unverified' | 'scanning' | 'confirmed' | 'conflict';

/**
 * Coarse phase of a corroboration_state string, e.g. the bridge's
 * "unverified_ring" → unverified, "scanning" → scanning, "confirmed" → confirmed.
 */
export function corroborationPhase(state: string): CorroborationPhase {
  const s = state.toLowerCase();
  if (/(conflict|disput|contradict)/.test(s)) return 'conflict';
  if (/(unverif|unconfirm|not.?confirm|unknown|report|tip|rumou?r)/.test(s)) return 'unverified';
  if (/(confirm|corroborated|verified|resolved)/.test(s)) return 'confirmed';
  if (/(scan|analy|verifying|corroborating|progress|partial|pending|single|likely|probable)/.test(s)) return 'scanning';
  return 'unverified';
}

// ---- Freshness ------------------------------------------------------------------

export const STALE_BELOW_PCT = 15;

export function freshnessTone(pct: number): Tone {
  if (pct < STALE_BELOW_PCT) return 'gray';
  if (pct < 40) return 'red';
  if (pct < 70) return 'amber';
  return 'green';
}

export function isStale(pct: number): boolean {
  return pct < STALE_BELOW_PCT;
}

// ---- Swarm --------------------------------------------------------------------

/** eventId → drone IDs that found it (found_history ∪ discovered_by). */
export function swarmIndex(events: DisasterEvent[], drones: Drone[]): Map<string, string[]> {
  const droneIds = new Set(drones.map((d) => d.id));
  const index = new Map<string, Set<string>>();
  const add = (eventId: string, droneId: string) => {
    let set = index.get(eventId);
    if (!set) index.set(eventId, (set = new Set()));
    set.add(droneId);
  };
  for (const d of drones) for (const id of d.found_history) add(id, d.id);
  // discovered_by can name a non-drone source (e.g. "RADIO_DISPATCH"): count drones only.
  for (const e of events) for (const id of e.discovered_by) if (droneIds.has(id)) add(e.id, id);
  const out = new Map<string, string[]>();
  for (const [k, v] of index) out.set(k, [...v].sort());
  return out;
}

export function isDroneOffline(drone: Drone): boolean {
  return /(offline|lost|no.?link|disconnect|comms)/i.test(drone.status);
}

/** Active = flying with a link (anything not offline). Gets a scan-radius circle. */
export function isDroneActive(drone: Drone): boolean {
  return !isDroneOffline(drone);
}

/** Who to credit for a new event: discovered_by, else the drone assigned to it, else found_history. */
export function discoveryCredit(event: DisasterEvent, drones: Drone[]): string[] {
  if (event.discovered_by.length > 0) return event.discovered_by;
  const assigned = drones.filter((d) => d.assigned_event_id === event.id).map((d) => d.id);
  if (assigned.length > 0) return assigned;
  return drones.filter((d) => d.found_history.includes(event.id)).map((d) => d.id);
}

export function hasReplayTrail(drone: Drone): boolean {
  return drone.offline_replay_trail.length > 0;
}

/** Indices of trail points that get a permanent time label: first, last and evenly spaced ones. */
export function breadcrumbLabelIndices(count: number, max = MAX_BREADCRUMB_LABELS): Set<number> {
  if (count <= max) return new Set(Array.from({ length: count }, (_, i) => i));
  const step = (count - 1) / (max - 1);
  return new Set(Array.from({ length: max }, (_, i) => Math.round(i * step)));
}

/** Values at or above this are Unix seconds (wall-clock sim time), below it seconds since start. */
const UNIX_SECONDS_FROM = 1e9;

/** "18:17:42" (UTC) for ISO / Unix sim times, else "T+44s" for seconds since start. */
export function formatSimSeconds(t: number | undefined, label?: string | null): string | null {
  const fromLabel = label ? Date.parse(label) / 1000 : NaN;
  const value = Number.isFinite(fromLabel) ? fromLabel : t;
  if (value === undefined) return null;
  if (value >= UNIX_SECONDS_FROM) return new Date(value * 1000).toISOString().slice(11, 19);
  return `T+${Math.max(0, Math.round(value))}s`;
}

/** "5 Dec 18:17:42 UTC" for an ISO string; the raw text if it does not parse. */
export function formatTimestamp(iso: string | null): string | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return iso;
  const d = new Date(ms);
  const month = d.toLocaleString('en-GB', { month: 'short', timeZone: 'UTC' });
  return `${d.getUTCDate()} ${month} ${d.toISOString().slice(11, 19)} UTC`;
}
