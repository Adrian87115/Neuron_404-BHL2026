import { useEffect } from 'react';
import { MapContainer, ZoomControl, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import type { DisasterEvent, Drone, LatLng, Lens, Selection } from '../types';
import { ProceduralTileLayer } from '../map/ProceduralTileLayer';
import { MAP_CENTER, MAP_ZOOM } from '../map/basemapGeometry';
import { eventOpacity } from '../lens';
import { EventMarker } from './EventMarker';
import { DroneMarker } from './DroneMarker';
import './TacticalMap.css';

export interface FocusRequest {
  coords: LatLng;
  /** Changes on every request so repeated focus on the same point still flies. */
  nonce: number;
}

export interface TacticalMapProps {
  events: DisasterEvent[];
  drones: Drone[];
  lens: Lens;
  selection: Selection | null;
  focus: FocusRequest | null;
  onSelectEvent: (id: string) => void;
  onSelectDrone: (id: string) => void;
}

/** Adds the offline procedural basemap once. */
function OfflineBasemap() {
  const map = useMap();
  useEffect(() => {
    const layer = new ProceduralTileLayer({ zIndex: 1 });
    layer.addTo(map);
    return () => {
      layer.remove();
    };
  }, [map]);
  return null;
}

/** Smoothly pans to a requested point (search results, drawer links). */
function MapFocus({ focus }: { focus: FocusRequest | null }) {
  const map = useMap();
  useEffect(() => {
    if (!focus) return;
    map.flyTo(focus.coords, Math.max(map.getZoom(), 16), { duration: 0.6 });
  }, [map, focus]);
  return null;
}

export function TacticalMap({
  events,
  drones,
  lens,
  selection,
  focus,
  onSelectEvent,
  onSelectDrone,
}: TacticalMapProps) {
  const selectedEventId = selection?.kind === 'event' ? selection.id : null;
  const selectedDroneId = selection?.kind === 'drone' ? selection.id : null;

  return (
    <MapContainer
      className="tactical-map"
      center={MAP_CENTER}
      zoom={MAP_ZOOM}
      minZoom={12}
      maxZoom={19}
      zoomControl={false}
      attributionControl={false}
      preferCanvas
      worldCopyJump={false}
    >
      <OfflineBasemap />
      <ZoomControl position="bottomright" />
      <MapFocus focus={focus} />

      {events.map((event) => (
        <EventMarker
          key={event.id}
          event={event}
          opacity={eventOpacity(event, lens)}
          selected={event.id === selectedEventId}
          onSelect={onSelectEvent}
        />
      ))}

      {drones.map((drone) => (
        <DroneMarker
          key={drone.id}
          drone={drone}
          emphasized={lens === 'drones'}
          selected={drone.id === selectedDroneId}
          onSelect={onSelectDrone}
        />
      ))}
    </MapContainer>
  );
}
