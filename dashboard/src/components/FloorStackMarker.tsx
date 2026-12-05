import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { FloorStack, Lens } from '../types';
import { LayersIcon, TONE_COLOR, corroborationTone, iconMarkup } from '../map/icons';
import { DIMMED_OPACITY, eventOpacity } from '../lens';
import { formatFloorShort, phaseLabel } from './EventMarker';
import './markers.css';

export interface FloorStackMarkerProps {
  stack: FloorStack;
  lens: Lens;
  selectedEventId: string | null;
  onSelect: (eventId: string) => void;
}

const SIZE: L.PointTuple = [64, 62];
const ANCHOR: L.PointTuple = [32, 59];
/** Most state dots shown in the count badge. */
const MAX_DOTS = 6;

/**
 * Compound marker for events at exactly the same [lat, lng] (e.g. floors of
 * one building): a stacked pin with an "N EVENTS" badge and one state dot per
 * event. Clicking opens the selected member (or the top floor); the drawer's
 * floor/event switcher moves between members.
 */
function FloorStackMarkerImpl({ stack, lens, selectedEventId, onSelect }: FloorStackMarkerProps) {
  const selectedMember = stack.events.find((e) => e.id === selectedEventId) ?? null;
  const anyMatch = stack.events.some((e) => eventOpacity(e, lens) === 1);
  const tones = stack.events.slice(0, MAX_DOTS).map((e) => TONE_COLOR[corroborationTone(e.corroboration_state)]);
  const count = stack.events.length;
  const tonesKey = tones.join(',');

  const icon = useMemo(() => {
    const dots = tonesKey
      .split(',')
      .map((c) => `<i style="background:${c}"></i>`)
      .join('');
    const html =
      `<div class="cmp-marker${selectedMember ? ' is-selected' : ''}">` +
      `<div class="cmp-pin-back"></div>` +
      `<div class="cmp-pin"><span class="evt-glyph">${iconMarkup(LayersIcon)}</span></div>` +
      `<span class="cmp-count">${count} EVENTS<span class="cmp-dots">${dots}</span></span>` +
      `</div>`;
    return L.divIcon({ html, className: 'cmp-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -60] });
  }, [count, tonesKey, selectedMember]);

  const target = selectedMember?.id ?? stack.events[0].id;
  const handlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({ click: () => onSelect(target) }), [onSelect, target]);
  const label = `${count} events at this location`;

  return (
    <Marker
      position={stack.coords}
      icon={icon}
      opacity={anyMatch ? 1 : DIMMED_OPACITY}
      zIndexOffset={selectedMember ? 1000 : anyMatch ? 50 : -200}
      eventHandlers={handlers}
      keyboard
      title={label}
      alt={label}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        <span className="tt-title">{label}</span>
        {stack.events.map((e) => (
          <span key={e.id} className="tt-meta">
            {e.floor_level === null || e.floor_level === '' ? '?' : formatFloorShort(e.floor_level)} · {e.title} ·{' '}
            {phaseLabel(e)}
          </span>
        ))}
      </Tooltip>
    </Marker>
  );
}

export const FloorStackMarker = memo(FloorStackMarkerImpl);
