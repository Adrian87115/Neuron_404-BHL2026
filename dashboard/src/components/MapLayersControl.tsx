import { useEffect, useState } from 'react';
import { Layers, X } from 'lucide-react';
import type { MapLayers } from '../types';
import './MapLayersControl.css';

export const DEFAULT_LAYERS: MapLayers = {
  headings: true,
  trails: true,
  swarmLinks: true,
  scanRadius: true,
  stacks: true,
};

const STORAGE_KEY = 'tactical-dashboard.layers';

/** Overlay toggles, persisted in localStorage (offline-safe). */
export function useMapLayers(): [MapLayers, (next: MapLayers) => void] {
  const [layers, setLayers] = useState<MapLayers>(() => {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? { ...DEFAULT_LAYERS, ...(JSON.parse(raw) as Partial<MapLayers>) } : DEFAULT_LAYERS;
    } catch {
      return DEFAULT_LAYERS;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(layers));
    } catch {
      /* storage unavailable: keep in memory only */
    }
  }, [layers]);
  return [layers, setLayers];
}

const TOGGLES: { key: keyof MapLayers; label: string; swatch: string }[] = [
  { key: 'headings', label: 'Drone destinations & patrol areas', swatch: 'heading' },
  { key: 'trails', label: 'Recon trail (selected drone)', swatch: 'trail' },
  { key: 'swarmLinks', label: 'Swarm tasking links', swatch: 'link' },
  { key: 'scanRadius', label: 'Drone scan radius (~150 m)', swatch: 'scan' },
  { key: 'stacks', label: 'Group dangers at one spot', swatch: 'stack' },
];

const LEGEND: { swatch: string; label: string }[] = [
  { swatch: 'unverified', label: 'Unverified report (dashed ring)' },
  { swatch: 'scanning', label: 'Corroborating (arc = confidence, confirmed at 75%)' },
  { swatch: 'fresh', label: 'Freshness (inner ring drains with age)' },
  { swatch: 'stale', label: 'Stale danger (< 15% fresh)' },
  { swatch: 'compound', label: 'Several dangers at one spot (N DANGERS)' },
  { swatch: 'ripple', label: 'New discovery ping (NEW · D-01)' },
  { swatch: 'swarm', label: 'Drones that found the danger' },
  { swatch: 'offline', label: 'Recon trail with timestamped breadcrumbs' },
  { swatch: 'lkp', label: 'Drone link lost: last known position' },
];

export function MapLayersControl({ layers, onChange }: { layers: MapLayers; onChange: (l: MapLayers) => void }) {
  const [open, setOpen] = useState(false);

  return (
    <div className={`layers-control${open ? ' is-open' : ''}`}>
      {open && (
        <div className="layers-card" role="dialog" aria-label="Map layers">
          <header className="layers-head">
            <span>Map layers</span>
            <button type="button" className="icon-btn" aria-label="Close map layers" onClick={() => setOpen(false)}>
              <X size={16} />
            </button>
          </header>
          <ul className="layers-toggles">
            {TOGGLES.map(({ key, label, swatch }) => (
              <li key={key}>
                <label>
                  <input
                    type="checkbox"
                    checked={layers[key]}
                    onChange={(e) => onChange({ ...layers, [key]: e.target.checked })}
                  />
                  <span className={`swatch sw-${swatch}`} aria-hidden />
                  {label}
                </label>
              </li>
            ))}
          </ul>
          <div className="layers-legend">
            {LEGEND.map(({ swatch, label }) => (
              <div key={swatch} className="legend-row">
                <span className={`swatch sw-${swatch}`} aria-hidden />
                {label}
              </div>
            ))}
          </div>
        </div>
      )}
      <button
        type="button"
        className="layers-btn"
        aria-expanded={open}
        aria-label="Map layers and legend"
        title="Map layers and legend"
        onClick={() => setOpen((o) => !o)}
      >
        <Layers size={20} />
      </button>
    </div>
  );
}
