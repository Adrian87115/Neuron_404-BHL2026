// Pure helpers that turn bridge state into map overlay geometry.
// No React or Leaflet here, so they're cheap to unit test and reuse.

import type { DisasterEvent, Drone, FloorStack, LatLng } from '../types';
import type { Tone } from './icons';

/** Events whose coords match to this many decimals (~0.1 m) form one compound stack. */
export const COLOCATION_DECIMALS = 6;
/** Scan footprint used when a drone doesn't report scan_radius_m. */
export const DEFAULT_SCAN_RADIUS_M = 150;
/** Most breadcrumb dots on a selected drone's trail that get a permanent time label. */
export const MAX_BREADCRUMB_LABELS = 4;

// ---- Floors & stacks ------------------------------------------------------------

/** Sort key for a floor: roof on top, basements below ground, unknown last. */
export function floorRank(floor: DisasterEvent['floor_level']): number {
  if (floor === null) return -1000;
  if (typeof floor === 'number') return floor;
  const s = floor.trim().toLowerCase();
  if (/^-?\d+$/.test(s)) return Number(s);
  if (/^(f|l)\s*(\d+)$/.test(s)) return Number(s.replace(/\D/g, ''));
  if (/^b\s*(\d+)$/.test(s)) return -Number(s.replace(/\D/g, ''));
  if (s.startsWith('roof')) return 500;
  if (s === 'g' || s.startsWith('ground')) return 0;
  if (s.startsWith('basement')) return -1;
  return -999;
}

export function colocationKey([lat, lng]: LatLng): string {
  return `${lat.toFixed(COLOCATION_DECIMALS)},${lng.toFixed(COLOCATION_DECIMALS)}`;
}

/**
 * Groups events that share exactly the same [lat, lng] (e.g. floors of one
 * building). Returns singletons and stacks separately; stacks list the
 * highest floor first.
 */
export function groupFloorStacks(events: DisasterEvent[]): { singles: DisasterEvent[]; stacks: FloorStack[] } {
  const groups = new Map<string, DisasterEvent[]>();
  for (const ev of [...events].sort((a, b) => a.id.localeCompare(b.id))) {
    const key = colocationKey(ev.coords);
    const list = groups.get(key);
    if (list) list.push(ev);
    else groups.set(key, [ev]);
  }

  const singles: DisasterEvent[] = [];
  const stacks: FloorStack[] = [];
  for (const members of groups.values()) {
    if (members.length === 1) {
      singles.push(members[0]);
      continue;
    }
    stacks.push({
      id: members.map((e) => e.id).join('|'),
      coords: members[0].coords,
      events: sortByFloor(members),
    });
  }
  return { singles, stacks };
}

/** Highest floor first; ties keep ID order. */
export function sortByFloor(events: DisasterEvent[]): DisasterEvent[] {
  return [...events].sort((a, b) => floorRank(b.floor_level) - floorRank(a.floor_level) || a.id.localeCompare(b.id));
}

/** All events at exactly the same point as `eventId`, including itself, highest floor first. */
export function colocatedEvents(eventId: string, events: DisasterEvent[]): DisasterEvent[] {
  const self = events.find((e) => e.id === eventId);
  if (!self) return [];
  const key = colocationKey(self.coords);
  return sortByFloor(events.filter((e) => colocationKey(e.coords) === key));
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

/** "T+44s", matching the TopBar SIM TIME format. */
export function formatSimSeconds(t: number | undefined): string | null {
  return t === undefined ? null : `T+${Math.max(0, Math.round(t))}s`;
}
