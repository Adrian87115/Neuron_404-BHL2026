import { useEffect, useState } from 'react';
import { fetchState, POLL_INTERVAL_MS } from '../api';
import type { BridgeState } from '../types';

export interface BridgeStatus {
  /** Last state successfully received; kept while the bridge is down. */
  state: BridgeState | null;
  /** True once a poll has failed and no success has arrived since. */
  offline: boolean;
  /** Whether at least one poll (success or failure) has completed. */
  settled: boolean;
  lastError: string | null;
  lastSuccessAt: number | null;
}

/** Longest gap between retries while the bridge is unreachable. */
const MAX_RETRY_MS = 3000;

/**
 * Polls GET /api/state once per second. Polls never overlap: the next one is
 * scheduled only after the previous one finishes. While offline, retries back
 * off gently (1s → 3s) to keep the console and CPU quiet.
 */
export function useBridgeState(): BridgeStatus {
  const [status, setStatus] = useState<BridgeStatus>({
    state: null,
    offline: false,
    settled: false,
    lastError: null,
    lastSuccessAt: null,
  });

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;

    const tick = async () => {
      const startedAt = performance.now();
      try {
        const state = await fetchState(controller.signal);
        failures = 0;
        setStatus({ state, offline: false, settled: true, lastError: null, lastSuccessAt: Date.now() });
      } catch (err) {
        if (controller.signal.aborted) return;
        failures += 1;
        const message = err instanceof Error ? err.message : String(err);
        // Keep the last known state so the map is never wiped.
        setStatus((prev) => ({ ...prev, offline: true, settled: true, lastError: message }));
      }
      if (controller.signal.aborted) return;
      const target = failures === 0 ? POLL_INTERVAL_MS : Math.min(MAX_RETRY_MS, POLL_INTERVAL_MS * failures);
      const elapsed = performance.now() - startedAt;
      timer = setTimeout(tick, Math.max(0, target - elapsed));
    };

    void tick();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, []);

  return status;
}
