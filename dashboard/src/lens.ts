import type { DisasterEvent, Drone, Lens } from './types';

/** Discipline tags (lower-case) that each role lens highlights. */
export const LENS_TAGS: Record<'medics' | 'engineers', readonly string[]> = {
  medics: ['medic', 'medics', 'medical', 'med', 'ems', 'triage', 'paramedic'],
  engineers: ['engineer', 'engineers', 'engineering', 'eng', 'structural', 'civil', 'utilities'],
};

export const DIMMED_OPACITY = 0.25;

export function eventMatchesLens(event: DisasterEvent, lens: Lens): boolean {
  if (lens === 'medics' || lens === 'engineers') {
    const wanted = LENS_TAGS[lens];
    return event.discipline_tags.some((t) => wanted.includes(t.trim().toLowerCase()));
  }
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
    'title' in item
      ? [item.title, item.id, item.hazard_type]
      : [item.name, item.id, item.status];
  return fields.some((f) => f.toLowerCase().includes(q));
}
