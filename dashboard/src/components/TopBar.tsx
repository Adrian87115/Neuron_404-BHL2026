import { useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { Database, Drone as DroneIcon, LayoutGrid, Search, WifiOff, X, type LucideIcon } from 'lucide-react';
import type { DisasterEvent, Drone, Lens } from '../types';
import { DANGER_TYPES, dangerInfo, isDangerFilter } from '../danger';
import { matchesQuery } from '../lens';
import { formatSimSeconds } from '../map/overlays';
import './TopBar.css';

export type SearchResult = { kind: 'event'; item: DisasterEvent } | { kind: 'drone'; item: Drone };

export type ConnectionState = 'connecting' | 'online' | 'offline';

export interface TopBarProps {
  query: string;
  onQueryChange: (q: string) => void;
  events: DisasterEvent[];
  drones: Drone[];
  onPickResult: (r: SearchResult) => void;
  simTime: number | null;
  /** The simulation clock as sent by the agent (ISO-8601), shown as HH:MM:SS UTC. */
  simTimeIso?: string | null;
  connection: ConnectionState;
  lens: Lens;
  onLensChange: (lens: Lens) => void;
}

/** All, one pill per danger type (filters and dims the map pins), then Drones and Resources. */
const LENSES: { id: Lens; label: string; icon: LucideIcon; color?: string }[] = [
  { id: 'all', label: 'All', icon: LayoutGrid },
  ...DANGER_TYPES.map(({ id, label, icon, color }) => ({ id, label, icon, color })),
  { id: 'drones', label: 'Drones', icon: DroneIcon },
  { id: 'resources', label: 'Resources', icon: Database },
];

const MAX_RESULTS = 8;

export function formatSimTime(t: number | null, iso?: string | null): string {
  if (t === null && !iso) return 'T+--';
  return formatSimSeconds(t ?? undefined, iso) ?? 'T+--';
}

export function TopBar({
  query,
  onQueryChange,
  events,
  drones,
  onPickResult,
  simTime,
  simTimeIso = null,
  connection,
  lens,
  onLensChange,
}: TopBarProps) {
  const [focused, setFocused] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const results = useMemo<SearchResult[]>(() => {
    if (!query.trim()) return [];
    const ev = events.filter((e) => matchesQuery(e, query)).map((item) => ({ kind: 'event' as const, item }));
    const dr = drones.filter((d) => matchesQuery(d, query)).map((item) => ({ kind: 'drone' as const, item }));
    return [...ev, ...dr];
  }, [events, drones, query]);

  const counts = useMemo(() => {
    const byType = new Map<string, number>();
    for (const e of events) byType.set(e.danger_type, (byType.get(e.danger_type) ?? 0) + 1);
    return byType;
  }, [events]);

  const shown = results.slice(0, MAX_RESULTS);
  const open = focused && query.trim().length > 0;
  const activeIndex = Math.min(active, Math.max(0, shown.length - 1));

  const pick = (r: SearchResult) => {
    onPickResult(r);
    setFocused(false);
    inputRef.current?.blur();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, shown.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Enter' && shown[activeIndex]) {
      e.preventDefault();
      pick(shown[activeIndex]);
    } else if (e.key === 'Escape') {
      if (query) onQueryChange('');
      else inputRef.current?.blur();
    }
  };

  const connectionLabel =
    connection === 'online' ? 'Bridge connected' : connection === 'offline' ? 'Bridge offline' : 'Connecting…';

  return (
    <header className="topbar">
      <div className="search-wrap">
        <div className={`search-pill${open && shown.length ? ' has-results' : ''}`}>
          <Search className="search-icon" size={18} aria-hidden />
          <input
            ref={inputRef}
            className="search-input"
            type="text"
            placeholder="Search dangers, drones"
            value={query}
            spellCheck={false}
            aria-label="Search dangers and drones"
            role="combobox"
            aria-expanded={open}
            aria-controls="search-results"
            onChange={(e) => {
              onQueryChange(e.target.value);
              setActive(0);
            }}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
            onKeyDown={onKeyDown}
          />
          {query && (
            <button
              type="button"
              className="icon-btn search-clear"
              aria-label="Clear search"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => onQueryChange('')}
            >
              <X size={16} />
            </button>
          )}
          <span className="search-divider" aria-hidden />
          <span className="sim-time" title={simTimeIso ? `Simulation time ${simTimeIso}` : 'Simulation time'}>
            <span className={`conn-dot is-${connection}`} title={connectionLabel} aria-label={connectionLabel} />
            {formatSimTime(simTime, simTimeIso)}
          </span>
        </div>

        {open && (
          <ul id="search-results" className="search-results" role="listbox">
            {shown.length === 0 && <li className="search-empty">No matching dangers or drones</li>}
            {shown.map((r, i) => {
              const Icon = r.kind === 'event' ? dangerInfo(r.item.danger_type).icon : DroneIcon;
              const title = r.kind === 'event' ? r.item.title : r.item.name;
              const meta =
                r.kind === 'event'
                  ? `${r.item.id} · ${dangerInfo(r.item.danger_type).label}`
                  : `${r.item.id} · ${r.item.status}`;
              return (
                <li
                  key={`${r.kind}:${r.item.id}`}
                  role="option"
                  aria-selected={i === activeIndex}
                  className={`search-result${i === activeIndex ? ' is-active' : ''}`}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => pick(r)}
                >
                  <span className={`result-icon is-${r.kind}`}>
                    <Icon size={16} />
                  </span>
                  <span className="result-text">
                    <span className="result-title">{title}</span>
                    <span className="result-meta">{meta}</span>
                  </span>
                </li>
              );
            })}
            {results.length > MAX_RESULTS && (
              <li className="search-more">+{results.length - MAX_RESULTS} more on map</li>
            )}
          </ul>
        )}
      </div>

      <nav className="lens-pills" aria-label="Filter the map by danger type">
        {LENSES.map(({ id, label, icon: Icon, color }) => {
          const count = isDangerFilter(id) ? (counts.get(id) ?? 0) : null;
          return (
            <button
              key={id}
              type="button"
              className={`lens-pill${lens === id ? ' is-active' : ''}${count === 0 ? ' is-empty' : ''}`}
              aria-pressed={lens === id}
              title={count === null ? undefined : `${count} ${label} danger${count === 1 ? '' : 's'}`}
              onClick={() => onLensChange(id)}
            >
              <Icon size={15} aria-hidden style={color && lens !== id ? { color } : undefined} />
              {label}
              {count !== null && <span className="lens-count">{count}</span>}
            </button>
          );
        })}
      </nav>

      {connection === 'offline' && (
        <div className="bridge-offline" role="status">
          <WifiOff size={13} aria-hidden />
          BRIDGE OFFLINE — RETRYING
        </div>
      )}
    </header>
  );
}
