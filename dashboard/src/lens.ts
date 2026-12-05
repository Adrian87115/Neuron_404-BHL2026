import type { DisasterEvent, Drone, Lens } from './types';
import { isDangerFilter } from './danger';

export const DIMMED_OPACITY = 0.25;

/** True when the lens is one of the four danger-type filters. */
export function isDangerLens(lens: Lens): boolean {
  return isDangerFilter(lens);
}

/** All, a matching danger type, or Resources: full strength. Drones lens and other types: dimmed. */
export function eventMatchesLens(event: DisasterEvent, lens: Lens): boolean {
  if (isDangerFilter(lens)) return event.danger_type === lens;
  return lens !== 'drones';
}

/** Opacity for an event marker under the active lens. */
export function eventOpacity(event: DisasterEvent, lens: Lens): number {
  return eventMatchesLens(event, lens) ? 1 : DIMMED_OPACITY;
}

/** Search filter shared by the search box and the map. */
export function matchesQuery(item: DisasterEvent | Drone, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const fields =
    'title' in item ? [item.title, item.id, item.danger_type] : [item.name, item.id, item.status];
  return fields.some((f) => f.toLowerCase().includes(q));
}
