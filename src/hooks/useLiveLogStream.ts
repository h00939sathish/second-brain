import { useEffect, useState, useRef, useCallback } from 'react';

export interface LogLine {
  id: number;
  line: string;
  timestamp: string;
}

export interface UseLiveLogStreamResult {
  lines: LogLine[];
  status: 'connecting' | 'streaming' | 'waiting' | 'disconnected' | 'error';
  logFile: string | null;
  clear: () => void;
  isAutoScroll: boolean;
  setIsAutoScroll: (autoScroll: boolean) => void;
  scrollRef: React.RefObject<HTMLDivElement | null>;
}

export function useLiveLogStream(
  taskId: string | null | undefined,
  workspace: string = '',
  enabled: boolean = true
): UseLiveLogStreamResult {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [status, setStatus] = useState<'connecting' | 'streaming' | 'waiting' | 'disconnected' | 'error'>('disconnected');
  const [logFile, setLogFile] = useState<string | null>(null);
  const [isAutoScroll, setIsAutoScroll] = useState<boolean>(true);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const lineCounterRef = useRef<number>(0);

  const clear = useCallback(() => {
    setLines([]);
    lineCounterRef.current = 0;
  }, []);

  useEffect(() => {
    if (!enabled || !taskId) {
      setStatus('disconnected');
      return;
    }

    setStatus('connecting');
    const query = new URLSearchParams({
      task_id: taskId,
      workspace: workspace || 'second-brain',
      tail: '200',
    });

    const url = `/api/logs/stream?${query.toString()}`;
    const eventSource = new EventSource(url);

    eventSource.onopen = () => {
      setStatus('connecting');
    };

    eventSource.addEventListener('status', (e: MessageEvent) => {
      try {
        const data = JSON.parse(e.data);
        if (data.file) {
          setLogFile(data.file);
        }
        if (data.status === 'streaming') {
          setStatus('streaming');
        } else if (data.status === 'waiting') {
          setStatus('waiting');
        }
      } catch {
        // ignore parse error
      }
    });

    const bufferRef: LogLine[] = [];
    let flushTimer: number | null = null;

    const flush = () => {
      if (bufferRef.length > 0) {
        const batch = bufferRef.splice(0, bufferRef.length);
        setLines((prev) => [...prev.slice(-(1000 - batch.length)), ...batch]);
        setStatus('streaming');
      }
      flushTimer = null;
    };

    const pushLine = (lineContent: string) => {
      lineCounterRef.current += 1;
      bufferRef.push({
        id: lineCounterRef.current,
        line: lineContent,
        timestamp: new Date().toLocaleTimeString(),
      });
      if (flushTimer === null) {
        flushTimer = window.setTimeout(flush, 50);
      }
    };

    eventSource.addEventListener('log', (e: MessageEvent) => {
      try {
        const data = JSON.parse(e.data);
        pushLine(data.line ?? String(e.data));
      } catch {
        pushLine(e.data);
      }
    });

    eventSource.onerror = () => {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
        flush();
      }
      setStatus('disconnected');
      eventSource.close();
    };

    return () => {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
      }
      eventSource.close();
    };
  }, [taskId, workspace, enabled]);

  // Handle auto-scroll
  useEffect(() => {
    if (isAutoScroll && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [lines, isAutoScroll]);

  return {
    lines,
    status,
    logFile,
    clear,
    isAutoScroll,
    setIsAutoScroll,
    scrollRef,
  };
}
