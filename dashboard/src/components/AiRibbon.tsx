import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, BrainCircuit, Check, ChevronDown, ChevronRight, ChevronUp, Cpu, Loader2, RotateCcw } from 'lucide-react';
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

const IDLE: SendState = { status: 'idle' };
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
 * Send state for the pending tie-breaker. Lives in the ribbon (not the prompt)
 * so minimizing and re-expanding keeps "SENT TO BRIDGE"; a new tie-breaker id
 * starts fresh.
 */
function useTieBreakerSend(tie: TieBreaker | null): [SendState, (choice: string) => void] {
  const [entry, setEntry] = useState<{ tieId: string; state: SendState } | null>(null);
  const state = tie && entry?.tieId === tie.id ? entry.state : IDLE;
  const tieId = tie?.id ?? null;

  const choose = useCallback(
    (choice: string) => {
      if (!tieId || state.status === 'sending' || state.status === 'sent') return;
      setEntry({ tieId, state: { status: 'sending', choice } });
      postOperatorAction('TIE_BREAKER', tieId, { choice }).then(
        () => setEntry({ tieId, state: { status: 'sent', choice } }),
        (err: unknown) => {
          const message = err instanceof Error ? err.message : 'Request failed';
          setEntry({ tieId, state: { status: 'error', choice, message } });
        },
      );
    },
    [tieId, state.status],
  );
  return [state, choose];
}

function PipelineStepper({ stage }: { stage: AiStream['pipeline_stage'] | null }) {
  const activeIndex = stage ? PIPELINE_STAGES.indexOf(stage) : -1;
  return (
    <ol className="pipeline" aria-label="AI pipeline stage">
      {PIPELINE_STAGES.map((s, i) => {
        const state = i < activeIndex ? 'done' : i === activeIndex ? 'active' : 'todo';
        return (
          <li key={s} className={`pipeline-step is-${state}`} aria-current={state === 'active' ? 'step' : undefined}>
            <span className="step-dot">{state === 'done' ? <Check size={9} strokeWidth={3.5} /> : i + 1}</span>
            <span className="step-label">{s}</span>
            {i < PIPELINE_STAGES.length - 1 && <ChevronRight className="step-sep" size={12} aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}

function TieBreakerPrompt({ tie, state, onChoose }: { tie: TieBreaker; state: SendState; onChoose: (choice: string) => void }) {
  const locked = state.status === 'sending' || state.status === 'sent';
  return (
    <div className={`tie-breaker is-${state.status}`} role="alert">
      <div className="tie-head">
        <AlertTriangle size={14} aria-hidden />
        <span className="tie-kicker">Tie-breaker</span>
        <p className="tie-prompt">{tie.prompt}</p>
        {state.status === 'sent' && (
          <span className="tie-sent">
            <Check size={12} strokeWidth={3} aria-hidden /> SENT TO BRIDGE
          </span>
        )}
        {state.status === 'error' && (
          <span className="tie-error" title={state.message}>
            <RotateCcw size={12} aria-hidden /> NOT SENT — TAP TO RETRY
          </span>
        )}
      </div>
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
              onClick={() => onChoose(option)}
            >
              {chosen && state.status === 'sending' && <Loader2 className="spin" size={13} aria-hidden />}
              {chosen && state.status === 'sent' && <Check size={13} strokeWidth={3} aria-hidden />}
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
  const [minimized, setMinimized] = useMinimized();
  const [thoughtOpen, setThoughtOpen] = useState(false);
  const confidence = Math.round(stream?.confidence_pct ?? 0);
  const confTone = confidence >= 75 ? 'high' : confidence >= 45 ? 'mid' : 'low';
  const stage = stream?.pipeline_stage ?? null;
  const tie = stream?.pending_tie_breaker ?? null;
  const [send, choose] = useTieBreakerSend(tie);
  const thought = stream?.thought_summary || 'Waiting for the AI pipeline…';
  const dock = `ai-ribbon-dock${drawerOpen ? ' with-drawer' : ''}`;

  if (minimized) {
    const awaiting = tie !== null && send.status !== 'sent';
    return (
      <div className={dock}>
        <section className="ai-pill" aria-label="AI thought stream (minimized)">
          <span className={`pill-status is-${confTone}`} title={thought}>
            <BrainCircuit size={14} aria-hidden />
            AI: {stage ?? '—'} · {stream ? `${confidence}%` : '—'}
          </span>
          {tie && (
            <button
              type="button"
              className={`pill-tie${awaiting ? ' is-pending' : ' is-sent'}`}
              onClick={() => setMinimized(false)}
              title={tie.prompt}
            >
              {awaiting ? <AlertTriangle size={12} aria-hidden /> : <Check size={12} strokeWidth={3} aria-hidden />}
              {awaiting ? '1 Tie-Breaker' : 'Tie-Breaker sent'}
            </button>
          )}
          <button type="button" className="ribbon-toggle" onClick={() => setMinimized(false)} aria-label="Expand AI ribbon">
            <ChevronUp size={14} aria-hidden /> Expand
          </button>
        </section>
      </div>
    );
  }

  return (
    <div className={dock}>
      <section className="ai-ribbon" aria-label="AI thought stream">
        {tie && <TieBreakerPrompt tie={tie} state={send} onChoose={choose} />}

        <div className="ribbon-row">
          <PipelineStepper stage={stage} />
          <div className="ribbon-telemetry">
            <span className="model-badge" title={`Active model: ${stream?.active_model ?? 'unknown'}`}>
              <Cpu size={12} aria-hidden />
              {stream?.active_model ?? '—'}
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
          className={`thought${thoughtOpen ? ' is-open' : ''}`}
          onClick={() => setThoughtOpen((v) => !v)}
          aria-expanded={thoughtOpen}
          title={thoughtOpen ? 'Collapse' : thought}
        >
          <BrainCircuit size={14} aria-hidden />
          <p>{thought}</p>
        </button>
      </section>
    </div>
  );
}
