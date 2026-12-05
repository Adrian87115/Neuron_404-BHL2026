import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { DisasterEvent } from '../types';
import { DroneIcon, TONE_COLOR, corroborationTone, escapeHtml, iconMarkup } from '../map/icons';
import { dangerInfo } from '../danger';
import { corroborationPhase, freshnessTone, isStale } from '../map/overlays';
import './markers.css';

export interface EventMarkerProps {
  event: DisasterEvent;
  /** 0–1: dimmed when a danger-type filter is active and this pin does not match it. */
  opacity: number;
  selected: boolean;
  onSelect: (id: string) => void;
  /** Number of swarm drones that found this event. */
  swarmCount?: number;
  /** True for a few seconds after the event first appears (the ping itself is <DiscoveryPing>). */
  discovering?: boolean;
}

// Pin head is centred at (24, 23) inside a 48×52 box; the pin tip is at (24, 43).
const SIZE: L.PointTuple = [48, 52];
const ANCHOR: L.PointTuple = [24, 43];

/** Freshness is quantized so the icon isn't rebuilt for every 1% change. */
export function quantizePct(pct: number, step = 5): number {
  return Math.round(pct / step) * step;
}

/** Shared HTML for the freshness ring (used by pins and danger stacks). */
export function freshnessVars(freshness: number): string {
  return `--fresh:${TONE_COLOR[freshnessTone(freshness)]};--fresh-pct:${freshness}`;
}

/** Ring markup shared by pins: outer = corroboration, inner = freshness. */
export function ringHtml(event: DisasterEvent): string {
  const phase = corroborationPhase(event.corroboration_state);
  const scan = quantizePct(event.scan_progress);
  return (
    `<span class="evt-ring-outer is-${phase}" style="--scan-pct:${scan}"></span>` +
    `<span class="evt-ring-inner${isStale(event.freshness_pct) ? ' is-stale' : ''}"></span>`
  );
}

/**
 * Teardrop pin for a danger:
 *   - glyph        = danger type (fire, collapse, hazmat, medical; ⚠ when unknown)
 *   - pin colour   = corroboration state (derived from confidence when the bridge sends none)
 *   - outer ring   = corroboration: dashed when unverified, a blue arc of scan_progress
 *                    while scanning, solid when confirmed, dashed purple on conflict
 *   - inner ring   = freshness_pct (dashed grey when stale)
 *   - top-right    = confidence %, top-left = conflict, right = swarm drones that found it
 */
function EventMarkerImpl({ event, opacity, selected, onSelect, swarmCount = 0, discovering = false }: EventMarkerProps) {
  const { id, title, danger_type, corroboration_state, conflict_flag } = event;
  const confidence = Math.round(event.confidence_pct);
  const hasConflict = Boolean(conflict_flag);
  const freshness = quantizePct(event.freshness_pct);
  const stale = isStale(event.freshness_pct);
  const phase = corroborationPhase(corroboration_state);
  const scan = quantizePct(event.scan_progress);

  const icon = useMemo(() => {
    const color = TONE_COLOR[corroborationTone(corroboration_state)];
    const cls = ['evt-marker', selected && 'is-selected', stale && 'is-stale', discovering && 'is-new']
      .filter(Boolean)
      .join(' ');
    const badge = confidence > 0 ? `<span class="evt-confidence">${confidence}%</span>` : '';
    const swarm =
      swarmCount > 0
        ? `<span class="evt-swarm" title="Found by ${swarmCount} drone${swarmCount === 1 ? '' : 's'}">${iconMarkup(DroneIcon)}<b>${swarmCount}</b></span>`
        : '';
    const html =
      `<div class="${cls}" data-event-id="${escapeHtml(id)}" style="--pin:${color};${freshnessVars(freshness)}">` +
      ringHtml(event) +
      `<div class="evt-pin"><span class="evt-glyph">${iconMarkup(dangerInfo(danger_type).icon)}</span></div>` +
      badge +
      (hasConflict ? '<span class="evt-conflict" title="Conflict">!</span>' : '') +
      swarm +
      `</div>`;
    return L.divIcon({ html, className: 'evt-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -44] });
    // `event` is read through ringHtml; phase, scan and freshness are its inputs.
  }, [id, danger_type, corroboration_state, phase, scan, confidence, hasConflict, selected, freshness, stale, swarmCount, discovering]);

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
        {dangerInfo(event.danger_type).label} · {phaseLabel(event)} · {Math.round(event.confidence_pct)}% confidence ·{' '}
        {stale ? 'stale' : 'fresh'} {Math.round(event.freshness_pct)}%
        {swarmCount > 0 && ` · found by ${swarmCount} drone${swarmCount === 1 ? '' : 's'}`}
      </span>
    </>
  );
}

export function phaseLabel(event: DisasterEvent): string {
  const phase = corroborationPhase(event.corroboration_state);
  if (phase === 'scanning') return 'Corroborating';
  return phase === 'unverified' ? 'Unverified' : phase === 'conflict' ? 'Conflict' : 'Confirmed';
}

export const EventMarker = memo(EventMarkerImpl);
