import { Crosshair, SquareDashed, X } from 'lucide-react';
import type { MapTool } from '../types';
import type { Notice } from '../hooks/useDroneControl';
import './MapToolBanner.css';

export interface MapToolBannerProps {
  tool: MapTool | null;
  notice: Notice | null;
  names: Map<string, string>;
  onCancel: () => void;
}

/** What the active map tool expects ("click on the map…"), or the result of the last drone command. */
export function MapToolBanner({ tool, notice, names, onCancel }: MapToolBannerProps) {
  if (tool) {
    const who = tool.droneIds.map((id) => names.get(id) ?? id).join(', ');
    return (
      <div className="map-tool-banner" role="status">
        {tool.kind === 'waypoint' ? <Crosshair size={16} aria-hidden /> : <SquareDashed size={16} aria-hidden />}
        <span>
          {tool.kind === 'waypoint'
            ? `Click on the map to send ${who} there`
            : `Press and drag on the map to draw the patrol area for ${who}`}
          <span className="map-tool-key"> · Esc to cancel</span>
        </span>
        <button type="button" className="icon-btn" aria-label="Cancel" onClick={onCancel}>
          <X size={16} />
        </button>
      </div>
    );
  }
  if (notice) {
    return (
      <div className={`map-tool-banner is-notice${notice.error ? ' is-error' : ''}`} role="status">
        <span>{notice.text}</span>
        {notice.action && (
          <button type="button" className="map-tool-action" onClick={notice.action.run}>
            {notice.action.label}
          </button>
        )}
      </div>
    );
  }
  return null;
}
