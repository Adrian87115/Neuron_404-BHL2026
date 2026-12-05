import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import {
  Ambulance,
  Biohazard,
  Building2,
  Drone as DroneIcon,
  Flame,
  HardHat,
  HeartPulse,
  Layers,
  Radiation,
  TriangleAlert,
  Truck,
  Waves,
  Zap,
  type LucideIcon,
} from 'lucide-react';

/** Icon for an event's hazard_type (substring match, case-insensitive). */
export function hazardIcon(hazardType: string): LucideIcon {
  const h = hazardType.toLowerCase();
  if (/(fire|smoke|burn)/.test(h)) return Flame;
  if (/(collapse|structur|building|debris)/.test(h)) return Building2;
  if (/(flood|water)/.test(h)) return Waves;
  if (/(chem|hazmat|toxic|bio)/.test(h)) return Biohazard;
  if (/(radiat|nuclear)/.test(h)) return Radiation;
  if (/(gas|explos|electric|power)/.test(h)) return Zap;
  if (/(medic|casualt|injur|trapped|victim)/.test(h)) return HeartPulse;
  return TriangleAlert;
}

/** Field unit type → icon. */
export function unitIcon(unitType: string): LucideIcon {
  const t = unitType.toUpperCase();
  if (t.startsWith('MED') || t.startsWith('EMS')) return Ambulance;
  if (t.startsWith('FIRE')) return Flame;
  if (t.startsWith('USAR') || t.startsWith('ENG')) return HardHat;
  return Truck;
}

export type Tone = 'red' | 'amber' | 'green' | 'blue' | 'purple' | 'gray';

export const TONE_COLOR: Record<Tone, string> = {
  red: '#d93025',
  amber: '#e37400',
  green: '#188038',
  blue: '#1a73e8',
  purple: '#9334e6',
  gray: '#5f6368',
};

export function corroborationTone(state: string): Tone {
  const s = state.toLowerCase();
  if (/(conflict|disput|contradict)/.test(s)) return 'purple';
  if (/(confirm|corroborat|verified)/.test(s) && !/(un|not)/.test(s)) return 'red';
  if (/(scan|analy|verifying|partial|pending|single|likely|probable)/.test(s)) return 'amber';
  if (/(resolved|cleared|closed|false)/.test(s)) return 'green';
  return 'gray';
}

export function droneStatusTone(status: string): Tone {
  const s = status.toLowerCase();
  if (/(offline|lost|down|fault|error)/.test(s)) return 'gray';
  if (/(rtb|return|low)/.test(s)) return 'amber';
  if (/(charg|idle|standby|docked|ready)/.test(s)) return 'green';
  return 'blue';
}

export function datasetTone(status: string): Tone {
  const s = status.toLowerCase();
  if (/(error|missing|fail|corrupt|offline)/.test(s)) return 'red';
  if (/(index|load|sync|pending|stale|partial)/.test(s)) return 'amber';
  if (/(ready|loaded|ok|online|active|available|indexed)/.test(s)) return 'green';
  return 'gray';
}

export function unitStatusTone(status: string): Tone {
  const s = status.toLowerCase();
  if (/(unavail|offline|down|out)/.test(s)) return 'gray';
  if (/(en.?route|transit|dispatch|moving)/.test(s)) return 'blue';
  if (/(on.?scene|engaged|busy|working|deployed)/.test(s)) return 'amber';
  if (/(avail|ready|standby|idle)/.test(s)) return 'green';
  return 'gray';
}

export function batteryTone(pct: number): Tone {
  if (pct < 20) return 'red';
  if (pct < 45) return 'amber';
  return 'green';
}

export { DroneIcon, Layers as LayersIcon };

/** Icons used inside Leaflet divIcons (which need plain HTML strings). */
const MARKER_ICONS: LucideIcon[] = [
  Flame,
  Building2,
  Waves,
  Biohazard,
  Radiation,
  Zap,
  HeartPulse,
  TriangleAlert,
  DroneIcon,
  Layers,
];
const MARKER_ICON_SIZE = 17;
const MARKER_STROKE = 2.25;

/**
 * Render each marker icon to SVG markup once, at module load (outside any React
 * render), reusing react-dom/client instead of bundling react-dom/server.
 */
const markupCache: Map<LucideIcon, string> = (() => {
  const cache = new Map<LucideIcon, string>();
  if (typeof document === 'undefined') return cache;
  const host = document.createElement('div');
  const root = createRoot(host);
  for (const Icon of MARKER_ICONS) {
    flushSync(() =>
      root.render(<Icon size={MARKER_ICON_SIZE} strokeWidth={MARKER_STROKE} color="currentColor" aria-hidden />),
    );
    cache.set(Icon, host.innerHTML);
  }
  root.unmount();
  return cache;
})();

/** Static SVG markup of a marker icon, for Leaflet divIcons. */
export function iconMarkup(Icon: LucideIcon): string {
  return markupCache.get(Icon) ?? markupCache.get(TriangleAlert) ?? '';
}

export function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}
