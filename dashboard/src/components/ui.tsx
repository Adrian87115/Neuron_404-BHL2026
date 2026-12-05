import type { ReactNode } from 'react';
import type { Tone } from '../map/icons';
import './ui.css';

export function Badge({ tone = 'gray', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={`badge tone-${tone}`} title={title}>
      {children}
    </span>
  );
}

export function ProgressBar({
  value,
  tone = 'blue',
  label,
  height = 6,
}: {
  /** 0–100 */
  value: number;
  tone?: Tone;
  label?: string;
  height?: number;
}) {
  const v = Math.min(100, Math.max(0, value));
  return (
    <div
      className={`progress tone-${tone}`}
      style={{ height }}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(v)}
      aria-label={label}
    >
      <div className="progress-fill" style={{ width: `${v}%` }} />
    </div>
  );
}

export function Metric({ label, value, children }: { label: string; value: ReactNode; children?: ReactNode }) {
  return (
    <div className="metric">
      <div className="metric-head">
        <span className="metric-label">{label}</span>
        <span className="metric-value">{value}</span>
      </div>
      {children}
    </div>
  );
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="drawer-section">
      <header className="section-head">
        <h3>{title}</h3>
        {aside}
      </header>
      {children}
    </section>
  );
}

/** Four-bar signal strength meter. */
export function SignalMeter({ value }: { value: number }) {
  const bars = value <= 0 ? 0 : Math.min(4, Math.ceil(value / 25));
  const tone: Tone = bars <= 1 ? 'red' : bars === 2 ? 'amber' : 'green';
  return (
    <span className={`signal-meter tone-${tone}`} aria-label={`Signal ${Math.round(value)}%`}>
      {[1, 2, 3, 4].map((b) => (
        <span key={b} className={`signal-bar${b <= bars ? ' is-on' : ''}`} style={{ height: 4 + b * 3 }} />
      ))}
    </span>
  );
}

export function formatCoords([lat, lng]: [number, number]): string {
  return `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
}

export function formatLabel(s: string): string {
  return s.replace(/[_-]+/g, ' ').trim();
}
