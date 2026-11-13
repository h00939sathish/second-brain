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

    eventSource.addEventListener('log', (e: MessageEvent) => {
      try {
        const data = JSON.parse(e.data);
        lineCounterRef.current += 1;
        setLines((prev) => [
          ...prev.slice(-1000),
          {
            id: lineCounterRef.current,
            line: data.line ?? String(e.data),
            timestamp: new Date().toLocaleTimeString(),
          },
        ]);
        setStatus('streaming');
      } catch {
        lineCounterRef.current += 1;
        setLines((prev) => [
          ...prev.slice(-1000),
          {
            id: lineCounterRef.current,
            line: e.data,
            timestamp: new Date().toLocaleTimeString(),
          },
        ]);
      }
    });

    eventSource.onerror = () => {
      setStatus('disconnected');
      eventSource.close();
    };

    return () => {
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
