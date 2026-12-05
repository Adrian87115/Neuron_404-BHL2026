// Pure helpers that turn bridge state into map overlay geometry.
// No React or Leaflet here, so they're cheap to unit test and reuse.

import type { DisasterEvent, Drone, FloorStack, LatLng, TrailPoint } from '../types';
import type { Tone } from './icons';

/** Events closer than this (metres) are drawn as one floor stack. */
export const FLOOR_STACK_RADIUS_M = 15;
/** Scan footprint used when a drone doesn't report scan_radius_m. */
export const DEFAULT_SCAN_RADIUS_M = 60;
/** Most trail segments drawn per drone (older points are decimated). */
export const MAX_TRAIL_SEGMENTS = 60;

// ---- Geometry -----------------------------------------------------------------

const EARTH_R = 6371008.8;

export function distanceMeters([lat1, lng1]: LatLng, [lat2, lng2]: LatLng): number {
  const toRad = Math.PI / 180;
  const dLat = (lat2 - lat1) * toRad;
  const dLng = (lng2 - lng1) * toRad;
  const a =
    Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLng / 2) ** 2;
  return 2 * EARTH_R * Math.asin(Math.min(1, Math.sqrt(a)));
}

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

/**
 * Greedy proximity grouping. Events within FLOOR_STACK_RADIUS_M of a stack's
 * first member join that stack. Returns singletons and stacks separately.
 */
export function groupFloorStacks(
  events: DisasterEvent[],
  radiusM = FLOOR_STACK_RADIUS_M,
): { singles: DisasterEvent[]; stacks: FloorStack[] } {
  const ordered = [...events].sort((a, b) => a.id.localeCompare(b.id));
  const groups: { anchor: LatLng; members: DisasterEvent[] }[] = [];
  for (const ev of ordered) {
    const group = groups.find((g) => distanceMeters(g.anchor, ev.coords) <= radiusM);
    if (group) group.members.push(ev);
    else groups.push({ anchor: ev.coords, members: [ev] });
  }

  const singles: DisasterEvent[] = [];
  const stacks: FloorStack[] = [];
  for (const g of groups) {
    if (g.members.length === 1) {
      singles.push(g.members[0]);
      continue;
    }
    const lat = g.members.reduce((s, e) => s + e.coords[0], 0) / g.members.length;
    const lng = g.members.reduce((s, e) => s + e.coords[1], 0) / g.members.length;
    stacks.push({
      id: g.members.map((e) => e.id).join('|'),
      coords: [lat, lng],
      events: [...g.members].sort((a, b) => floorRank(b.floor_level) - floorRank(a.floor_level)),
    });
  }
  return { singles, stacks };
}

/** Event IDs sharing a structure with `eventId` (excluding itself), highest floor first. */
export function colocatedEvents(eventId: string, events: DisasterEvent[]): DisasterEvent[] {
  const self = events.find((e) => e.id === eventId);
  if (!self) return [];
  return events
    .filter((e) => e.id !== eventId && distanceMeters(e.coords, self.coords) <= FLOOR_STACK_RADIUS_M)
    .sort((a, b) => floorRank(b.floor_level) - floorRank(a.floor_level));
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
  const index = new Map<string, Set<string>>();
  const add = (eventId: string, droneId: string) => {
    let set = index.get(eventId);
    if (!set) index.set(eventId, (set = new Set()));
    set.add(droneId);
  };
  for (const d of drones) for (const id of d.found_history) add(id, d.id);
  for (const e of events) for (const id of e.discovered_by) add(e.id, id);
  const out = new Map<string, string[]>();
  for (const [k, v] of index) out.set(k, [...v].sort());
  return out;
}

export function isDroneOffline(drone: Drone): boolean {
  return /(offline|lost|no.?link|disconnect|comms)/i.test(drone.status);
}

export function isDroneScanning(drone: Drone): boolean {
  return /(scan|search|survey|sweep|recon|map)/i.test(drone.status);
}

// ---- Trails -------------------------------------------------------------------

export interface TrailSegment {
  key: string;
  points: LatLng[];
  /** 0 (oldest) → 1 (newest); drives the fade. */
  age: number;
  offline: boolean;
}

/** Keep at most `max` points, always including the first and last. */
function decimate(points: TrailPoint[], max: number): TrailPoint[] {
  if (points.length <= max) return points;
  const step = (points.length - 1) / (max - 1);
  return Array.from({ length: max }, (_, i) => points[Math.round(i * step)]);
}

/**
 * Splits a drone's replay trail into short segments ending at its current
 * position, so each can be faded by age and dashed when recorded offline.
 */
export function trailSegments(drone: Drone): TrailSegment[] {
  const raw = drone.offline_replay_trail;
  if (raw.length === 0) return [];
  const pts = decimate(raw, MAX_TRAIL_SEGMENTS + 1);
  const droneOffline = isDroneOffline(drone);
  // Join the newest trail point to the live (or last-known) position.
  const path: TrailPoint[] = [...pts, { coords: drone.coords, offline: droneOffline }];
  const n = path.length - 1;
  const segments: TrailSegment[] = [];
  for (let i = 0; i < n; i++) {
    const a = path[i];
    const b = path[i + 1];
    if (a.coords[0] === b.coords[0] && a.coords[1] === b.coords[1]) continue;
    segments.push({
      key: `${drone.id}:${i}`,
      points: [a.coords, b.coords],
      age: n <= 1 ? 1 : i / (n - 1),
      offline: Boolean(b.offline) || (droneOffline && i === n - 1),
    });
  }
  return segments;
}

export function trailHasOfflineReplay(drone: Drone): boolean {
  return isDroneOffline(drone) || drone.offline_replay_trail.some((p) => p.offline);
}
