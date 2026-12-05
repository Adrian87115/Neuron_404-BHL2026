import { memo, useMemo } from 'react';
import L from 'leaflet';
import { Marker } from 'react-leaflet';
import type { DiscoveryPulse } from '../types';
import { escapeHtml } from '../map/icons';
import './markers.css';

const SIZE: L.PointTuple = [120, 120];
const ANCHOR: L.PointTuple = [60, 60];

/** "NEW · D-01", or "NEW · RADIO DISPATCH" for a non-drone source, or just "NEW". */
export function pingLabel(pulse: DiscoveryPulse): string {
  const who = pulse.droneIds[0];
  return who ? `NEW · ${who.replace(/_/g, ' ')}` : 'NEW';
}

/**
 * Expanding radar-ping rings plus a brief "NEW · D-01" tag at a newly
 * discovered event. Purely decorative: not interactive, never steals clicks.
 */
function DiscoveryPingImpl({ pulse }: { pulse: DiscoveryPulse }) {
  const label = pingLabel(pulse);
  const icon = useMemo(
    () =>
      L.divIcon({
        html:
          '<div class="ping"><span class="ping-ring"></span><span class="ping-ring"></span><span class="ping-ring"></span>' +
          `<span class="ping-tag">${escapeHtml(label)}</span></div>`,
        className: 'ping-icon',
        iconSize: SIZE,
        iconAnchor: ANCHOR,
      }),
    [label],
  );
  return <Marker position={pulse.coords} icon={icon} interactive={false} keyboard={false} zIndexOffset={1500} />;
}

export const DiscoveryPing = memo(DiscoveryPingImpl);
