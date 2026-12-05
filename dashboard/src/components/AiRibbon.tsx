import { useEffect, useState } from 'react';
import { Activity, BrainCircuit, ChevronDown, ChevronUp, Cpu } from 'lucide-react';
import type { AiThinking } from '../types';
import './AiRibbon.css';

export interface AiRibbonProps {
  thinking: AiThinking | null;
  /** Shift right to make room for the open left drawer. */
  drawerOpen: boolean;
}

const STORAGE_KEY = 'tactical-dashboard.aiRibbon';

/** Minimized/expanded preference, persisted in localStorage (offline-safe). */
function useMinimized(): [boolean, (next: boolean) => void] {
  const [minimized, setMinimized] = useState<boolean>(() => {
    try {
      return localStorage.getItem(STORAGE_KEY) === 'minimized';
    } catch {
      return false;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, minimized ? 'minimized' : 'expanded');
    } catch {
      /* storage unavailable: keep in memory only */
    }
  }, [minimized]);
  return [minimized, setMinimized];
}

/**
 * Read-only view of the agent's reasoning (`ai_thinking`): whatever step it
 * reports, the model, its confidence and a summary. Clicking the summary
 * expands the list of thought steps. Operator decisions are made in JetBrains
 * Air, not here.
 */
export function AiRibbon({ thinking, drawerOpen }: AiRibbonProps) {
  const [minimized, setMinimized] = useMinimized();
  const [stepsOpen, setStepsOpen] = useState(false);
  const confidence = Math.round(thinking?.confidence_pct ?? 0);
  const confTone = confidence >= 75 ? 'high' : confidence >= 45 ? 'mid' : 'low';
  const step = thinking?.current_step || 'Waiting for the AI agent…';
  const summary = thinking?.thought_summary || 'No reasoning reported yet.';
  const steps = thinking?.thought_steps ?? [];
  const dock = `ai-ribbon-dock${drawerOpen ? ' with-drawer' : ''}`;

  if (minimized) {
    return (
      <div className={dock}>
        <section className="ai-pill" aria-label="AI thinking (minimized)">
          <span className={`pill-status is-${confTone}`} title={`${step}\n${summary}`}>
            <BrainCircuit size={14} aria-hidden />
            <span className="pill-step">AI: {step}</span>
            <span className="pill-confidence">· {thinking ? `${confidence}%` : '—'}</span>
          </span>
          <button type="button" className="ribbon-toggle" onClick={() => setMinimized(false)} aria-label="Expand AI ribbon">
            <ChevronUp size={14} aria-hidden /> Expand
          </button>
        </section>
      </div>
    );
  }

  return (
    <div className={dock}>
      <section className="ai-ribbon" aria-label="AI thinking">
        <div className="ribbon-row">
          <span className="current-step" title={step} aria-live="polite">
            <Activity size={14} aria-hidden />
            <span className="current-step-text">{step}</span>
          </span>
          <div className="ribbon-telemetry">
            <span className="model-badge" title={`Active model: ${thinking?.active_model ?? 'unknown'}`}>
              <Cpu size={12} aria-hidden />
              {thinking?.active_model ?? '—'}
            </span>
            <span className="confidence" title="Model confidence">
              <span className="confidence-track">
                <span className={`confidence-fill is-${confTone}`} style={{ width: `${confidence}%` }} />
              </span>
              <span className="confidence-value">{confidence}%</span>
            </span>
            <button type="button" className="ribbon-toggle" onClick={() => setMinimized(true)} aria-label="Minimize AI ribbon">
              <ChevronDown size={14} aria-hidden /> Minimize
            </button>
          </div>
        </div>

        <button
          type="button"
          className={`thought${stepsOpen ? ' is-open' : ''}`}
          onClick={() => setStepsOpen((v) => !v)}
          aria-expanded={stepsOpen}
          aria-controls="ai-thought-steps"
          title={stepsOpen ? 'Hide thought steps' : 'Show thought steps'}
        >
          <BrainCircuit size={14} aria-hidden />
          <p>{summary}</p>
          {steps.length > 0 && (
            <span className="thought-count">
              {steps.length} step{steps.length === 1 ? '' : 's'}
              {stepsOpen ? <ChevronDown size={12} aria-hidden /> : <ChevronUp size={12} aria-hidden />}
            </span>
          )}
        </button>

        {stepsOpen && (
          <ol id="ai-thought-steps" className="thought-steps">
            {steps.length === 0 ? (
              <li className="thought-empty">The agent has not reported any steps.</li>
            ) : (
              steps.map((text, i) => (
                <li key={`${i}-${text}`} className={i === steps.length - 1 ? 'is-latest' : undefined}>
                  <span className="thought-index">{i + 1}</span>
                  <span>{text}</span>
                </li>
              ))
            )}
          </ol>
        )}
      </section>
    </div>
  );
}
