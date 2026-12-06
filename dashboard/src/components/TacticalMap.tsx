import { useCallback, useEffect, useMemo, useRef } from 'react';
import L from 'leaflet';
import { MapContainer, ZoomControl, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import type { DiscoveryPulse, DisasterEvent, Drone, LatLng, Lens, MapLayers, MapTool, Selection } from '../types';
import { ProceduralTileLayer, setOsmBasemap } from '../map/ProceduralTileLayer';
import { loadOsmBasemap } from '../map/osmBasemap';
import { MAP_CENTER, MAP_ZOOM } from '../map/basemapGeometry';
import { groupColocated } from '../map/overlays';
import { eventOpacity, isDangerLens } from '../lens';
import { EventMarker } from './EventMarker';
import { DangerStackMarker } from './DangerStackMarker';
import { DroneMarker } from './DroneMarker';
import { DroneTrail, type OverlayEmphasis } from './DroneTrail';
import { SwarmOverlay } from './SwarmOverlay';
import { DroneHeadings } from './DroneHeadings';
import { MapToolLayer } from './MapToolLayer';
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
  /** Active map tool (place a waypoint / draw a patrol area), if any. */
  tool?: MapTool | null;
  /** Drone steering from the map; absent = read-only headings. */
  onSetWaypoint?: (droneIds: string[], coords: LatLng) => void;
  onSetArea?: (droneIds: string[], bounds: [LatLng, LatLng]) => void;
}

/** Adds the offline procedural basemap once. */
function OfflineBasemap() {
  const map = useMap();
  useEffect(() => {
    const layer = new ProceduralTileLayer({ zIndex: 1 });
    layer.addTo(map);
    // The real streets of the scene's part of Warsaw (OpenStreetMap), when the cut-out is there.
    let credit: L.Control.Attribution | null = null;
    let live = true;
    loadOsmBasemap().then((osm) => {
      if (!live || !osm) return;
      setOsmBasemap(osm);
      layer.redraw();
      credit = L.control.attribution({ prefix: false, position: 'bottomleft' }).addAttribution(osm.attribution);
      credit.addTo(map);
    });
    return () => {
      live = false;
      credit?.remove();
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

/**
 * Once, when the first dangers or drones arrive, fit the view to them, so the
 * map opens on the mission wherever the agent's coordinates are.
 */
function FitToFirstData({ points }: { points: LatLng[] }) {
  const map = useMap();
  const done = useRef(false);
  useEffect(() => {
    if (done.current || points.length === 0) return;
    done.current = true;
    if (points.length === 1) map.setView(points[0], Math.max(map.getZoom(), 16));
    else map.fitBounds(L.latLngBounds(points), { padding: [80, 80], maxZoom: 17 });
  }, [map, points]);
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
  tool = null,
  onSetWaypoint,
  onSetArea,
}: TacticalMapProps) {
  const selectedEventId = selection?.kind === 'event' ? selection.id : null;
  const selectedDroneId = selection?.kind === 'drone' ? selection.id : null;

  const { singles, stacks } = useMemo(
    () => (layers.stacks ? groupColocated(events) : { singles: events, stacks: [] }),
    [events, layers.stacks],
  );
  const allPoints = useMemo(() => [...events.map((e) => e.coords), ...drones.map((d) => d.coords)], [events, drones]);

  // Drones step back while a danger-type filter is active.
  const droneLensDim = isDangerLens(lens);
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
      <FitToFirstData points={allPoints} />

      {/* Vector overlays (canvas) sit below all markers. */}
      <SwarmOverlay
        drones={drones}
        events={events}
        showLinks={layers.swarmLinks}
        showScan={layers.scanRadius}
        emphasisFor={emphasisFor}
      />
      {/* Where each drone is flying and the area it was told to patrol. */}
      {layers.headings && (
        <DroneHeadings
          drones={drones}
          emphasisFor={emphasisFor}
          onMoveWaypoint={onSetWaypoint ? (id, coords) => onSetWaypoint([id], coords) : undefined}
          onMoveArea={onSetArea}
        />
      )}
      {onSetWaypoint && onSetArea && <MapToolLayer tool={tool} onWaypoint={onSetWaypoint} onArea={onSetArea} />}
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
        <DangerStackMarker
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
