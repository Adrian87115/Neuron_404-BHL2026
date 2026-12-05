import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { DisasterEvent } from '../types';
import { DroneIcon, TONE_COLOR, corroborationTone, escapeHtml, hazardIcon, iconMarkup } from '../map/icons';
import { freshnessTone, isStale } from '../map/overlays';
import './markers.css';

export interface EventMarkerProps {
  event: DisasterEvent;
  /** 0–1, driven by the active role lens. */
  opacity: number;
  selected: boolean;
  onSelect: (id: string) => void;
  /** Number of swarm drones that found this event. */
  swarmCount?: number;
  /** True for a few seconds after a new swarm discovery. */
  discovering?: boolean;
}

const SIZE: L.PointTuple = [40, 48];
const ANCHOR: L.PointTuple = [20, 44];

/** Freshness is quantized so the icon isn't rebuilt for every 1% change. */
export function quantizePct(pct: number, step = 5): number {
  return Math.round(pct / step) * step;
}

/** Shared HTML for the freshness ring (used by pins and floor stacks). */
export function freshnessVars(freshness: number): string {
  return `--fresh:${TONE_COLOR[freshnessTone(freshness)]};--fresh-pct:${freshness}`;
}

/**
 * Teardrop pin for a disaster event:
 *   - pin colour  = corroboration state
 *   - outer arc   = hazard freshness (drains as reports age; dashed + grey when stale)
 *   - top-right   = floor, top-left = conflict, right = swarm drones that found it
 *   - ripple      = new swarm discovery
 */
function EventMarkerImpl({ event, opacity, selected, onSelect, swarmCount = 0, discovering = false }: EventMarkerProps) {
  const { id, title, hazard_type, corroboration_state, floor_level, conflict_flag } = event;
  const hasConflict = Boolean(conflict_flag);
  const freshness = quantizePct(event.freshness_pct);
  const stale = isStale(event.freshness_pct);

  const icon = useMemo(() => {
    const color = TONE_COLOR[corroborationTone(corroboration_state)];
    const cls = ['evt-marker', selected && 'is-selected', stale && 'is-stale', discovering && 'is-discovering']
      .filter(Boolean)
      .join(' ');
    const floor =
      floor_level === null || floor_level === ''
        ? ''
        : `<span class="evt-floor">${escapeHtml(formatFloorShort(floor_level))}</span>`;
    const swarm =
      swarmCount > 0
        ? `<span class="evt-swarm" title="Found by ${swarmCount} drone${swarmCount === 1 ? '' : 's'}">${iconMarkup(DroneIcon)}<b>${swarmCount}</b></span>`
        : '';
    const html =
      `<div class="${cls}" style="--pin:${color};${freshnessVars(freshness)}">` +
      (discovering ? '<span class="evt-ripple"></span><span class="evt-ripple is-late"></span>' : '') +
      `<span class="evt-fresh"></span>` +
      `<div class="evt-pin"><span class="evt-glyph">${iconMarkup(hazardIcon(hazard_type))}</span></div>` +
      floor +
      (hasConflict ? '<span class="evt-conflict" title="Conflict">!</span>' : '') +
      swarm +
      `</div>`;
    return L.divIcon({ html, className: 'evt-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -40] });
  }, [hazard_type, corroboration_state, floor_level, hasConflict, selected, freshness, stale, swarmCount, discovering]);

  const handlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({ click: () => onSelect(id) }), [id, onSelect]);

  return (
    <Marker
      position={event.coords}
      icon={icon}
      opacity={opacity}
      zIndexOffset={selected ? 1000 : discovering ? 800 : opacity < 1 ? -200 : 0}
      eventHandlers={handlers}
      keyboard
      title={title}
      alt={title}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        <EventTooltip event={event} swarmCount={swarmCount} discovering={discovering} />
      </Tooltip>
    </Marker>
  );
}

export function EventTooltip({
  event,
  swarmCount,
  discovering,
}: {
  event: DisasterEvent;
  swarmCount: number;
  discovering: boolean;
}) {
  const stale = isStale(event.freshness_pct);
  return (
    <>
      <span className="tt-title">
        {discovering && <span className="tt-new">NEW</span>}
        {event.title}
      </span>
      <span className="tt-meta">
        {stale ? 'Stale' : 'Freshness'} {Math.round(event.freshness_pct)}%
        {swarmCount > 0 && ` · found by ${swarmCount} drone${swarmCount === 1 ? '' : 's'}`}
      </span>
    </>
  );
}

export function formatFloorShort(floor: number | string): string {
  const s = String(floor).trim().toUpperCase();
  const n = typeof floor === 'number' ? floor : /^-?\d+$/.test(s) ? Number(s) : null;
  if (n !== null) return n === 0 ? 'G' : n < 0 ? `B${Math.abs(n)}` : `F${n}`;
  return s.length <= 4 ? s : s.slice(0, 3);
}

export const EventMarker = memo(EventMarkerImpl);
