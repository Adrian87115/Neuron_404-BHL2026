import { useEffect, useState } from 'react';
import { Rectangle, useMap, useMapEvents } from 'react-leaflet';
import type { LatLng, MapTool } from '../types';

export interface MapToolLayerProps {
  tool: MapTool | null;
  onWaypoint: (droneIds: string[], coords: LatLng) => void;
  onArea: (droneIds: string[], bounds: [LatLng, LatLng]) => void;
}

/** Click = waypoint; press, drag and release = patrol area. Map panning is off while drawing an area. */
export function MapToolLayer({ tool, onWaypoint, onArea }: MapToolLayerProps) {
  const map = useMap();
  const [start, setStart] = useState<LatLng | null>(null);
  const [end, setEnd] = useState<LatLng | null>(null);

  useEffect(() => {
    if (!tool) return;
    const container = map.getContainer();
    container.classList.add('is-picking');
    if (tool.kind === 'area') {
      map.dragging.disable();
      map.boxZoom.disable();
    }
    return () => {
      container.classList.remove('is-picking');
      map.dragging.enable();
      map.boxZoom.enable();
      setStart(null);
      setEnd(null);
    };
  }, [map, tool]);

  useMapEvents({
    click(e) {
      if (tool?.kind === 'waypoint') onWaypoint(tool.droneIds, [e.latlng.lat, e.latlng.lng]);
    },
    mousedown(e) {
      if (tool?.kind !== 'area') return;
      const p: LatLng = [e.latlng.lat, e.latlng.lng];
      setStart(p);
      setEnd(p);
    },
    mousemove(e) {
      if (tool?.kind === 'area' && start) setEnd([e.latlng.lat, e.latlng.lng]);
    },
    mouseup(e) {
      if (tool?.kind !== 'area' || !start) return;
      const p: LatLng = [e.latlng.lat, e.latlng.lng];
      setStart(null);
      setEnd(null);
      // A plain click (no drag) is not an area.
      const a = map.latLngToContainerPoint(start);
      const b = map.latLngToContainerPoint(p);
      if (Math.abs(a.x - b.x) < 8 || Math.abs(a.y - b.y) < 8) return;
      onArea(tool.droneIds, [start, p]);
    },
  });

  if (tool?.kind !== 'area' || !start || !end) return null;
  return (
    <Rectangle
      bounds={[start, end]}
      interactive={false}
      pathOptions={{ color: '#1a73e8', weight: 2, dashArray: '8 6', fillColor: '#1a73e8', fillOpacity: 0.12 }}
    />
  );
}
