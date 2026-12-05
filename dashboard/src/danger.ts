// Danger types: the four filter categories, their icons, and keyword inference.
// Mirrors bridge/mission.py so data from any source lands in the same buckets.

import { Biohazard, Building2, Flame, HeartPulse, TriangleAlert, type LucideIcon } from 'lucide-react';

export type DangerType = 'fire' | 'collapse' | 'hazmat' | 'medical' | 'unknown';
export type DangerFilter = Exclude<DangerType, 'unknown'>;

export interface DangerTypeInfo {
  id: DangerFilter;
  /** Top-bar pill label. */
  label: string;
  icon: LucideIcon;
  /** Icon tint in the top bar and drawer. */
  color: string;
}

export const DANGER_TYPES: readonly DangerTypeInfo[] = [
  { id: 'fire', label: 'Fire / Smoke', icon: Flame, color: '#d93025' },
  { id: 'collapse', label: 'Collapse', icon: Building2, color: '#8d5524' },
  { id: 'hazmat', label: 'Hazmat / Gas', icon: Biohazard, color: '#b08900' },
  { id: 'medical', label: 'Medical', icon: HeartPulse, color: '#1a73e8' },
];

const UNKNOWN_INFO = { label: 'Unknown', icon: TriangleAlert, color: '#5f6368' } as const;

// Checked in order; the first match wins. English and Polish stems.
const KEYWORDS: [DangerFilter, RegExp][] = [
  ['fire', /fire|smoke|flame|burn|blaze|ember|thermal hotspot|pożar|pozar|dym|ogie|płom|plom|spalon/i],
  ['collapse', /collaps|structur|debris|rubble|crack|facade|façade|cave.?in|landslide|zawal|zawał|gruz|katastrof|osuw|pęknię|pekni/i],
  ['hazmat', /hazmat|gas|leak|chemical|toxic|spill|fume|ammonia|chlorine|radiat|biohazard|gaz|wyciek|chemicz|toksycz|skaż|skaz/i],
  ['medical', /medic|injur|casualt|wound|victim|unconscious|unresponsive|person down|bleed|trapped|survivor|triage|ranny|ranni|poszkodowan|nieprzytomn|ofiar|uwięzi|uwiezi/i],
];

export function inferDangerType(text: string): DangerType {
  for (const [type, pattern] of KEYWORDS) if (pattern.test(text)) return type;
  return 'unknown';
}

export function isDangerFilter(value: string): value is DangerFilter {
  return DANGER_TYPES.some((t) => t.id === value);
}

/** A bridge danger_type (or legacy hazard_type) as one of the four types; falls back to the description. */
export function canonicalDangerType(value: string, description: string): DangerType {
  const key = value.trim().toLowerCase();
  if (isDangerFilter(key)) return key;
  const fromValue = key ? inferDangerType(key.replace(/[_-]+/g, ' ')) : 'unknown';
  return fromValue !== 'unknown' ? fromValue : inferDangerType(description);
}

export function dangerInfo(type: DangerType): { label: string; icon: LucideIcon; color: string } {
  return DANGER_TYPES.find((t) => t.id === type) ?? UNKNOWN_INFO;
}

export function dangerIcon(type: DangerType): LucideIcon {
  return dangerInfo(type).icon;
}
