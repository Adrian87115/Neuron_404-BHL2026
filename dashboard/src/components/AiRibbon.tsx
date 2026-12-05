import { useState } from 'react';
import { AlertTriangle, BrainCircuit, Check, ChevronRight, Cpu, Loader2, RotateCcw } from 'lucide-react';
import type { AiStream, TieBreaker } from '../types';
import { PIPELINE_STAGES } from '../types';
import { postOperatorAction } from '../api';
import './AiRibbon.css';

export interface AiRibbonProps {
  stream: AiStream | null;
  /** Shift right to make room for the open left drawer. */
  drawerOpen: boolean;
}

type SendState =
  | { status: 'idle' }
  | { status: 'sending'; choice: string }
  | { status: 'sent'; choice: string }
  | { status: 'error'; choice: string; message: string };

function PipelineStepper({ stage }: { stage: AiStream['pipeline_stage'] | null }) {
  const activeIndex = stage ? PIPELINE_STAGES.indexOf(stage) : -1;
  return (
    <ol className="pipeline" aria-label="AI pipeline stage">
      {PIPELINE_STAGES.map((s, i) => {
        const state = i < activeIndex ? 'done' : i === activeIndex ? 'active' : 'todo';
        return (
          <li key={s} className={`pipeline-step is-${state}`} aria-current={state === 'active' ? 'step' : undefined}>
            <span className="step-dot">{state === 'done' ? <Check size={10} strokeWidth={3} /> : i + 1}</span>
            <span className="step-label">{s}</span>
            {i < PIPELINE_STAGES.length - 1 && <ChevronRight className="step-sep" size={14} aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}

function TieBreakerPrompt({ tie }: { tie: TieBreaker }) {
  // Keyed by tie.id in the parent, so a new tie-breaker starts fresh.
  const [state, setState] = useState<SendState>({ status: 'idle' });
  const locked = state.status === 'sending' || state.status === 'sent';

  const choose = async (choice: string) => {
    if (locked) return;
    setState({ status: 'sending', choice });
    try {
      await postOperatorAction('TIE_BREAKER', tie.id, { choice });
      setState({ status: 'sent', choice });
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Request failed';
      setState({ status: 'error', choice, message });
    }
  };

  return (
    <div className={`tie-breaker is-${state.status}`} role="alert">
      <div className="tie-head">
        <AlertTriangle size={16} aria-hidden />
        <span className="tie-kicker">Operator tie-breaker</span>
        {state.status === 'sent' && (
          <span className="tie-sent">
            <Check size={13} strokeWidth={3} aria-hidden /> SENT TO BRIDGE
          </span>
        )}
        {state.status === 'error' && (
          <span className="tie-error" title={state.message}>
            <RotateCcw size={13} aria-hidden /> NOT SENT — TAP TO RETRY
          </span>
        )}
      </div>
      <p className="tie-prompt">{tie.prompt}</p>
      <div className="tie-options">
        {tie.options.map((option) => {
          const chosen = 'choice' in state && state.choice === option;
          return (
            <button
              key={option}
              type="button"
              className={`tie-option${chosen ? ' is-chosen' : ''}`}
              disabled={locked && !chosen}
              aria-pressed={chosen}
              onClick={() => void choose(option)}
            >
              {chosen && state.status === 'sending' && <Loader2 className="spin" size={14} aria-hidden />}
              {chosen && state.status === 'sent' && <Check size={14} strokeWidth={3} aria-hidden />}
              {option}
            </button>
          );
        })}
        {tie.options.length === 0 && <span className="tie-empty">No options provided by the bridge.</span>}
      </div>
    </div>
  );
}

export function AiRibbon({ stream, drawerOpen }: AiRibbonProps) {
  const confidence = stream?.confidence_pct ?? 0;
  const confTone = confidence >= 75 ? 'high' : confidence >= 45 ? 'mid' : 'low';
  const tie = stream?.pending_tie_breaker ?? null;

  return (
    <div className={`ai-ribbon-dock${drawerOpen ? ' with-drawer' : ''}`}>
      <section className="ai-ribbon" aria-label="AI thought stream">
        {tie && <TieBreakerPrompt key={tie.id} tie={tie} />}

        <div className="ribbon-row">
          <PipelineStepper stage={stream?.pipeline_stage ?? null} />
          <div className="ribbon-telemetry">
            <span className="model-badge" title="Active model">
              <Cpu size={13} aria-hidden />
              {stream?.active_model ?? '—'}
            </span>
            <span className="confidence" title="Model confidence">
              <span className="confidence-track">
                <span className={`confidence-fill is-${confTone}`} style={{ width: `${confidence}%` }} />
              </span>
              <span className="confidence-value">{Math.round(confidence)}%</span>
            </span>
          </div>
        </div>

        <div className="thought">
          <BrainCircuit size={16} aria-hidden />
          <p>{stream?.thought_summary || 'Waiting for the AI pipeline…'}</p>
        </div>
      </section>
    </div>
  );
}
