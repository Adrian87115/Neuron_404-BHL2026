import { useMemo, useRef, useState, type KeyboardEvent } from 'react';
import {
  Database,
  Drone as DroneIcon,
  HardHat,
  LayoutGrid,
  Search,
  Stethoscope,
  WifiOff,
  X,
  type LucideIcon,
} from 'lucide-react';
import type { DisasterEvent, Drone, Lens } from '../types';
import { matchesQuery } from '../lens';
import { hazardIcon } from '../map/icons';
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
  connection: ConnectionState;
  lens: Lens;
  onLensChange: (lens: Lens) => void;
}

const LENSES: { id: Lens; label: string; icon: LucideIcon }[] = [
  { id: 'all', label: 'All', icon: LayoutGrid },
  { id: 'medics', label: 'Medics', icon: Stethoscope },
  { id: 'engineers', label: 'Engineers', icon: HardHat },
  { id: 'drones', label: 'Drones', icon: DroneIcon },
  { id: 'resources', label: 'Resources', icon: Database },
];

const MAX_RESULTS = 8;

export function formatSimTime(t: number | null): string {
  if (t === null) return 'T+--';
  return `T+${Math.max(0, Math.floor(t))}s`;
}

export function TopBar({
  query,
  onQueryChange,
  events,
  drones,
  onPickResult,
  simTime,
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
            placeholder="Search events, drones, hazards"
            value={query}
            spellCheck={false}
            aria-label="Search events and drones"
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
          <span className="sim-time" title="Simulation time">
            <span className={`conn-dot is-${connection}`} title={connectionLabel} aria-label={connectionLabel} />
            {formatSimTime(simTime)}
          </span>
        </div>

        {open && (
          <ul id="search-results" className="search-results" role="listbox">
            {shown.length === 0 && <li className="search-empty">No matching events or drones</li>}
            {shown.map((r, i) => {
              const Icon = r.kind === 'event' ? hazardIcon(r.item.hazard_type) : DroneIcon;
              const title = r.kind === 'event' ? r.item.title : r.item.name;
              const meta =
                r.kind === 'event' ? `${r.item.id} · ${r.item.hazard_type}` : `${r.item.id} · ${r.item.status}`;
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

      <nav className="lens-pills" aria-label="Tactical role lens">
        {LENSES.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            className={`lens-pill${lens === id ? ' is-active' : ''}`}
            aria-pressed={lens === id}
            onClick={() => onLensChange(id)}
          >
            <Icon size={15} aria-hidden />
            {label}
          </button>
        ))}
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
