import { CheckCircle2, Circle, ImageOff, Layers, MapPin, ShieldAlert, Clock, Radar } from 'lucide-react';
import type { DisasterEvent } from '../../types';
import { TONE_COLOR, corroborationTone, hazardIcon } from '../../map/icons';
import { Badge, Metric, ProgressBar, Section, formatCoords, formatLabel } from '../ui';

export function formatFloor(floor: DisasterEvent['floor_level']): string {
  if (floor === null || floor === '') return 'Unknown floor';
  if (typeof floor === 'number') {
    if (floor === 0) return 'Ground floor';
    return floor < 0 ? `Basement ${Math.abs(floor)}` : `Floor ${floor}`;
  }
  return /^\d+$/.test(floor) ? `Floor ${floor}` : floor;
}

/**
 * Framed placeholder for the annotated disaster photo. Task 4 replaces this
 * component with the bounding-box canvas; its props already carry what it needs.
 */
export function EventPhotoPlaceholder({ event }: { event: DisasterEvent }) {
  return (
    <figure className="photo-frame" data-photo-url={event.photo_url ?? undefined}>
      <div className="photo-placeholder">
        <ImageOff size={28} aria-hidden />
        <span className="photo-title">Annotated photo</span>
        <span className="photo-note">
          Placeholder in mock mode
          {event.annotations.length > 0 && ` · ${event.annotations.length} annotation${event.annotations.length === 1 ? '' : 's'}`}
        </span>
      </div>
      <figcaption className="photo-caption" title={event.photo_url ?? ''}>
        {event.photo_url ?? 'No photo_url provided'}
      </figcaption>
    </figure>
  );
}

function ConflictBanner({ flag }: { flag: DisasterEvent['conflict_flag'] }) {
  if (!flag) return null;
  return (
    <div className="conflict-banner" role="alert">
      <ShieldAlert size={18} aria-hidden />
      <div>
        <strong>Conflicting reports</strong>
        <span>{typeof flag === 'string' ? flag : 'Sources disagree on this event. Review before acting.'}</span>
      </div>
    </div>
  );
}

export function EventDetails({ event }: { event: DisasterEvent }) {
  const Icon = hazardIcon(event.hazard_type);
  const tone = corroborationTone(event.corroboration_state);
  const done = event.steps.filter((s) => s.done).length;

  return (
    <div className="drawer-body">
      <div className="drawer-hero">
        <span className="hero-icon" style={{ background: TONE_COLOR[tone] }}>
          <Icon size={22} color="#fff" aria-hidden />
        </span>
        <div className="hero-text">
          <h2 className="drawer-title">{event.title}</h2>
          <span className="drawer-id">{event.id}</span>
        </div>
      </div>

      <div className="chip-row">
        <Badge tone="red">{formatLabel(event.hazard_type)}</Badge>
        <Badge tone={tone} title="Corroboration state">
          {formatLabel(event.corroboration_state)}
        </Badge>
        <Badge tone="gray">
          <Layers size={12} aria-hidden /> {formatFloor(event.floor_level)}
        </Badge>
      </div>

      <ConflictBanner flag={event.conflict_flag} />

      <div className="metric-grid">
        <Metric label="Scan progress" value={`${Math.round(event.scan_progress)}%`}>
          <ProgressBar value={event.scan_progress} tone="blue" label="Scan progress" />
        </Metric>
        <Metric label="Freshness" value={`${Math.round(event.freshness_pct)}%`}>
          <ProgressBar
            value={event.freshness_pct}
            tone={event.freshness_pct < 30 ? 'red' : event.freshness_pct < 60 ? 'amber' : 'green'}
            label="Freshness"
          />
        </Metric>
      </div>

      <EventPhotoPlaceholder event={event} />

      {event.discipline_tags.length > 0 && (
        <Section title="Disciplines">
          <div className="chip-row">
            {event.discipline_tags.map((t) => (
              <span key={t} className="tag-chip">
                {formatLabel(t)}
              </span>
            ))}
          </div>
        </Section>
      )}

      <Section
        title="Steps"
        aside={event.steps.length > 0 && <span className="section-count">{done}/{event.steps.length}</span>}
      >
        {event.steps.length === 0 ? (
          <p className="empty-note">No steps yet.</p>
        ) : (
          <ul className="checklist">
            {event.steps.map((s, i) => (
              <li key={s.id ?? i} className={s.done ? 'is-done' : ''}>
                {s.done ? (
                  <CheckCircle2 size={18} className="check-icon is-done" aria-label="Done" />
                ) : (
                  <Circle size={18} className="check-icon" aria-label="Pending" />
                )}
                <span>{s.text}</span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Citations">
        {event.citations.length === 0 ? (
          <p className="empty-note">No citations.</p>
        ) : (
          <div className="chip-row">
            {event.citations.map((c, i) => (
              <span key={c.id ?? i} className="citation-chip" title={c.source ?? c.label}>
                <span className="citation-index">{i + 1}</span>
                {c.label}
              </span>
            ))}
          </div>
        )}
      </Section>

      <div className="meta-list">
        <span>
          <MapPin size={14} aria-hidden /> {formatCoords(event.coords)}
        </span>
        <span>
          <Radar size={14} aria-hidden /> {event.annotations.length} detections
        </span>
        <span>
          <Clock size={14} aria-hidden /> {Math.round(event.freshness_pct)}% fresh
        </span>
      </div>
    </div>
  );
}
