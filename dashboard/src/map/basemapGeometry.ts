// Stylized, fully procedural geometry for the offline Warsaw basemap.
// Everything is defined in lat/lng so it stays consistent at every zoom.

import type { LatLng } from '../types';

// Opening view, around the mission area; the map also fits itself to the first data.
export const MAP_CENTER: LatLng = [52.2209, 20.9859]; // the Warszawa Unity scene (see public/basemap)
export const MAP_ZOOM = 15;

// ---- Vistula river -------------------------------------------------------

const RIVER_REF_LAT = 52.2485;
const RIVER_BASE_LNG = 21.032;

/** Centre line of the stylized Vistula at a given latitude. */
export function riverCenterLng(lat: number): number {
  const d = lat - RIVER_REF_LAT;
  return (
    RIVER_BASE_LNG +
    0.0042 * Math.sin(d * 38) +
    0.0012 * Math.sin(d * 115 + 1.1) +
    d * 0.1
  );
}

/** Half of the river width (degrees of longitude) at a given latitude. */
export function riverHalfWidth(lat: number): number {
  return 0.0027 + 0.00045 * Math.sin(lat * 90) + 0.00025 * Math.sin(lat * 230);
}

export function isInRiver(lat: number, lng: number, margin = 0): boolean {
  return Math.abs(lng - riverCenterLng(lat)) < riverHalfWidth(lat) + margin;
}

const RIVER_LAT_MIN = 52.05;
const RIVER_LAT_MAX = 52.45;
const RIVER_STEP = 0.0003;

export interface RiverSample {
  lat: number;
  west: number;
  east: number;
  center: number;
}

export const RIVER_SAMPLES: RiverSample[] = (() => {
  const out: RiverSample[] = [];
  for (let lat = RIVER_LAT_MIN; lat <= RIVER_LAT_MAX; lat += RIVER_STEP) {
    const c = riverCenterLng(lat);
    const h = riverHalfWidth(lat);
    out.push({ lat, west: c - h, east: c + h, center: c });
  }
  return out;
})();

// ---- Parks -----------------------------------------------------------------

export interface Polygon {
  name?: string;
  points: LatLng[];
}

function rect(south: number, west: number, north: number, east: number, name?: string): Polygon {
  return { name, points: [[south, west], [north, west], [north, east], [south, east]] };
}

/** Green strip along the east (Praga) bank. */
function riversidePark(fromLat: number, toLat: number, depth: number): Polygon {
  const east: LatLng[] = [];
  const bank: LatLng[] = [];
  for (let lat = fromLat; lat <= toLat; lat += 0.0005) {
    const edge = riverCenterLng(lat) + riverHalfWidth(lat);
    bank.push([lat, edge - 0.0002]);
    east.push([lat, edge + depth * (0.75 + 0.25 * Math.sin(lat * 400))]);
  }
  return { name: 'Riverside Park', points: [...bank, ...east.reverse()] };
}

export const PARKS: Polygon[] = [
  riversidePark(52.2395, 52.2635, 0.0032),
  riversidePark(52.2165, 52.2300, 0.0024),
  {
    name: 'East Park',
    points: [
      [52.2402, 21.0478],
      [52.2452, 21.0472],
      [52.2459, 21.0548],
      [52.2446, 21.0601],
      [52.2405, 21.0596],
    ],
  },
  rect(52.2552, 21.0048, 52.2611, 21.0152, 'North Garden'),
  rect(52.2296, 21.0176, 52.2338, 21.0262, 'Central Garden'),
  rect(52.2678, 21.0498, 52.2726, 21.0612, 'Zoo Park'),
];

// ---- Arterial roads ------------------------------------------------------------

export interface Road {
  /** Relative width (1 = standard arterial). */
  weight: number;
  /** Dry-land polylines (already split where they would cross the river). */
  segments: LatLng[][];
  bridge: boolean;
}

function densify(points: LatLng[], step = 0.00015): LatLng[] {
  const out: LatLng[] = [];
  for (let i = 0; i < points.length - 1; i++) {
    const [a0, a1] = points[i];
    const [b0, b1] = points[i + 1];
    const n = Math.max(1, Math.ceil(Math.hypot(b0 - a0, b1 - a1) / step));
    for (let k = 0; k < n; k++) out.push([a0 + ((b0 - a0) * k) / n, a1 + ((b1 - a1) * k) / n]);
  }
  out.push(points[points.length - 1]);
  return out;
}

function road(points: LatLng[], weight: number, bridge = false): Road {
  if (bridge) return { weight, bridge, segments: [points] };
  const dense = densify(points);
  const segments: LatLng[][] = [];
  let current: LatLng[] = [];
  for (const p of dense) {
    if (isInRiver(p[0], p[1], 0.0004)) {
      if (current.length > 1) segments.push(current);
      current = [];
    } else {
      current.push(p);
    }
  }
  if (current.length > 1) segments.push(current);
  return { weight, bridge, segments };
}

export const ROADS: Road[] = [
  // East–west arteries crossing the river on bridges.
  road([[52.2368, 20.8], [52.2371, 21.03], [52.2382, 21.3]], 1.15, true),
  road([[52.2452, 20.8], [52.2456, 21.04], [52.2449, 21.3]], 1, true),
  road([[52.2561, 20.8], [52.2566, 21.03], [52.2578, 21.3]], 1, true),
  road([[52.2662, 20.8], [52.2659, 21.05], [52.2668, 21.3]], 0.9, true),
  // North–south arteries (split at the river where needed).
  road([[52.1, 21.0128], [52.25, 21.0132], [52.4, 21.0118]], 1),
  road([[52.1, 21.0232], [52.25, 21.0226], [52.4, 21.0238]], 0.85),
  road([[52.1, 21.0556], [52.25, 21.0562], [52.4, 21.0551]], 1),
  road([[52.1, 21.0702], [52.25, 21.0698], [52.4, 21.0709]], 0.9),
  road([[52.1, 21.0425], [52.2440, 21.0418], [52.4, 21.0436]], 0.75),
  // Diagonals.
  road([[52.2100, 21.0300], [52.2290, 21.0478], [52.2500, 21.0680], [52.2730, 21.0890], [52.3100, 21.1250]], 0.9),
  road([[52.1800, 20.9760], [52.2190, 20.9950], [52.2420, 21.0060], [52.2660, 21.0170]], 0.85),
];

// ---- Sector grid & labels ---------------------------------------------------------

export const SECTOR = {
  originLat: 52.33,
  originLng: 20.94,
  latStep: 0.01,
  lngStep: 0.015,
};

export function sectorName(row: number, col: number): string {
  const letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  const letter = letters[((col % 26) + 26) % 26];
  return `SECTOR ${letter}-${row + 1}`;
}

export const RIVER_LABEL = 'Wisła';
export const RIVER_LABEL_LATS = [52.205, 52.225, 52.2445, 52.264, 52.285];
