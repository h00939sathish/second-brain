import { useEffect, useRef, useState, useCallback } from 'react';

export type SSEConnectionStatus = 'connected' | 'connecting' | 'polling' | 'offline';

export interface UseSSEOptions {
  endpoint: string;
  enabled?: boolean;
  onEvent?: (event: MessageEvent) => void;
  onConnected?: (data: any) => void;
  fallbackPollInterval?: number;
  onPollFallback?: () => void;
}

export interface UseSSEResult {
  status: SSEConnectionStatus;
  lastSeq: number;
  reconnectCount: number;
  disconnect: () => void;
  reconnect: () => void;
}

/**
 * Robust SSE client with exponential backoff, sequence continuity,
 * and automatic fallback polling for multi-client reconnection.
 */
export function useSSE({
  endpoint,
  enabled = true,
  onEvent,
  onConnected,
  fallbackPollInterval = 4000,
  onPollFallback,
}: UseSSEOptions): UseSSEResult {
  const [status, setStatus] = useState<SSEConnectionStatus>('connecting');
  const [lastSeq, setLastSeq] = useState<number>(0);
  const [reconnectCount, setReconnectCount] = useState<number>(0);

  const eventSourceRef = useRef<EventSource | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  const backoffDelayRef = useRef<number>(1000);
  const reconnectTimerRef = useRef<number | null>(null);
  const lastSeqRef = useRef<number>(0);
  const isCancelledRef = useRef<boolean>(false);

  // Keep callback refs updated to avoid re-subscription cycles
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const onConnectedRef = useRef(onConnected);
  onConnectedRef.current = onConnected;
  const onPollFallbackRef = useRef(onPollFallback);
  onPollFallbackRef.current = onPollFallback;

  const cleanupTimers = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const closeEventSource = useCallback(() => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
  }, []);

  const startFallbackPolling = useCallback(() => {
    if (pollTimerRef.current === null && onPollFallbackRef.current) {
      pollTimerRef.current = window.setInterval(() => {
        onPollFallbackRef.current?.();
      }, fallbackPollInterval);
    }
  }, [fallbackPollInterval]);

  const connect = useCallback(() => {
    if (!enabled || isCancelledRef.current) return;

    closeEventSource();
    cleanupTimers();

    const delimiter = endpoint.includes('?') ? '&' : '?';
    const seqParam = lastSeqRef.current > 0 ? `${delimiter}since=${lastSeqRef.current}` : '';
    const fullUrl = `${endpoint}${seqParam}`;

    try {
      setStatus('connecting');
      const es = new EventSource(fullUrl);
      eventSourceRef.current = es;

      es.onopen = () => {
        if (isCancelledRef.current) return;
        setStatus('connected');
        backoffDelayRef.current = 1000; // Reset backoff on success
        if (pollTimerRef.current !== null) {
          window.clearInterval(pollTimerRef.current);
          pollTimerRef.current = null;
        }
      };

      es.addEventListener('connected', (e: MessageEvent) => {
        if (isCancelledRef.current) return;
        try {
          const parsed = JSON.parse(e.data);
          if (typeof parsed.last_seq === 'number') {
            lastSeqRef.current = parsed.last_seq;
            setLastSeq(parsed.last_seq);
          }
          onConnectedRef.current?.(parsed);
        } catch {}
      });

      es.onmessage = (e: MessageEvent) => {
        if (isCancelledRef.current) return;
        try {
          const data = JSON.parse(e.data);
          if (data && typeof data.sequence === 'number') {
            const nextSeq = Math.max(lastSeqRef.current, data.sequence);
            lastSeqRef.current = nextSeq;
            setLastSeq(nextSeq);
          }
        } catch {}
        onEventRef.current?.(e);
      };

      es.onerror = () => {
        if (isCancelledRef.current) return;
        closeEventSource();
        setStatus('polling');
        startFallbackPolling();

        // Schedule SSE reconnect with exponential backoff
        const delay = Math.min(backoffDelayRef.current, 15000);
        backoffDelayRef.current = delay * 1.5;

        reconnectTimerRef.current = window.setTimeout(() => {
          setReconnectCount((c) => c + 1);
          connect();
        }, delay);
      };
    } catch {
      setStatus('polling');
      startFallbackPolling();
    }
  }, [endpoint, enabled, closeEventSource, cleanupTimers, startFallbackPolling]);

  useEffect(() => {
    isCancelledRef.current = false;
    if (enabled) {
      connect();
    } else {
      closeEventSource();
      cleanupTimers();
      setStatus('offline');
    }

    return () => {
      isCancelledRef.current = true;
      closeEventSource();
      cleanupTimers();
    };
  }, [enabled, endpoint, connect, closeEventSource, cleanupTimers]);

  return {
    status,
    lastSeq,
    reconnectCount,
    disconnect: () => {
      closeEventSource();
      cleanupTimers();
      setStatus('offline');
    },
    reconnect: () => {
      backoffDelayRef.current = 1000;
      connect();
    },
  };
}

export default useSSE;
