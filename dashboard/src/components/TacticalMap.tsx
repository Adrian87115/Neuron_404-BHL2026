import { useCallback, useEffect, useMemo } from 'react';
import { MapContainer, ZoomControl, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import type { DiscoveryPulse, DisasterEvent, Drone, LatLng, Lens, MapLayers, Selection } from '../types';
import { ProceduralTileLayer } from '../map/ProceduralTileLayer';
import { MAP_CENTER, MAP_ZOOM } from '../map/basemapGeometry';
import { groupFloorStacks } from '../map/overlays';
import { eventOpacity } from '../lens';
import { EventMarker } from './EventMarker';
import { FloorStackMarker } from './FloorStackMarker';
import { DroneMarker } from './DroneMarker';
import { DroneTrail, type OverlayEmphasis } from './DroneTrail';
import { SwarmOverlay } from './SwarmOverlay';
import { DiscoveryPing } from './DiscoveryPing';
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
  /** eventId → drone IDs that found it. */
  swarm: Map<string, string[]>;
  /** Fresh discoveries (new event IDs since the previous poll) to radar-ping. */
  pulses: Map<string, DiscoveryPulse>;
  layers: MapLayers;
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

const EMPTY: string[] = [];

export function TacticalMap({
  events,
  drones,
  lens,
  selection,
  focus,
  onSelectEvent,
  onSelectDrone,
  swarm,
  pulses,
  layers,
}: TacticalMapProps) {
  const selectedEventId = selection?.kind === 'event' ? selection.id : null;
  const selectedDroneId = selection?.kind === 'drone' ? selection.id : null;

  const { singles, stacks } = useMemo(
    () => (layers.floorStacks ? groupFloorStacks(events) : { singles: events, stacks: [] }),
    [events, layers.floorStacks],
  );

  // How strongly drone overlays are drawn under the current lens.
  const droneLensDim = lens === 'medics' || lens === 'engineers';
  const selectedDrone = selectedDroneId ? drones.find((d) => d.id === selectedDroneId) ?? null : null;
  const eventIds = useMemo(() => new Set(events.map((e) => e.id)), [events]);
  const activePulses = useMemo(() => [...pulses.values()].filter((p) => eventIds.has(p.eventId)), [pulses, eventIds]);

  const emphasisFor = useCallback(
    (droneId: string): OverlayEmphasis => {
      if (droneId === selectedDroneId || lens === 'drones') return 'strong';
      return droneLensDim ? 'dim' : 'normal';
    },
    [selectedDroneId, lens, droneLensDim],
  );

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

      {/* Vector overlays (canvas) sit below all markers. */}
      <SwarmOverlay
        drones={drones}
        events={events}
        showLinks={layers.swarmLinks}
        showScan={layers.scanRadius}
        emphasisFor={emphasisFor}
      />
      {/* Offline recon trail: only for the selected drone, so the map stays readable. */}
      {layers.trails && selectedDrone && <DroneTrail key={selectedDrone.id} drone={selectedDrone} />}

      {singles.map((event) => (
        <EventMarker
          key={event.id}
          event={event}
          opacity={eventOpacity(event, lens)}
          selected={event.id === selectedEventId}
          onSelect={onSelectEvent}
          swarmCount={(swarm.get(event.id) ?? EMPTY).length}
          discovering={pulses.has(event.id)}
        />
      ))}

      {stacks.map((stack) => (
        <FloorStackMarker
          key={stack.id}
          stack={stack}
          lens={lens}
          selectedEventId={selectedEventId}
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
          dimmed={droneLensDim}
        />
      ))}

      {/* Radar ping + "NEW · D-01" tag on events that appeared since the previous poll. */}
      {activePulses.map((pulse) => (
        <DiscoveryPing key={`${pulse.eventId}:${pulse.at}`} pulse={pulse} />
      ))}
    </MapContainer>
  );
}
