import L from 'leaflet';
import type { LatLng } from '../types';
import {
  PARKS,
  RIVER_LABEL,
  RIVER_LABEL_LATS,
  RIVER_SAMPLES,
  ROADS,
  SECTOR,
  isInRiver,
  riverCenterLng,
  sectorName,
} from './basemapGeometry';
import { paintOsm, type OsmBasemap } from './osmBasemap';

/** The real-map cut-out, once loaded: painted over the stylized map. */
let osm: OsmBasemap | null = null;
export function setOsmBasemap(map: OsmBasemap | null) {
  osm = map;
}

// Google-Maps-like palette.
const C = {
  land: '#f1f3f4',
  building: '#e8eaed',
  buildingEdge: '#dfe1e5',
  park: '#ceead6',
  water: '#aadaff',
  waterEdge: '#9fd0f5',
  minorRoad: '#ffffff',
  roadFill: '#ffffff',
  roadCasing: '#dadce0',
  sectorLine: 'rgba(95, 99, 104, 0.16)',
  sectorText: 'rgba(95, 99, 104, 0.72)',
  coordText: 'rgba(128, 134, 139, 0.7)',
  waterText: '#5b8fc9',
  halo: 'rgba(255, 255, 255, 0.9)',
} as const;

const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
const TILE = 256;

// Minor street grid (degrees).
const BLOCK_LAT = 0.0011;
const BLOCK_LNG = 0.0017;

// ---- Web Mercator helpers (identical to Leaflet's EPSG:3857 at 256px tiles) ----

function worldSize(z: number): number {
  return TILE * Math.pow(2, z);
}
function lngToX(lng: number, z: number): number {
  return ((lng + 180) / 360) * worldSize(z);
}
function latToY(lat: number, z: number): number {
  const r = (lat * Math.PI) / 180;
  return ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * worldSize(z);
}
function xToLng(x: number, z: number): number {
  return (x / worldSize(z)) * 360 - 180;
}
function yToLat(y: number, z: number): number {
  const n = Math.PI * (1 - (2 * y) / worldSize(z));
  return (Math.atan(Math.sinh(n)) * 180) / Math.PI;
}

/** Deterministic 0–1 hash for a block cell. */
function hash2(a: number, b: number): number {
  let h = (a * 374761393 + b * 668265263) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  h ^= h >>> 16;
  return (h >>> 0) / 4294967295;
}

interface TileCtx {
  ctx: CanvasRenderingContext2D;
  z: number;
  ox: number; // tile origin in world pixels
  oy: number;
  north: number;
  south: number;
  west: number;
  east: number;
}

function px(t: TileCtx, [lat, lng]: LatLng): [number, number] {
  return [lngToX(lng, t.z) - t.ox, latToY(lat, t.z) - t.oy];
}

function tracePath(t: TileCtx, points: LatLng[], close: boolean) {
  const { ctx } = t;
  ctx.beginPath();
  points.forEach((p, i) => {
    const [x, y] = px(t, p);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  if (close) ctx.closePath();
}

function polygonIntersects(t: TileCtx, points: LatLng[], marginDeg = 0.002): boolean {
  let s = Infinity, n = -Infinity, w = Infinity, e = -Infinity;
  for (const [lat, lng] of points) {
    s = Math.min(s, lat); n = Math.max(n, lat);
    w = Math.min(w, lng); e = Math.max(e, lng);
  }
  return !(n < t.south - marginDeg || s > t.north + marginDeg || e < t.west - marginDeg || w > t.east + marginDeg);
}

// ---- Drawing passes ---------------------------------------------------------

function drawBlocks(t: TileCtx) {
  if (t.z < 14) return;
  const { ctx } = t;
  const streetHalf = minorRoadWidth(t.z) / 2;
  const showBuildings = t.z >= 16;
  const i0 = Math.floor(t.south / BLOCK_LAT) - 1;
  const i1 = Math.ceil(t.north / BLOCK_LAT) + 1;
  const j0 = Math.floor(t.west / BLOCK_LNG) - 1;
  const j1 = Math.ceil(t.east / BLOCK_LNG) + 1;

  for (let i = i0; i <= i1; i++) {
    for (let j = j0; j <= j1; j++) {
      const s = i * BLOCK_LAT, n = s + BLOCK_LAT;
      const w = j * BLOCK_LNG, e = w + BLOCK_LNG;
      const cLat = (s + n) / 2, cLng = (w + e) / 2;
      if (isInRiver(cLat, cLng, 0.0006)) continue;
      const [x0, y0] = px(t, [n, w]);
      const [x1, y1] = px(t, [s, e]);
      const r = hash2(i, j);
      if (r < 0.055) {
        ctx.fillStyle = C.park;
        ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
      } else if (showBuildings && r > 0.12) {
        // Split the block into 2–3 building footprints.
        const inset = streetHalf + Math.max(2, (x1 - x0) * 0.05);
        const bx0 = x0 + inset, by0 = y0 + inset, bx1 = x1 - inset, by1 = y1 - inset;
        if (bx1 <= bx0 || by1 <= by0) continue;
        const parts = r > 0.6 ? 3 : 2;
        const gap = Math.max(2, (bx1 - bx0) * 0.04);
        const wPart = (bx1 - bx0 - gap * (parts - 1)) / parts;
        ctx.fillStyle = C.building;
        ctx.strokeStyle = C.buildingEdge;
        ctx.lineWidth = 1;
        for (let k = 0; k < parts; k++) {
          const hx = bx0 + k * (wPart + gap);
          const shrink = hash2(i * 7 + k, j * 13) * (by1 - by0) * 0.25;
          ctx.fillRect(hx, by0 + shrink * 0.3, wPart, by1 - by0 - shrink);
          ctx.strokeRect(hx + 0.5, by0 + shrink * 0.3 + 0.5, wPart - 1, by1 - by0 - shrink - 1);
        }
      }
    }
  }
}

function minorRoadWidth(z: number): number {
  return Math.min(10, Math.max(1, 2.2 * Math.pow(2, z - 15)));
}

function arterialWidth(z: number, weight: number): number {
  return Math.min(20, Math.max(1.6, 6 * weight * Math.pow(2, (z - 15) * 0.8)));
}

function drawMinorStreets(t: TileCtx) {
  if (t.z < 13) return;
  const { ctx } = t;
  ctx.strokeStyle = C.minorRoad;
  ctx.globalAlpha = t.z === 13 ? 0.45 : t.z === 14 ? 0.7 : 1;
  ctx.lineWidth = t.z === 13 ? 0.75 : minorRoadWidth(t.z);
  ctx.lineCap = 'butt';
  ctx.beginPath();
  for (let i = Math.floor(t.south / BLOCK_LAT); i <= Math.ceil(t.north / BLOCK_LAT); i++) {
    const y = latToY(i * BLOCK_LAT, t.z) - t.oy;
    ctx.moveTo(-2, y);
    ctx.lineTo(TILE + 2, y);
  }
  for (let j = Math.floor(t.west / BLOCK_LNG); j <= Math.ceil(t.east / BLOCK_LNG); j++) {
    const x = lngToX(j * BLOCK_LNG, t.z) - t.ox;
    ctx.moveTo(x, -2);
    ctx.lineTo(x, TILE + 2);
  }
  ctx.stroke();
  ctx.globalAlpha = 1;
}

function drawParks(t: TileCtx) {
  const { ctx } = t;
  ctx.fillStyle = C.park;
  for (const park of PARKS) {
    if (!polygonIntersects(t, park.points)) continue;
    tracePath(t, park.points, true);
    ctx.fill();
  }
}

function drawRiver(t: TileCtx) {
  const margin = 0.01;
  const rows = RIVER_SAMPLES.filter((s) => s.lat >= t.south - margin && s.lat <= t.north + margin);
  if (rows.length < 2) return;
  const minLng = Math.min(...rows.map((r) => r.west));
  const maxLng = Math.max(...rows.map((r) => r.east));
  if (maxLng < t.west - margin || minLng > t.east + margin) return;

  const outline: LatLng[] = [
    ...rows.map((r): LatLng => [r.lat, r.west]),
    ...rows.slice().reverse().map((r): LatLng => [r.lat, r.east]),
  ];
  const { ctx } = t;
  tracePath(t, outline, true);
  ctx.fillStyle = C.water;
  ctx.fill();
  if (t.z >= 15) {
    ctx.strokeStyle = C.waterEdge;
    ctx.lineWidth = 1;
    ctx.stroke();
  }
}

function drawArterials(t: TileCtx) {
  const { ctx } = t;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  const visible = ROADS.map((road) => ({
    road,
    segments: road.segments.filter((seg) => polygonIntersects(t, seg, 0.003)),
  })).filter((r) => r.segments.length > 0);

  // Casing pass first so crossings merge cleanly.
  for (const pass of ['casing', 'fill'] as const) {
    for (const { road, segments } of visible) {
      const w = arterialWidth(t.z, road.weight);
      ctx.strokeStyle = pass === 'casing' ? C.roadCasing : C.roadFill;
      ctx.lineWidth = pass === 'casing' ? w + (road.bridge ? 2.5 : 2) : w;
      for (const seg of segments) {
        tracePath(t, seg, false);
        ctx.stroke();
      }
    }
  }
}

function haloText(ctx: CanvasRenderingContext2D, text: string, x: number, y: number) {
  ctx.lineWidth = 3;
  ctx.strokeStyle = C.halo;
  ctx.strokeText(text, x, y);
  ctx.fillText(text, x, y);
}

function drawSectors(t: TileCtx) {
  if (t.z < 13) return;
  const { ctx } = t;
  const { originLat, originLng, latStep, lngStep } = SECTOR;
  // Include neighbours whose label may spill into this tile.
  const r0 = Math.floor((originLat - t.north) / latStep) - 1;
  const r1 = Math.ceil((originLat - t.south) / latStep);
  const c0 = Math.floor((t.west - originLng) / lngStep) - 2;
  const c1 = Math.ceil((t.east - originLng) / lngStep);

  ctx.save();
  ctx.strokeStyle = C.sectorLine;
  ctx.lineWidth = 1;
  ctx.setLineDash([6, 6]);
  ctx.beginPath();
  for (let r = r0; r <= r1 + 1; r++) {
    const y = Math.round(latToY(originLat - r * latStep, t.z) - t.oy) + 0.5;
    ctx.moveTo(0, y);
    ctx.lineTo(TILE, y);
  }
  for (let c = c0; c <= c1 + 1; c++) {
    const x = Math.round(lngToX(originLng + c * lngStep, t.z) - t.ox) + 0.5;
    ctx.moveTo(x, 0);
    ctx.lineTo(x, TILE);
  }
  ctx.stroke();
  ctx.restore();

  if (t.z < 14) return;
  ctx.textBaseline = 'top';
  ctx.textAlign = 'left';
  for (let r = r0; r <= r1; r++) {
    for (let c = c0; c <= c1; c++) {
      const lat = originLat - r * latStep;
      const lng = originLng + c * lngStep;
      const x = lngToX(lng, t.z) - t.ox + 6;
      const y = latToY(lat, t.z) - t.oy + 6;
      if (x > TILE || y > TILE || x < -170 || y < -32) continue;
      ctx.font = `600 10px ${FONT}`;
      ctx.fillStyle = C.sectorText;
      haloText(ctx, sectorName(r, c), x, y);
      ctx.font = `400 9.5px ${FONT}`;
      ctx.fillStyle = C.coordText;
      haloText(ctx, `${lat.toFixed(3)}°N  ${lng.toFixed(3)}°E`, x, y + 13);
    }
  }
}

function drawRiverLabels(t: TileCtx) {
  if (t.z < 13) return;
  const { ctx } = t;
  ctx.font = `italic 500 ${t.z >= 16 ? 14 : 12}px ${FONT}`;
  ctx.fillStyle = C.waterText;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (const lat of RIVER_LABEL_LATS) {
    const x = lngToX(riverCenterLng(lat), t.z) - t.ox;
    const y = latToY(lat, t.z) - t.oy;
    if (x < -60 || x > TILE + 60 || y < -20 || y > TILE + 20) continue;
    // Rotate to follow the river's local direction.
    const dy = latToY(lat + 0.002, t.z) - latToY(lat - 0.002, t.z);
    const dx = lngToX(riverCenterLng(lat + 0.002), t.z) - lngToX(riverCenterLng(lat - 0.002), t.z);
    let angle = Math.atan2(dy, dx);
    if (angle > Math.PI / 2) angle -= Math.PI;
    if (angle < -Math.PI / 2) angle += Math.PI;
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(170, 218, 255, 0.9)';
    ctx.strokeText(RIVER_LABEL, 0, 0);
    ctx.fillText(RIVER_LABEL, 0, 0);
    ctx.restore();
  }
}

/** Paint one 256×256 tile of the offline basemap. */
export function paintTile(canvas: HTMLCanvasElement, x: number, y: number, z: number) {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = TILE * dpr;
  canvas.height = TILE * dpr;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.scale(dpr, dpr);

  const ox = x * TILE;
  const oy = y * TILE;
  const t: TileCtx = {
    ctx,
    z,
    ox,
    oy,
    north: yToLat(oy, z),
    south: yToLat(oy + TILE, z),
    west: xToLng(ox, z),
    east: xToLng(ox + TILE, z),
  };

  ctx.fillStyle = C.land;
  ctx.fillRect(0, 0, TILE, TILE);
  drawBlocks(t);
  drawMinorStreets(t);
  drawParks(t);
  drawRiver(t);
  drawArterials(t);
  if (osm) paintOsm(ctx, osm, z, ox, oy);
  drawSectors(t);
  drawRiverLabels(t);
}

/**
 * Leaflet GridLayer that renders a Google-Maps-styled basemap onto <canvas>
 * tiles, entirely offline (no tile server, no network requests).
 */
export class ProceduralTileLayer extends L.GridLayer {
  constructor(options: L.GridLayerOptions = {}) {
    super({ tileSize: TILE, updateWhenIdle: true, keepBuffer: 2, ...options });
  }

  createTile(coords: L.Coords): HTMLElement {
    const canvas = document.createElement('canvas');
    canvas.className = 'procedural-tile';
    paintTile(canvas, coords.x, coords.y, coords.z);
    return canvas;
  }
}
