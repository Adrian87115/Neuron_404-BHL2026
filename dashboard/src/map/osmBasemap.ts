// The real streets, buildings, parks and railways of the Unity scene's part of Warsaw, cut out of
// OpenStreetMap by scripts/osm_basemap.py into public/basemap/osm.json. Drawn by the offline tile layer over
// the stylized map; outside the cut, the stylized map stays (faded).

const TILE = 256;

type AreaClass =
  | 'building' | 'campus' | 'industrial' | 'rail' | 'parking' | 'pitch' | 'green' | 'forest' | 'cemetery'
  | 'water' | 'path_area';
type LineClass =
  | 'motorway' | 'primary' | 'secondary' | 'tertiary' | 'street' | 'service' | 'path'
  | 'rail' | 'railsvc' | 'tram' | 'waterway';

interface RawBasemap {
  attribution: string;
  bbox: [number, number, number, number]; // west, south, east, north
  origin: [number, number]; // micro-degrees lon, lat
  areas: [AreaClass, ...number[][]][];
  lines: [LineClass, number[]][];
  labels: [string, number, number, number, number][]; // text, minZoom, lon µ°, lat µ°, angle
}

/** Coordinates as Web Mercator fractions (0–1), so a tile only scales and shifts them. */
interface Shape<C> {
  cls: C;
  rings: Float64Array[];
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

interface Label {
  text: string;
  minZoom: number;
  x: number;
  y: number;
  angle: number;
}

export interface OsmBasemap {
  attribution: string;
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
  areas: Shape<AreaClass>[];
  lines: Shape<LineClass>[];
  labels: Label[];
}

const mercX = (lng: number) => (lng + 180) / 360;
const mercY = (lat: number) => {
  const r = (lat * Math.PI) / 180;
  return (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2;
};

function decode(delta: number[], origin: [number, number]): Float64Array {
  const out = new Float64Array(delta.length);
  let lon = origin[0];
  let lat = origin[1];
  for (let i = 0; i < delta.length; i += 2) {
    lon += delta[i];
    lat += delta[i + 1];
    out[i] = mercX(lon / 1e6);
    out[i + 1] = mercY(lat / 1e6);
  }
  return out;
}

function shape<C>(cls: C, rings: Float64Array[]): Shape<C> {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const r of rings) {
    for (let i = 0; i < r.length; i += 2) {
      if (r[i] < minX) minX = r[i];
      if (r[i] > maxX) maxX = r[i];
      if (r[i + 1] < minY) minY = r[i + 1];
      if (r[i + 1] > maxY) maxY = r[i + 1];
    }
  }
  return { cls, rings, minX, minY, maxX, maxY };
}

let loading: Promise<OsmBasemap | null> | null = null;

/** Loads the cut-out once; null when the file is missing (the stylized map is used alone). */
export function loadOsmBasemap(): Promise<OsmBasemap | null> {
  loading ??= fetch(`${import.meta.env.BASE_URL}basemap/osm.json`)
    .then((r) => (r.ok ? (r.json() as Promise<RawBasemap>) : null))
    .then((raw) => {
      if (!raw) return null;
      const [w, s, e, n] = raw.bbox;
      return {
        attribution: raw.attribution,
        minX: mercX(w),
        maxX: mercX(e),
        minY: mercY(n),
        maxY: mercY(s),
        areas: raw.areas.map(([cls, ...rings]) => shape(cls, rings.map((r) => decode(r, raw.origin)))),
        lines: raw.lines.map(([cls, line]) => shape(cls, [decode(line, raw.origin)])),
        labels: raw.labels.map(([text, minZoom, lon, lat, angle]) => ({
          text,
          minZoom,
          x: mercX(lon / 1e6),
          y: mercY(lat / 1e6),
          angle,
        })),
      };
    })
    .catch(() => null);
  return loading;
}

// ---- Style -------------------------------------------------------------------------------

const AREA_FILL: Record<AreaClass, string> = {
  campus: '#f1ece3',
  industrial: '#eceaee',
  rail: '#e9e6ee',
  parking: '#e9ecef',
  pitch: '#bfe3c9',
  green: '#ceead6',
  forest: '#b9e0c3',
  cemetery: '#d3e6d8',
  water: '#aadaff',
  path_area: '#f8f9fa',
  building: '#e3e5e8',
};

interface RoadStyle {
  widthM: number;
  minPx: number;
  minZoom: number;
  fill: string;
  casing: string;
}

const ROAD: Partial<Record<LineClass, RoadStyle>> = {
  path: { widthM: 2.5, minPx: 0.8, minZoom: 16, fill: '#ffffff', casing: '' },
  service: { widthM: 5, minPx: 0.7, minZoom: 15, fill: '#ffffff', casing: '#e3e5e8' },
  street: { widthM: 9, minPx: 0.9, minZoom: 13, fill: '#ffffff', casing: '#d9dce0' },
  tertiary: { widthM: 12, minPx: 1.3, minZoom: 12, fill: '#ffffff', casing: '#d2d5d9' },
  secondary: { widthM: 15, minPx: 1.8, minZoom: 12, fill: '#ffffff', casing: '#c9ccd1' },
  primary: { widthM: 18, minPx: 2.2, minZoom: 12, fill: '#fde293', casing: '#f2c35b' },
  motorway: { widthM: 22, minPx: 2.6, minZoom: 12, fill: '#fcd062', casing: '#e7a93a' },
};
const ROAD_ORDER: LineClass[] = ['path', 'service', 'street', 'tertiary', 'secondary', 'primary', 'motorway'];

const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';

// ---- Painting ----------------------------------------------------------------------------

interface View {
  ctx: CanvasRenderingContext2D;
  z: number;
  size: number; // world size in px
  ox: number;
  oy: number;
  /** Visible part, in Mercator fractions, with a margin for wide strokes and labels. */
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
  /** Metres per pixel at the cut's latitude. */
  mpp: number;
}

function visible(v: View, s: { minX: number; minY: number; maxX: number; maxY: number }): boolean {
  return !(s.maxX < v.minX || s.minX > v.maxX || s.maxY < v.minY || s.minY > v.maxY);
}

function trace(v: View, ring: Float64Array, close: boolean) {
  const { ctx, size, ox, oy } = v;
  ctx.moveTo(ring[0] * size - ox, ring[1] * size - oy);
  for (let i = 2; i < ring.length; i += 2) ctx.lineTo(ring[i] * size - ox, ring[i + 1] * size - oy);
  if (close) ctx.closePath();
}

function drawAreas(v: View, map: OsmBasemap) {
  const { ctx, z } = v;
  for (const a of map.areas) {
    if (a.cls === 'building' && z < 15) continue;
    if (!visible(v, a)) continue;
    ctx.beginPath();
    for (const r of a.rings) trace(v, r, true);
    ctx.fillStyle = AREA_FILL[a.cls];
    ctx.fill('evenodd');
    if (a.cls === 'building' && z >= 16) {
      ctx.strokeStyle = '#d5d8dc';
      ctx.lineWidth = 0.8;
      ctx.stroke();
    }
  }
}

function strokeClass(v: View, map: OsmBasemap, cls: LineClass, width: number, color: string, dash?: number[]) {
  const { ctx } = v;
  ctx.beginPath();
  let any = false;
  for (const l of map.lines) {
    if (l.cls !== cls || !visible(v, l)) continue;
    trace(v, l.rings[0], false);
    any = true;
  }
  if (!any) return;
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.setLineDash(dash ?? []);
  ctx.stroke();
  ctx.setLineDash([]);
}

function drawLines(v: View, map: OsmBasemap) {
  const { ctx, z, mpp } = v;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  strokeClass(v, map, 'waterway', Math.max(1.2, 6 / mpp), AREA_FILL.water);
  const roads = ROAD_ORDER.filter((c) => z >= ROAD[c]!.minZoom);
  const width = (c: LineClass) => Math.max(ROAD[c]!.minPx, ROAD[c]!.widthM / mpp);
  // All casings first, so crossings merge.
  if (z >= 14) {
    for (const c of roads) {
      const st = ROAD[c]!;
      if (st.casing) strokeClass(v, map, c, width(c) + (z >= 16 ? 2 : 1.2), st.casing);
    }
  }
  for (const c of roads) strokeClass(v, map, c, width(c), ROAD[c]!.fill);
  // Railways: grey with white dashes when close.
  ctx.lineCap = 'butt';
  if (z >= 15) strokeClass(v, map, 'railsvc', 1, '#cfd2d6');
  strokeClass(v, map, 'rail', z >= 16 ? 2.4 : 1.4, '#b1b5ba');
  if (z >= 16) strokeClass(v, map, 'rail', 1, '#ffffff', [5, 7]);
  if (z >= 15) strokeClass(v, map, 'tram', 1, '#b4b8bd');
}

function drawLabels(v: View, map: OsmBasemap) {
  const { ctx, z, size, ox, oy } = v;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  for (const l of map.labels) {
    if (z < l.minZoom) continue;
    const x = l.x * size - ox;
    const y = l.y * size - oy;
    if (x < -160 || x > TILE + 160 || y < -40 || y > TILE + 40) continue;
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(l.angle);
    ctx.font = `500 ${l.minZoom <= 15 ? 12 : 11}px ${FONT}`;
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.92)';
    ctx.strokeText(l.text, 0, 0);
    ctx.fillStyle = '#5f6368';
    ctx.fillText(l.text, 0, 0);
    ctx.restore();
  }
}

/**
 * Paint the cut-out onto a tile already holding the stylized map: the real map inside the cut, a light wash
 * outside it. Returns false when the tile lies wholly outside (nothing drawn).
 */
export function paintOsm(ctx: CanvasRenderingContext2D, map: OsmBasemap, z: number, ox: number, oy: number): boolean {
  const size = TILE * Math.pow(2, z);
  const pad = 200 / size;
  const t = { minX: ox / size, minY: oy / size, maxX: (ox + TILE) / size, maxY: (oy + TILE) / size };
  const near = !(map.maxX < t.minX - pad || map.minX > t.maxX + pad || map.maxY < t.minY - pad || map.minY > t.maxY + pad);
  if (!near) return false;
  const latMid = (Math.atan(Math.sinh(Math.PI * (1 - (map.minY + map.maxY)))) * 180) / Math.PI;
  const v: View = {
    ctx,
    z,
    size,
    ox,
    oy,
    minX: t.minX - pad,
    minY: t.minY - pad,
    maxX: t.maxX + pad,
    maxY: t.maxY + pad,
    mpp: (40075016.7 * Math.cos((latMid * Math.PI) / 180)) / size,
  };
  const cut = {
    x: map.minX * size - ox,
    y: map.minY * size - oy,
    w: (map.maxX - map.minX) * size,
    h: (map.maxY - map.minY) * size,
  };
  // Fade the stylized map outside the cut.
  ctx.save();
  ctx.beginPath();
  ctx.rect(-1, -1, TILE + 2, TILE + 2);
  ctx.rect(cut.x, cut.y, cut.w, cut.h);
  ctx.fillStyle = 'rgba(248, 249, 250, 0.6)';
  ctx.fill('evenodd');
  ctx.restore();

  ctx.save();
  ctx.beginPath();
  ctx.rect(cut.x, cut.y, cut.w, cut.h);
  ctx.clip();
  ctx.fillStyle = '#f1f3f4';
  ctx.fillRect(cut.x, cut.y, cut.w, cut.h);
  drawAreas(v, map);
  drawLines(v, map);
  drawLabels(v, map);
  ctx.restore();

  ctx.strokeStyle = 'rgba(95, 99, 104, 0.35)';
  ctx.lineWidth = 1;
  ctx.setLineDash([]);
  ctx.strokeRect(Math.round(cut.x) + 0.5, Math.round(cut.y) + 0.5, Math.round(cut.w), Math.round(cut.h));
  return true;
}
