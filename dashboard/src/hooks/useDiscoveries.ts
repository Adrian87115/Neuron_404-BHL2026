import { useEffect, useRef, useState } from 'react';
import type { DisasterEvent, DiscoveryPulse, Drone } from '../types';
import { discoveryCredit } from '../map/overlays';

/** How long a discovery ping stays on the map. */
export const DISCOVERY_PULSE_MS = 8000;

/**
 * Detects event IDs that are in this poll's `events` but were not in the
 * previous poll's, and returns them as short-lived pings. The first state
 * received is only a baseline, so loading the page doesn't ping everything.
 * Comparing with the previous poll (not "ever seen") means hazards found
 * again after a simulation loop reset ping again.
 */
export function useDiscoveries(events: DisasterEvent[], drones: Drone[], ready: boolean): Map<string, DiscoveryPulse> {
  const [pulses, setPulses] = useState<Map<string, DiscoveryPulse>>(() => new Map());
  const previousIds = useRef<Set<string> | null>(null);

  useEffect(() => {
    if (!ready) return;
    const ids = new Set(events.map((e) => e.id));
    const previous = previousIds.current;
    previousIds.current = ids;
    if (previous === null) return;

    const fresh = events.filter((e) => !previous.has(e.id));
    if (fresh.length === 0) return;
    const now = Date.now();
    setPulses((prev) => {
      const next = new Map(prev);
      for (const e of fresh) {
        next.set(e.id, { eventId: e.id, coords: e.coords, droneIds: discoveryCredit(e, drones), at: now });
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
