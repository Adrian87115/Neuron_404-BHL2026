import { useState } from 'react';
import { BookOpen, ChevronLeft, ChevronRight, Clock, ImageOff, Layers, MapPin, ShieldAlert, Sparkles } from 'lucide-react';
import type { DisasterEvent, Drone } from '../../types';
import { DroneIcon, TONE_COLOR, corroborationTone, type Tone } from '../../map/icons';
import { dangerInfo } from '../../danger';
import { freshnessTone, formatTimestamp, isStale } from '../../map/overlays';
import { phaseLabel } from '../EventMarker';
import { Badge, Metric, ProgressBar, Section, formatCoords } from '../ui';

function confidenceTone(pct: number): Tone {
  return pct >= 75 ? 'green' : pct >= 45 ? 'amber' : 'red';
}

/**
 * Drone photos of a danger: a large frame with previous / next, a "1 / 2 Photos"
 * counter, confidence and capture-time overlays, and a thumbnail strip.
 * Photos come from the bridge's /photos folder, so this works offline.
 * Render it with `key={event.id}` so switching dangers starts at the first photo.
 */
export function PhotoGallery({ event }: { event: DisasterEvent }) {
  const { photos } = event;
  const [index, setIndex] = useState(0);
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set());

  // Fewer photos than before (e.g. a re-sent payload): stay in range.
  const current = Math.min(index, Math.max(0, photos.length - 1));
  const url = photos[current];
  const many = photos.length > 1;
  const pending = event.photo_count - photos.length;
  const detected = formatTimestamp(event.detected_at);
  const confidence = Math.round(event.confidence_pct);

  const go = (step: number) => setIndex((current + step + photos.length) % photos.length);
  const markFailed = (u: string) => setFailed((prev) => new Set(prev).add(u));

  return (
    <figure className="gallery" aria-label={`Photos of ${event.id}`}>
      <div
        className="gallery-stage"
        tabIndex={many ? 0 : undefined}
        onKeyDown={(e) => {
          if (!many) return;
          if (e.key === 'ArrowLeft') go(-1);
          if (e.key === 'ArrowRight') go(1);
        }}
      >
        {url && !failed.has(url) ? (
          <img key={url} className="gallery-image" src={url} alt={`${event.title}, photo ${current + 1}`} onError={() => markFailed(url)} />
        ) : (
          <div className="gallery-empty">
            <ImageOff size={28} aria-hidden />
            <span className="gallery-empty-title">{url ? 'Photo not available' : 'No photos yet'}</span>
            <span className="gallery-empty-note">
              {url ? 'The bridge could not serve this file.' : 'The drone has not uploaded a capture.'}
            </span>
          </div>
        )}

        <span className={`gallery-badge is-confidence tone-${confidenceTone(confidence)}`} title="Detection confidence">
          {confidence}% confidence
        </span>
        <span className="gallery-badge is-count">
          {photos.length === 0 ? 0 : current + 1} / {photos.length} Photos
        </span>
        {detected && (
          <span className="gallery-badge is-time" title={event.detected_at ?? undefined}>
            <Clock size={11} aria-hidden /> {detected}
          </span>
        )}

        {many && (
          <>
            <button type="button" className="gallery-nav is-prev" aria-label="Previous photo" onClick={() => go(-1)}>
              <ChevronLeft size={18} />
            </button>
            <button type="button" className="gallery-nav is-next" aria-label="Next photo" onClick={() => go(1)}>
              <ChevronRight size={18} />
            </button>
          </>
        )}
      </div>

      {many && (
        <div className="gallery-thumbs" role="tablist" aria-label="Choose a photo">
          {photos.map((u, i) => (
            <button
              key={u}
              type="button"
              role="tab"
              aria-selected={i === current}
              className={`gallery-thumb${i === current ? ' is-current' : ''}`}
              onClick={() => setIndex(i)}
              title={`Photo ${i + 1}`}
            >
              {failed.has(u) ? <ImageOff size={14} aria-hidden /> : <img src={u} alt="" onError={() => markFailed(u)} />}
            </button>
          ))}
        </div>
      )}

      {pending > 0 && (
        <figcaption className="gallery-caption">
          {pending} more capture{pending === 1 ? '' : 's'} reported, not uploaded yet
        </figcaption>
      )}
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
        <span>{typeof flag === 'string' ? flag : 'Sources disagree on this danger. Review before acting.'}</span>
      </div>
    </div>
  );
}

export interface EventRelated {
  /** Every danger at this exact location, this one included, sorted by ID. */
  colocated: DisasterEvent[];
  /** Drones that found this danger (Drone, or a bare ID when the drone is not in state). */
  foundBy: (Drone | string)[];
}

export interface EventDetailsProps {
  event: DisasterEvent;
  related?: EventRelated;
  onOpenEvent?: (id: string) => void;
  onOpenDrone?: (id: string) => void;
}

/** Tabs at the top of the drawer when several dangers share this exact [lat, lng]. */
function StackTabs({
  event,
  colocated,
  onOpenEvent,
}: {
  event: DisasterEvent;
  colocated: DisasterEvent[];
  onOpenEvent?: (id: string) => void;
}) {
  if (colocated.length < 2) return null;
  return (
    <nav className="stack-tabs" aria-label="Dangers at this location">
      <span className="stack-tabs-head">
        <Layers size={13} aria-hidden /> {colocated.length} dangers at this location
      </span>
      <div className="stack-tabs-list" role="tablist">
        {colocated.map((e) => {
          const current = e.id === event.id;
          const Icon = dangerInfo(e.danger_type).icon;
          return (
            <button
              key={e.id}
              type="button"
              role="tab"
              className={`stack-tab${current ? ' is-current' : ''}`}
              aria-selected={current}
              disabled={!onOpenEvent}
              onClick={() => !current && onOpenEvent?.(e.id)}
              title={`${e.id} · ${e.title}`}
            >
              <span className="stack-tab-icon" style={{ background: TONE_COLOR[corroborationTone(e.corroboration_state)] }}>
                <Icon size={12} color="#fff" aria-hidden />
              </span>
              <span className="stack-tab-id">{e.id}</span>
              <span className="stack-tab-title">{e.title}</span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}

function CorroboratingDrones({ foundBy, onOpenDrone }: { foundBy: (Drone | string)[]; onOpenDrone?: (id: string) => void }) {
  return (
    <Section title="Corroborating drones" aside={<span className="section-count">{foundBy.length}</span>}>
      {foundBy.length === 0 ? (
        <p className="empty-note">No drone has reported this danger yet.</p>
      ) : (
        <div className="chip-row">
          {foundBy.map((d) => {
            const id = typeof d === 'string' ? d : d.id;
            const name = typeof d === 'string' ? d : d.name;
            return (
              <button
                key={id}
                type="button"
                className="drone-chip"
                disabled={typeof d === 'string' || !onOpenDrone}
                onClick={() => onOpenDrone?.(id)}
                title={typeof d === 'string' ? `${id} (not in the current drone list)` : `${name} · ${id}`}
              >
                <DroneIcon size={13} aria-hidden />
                {id}
                {name !== id && <span className="drone-chip-name">{name}</span>}
              </button>
            );
          })}
        </div>
      )}
    </Section>
  );
}

export function EventDetails({ event, related, onOpenEvent, onOpenDrone }: EventDetailsProps) {
  const info = dangerInfo(event.danger_type);
  const Icon = info.icon;
  const tone = corroborationTone(event.corroboration_state);

  return (
    <div className="drawer-body">
      {related && <StackTabs event={event} colocated={related.colocated} onOpenEvent={onOpenEvent} />}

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
        <span className="danger-chip" style={{ color: info.color, borderColor: info.color }}>
          <Icon size={13} aria-hidden /> {info.label}
          {event.danger_type_inferred && (
            <span title="The bridge inferred the type from the description">
              <Sparkles size={11} aria-label="inferred" />
            </span>
          )}
        </span>
        <Badge tone={tone} title="Corroboration state">
          {phaseLabel(event)}
        </Badge>
      </div>

      <ConflictBanner flag={event.conflict_flag} />

      <div className="metric-grid">
        <Metric label="Confidence" value={`${Math.round(event.confidence_pct)}%`}>
          <ProgressBar value={event.confidence_pct} tone={confidenceTone(event.confidence_pct)} label="Confidence" />
        </Metric>
        <Metric
          label={isStale(event.freshness_pct) ? 'Freshness · stale' : 'Freshness'}
          value={`${Math.round(event.freshness_pct)}%`}
        >
          <ProgressBar value={event.freshness_pct} tone={freshnessTone(event.freshness_pct)} label="Freshness" />
        </Metric>
      </div>

      <PhotoGallery key={event.id} event={event} />

      {related && <CorroboratingDrones foundBy={related.foundBy} onOpenDrone={onOpenDrone} />}

      <Section
        title="Instructions"
        aside={event.instructions.length > 0 && <span className="section-count">{event.instructions.length}</span>}
      >
        {event.instructions.length === 0 ? (
          <p className="empty-note">No instructions yet.</p>
        ) : (
          <ol className="instruction-list">
            {event.instructions.map((text, i) => (
              <li key={i}>
                <span className="instruction-index">{i + 1}</span>
                <span>{text}</span>
              </li>
            ))}
          </ol>
        )}
      </Section>

      <Section title="Citations">
        {event.citations.length === 0 ? (
          <p className="empty-note">No citations.</p>
        ) : (
          <ul className="citation-list">
            {event.citations.map((c, i) => (
              <li key={`${c.ref_id}-${i}`} className="citation-row">
                <span className="citation-index">{c.ref_id}</span>
                <span className="citation-text">
                  {c.dataset && (
                    <span className="citation-dataset">
                      <BookOpen size={12} aria-hidden /> {c.dataset}
                    </span>
                  )}
                  <span className="citation-section">{c.section || '—'}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <div className="meta-list">
        <span>
          <MapPin size={14} aria-hidden /> {formatCoords(event.coords)}
        </span>
        {event.detected_at && (
          <span title={event.detected_at}>
            <Clock size={14} aria-hidden /> Detected {formatTimestamp(event.detected_at)}
          </span>
        )}
      </div>
    </div>
  );
}
