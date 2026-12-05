import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Lens, Selection } from './types';
import { useBridgeState } from './hooks/useBridgeState';
import { matchesQuery } from './lens';
import { TacticalMap, type FocusRequest } from './components/TacticalMap';
import { TopBar, type ConnectionState, type SearchResult } from './components/TopBar';
import { LeftDrawer } from './components/LeftDrawer';
import { AiRibbon } from './components/AiRibbon';

type MapLens = Exclude<Lens, 'resources'>;

export default function App() {
  const bridge = useBridgeState();
  const state = bridge.state;

  const [mapLens, setMapLens] = useState<MapLens>('all');
  const [query, setQuery] = useState('');
  const [selection, setSelection] = useState<Selection | null>(null);
  const [expanded, setExpanded] = useState(true);
  const [focus, setFocus] = useState<FocusRequest | null>(null);

  const events = useMemo(() => state?.events ?? [], [state]);
  const drones = useMemo(() => state?.drones ?? [], [state]);

  // Search filters the map live.
  const visibleEvents = useMemo(() => events.filter((e) => matchesQuery(e, query)), [events, query]);
  const visibleDrones = useMemo(() => drones.filter((d) => matchesQuery(d, query)), [drones, query]);

  const open = useCallback((next: Selection) => {
    setSelection(next);
    setExpanded(true);
  }, []);

  const selectEvent = useCallback((id: string) => open({ kind: 'event', id }), [open]);
  const selectDrone = useCallback((id: string) => open({ kind: 'drone', id }), [open]);

  const openEventAndFocus = useCallback(
    (id: string) => {
      selectEvent(id);
      const ev = events.find((e) => e.id === id);
      if (ev) setFocus({ coords: ev.coords, nonce: Date.now() });
    },
    [events, selectEvent],
  );

  const onPickResult = useCallback(
    (r: SearchResult) => {
      if (r.kind === 'event') selectEvent(r.item.id);
      else selectDrone(r.item.id);
      setFocus({ coords: r.item.coords, nonce: Date.now() });
    },
    [selectEvent, selectDrone],
  );

  const resourcesOpen = selection?.kind === 'resources';
  const activeLens: Lens = resourcesOpen ? 'resources' : mapLens;

  const onLensChange = useCallback(
    (lens: Lens) => {
      if (lens === 'resources') {
        if (resourcesOpen && expanded) setSelection(null);
        else open({ kind: 'resources' });
        return;
      }
      setMapLens(lens);
      if (resourcesOpen) setSelection(null);
    },
    [resourcesOpen, expanded, open],
  );

  const closeDrawer = useCallback(() => setSelection(null), []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return;
      setSelection(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const connection: ConnectionState = bridge.offline ? 'offline' : state ? 'online' : 'connecting';

  return (
    <div className="app">
      <TacticalMap
        events={visibleEvents}
        drones={visibleDrones}
        lens={mapLens}
        selection={selection}
        focus={focus}
        onSelectEvent={selectEvent}
        onSelectDrone={selectDrone}
      />

      <TopBar
        query={query}
        onQueryChange={setQuery}
        events={events}
        drones={drones}
        onPickResult={onPickResult}
        simTime={state ? state.sim_time : null}
        connection={connection}
        lens={activeLens}
        onLensChange={onLensChange}
      />

      <LeftDrawer
        selection={selection}
        expanded={expanded}
        onExpandedChange={setExpanded}
        onClose={closeDrawer}
        events={events}
        drones={drones}
        resources={state?.resources ?? null}
        onOpenEvent={openEventAndFocus}
      />

      <AiRibbon stream={state?.ai_stream ?? null} drawerOpen={selection !== null && expanded} />
    </div>
  );
}
