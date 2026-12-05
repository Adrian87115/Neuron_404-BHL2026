import { Fragment, memo, useMemo, useState } from 'react';
import L from 'leaflet';
import { Marker, Polyline, Rectangle, Tooltip } from 'react-leaflet';
import type { Drone, DroneTarget, LatLng, PatrolArea } from '../types';
import { TONE_COLOR, droneStatusTone } from '../map/icons';
import type { OverlayEmphasis } from './DroneTrail';
import './DroneHeadings.css';

export interface DroneHeadingsProps {
  drones: Drone[];
  emphasisFor: (droneId: string) => OverlayEmphasis;
  /** Drag a target to make it the drone's waypoint (absent = read-only). */
  onMoveWaypoint?: (droneId: string, coords: LatLng) => void;
  /** Drag an area's corner or centre handle to change it for all drones that share it. */
  onMoveArea?: (droneIds: string[], bounds: [LatLng, LatLng]) => void;
}

const ALPHA: Record<OverlayEmphasis, number> = { dim: 0.3, normal: 0.8, strong: 1 };

const TARGET_LABEL: Record<DroneTarget['kind'], string> = {
  waypoint: 'Patrol waypoint',
  inspect: 'Flying over to inspect a spot',
  base: 'Returning to base',
  operator: 'Your waypoint',
};

const AREA_COLOR = '#1a73e8';

type Bounds = [LatLng, LatLng];
type Handle = 'nw' | 'ne' | 'sw' | 'se' | 'c';

interface AreaGroup {
  key: string;
  area: PatrolArea;
  ids: string[];
  names: string[];
}

/** Drones sent to the same box share one rectangle, one label and one set of handles. */
function groupAreas(drones: Drone[]): AreaGroup[] {
  const groups = new Map<string, AreaGroup>();
  for (const d of drones) {
    if (!d.patrol_area) continue;
    const key = d.patrol_area.bounds.flat().map((n) => n.toFixed(5)).join(',');
    const g = groups.get(key) ?? { key, area: d.patrol_area, ids: [], names: [] };
    g.ids.push(d.id);
    g.names.push(d.name);
    groups.set(key, g);
  }
  return [...groups.values()];
}

// Icons are cached: a marker that gets a new icon object while being dragged loses the drag.
const iconCache = new Map<string, L.DivIcon>();
function cached(key: string, make: () => L.DivIcon): L.DivIcon {
  let icon = iconCache.get(key);
  if (!icon) {
    if (iconCache.size > 500) iconCache.clear();
    icon = make();
    iconCache.set(key, icon);
  }
  return icon;
}

function labelIcon(text: string): L.DivIcon {
  return cached(`label:${text}`, () => {
    const span = document.createElement('span');
    span.className = 'area-label-text';
    span.textContent = text; // textContent: the label comes from the agent, never inject it as HTML
    return L.divIcon({ className: 'area-label', html: span.outerHTML, iconSize: undefined, iconAnchor: [0, 0] });
  });
}

function targetIcon(kind: DroneTarget['kind'], color: string, editable: boolean): L.DivIcon {
  return cached(`target:${kind}:${color}:${editable}`, () =>
    L.divIcon({
      className: `target-icon is-${kind}${editable ? ' is-editable' : ''}`,
      html: `<span class="target-dot" style="border-color:${color}${kind === 'operator' ? `;background:${color}` : ''}"></span>`,
      iconSize: [18, 18],
      iconAnchor: [9, 9],
    }),
  );
}

const HANDLE_ICON: Record<'corner' | 'center', L.DivIcon> = {
  corner: L.divIcon({ className: 'area-handle is-corner', iconSize: [12, 12], iconAnchor: [6, 6] }),
  center: L.divIcon({
    className: 'area-handle is-center',
    html: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v20M2 12h20M12 2l-3 3M12 2l3 3M12 22l-3-3M12 22l3-3M2 12l3-3M2 12l3 3M22 12l-3-3M22 12l-3 3"/></svg>',
    iconSize: [24, 24],
    iconAnchor: [12, 12],
  }),
};

function handlePoints([[s, w], [n, e]]: Bounds): Record<Handle, LatLng> {
  return { nw: [n, w], ne: [n, e], sw: [s, w], se: [s, e], c: [(s + n) / 2, (w + e) / 2] };
}

/** New bounds when `handle` is dragged to `p` (corners resize, the centre moves the whole box). */
function dragBounds([[s, w], [n, e]]: Bounds, handle: Handle, [lat, lng]: LatLng): Bounds {
  switch (handle) {
    case 'nw': return [[s, lng], [lat, e]];
    case 'ne': return [[s, w], [lat, lng]];
    case 'sw': return [[lat, lng], [n, e]];
    case 'se': return [[lat, w], [n, lng]];
    case 'c': {
      const dLat = lat - (s + n) / 2;
      const dLng = lng - (w + e) / 2;
      return [[s + dLat, w + dLng], [n + dLat, e + dLng]];
    }
  }
}

const ll = (m: L.Marker): LatLng => {
  const p = m.getLatLng();
  return [p.lat, p.lng];
};

/**
 * Where the drones are heading: a dashed line from each flying drone to its current target, and the patrol
 * area (focus box) each drone was told to cover, labelled with the drone names. When editable, targets can be
 * dragged (→ the drone's waypoint) and areas resized / moved by their handles.
 */
function DroneHeadingsImpl({ drones, emphasisFor, onMoveWaypoint, onMoveArea }: DroneHeadingsProps) {
  const areas = useMemo(() => groupAreas(drones), [drones]);
  // Live geometry while a handle or target is being dragged.
  const [dragArea, setDragArea] = useState<{ key: string; bounds: Bounds } | null>(null);
  const [dragTarget, setDragTarget] = useState<{ id: string; coords: LatLng } | null>(null);

  return (
    <>
      {areas.map((g) => {
        const bounds = dragArea?.key === g.key ? dragArea.bounds : g.area.bounds;
        const pts = handlePoints(bounds);
        const text = `${g.names.join(', ')}${g.area.label ? ` · ${g.area.label}` : ''}`;
        return (
          <Fragment key={g.key}>
            <Rectangle
              bounds={bounds}
              interactive={false}
              pathOptions={{ color: AREA_COLOR, weight: 2, opacity: 0.7, dashArray: '8 6', fillColor: AREA_COLOR, fillOpacity: 0.06 }}
            />
            <Marker position={pts.nw} icon={labelIcon(text)} interactive={false} keyboard={false} />
            {onMoveArea &&
              (Object.keys(pts) as Handle[]).map((h) => (
                <Marker
                  key={h}
                  position={pts[h]}
                  icon={h === 'c' ? HANDLE_ICON.center : HANDLE_ICON.corner}
                  draggable
                  autoPan
                  title={h === 'c' ? `Move the patrol area of ${g.names.join(', ')}` : 'Resize the patrol area'}
                  eventHandlers={{
                    drag: (e) => setDragArea({ key: g.key, bounds: dragBounds(g.area.bounds, h, ll(e.target)) }),
                    dragend: (e) => {
                      onMoveArea(g.ids, dragBounds(g.area.bounds, h, ll(e.target)));
                      setDragArea(null);
                    },
                  }}
                />
              ))}
          </Fragment>
        );
      })}

      {drones.map((d) => {
        if (!d.target) return null;
        const kind = d.target.kind;
        const color = kind === 'inspect' ? TONE_COLOR.red : TONE_COLOR[droneStatusTone(d.status)];
        const a = ALPHA[emphasisFor(d.id)];
        const editable = Boolean(onMoveWaypoint) && kind !== 'base';
        const at = dragTarget?.id === d.id ? dragTarget.coords : d.target.coords;
        return (
          <Fragment key={d.id}>
            <Polyline
              positions={[d.coords, at]}
              interactive={false}
              pathOptions={{
                color,
                weight: kind === 'operator' ? 3 : 2,
                opacity: (kind === 'operator' ? 0.9 : 0.7) * a,
                dashArray: kind === 'operator' ? '10 6' : '6 6',
                lineCap: 'round',
              }}
            />
            <Marker
              position={at}
              icon={targetIcon(kind, color, editable)}
              opacity={Math.max(a, 0.5)}
              draggable={editable}
              autoPan
              eventHandlers={
                editable
                  ? {
                      drag: (e) => setDragTarget({ id: d.id, coords: ll(e.target) }),
                      dragend: (e) => {
                        onMoveWaypoint!(d.id, ll(e.target));
                        setDragTarget(null);
                      },
                    }
                  : undefined
              }
            >
              <Tooltip direction="top" offset={[0, -8]} className="map-tooltip" opacity={1}>
                <span className="tt-title">{d.name}</span>
                <span className="tt-meta">
                  {TARGET_LABEL[kind]}
                  {editable ? ' · drag to move' : ''}
                </span>
              </Tooltip>
            </Marker>
          </Fragment>
        );
      })}
    </>
  );
}

export const DroneHeadings = memo(DroneHeadingsImpl);
