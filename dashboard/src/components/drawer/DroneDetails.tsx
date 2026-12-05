import { ArrowUpRight, Battery, Crosshair, History, MapPin, Maximize2, Route, SquareDashed, WifiOff, X } from 'lucide-react';
import type { DroneControl } from '../../hooks/useDroneControl';
import { isDroneOffline } from '../../map/overlays';
import type { DisasterEvent, Drone } from '../../types';
import { DroneIcon, TONE_COLOR, batteryTone, droneStatusTone } from '../../map/icons';
import { Badge, Metric, ProgressBar, Section, SignalMeter, formatCoords, formatLabel } from '../ui';

export interface DroneDetailsProps {
  drone: Drone;
  events: DisasterEvent[];
  onOpenEvent: (id: string) => void;
  /** Optional: steer the drone from the map. */
  control?: DroneControl;
}

export function DroneDetails({ drone, events, onOpenEvent, control }: DroneDetailsProps) {
  const tone = droneStatusTone(drone.status);
  const offline = isDroneOffline(drone);
  const replayCount = drone.offline_replay_trail.filter((p) => p.offline).length;
  const eventTitle = (id: string) => events.find((e) => e.id === id)?.title;
  const assignedTitle = drone.assigned_event_id ? eventTitle(drone.assigned_event_id) : undefined;
  // found_history if the bridge sends one, plus every danger that lists this drone in drone_ids.
  const found = [
    ...new Set([...drone.found_history, ...events.filter((e) => e.discovered_by.includes(drone.id)).map((e) => e.id)]),
  ];

  return (
    <div className="drawer-body">
      <div className="drawer-hero">
        <span className="hero-icon is-drone" style={{ color: TONE_COLOR[tone], borderColor: TONE_COLOR[tone] }}>
          <DroneIcon size={22} aria-hidden />
        </span>
        <div className="hero-text">
          <h2 className="drawer-title">{drone.name}</h2>
          <span className="drawer-id">{drone.id}</span>
        </div>
      </div>

      <div className="chip-row">
        <Badge tone={tone}>{formatLabel(drone.status)}</Badge>
        {replayCount > 0 && <Badge tone="gray">{replayCount} pts replayed offline</Badge>}
      </div>

      {offline && (
        <div className="offline-banner" role="status">
          <WifiOff size={16} aria-hidden />
          <span>
            Link lost. The map shows the last known position and the recon trail recorded before the
            drop.
          </span>
        </div>
      )}

      <div className="metric-grid">
        <Metric
          label="Battery"
          value={
            <>
              <Battery size={13} aria-hidden style={{ verticalAlign: -2, marginRight: 4 }} />
              {Math.round(drone.battery_pct)}%
            </>
          }
        >
          <ProgressBar value={drone.battery_pct} tone={batteryTone(drone.battery_pct)} label="Battery" height={8} />
        </Metric>
        <Metric label="Signal" value={`${Math.round(drone.signal_pct)}%`}>
          <div className="signal-row">
            <SignalMeter value={drone.signal_pct} />
            <ProgressBar
              value={drone.signal_pct}
              tone={drone.signal_pct < 25 ? 'red' : drone.signal_pct < 50 ? 'amber' : 'green'}
              label="Signal"
            />
          </div>
        </Metric>
      </div>

      {control && <DroneControls drone={drone} control={control} />}

      <Section title="Assignment">
        {drone.assigned_event_id ? (
          <button type="button" className="link-card" onClick={() => onOpenEvent(drone.assigned_event_id!)}>
            <span className="link-card-text">
              <span className="link-card-title">{assignedTitle ?? drone.assigned_event_id}</span>
              <span className="link-card-meta">{drone.assigned_event_id}</span>
            </span>
            <ArrowUpRight size={18} aria-hidden />
          </button>
        ) : (
          <p className="empty-note">Not assigned to a danger.</p>
        )}
      </Section>

      <Section
        title="Found history"
        aside={<span className="section-count">{found.length}</span>}
      >
        {found.length === 0 ? (
          <p className="empty-note">No dangers found yet.</p>
        ) : (
          <ul className="history-list">
            {found.map((id, i) => {
              const title = eventTitle(id);
              return (
                <li key={`${id}-${i}`}>
                  <button type="button" className="history-item" onClick={() => onOpenEvent(id)} disabled={!title}>
                    <History size={14} aria-hidden />
                    <span className="history-id">{id}</span>
                    {title && <span className="history-title">{title}</span>}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </Section>

      <div className="meta-list">
        <span>
          <MapPin size={14} aria-hidden /> {formatCoords(drone.coords)}
        </span>
        <span>
          <Route size={14} aria-hidden /> {drone.offline_replay_trail.length} trail points
          {replayCount > 0 && ` (${replayCount} recorded offline)`}
        </span>
      </div>
    </div>
  );
}

/** Waypoint / patrol area tools for one drone. The agent applies them through the bridge. */
function DroneControls({ drone, control }: { drone: Drone; control: DroneControl }) {
  const ids = [drone.id];
  const grounded = /(return|rtb|charg)/i.test(drone.status);
  const picking = control.tool?.droneIds.includes(drone.id) ? control.tool.kind : null;
  return (
    <Section title="Control">
      <div className="control-grid">
        <button
          type="button"
          className={`control-btn${picking === 'waypoint' ? ' is-active' : ''}`}
          disabled={grounded}
          title={grounded ? 'Returning to base or charging' : 'Then click on the map'}
          onClick={() => (picking === 'waypoint' ? control.cancelTool() : control.startTool('waypoint', ids))}
        >
          <Crosshair size={16} aria-hidden /> Set waypoint
        </button>
        <button
          type="button"
          className={`control-btn${picking === 'area' ? ' is-active' : ''}`}
          title="Then press and drag on the map"
          onClick={() => (picking === 'area' ? control.cancelTool() : control.startTool('area', ids))}
        >
          <SquareDashed size={16} aria-hidden /> Draw patrol area
        </button>
        {drone.target?.kind === 'operator' && (
          <button type="button" className="control-btn" onClick={() => control.clearWaypoint(ids)}>
            <X size={16} aria-hidden /> Remove waypoint
          </button>
        )}
        {drone.patrol_area && (
          <button type="button" className="control-btn" onClick={() => control.clearArea(ids)}>
            <Maximize2 size={16} aria-hidden /> Patrol whole area
          </button>
        )}
      </div>
      <p className="control-hint">
        {drone.patrol_area ? `Patrol area: ${drone.patrol_area.label || 'set on the map'}. ` : 'Patrols the whole area. '}
        Drag the target circle or the area handles on the map to move them.
      </p>
    </Section>
  );
}
