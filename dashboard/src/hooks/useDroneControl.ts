import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { boxPayload, sendOperatorAction, type OperatorActionType } from '../api';
import type { Drone, LatLng, MapTool } from '../types';

/** How long a dragged / placed position is shown before the bridge state takes over again. */
const OVERRIDE_MS = 5000;
const NOTICE_MS = 3500;

export interface Notice {
  text: string;
  error?: boolean;
}

export interface DroneControl {
  tool: MapTool | null;
  startTool: (kind: MapTool['kind'], droneIds: string[]) => void;
  cancelTool: () => void;
  setWaypoint: (droneIds: string[], coords: LatLng) => void;
  clearWaypoint: (droneIds: string[]) => void;
  setArea: (droneIds: string[], bounds: [LatLng, LatLng]) => void;
  clearArea: (droneIds: string[]) => void;
  notice: Notice | null;
  /** Drones with the operator's latest edits applied, until the agent confirms them through the bridge. */
  apply: (drones: Drone[]) => Drone[];
}

type Override =
  | { kind: 'waypoint'; coords: LatLng | null; until: number }
  | { kind: 'area'; bounds: [LatLng, LatLng] | null; until: number };

/**
 * Map editing of drone waypoints and patrol areas. Every edit is sent to the bridge as an operator action
 * (the agent applies it to the drones); the edit is shown right away and for a few seconds after, so the
 * marker doesn't jump back while the agent picks it up.
 */
export function useDroneControl(names: Map<string, string>): DroneControl {
  const [tool, setTool] = useState<MapTool | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [overrides, setOverrides] = useState<Map<string, Override>>(new Map());
  const noticeTimer = useRef<number | undefined>(undefined);

  const say = useCallback((text: string, error = false) => {
    setNotice({ text, error });
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(null), NOTICE_MS);
  }, []);

  // Drop expired overrides.
  useEffect(() => {
    if (overrides.size === 0) return;
    const next = Math.min(...[...overrides.values()].map((o) => o.until));
    const timer = window.setTimeout(() => {
      const now = Date.now();
      setOverrides((prev) => new Map([...prev].filter(([, o]) => o.until > now)));
    }, Math.max(0, next - Date.now()) + 20);
    return () => window.clearTimeout(timer);
  }, [overrides]);

  const label = useCallback((ids: string[]) => ids.map((id) => names.get(id) ?? id).join(', '), [names]);

  const send = useCallback(
    (type: OperatorActionType, ids: string[], payload: Record<string, unknown>, done: string, edit?: Override['kind'], value?: unknown) => {
      if (edit) {
        const until = Date.now() + OVERRIDE_MS;
        setOverrides((prev) => {
          const next = new Map(prev);
          for (const id of ids) {
            next.set(`${edit}:${id}`, edit === 'waypoint'
              ? { kind: 'waypoint', coords: value as LatLng | null, until }
              : { kind: 'area', bounds: value as [LatLng, LatLng] | null, until });
          }
          return next;
        });
      }
      sendOperatorAction(type, ids, payload)
        .then(() => say(`${done} · ${label(ids)}`))
        .catch((err: unknown) => say(`Not sent: ${err instanceof Error ? err.message : String(err)}`, true));
    },
    [label, say],
  );

  const startTool = useCallback((kind: MapTool['kind'], droneIds: string[]) => setTool({ kind, droneIds }), []);
  const cancelTool = useCallback(() => setTool(null), []);

  const setWaypoint = useCallback(
    (ids: string[], coords: LatLng) => {
      setTool(null);
      send('SET_WAYPOINT', ids, { lat: coords[0], lon: coords[1] }, 'Waypoint sent', 'waypoint', coords);
    },
    [send],
  );
  const clearWaypoint = useCallback(
    (ids: string[]) => send('CLEAR_WAYPOINT', ids, {}, 'Waypoint removed', 'waypoint', null),
    [send],
  );
  const setArea = useCallback(
    (ids: string[], bounds: [LatLng, LatLng]) => {
      setTool(null);
      const box = boxPayload(bounds);
      const normalized: [LatLng, LatLng] = [[box.lat_min, box.lon_min], [box.lat_max, box.lon_max]];
      send('SET_PATROL_AREA', ids, box, 'Patrol area sent', 'area', normalized);
    },
    [send],
  );
  const clearArea = useCallback(
    (ids: string[]) => send('CLEAR_PATROL_AREA', ids, {}, 'Patrolling the whole area', 'area', null),
    [send],
  );

  const apply = useCallback(
    (drones: Drone[]) =>
      overrides.size === 0
        ? drones
        : drones.map((d) => {
            const wp = overrides.get(`waypoint:${d.id}`);
            const area = overrides.get(`area:${d.id}`);
            if (!wp && !area) return d;
            const next = { ...d };
            if (wp?.kind === 'waypoint') next.target = wp.coords ? { coords: wp.coords, kind: 'operator' } : null;
            if (area?.kind === 'area') {
              next.patrol_area = area.bounds ? { label: d.patrol_area?.label ?? '', bounds: area.bounds } : null;
            }
            return next;
          }),
    [overrides],
  );

  return useMemo(
    () => ({ tool, startTool, cancelTool, setWaypoint, clearWaypoint, setArea, clearArea, notice, apply }),
    [tool, startTool, cancelTool, setWaypoint, clearWaypoint, setArea, clearArea, notice, apply],
  );
}
