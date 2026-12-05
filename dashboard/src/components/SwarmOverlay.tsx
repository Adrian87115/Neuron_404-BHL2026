import { Fragment, memo } from 'react';
import { Circle, Polyline } from 'react-leaflet';
import type { DisasterEvent, Drone } from '../types';
import { TONE_COLOR, droneStatusTone } from '../map/icons';
import { DEFAULT_SCAN_RADIUS_M, isDroneActive, isDroneOffline } from '../map/overlays';
import type { OverlayEmphasis } from './DroneTrail';

export interface SwarmOverlayProps {
  drones: Drone[];
  events: DisasterEvent[];
  showLinks: boolean;
  showScan: boolean;
  emphasisFor: (droneId: string) => OverlayEmphasis;
}

const ALPHA: Record<OverlayEmphasis, number> = { dim: 0.3, normal: 0.8, strong: 1 };

/**
 * Autonomous swarm layer: a subtle scan-radius circle (~150 m, or the drone's
 * scan_radius_m) around every active drone, and a dotted tasking line from each
 * drone to its assigned event. Drawn on the shared canvas renderer and
 * non-interactive.
 */
function SwarmOverlayImpl({ drones, events, showLinks, showScan, emphasisFor }: SwarmOverlayProps) {
  const byId = new Map(events.map((e) => [e.id, e]));
  return (
    <>
      {drones.map((d) => {
        const color = TONE_COLOR[droneStatusTone(d.status)];
        const a = ALPHA[emphasisFor(d.id)];
        const offline = isDroneOffline(d);
        const target = d.assigned_event_id ? byId.get(d.assigned_event_id) : undefined;
        return (
          <Fragment key={d.id}>
            {showScan && isDroneActive(d) && (
              <Circle
                center={d.coords}
                radius={d.scan_radius_m ?? DEFAULT_SCAN_RADIUS_M}
                interactive={false}
                pathOptions={{
                  color,
                  weight: 1,
                  opacity: 0.35 * a,
                  fillColor: color,
                  fillOpacity: 0.06 * a,
                }}
              />
            )}
            {showLinks && target && (
              <Polyline
                positions={[d.coords, target.coords]}
                interactive={false}
                pathOptions={{
                  color: offline ? '#9aa0a6' : color,
                  weight: 2,
                  opacity: 0.75 * a,
                  dashArray: '1 6',
                  lineCap: 'round',
                }}
              />
            )}
          </Fragment>
        );
      })}
    </>
  );
}

export const SwarmOverlay = memo(SwarmOverlayImpl);
