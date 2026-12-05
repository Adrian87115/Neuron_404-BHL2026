import { memo, useMemo } from 'react';
import { CircleMarker, Polyline } from 'react-leaflet';
import type { Drone, LatLng } from '../types';
import { TONE_COLOR, droneStatusTone } from '../map/icons';
import { trailSegments } from '../map/overlays';

export type OverlayEmphasis = 'dim' | 'normal' | 'strong';

export interface DroneTrailProps {
  drone: Drone;
  emphasis: OverlayEmphasis;
}

/** Number of opacity steps the trail fades through (one canvas path per step). */
const FADE_BUCKETS = 6;
const OFFLINE_COLOR = '#5f6368';
const EMPHASIS_ALPHA: Record<OverlayEmphasis, number> = { dim: 0.3, normal: 0.85, strong: 1 };

/**
 * Recon trail from `offline_replay_trail` to the drone's current position.
 * Older segments fade out; segments recorded while the drone had no link are
 * dashed grey (replayed once it reconnected). Segments are bucketed by age so
 * a trail is at most ~2×FADE_BUCKETS canvas paths, regardless of length.
 * Non-interactive, so it never steals clicks from markers.
 */
function DroneTrailImpl({ drone, emphasis }: DroneTrailProps) {
  const color = TONE_COLOR[droneStatusTone(drone.status)];
  const alpha = EMPHASIS_ALPHA[emphasis];
  const weight = emphasis === 'strong' ? 4 : 3;

  const buckets = useMemo(() => {
    const out = new Map<string, { offline: boolean; level: number; lines: LatLng[][] }>();
    for (const seg of trailSegments(drone)) {
      const level = Math.min(FADE_BUCKETS - 1, Math.floor(seg.age * FADE_BUCKETS));
      const key = `${seg.offline ? 'off' : 'on'}-${level}`;
      let b = out.get(key);
      if (!b) out.set(key, (b = { offline: seg.offline, level, lines: [] }));
      b.lines.push(seg.points);
    }
    return [...out.entries()];
  }, [drone]);

  if (buckets.length === 0) return null;
  const start = drone.offline_replay_trail[0]?.coords;

  return (
    <>
      {buckets.map(([key, b]) => {
        const fade = 0.15 + (0.85 * (b.level + 1)) / FADE_BUCKETS;
        return (
          <Polyline
            key={key}
            positions={b.lines}
            interactive={false}
            pathOptions={{
              color: b.offline ? OFFLINE_COLOR : color,
              weight: b.offline ? weight - 0.5 : weight,
              opacity: fade * alpha,
              dashArray: b.offline ? '3 7' : undefined,
              lineCap: 'round',
              lineJoin: 'round',
            }}
          />
        );
      })}
      {start && (
        <CircleMarker
          center={start}
          radius={3.5}
          interactive={false}
          pathOptions={{ color, weight: 2, fillColor: '#fff', fillOpacity: alpha, opacity: 0.6 * alpha }}
        />
      )}
    </>
  );
}

export const DroneTrail = memo(DroneTrailImpl);
