import { useEffect, useRef, useState } from 'react';
import type { DisasterEvent, DiscoveryPulse, Drone } from '../types';
import { swarmIndex } from '../map/overlays';

/** How long a discovery ripple stays on the map. */
export const DISCOVERY_PULSE_MS = 8000;

/**
 * Watches successive bridge states for new swarm discoveries: a drone adding an
 * event to its found_history, or a brand-new event appearing. The first state
 * received is treated as the baseline, so a page reload doesn't ripple everything.
 */
export function useDiscoveries(events: DisasterEvent[], drones: Drone[], ready: boolean): Map<string, DiscoveryPulse> {
  const [pulses, setPulses] = useState<Map<string, DiscoveryPulse>>(() => new Map());
  const seenPairs = useRef<Set<string> | null>(null);
  const seenEvents = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (!ready) return;
    const index = swarmIndex(events, drones);
    const pairs = new Set<string>();
    for (const [eventId, droneIds] of index) for (const d of droneIds) pairs.add(`${d}|${eventId}`);
    const eventIds = new Set(events.map((e) => e.id));

    if (seenPairs.current === null) {
      seenPairs.current = pairs;
      seenEvents.current = eventIds;
      return;
    }

    const fresh = new Map<string, Set<string>>();
    const mark = (eventId: string, droneId?: string) => {
      if (!eventIds.has(eventId)) return;
      let set = fresh.get(eventId);
      if (!set) fresh.set(eventId, (set = new Set()));
      if (droneId) set.add(droneId);
    };
    for (const p of pairs) {
      if (seenPairs.current.has(p)) continue;
      const [droneId, eventId] = p.split('|');
      mark(eventId, droneId);
    }
    for (const id of eventIds) if (!seenEvents.current.has(id)) mark(id);
    // Remember everything seen so far (union), so a pair that flickers out and back doesn't re-pulse.
    for (const p of pairs) seenPairs.current.add(p);
    for (const id of eventIds) seenEvents.current.add(id);

    if (fresh.size === 0) return;
    const now = Date.now();
    setPulses((prev) => {
      const next = new Map(prev);
      for (const [eventId, droneIds] of fresh) {
        const credited = droneIds.size ? [...droneIds] : (index.get(eventId) ?? []);
        next.set(eventId, { eventId, droneIds: credited, at: now });
      }
      return next;
    });
  }, [events, drones, ready]);

  // Expire pulses.
  useEffect(() => {
    if (pulses.size === 0) return;
    const oldest = Math.min(...[...pulses.values()].map((p) => p.at));
    const wait = Math.max(50, oldest + DISCOVERY_PULSE_MS - Date.now());
    const timer = setTimeout(() => {
      const now = Date.now();
      setPulses((prev) => {
        const next = new Map([...prev].filter(([, p]) => now - p.at < DISCOVERY_PULSE_MS));
        return next.size === prev.size ? prev : next;
      });
    }, wait);
    return () => clearTimeout(timer);
  }, [pulses]);

  return pulses;
}
