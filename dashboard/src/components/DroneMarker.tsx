import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Tooltip } from 'react-leaflet';
import type { Drone } from '../types';
import { DroneIcon, TONE_COLOR, batteryTone, droneStatusTone, escapeHtml, iconMarkup } from '../map/icons';
import { hasReplayTrail, isDroneOffline } from '../map/overlays';
import './markers.css';

export interface DroneMarkerProps {
  drone: Drone;
  /** Emphasized when the "Drones" lens is active. */
  emphasized: boolean;
  selected: boolean;
  onSelect: (id: string) => void;
  /** Dimmed by a role lens that isn't about drones. */
  dimmed?: boolean;
}

const SIZE: L.PointTuple = [36, 36];
const ANCHOR: L.PointTuple = [18, 18];

/**
 * Round drone badge with a battery ring and name label. When the drone has lost
 * its link it is drawn as a dashed "last known position" (LKP) ghost; its recon
 * trail is drawn by <DroneTrail> while the drone is selected; REC marks drones that have one.
 */
function DroneMarkerImpl({ drone, emphasized, selected, onSelect, dimmed = false }: DroneMarkerProps) {
  const { id, name, status } = drone;
  // Quantize battery to 5% steps so the icon is not rebuilt on every tiny change.
  const battery = Math.round(drone.battery_pct / 5) * 5;
  const offline = isDroneOffline(drone);
  const replay = hasReplayTrail(drone);

  const icon = useMemo(() => {
    const statusColor = TONE_COLOR[droneStatusTone(status)];
    const batteryColor = TONE_COLOR[batteryTone(battery)];
    const cls = [
      'drone-marker',
      selected && 'is-selected',
      emphasized && 'is-emphasized',
      offline && 'is-offline',
    ]
      .filter(Boolean)
      .join(' ');
    const label = offline ? `${escapeHtml(name)} · LKP` : escapeHtml(name);
    const html =
      `<div class="${cls}" style="--status:${statusColor};--battery:${batteryColor};--battery-pct:${battery}">` +
      `<div class="drone-ring"><div class="drone-core">${iconMarkup(DroneIcon)}</div></div>` +
      (replay ? '<span class="drone-replay" title="Has a recon trail: select to show it">REC</span>' : '') +
      `<span class="drone-label">${label}</span>` +
      `</div>`;
    return L.divIcon({ html, className: 'drone-icon', iconSize: SIZE, iconAnchor: ANCHOR, tooltipAnchor: [0, -18] });
  }, [name, status, battery, selected, emphasized, offline, replay]);

  const handlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({ click: () => onSelect(id) }), [id, onSelect]);

  return (
    <Marker
      position={drone.coords}
      icon={icon}
      opacity={dimmed && !selected ? 0.55 : 1}
      zIndexOffset={selected ? 1100 : emphasized ? 900 : 100}
      eventHandlers={handlers}
      keyboard
      title={name}
      alt={name}
    >
      <Tooltip direction="top" className="map-tooltip" opacity={1}>
        <span className="tt-title">{name}</span>
        <span className="tt-meta">
          {offline ? 'Link lost — last known position' : status}
          {replay && ` · ${drone.offline_replay_trail.length} trail pts${selected ? '' : ' (select to show)'}`}
        </span>
      </Tooltip>
    </Marker>
  );
}

export const DroneMarker = memo(DroneMarkerImpl);
