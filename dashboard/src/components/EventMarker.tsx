import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { DisasterEvent } from '../types';
import { TONE_COLOR, corroborationTone, escapeHtml, hazardIcon, iconMarkup } from '../map/icons';
import './markers.css';

export interface EventMarkerProps {
  event: DisasterEvent;
  /** 0–1, driven by the active role lens. */
  opacity: number;
  selected: boolean;
  onSelect: (id: string) => void;
}

const SIZE: L.PointTuple = [40, 48];
const ANCHOR: L.PointTuple = [20, 44];

/**
 * Teardrop pin for a disaster event. Kept self-contained so later tasks can add
 * corroboration rings and floor stacks inside `buildHtml` without touching the map.
 */
function EventMarkerImpl({ event, opacity, selected, onSelect }: EventMarkerProps) {
  const { id, title, hazard_type, corroboration_state, floor_level, conflict_flag } = event;
  const hasConflict = Boolean(conflict_flag);

  const icon = useMemo(() => {
    const color = TONE_COLOR[corroborationTone(corroboration_state)];
    const floor =
      floor_level === null || floor_level === ''
        ? ''
        : `<span class="evt-floor">${escapeHtml(formatFloorShort(floor_level))}</span>`;
    const html =
      `<div class="evt-marker${selected ? ' is-selected' : ''}" style="--pin:${color}">` +
      `<div class="evt-pin"><span class="evt-glyph">${iconMarkup(hazardIcon(hazard_type))}</span></div>` +
      floor +
      (hasConflict ? '<span class="evt-conflict" title="Conflict">!</span>' : '') +
      `</div>`;
    return L.divIcon({ html, className: 'evt-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -40] });
  }, [hazard_type, corroboration_state, floor_level, hasConflict, selected]);

  const handlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({ click: () => onSelect(id) }), [id, onSelect]);

  return (
    <Marker
      position={event.coords}
      icon={icon}
      opacity={opacity}
      zIndexOffset={selected ? 1000 : opacity < 1 ? -200 : 0}
      eventHandlers={handlers}
      keyboard
      title={title}
      alt={title}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        {title}
      </Tooltip>
    </Marker>
  );
}

export function formatFloorShort(floor: number | string): string {
  const s = String(floor).trim().toUpperCase();
  const n = typeof floor === 'number' ? floor : /^-?\d+$/.test(s) ? Number(s) : null;
  if (n !== null) return n === 0 ? 'G' : n < 0 ? `B${Math.abs(n)}` : `F${n}`;
  return s.length <= 4 ? s : s.slice(0, 3);
}

export const EventMarker = memo(EventMarkerImpl);
