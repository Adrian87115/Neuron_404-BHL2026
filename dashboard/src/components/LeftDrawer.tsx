import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import type { DisasterEvent, Drone, Resources, Selection } from '../types';
import { EventDetails } from './drawer/EventDetails';
import { DroneDetails } from './drawer/DroneDetails';
import type { DroneControl } from '../hooks/useDroneControl';
import { ResourcesPanel } from './drawer/ResourcesPanel';
import { colocatedEvents } from '../map/overlays';
import './LeftDrawer.css';

export interface LeftDrawerProps {
  selection: Selection | null;
  /** false = collapsed (slid away, selection kept). */
  expanded: boolean;
  onExpandedChange: (expanded: boolean) => void;
  onClose: () => void;
  events: DisasterEvent[];
  drones: Drone[];
  resources: Resources | null;
  onOpenEvent: (id: string) => void;
  /** Optional: open a drone (from an event's "found by" list). */
  onOpenDrone?: (id: string) => void;
  /** Optional: eventId → drone IDs that found it. */
  swarm?: Map<string, string[]>;
  /** Optional: steer drones from the drawer (waypoint / patrol area tools). */
  control?: DroneControl;
}

const MODE_LABEL: Record<Selection['kind'], string> = {
  event: 'Danger',
  drone: 'Drone',
  resources: 'Resources',
};

function Missing({ kind, id }: { kind: string; id: string }) {
  return (
    <div className="drawer-body">
      <p className="empty-note">
        {kind} <code>{id}</code> is no longer in the bridge state.
      </p>
    </div>
  );
}

export function LeftDrawer({
  selection,
  expanded,
  onExpandedChange,
  onClose,
  events,
  drones,
  resources,
  onOpenEvent,
  onOpenDrone,
  swarm,
  control,
}: LeftDrawerProps) {
  const visible = selection !== null && expanded;

  let content = null;
  if (selection?.kind === 'event') {
    const event = events.find((e) => e.id === selection.id);
    content = event ? (
      <EventDetails
        event={event}
        related={{
          colocated: colocatedEvents(event.id, events),
          foundBy: (swarm?.get(event.id) ?? []).map((id) => drones.find((d) => d.id === id) ?? id),
        }}
        onOpenEvent={onOpenEvent}
        onOpenDrone={onOpenDrone}
      />
    ) : (
      <Missing kind="Danger" id={selection.id} />
    );
  } else if (selection?.kind === 'drone') {
    const drone = drones.find((d) => d.id === selection.id);
    content = drone ? (
      <DroneDetails drone={drone} events={events} onOpenEvent={onOpenEvent} control={control} />
    ) : (
      <Missing kind="Drone" id={selection.id} />
    );
  } else if (selection?.kind === 'resources') {
    content = <ResourcesPanel resources={resources} />;
  }

  return (
    <>
      <aside
        className={`left-drawer${visible ? ' is-open' : ''}`}
        aria-hidden={!visible}
        aria-label="Details"
        inert={!visible}
      >
        <div className="drawer-toolbar">
          <span className="drawer-mode">{selection ? MODE_LABEL[selection.kind] : ''}</span>
          <button type="button" className="icon-btn" aria-label="Close details" onClick={onClose}>
            <X size={18} />
          </button>
        </div>
        <div className="drawer-scroll">{content}</div>
      </aside>

      {selection && (
        <button
          type="button"
          className={`drawer-tab${expanded ? ' is-open' : ''}`}
          aria-label={expanded ? 'Collapse side panel' : 'Expand side panel'}
          onClick={() => onExpandedChange(!expanded)}
        >
          {expanded ? <ChevronLeft size={18} /> : <ChevronRight size={18} />}
        </button>
      )}
    </>
  );
}
