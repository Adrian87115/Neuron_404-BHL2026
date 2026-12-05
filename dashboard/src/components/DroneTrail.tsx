import { memo, useMemo } from 'react';
import { CircleMarker, Polyline, Tooltip } from 'react-leaflet';
import type { Drone, LatLng } from '../types';
import { TONE_COLOR, droneStatusTone } from '../map/icons';
import { breadcrumbLabelIndices, formatSimSeconds } from '../map/overlays';

export type OverlayEmphasis = 'dim' | 'normal' | 'strong';

export interface DroneTrailProps {
  drone: Drone;
}

const OFFLINE_DOT = '#5f6368';

/**
 * Offline recon trail for the SELECTED drone: a dashed polyline along
 * `offline_replay_trail`, with a breadcrumb dot per point. Evenly spaced dots
 * (always the first and last) and dots with a note carry a permanent sim-time
 * label ("18:16:10 · Signal lost", or "T+44s" for relative sim time); the others show theirs on hover. A Leaflet layer
 * holds a single tooltip, hence one or the other per dot. Offline dots are grey.
 */
function DroneTrailImpl({ drone }: DroneTrailProps) {
  const color = TONE_COLOR[droneStatusTone(drone.status)];
  const points = drone.offline_replay_trail;
  const positions = useMemo<LatLng[]>(() => points.map((p) => p.coords), [points]);
  const labelled = useMemo(() => {
    const set = breadcrumbLabelIndices(points.length);
    points.forEach((p, i) => p.note && set.add(i));
    return set;
  }, [points]);

  if (points.length === 0) return null;

  return (
    <>
      {points.length > 1 && (
        <Polyline
          positions={positions}
          interactive={false}
          pathOptions={{ color, weight: 3, opacity: 0.9, dashArray: '6 6', lineCap: 'round', lineJoin: 'round' }}
        />
      )}
      {points.map((p, i) => {
        const time = formatSimSeconds(p.t, p.time) ?? `#${i + 1}`;
        const last = i === points.length - 1;
        return (
          <CircleMarker
            key={`${drone.id}:${i}:${p.t ?? ''}`}
            center={p.coords}
            radius={last ? 5 : 4}
            pathOptions={{
              color: p.offline ? OFFLINE_DOT : color,
              weight: 2,
              fillColor: p.offline ? '#e8eaed' : '#fff',
              fillOpacity: 1,
            }}
          >
            {labelled.has(i) ? (
              <Tooltip
                key="label"
                permanent
                direction="right"
                offset={[6, 0]}
                className={`crumb-tooltip${p.offline ? ' is-offline' : ''}`}
                opacity={1}
              >
                {p.note ? `${time} · ${p.note}` : time}
              </Tooltip>
            ) : (
              <Tooltip key="hover" direction="top" className="map-tooltip" opacity={1}>
                <span className="tt-title">
                  {drone.name} · {time}
                </span>
                <span className="tt-meta">{p.offline ? 'Recorded offline, replayed' : 'Live position'}</span>
              </Tooltip>
            )}
          </CircleMarker>
        );
      })}
    </>
  );
}

export const DroneTrail = memo(DroneTrailImpl);
