import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { DiscoveryPulse, FloorStack, Lens } from '../types';
import { TONE_COLOR, corroborationTone, escapeHtml, hazardIcon, iconMarkup } from '../map/icons';
import { isStale } from '../map/overlays';
import { DIMMED_OPACITY, eventOpacity } from '../lens';
import { formatFloorShort, freshnessVars, quantizePct } from './EventMarker';
import './markers.css';

export interface FloorStackMarkerProps {
  stack: FloorStack;
  lens: Lens;
  selectedEventId: string | null;
  swarm: Map<string, string[]>;
  pulses: Map<string, DiscoveryPulse>;
  onSelect: (eventId: string) => void;
}

/** Rows shown before collapsing into "+N more". */
const MAX_ROWS = 5;
const WIDTH = 112;
const HEAD_H = 22;
const ROW_H = 24;
const TAIL_H = 9;

/**
 * Co-located events (same structure, different floors) drawn as one vertical
 * stack, highest floor on top. Each floor row opens its own event.
 */
function FloorStackMarkerImpl({ stack, lens, selectedEventId, swarm, pulses, onSelect }: FloorStackMarkerProps) {
  const shown = stack.events.slice(0, MAX_ROWS);
  const hidden = stack.events.length - shown.length;

  // Everything that changes the icon, as one string, so useMemo can compare cheaply.
  const signature = shown
    .map((e) =>
      [
        e.id,
        e.floor_level,
        e.hazard_type,
        e.corroboration_state,
        quantizePct(e.freshness_pct),
        Boolean(e.conflict_flag),
        swarm.get(e.id)?.length ?? 0,
        pulses.has(e.id),
        eventOpacity(e, lens),
        e.id === selectedEventId,
      ].join('~'),
    )
    .join('|');

  const anySelected = stack.events.some((e) => e.id === selectedEventId);
  const anyNew = stack.events.some((e) => pulses.has(e.id));
  const allDimmed = stack.events.every((e) => eventOpacity(e, lens) < 1);

  const icon = useMemo(() => {
    const rows = shown
      .map((e) => {
        const tone = TONE_COLOR[corroborationTone(e.corroboration_state)];
        const fresh = quantizePct(e.freshness_pct);
        const count = swarm.get(e.id)?.length ?? 0;
        const cls = [
          'stack-row',
          e.id === selectedEventId && 'is-selected',
          eventOpacity(e, lens) < 1 && 'is-dimmed',
          isStale(e.freshness_pct) && 'is-stale',
          pulses.has(e.id) && 'is-new',
        ]
          .filter(Boolean)
          .join(' ');
        const floor = e.floor_level === null || e.floor_level === '' ? '?' : formatFloorShort(e.floor_level);
        return (
          `<div class="${cls}" data-event-id="${escapeHtml(e.id)}" title="${escapeHtml(e.title)}" style="--pin:${tone};${freshnessVars(fresh)}">` +
          `<span class="stack-floor">${escapeHtml(floor)}</span>` +
          `<span class="stack-glyph">${iconMarkup(hazardIcon(e.hazard_type))}</span>` +
          `<span class="stack-fresh"><i></i></span>` +
          (e.conflict_flag ? '<span class="stack-flag">!</span>' : '') +
          (count > 0 ? `<span class="stack-count">${count}</span>` : '') +
          `</div>`
        );
      })
      .join('');
    const more = hidden > 0 ? `<div class="stack-more" data-event-id="${escapeHtml(stack.events[MAX_ROWS].id)}">+${hidden} more</div>` : '';
    const html =
      `<div class="stack-marker${anySelected ? ' is-selected' : ''}${anyNew ? ' is-discovering' : ''}${allDimmed ? ' all-dimmed' : ''}">` +
      `<div class="stack-card">` +
      `<div class="stack-head">${iconMarkup(hazardIcon('building'))}<span>${stack.events.length} floors</span></div>` +
      rows +
      more +
      `</div><div class="stack-tail"></div></div>`;
    const height = HEAD_H + shown.length * ROW_H + (hidden > 0 ? 18 : 0) + TAIL_H + 6;
    return L.divIcon({
      html,
      className: 'stack-icon',
      iconSize: [WIDTH, height],
      iconAnchor: [WIDTH / 2, height],
      tooltipAnchor: [0, -height],
    });
    // `signature` captures every per-row input used above.
  }, [signature, hidden, anySelected, anyNew, allDimmed]);

  const topId = stack.events[0].id;
  const handlers = useMemo<L.LeafletEventHandlerFnMap>(
    () => ({
      click: (e: L.LeafletMouseEvent) => {
        const target = e.originalEvent?.target as Element | null;
        const row = target?.closest?.('[data-event-id]') as HTMLElement | null;
        onSelect(row?.dataset.eventId ?? topId);
      },
    }),
    [onSelect, topId],
  );

  return (
    <Marker
      position={stack.coords}
      icon={icon}
      opacity={allDimmed ? DIMMED_OPACITY : 1}
      zIndexOffset={anySelected ? 1000 : anyNew ? 800 : allDimmed ? -200 : 50}
      eventHandlers={handlers}
      keyboard
      title={`${stack.events.length} co-located reports`}
      alt={`${stack.events.length} co-located reports`}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        <span className="tt-title">Same structure · {stack.events.length} reports</span>
        <span className="tt-meta">Click a floor to open it</span>
      </Tooltip>
    </Marker>
  );
}

export const FloorStackMarker = memo(FloorStackMarkerImpl);
