import { Database, MapPin } from 'lucide-react';
import type { Resources } from '../../types';
import { datasetTone, unitIcon, unitStatusTone } from '../../map/icons';
import { Badge, Section, formatCoords, formatLabel } from '../ui';

const numberFormat = new Intl.NumberFormat('en-US');

export function ResourcesPanel({ resources }: { resources: Resources | null }) {
  const datasets = resources?.datasets ?? [];
  const units = resources?.field_units ?? [];

  return (
    <div className="drawer-body">
      <div className="drawer-hero">
        <span className="hero-icon" style={{ background: '#1a73e8' }}>
          <Database size={22} color="#fff" aria-hidden />
        </span>
        <div className="hero-text">
          <h2 className="drawer-title">Resources</h2>
          <span className="drawer-id">Offline knowledge &amp; field units</span>
        </div>
      </div>

      <Section title="Knowledge datasets" aside={<span className="section-count">{datasets.length}</span>}>
        {datasets.length === 0 ? (
          <p className="empty-note">No datasets reported by the bridge.</p>
        ) : (
          <ul className="resource-list">
            {datasets.map((d) => (
              <li key={d.id} className="resource-row">
                <span className="resource-icon">
                  <Database size={16} aria-hidden />
                </span>
                <span className="resource-text">
                  <span className="resource-name">{d.name}</span>
                  <span className="resource-meta">
                    {d.record_count === null ? 'Record count unknown' : `${numberFormat.format(d.record_count)} records`}
                  </span>
                </span>
                <Badge tone={datasetTone(d.status)}>{formatLabel(d.status)}</Badge>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Field response units" aside={<span className="section-count">{units.length}</span>}>
        {units.length === 0 ? (
          <p className="empty-note">No field units reported by the bridge.</p>
        ) : (
          <ul className="resource-list">
            {units.map((u) => {
              const Icon = unitIcon(u.unit_type);
              return (
                <li key={u.id} className="resource-row">
                  <span className="resource-icon is-unit">
                    <Icon size={16} aria-hidden />
                  </span>
                  <span className="resource-text">
                    <span className="resource-name">
                      {u.name}
                      {u.unit_type && u.unit_type !== u.name.toUpperCase() && (
                        <span className="unit-type">{u.unit_type}</span>
                      )}
                    </span>
                    <span className="resource-meta">
                      <MapPin size={12} aria-hidden /> {u.coords ? formatCoords(u.coords) : 'Position unknown'}
                    </span>
                  </span>
                  <Badge tone={unitStatusTone(u.status)}>{formatLabel(u.status)}</Badge>
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </div>
  );
}
