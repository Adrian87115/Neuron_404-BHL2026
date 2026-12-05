import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { Drone } from '../types';
import { DroneIcon, TONE_COLOR, batteryTone, droneStatusTone, escapeHtml, iconMarkup } from '../map/icons';
import './markers.css';

export interface DroneMarkerProps {
  drone: Drone;
  /** Emphasized when the "Drones" lens is active. */
  emphasized: boolean;
  selected: boolean;
  onSelect: (id: string) => void;
}

const SIZE: L.PointTuple = [36, 36];
const ANCHOR: L.PointTuple = [18, 18];

/**
 * Round drone badge with a battery ring and name label. Designed to be extended
 * with replay trails (offline_replay_trail) as sibling layers in a later task.
 */
function DroneMarkerImpl({ drone, emphasized, selected, onSelect }: DroneMarkerProps) {
  const { id, name, status } = drone;
  // Quantize battery to 5% steps so the icon is not rebuilt on every tiny change.
  const battery = Math.round(drone.battery_pct / 5) * 5;

  const icon = useMemo(() => {
    const statusColor = TONE_COLOR[droneStatusTone(status)];
    const batteryColor = TONE_COLOR[batteryTone(battery)];
    const cls = ['drone-marker', selected && 'is-selected', emphasized && 'is-emphasized']
      .filter(Boolean)
      .join(' ');
    const html =
      `<div class="${cls}" style="--status:${statusColor};--battery:${batteryColor};--battery-pct:${battery}">` +
      `<div class="drone-ring"><div class="drone-core">${iconMarkup(DroneIcon)}</div></div>` +
      `<span class="drone-label">${escapeHtml(name)}</span>` +
      `</div>`;
    return L.divIcon({ html, className: 'drone-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -18] });
  }, [name, status, battery, selected, emphasized]);

  const handlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({ click: () => onSelect(id) }), [id, onSelect]);

  return (
    <Marker
      position={drone.coords}
      icon={icon}
      zIndexOffset={selected ? 1100 : emphasized ? 900 : 100}
      eventHandlers={handlers}
      keyboard
      title={name}
      alt={name}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        {name} · {status}
      </Tooltip>
    </Marker>
  );
}

export const DroneMarker = memo(DroneMarkerImpl);
