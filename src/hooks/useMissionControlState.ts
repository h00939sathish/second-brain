import { useState, useEffect, useRef, useCallback } from 'react';
import {
  KanbanTask,
  FileLease,
  AgentHandoff,
  ContextStreamMessage,
  LogEntry,
  GraphNode,
  AgentPresence,
} from '../types';

export type ConnectionStatus = 'connected' | 'connecting' | 'polling' | 'offline';

export interface UseMissionControlStateResult {
  daemon: { active: boolean; detail: string; pid?: number };
  workspaces: string[];
  vaultPath: string;
  kanbanTasks: KanbanTask[];
  fileLeases: FileLease[];
  handoffs: AgentHandoff[];
  contextMessages: ContextStreamMessage[];
  logs: LogEntry[];
  graphNodes: GraphNode[];
  agents: AgentPresence[];
  apiOnline: boolean | null;
  lastSuccessfulFetch: string;
  connectionStatus: ConnectionStatus;
  setKanbanTasks: React.Dispatch<React.SetStateAction<KanbanTask[]>>;
  setFileLeases: React.Dispatch<React.SetStateAction<FileLease[]>>;
  setGraphNodes: React.Dispatch<React.SetStateAction<GraphNode[]>>;
  setLogs: React.Dispatch<React.SetStateAction<LogEntry[]>>;
  refresh: () => Promise<void>;
}

export function useMissionControlState(workspace: string): UseMissionControlStateResult {
  const [daemon, setDaemon] = useState<{ active: boolean; detail: string; pid?: number }>({
    active: false,
    detail: 'connecting',
  });
  const [workspaces, setWorkspaces] = useState<string[]>([]);
  const [vaultPath, setVaultPath] = useState('');
  const [kanbanTasks, setKanbanTasks] = useState<KanbanTask[]>([]);
  const [fileLeases, setFileLeases] = useState<FileLease[]>([]);
  const [handoffs, setHandoffs] = useState<AgentHandoff[]>([]);
  const [contextMessages, setContextMessages] = useState<ContextStreamMessage[]>([]);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [graphNodes, setGraphNodes] = useState<GraphNode[]>([]);
  const [agents, setAgents] = useState<AgentPresence[]>([]);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [lastSuccessfulFetch, setLastSuccessfulFetch] = useState<string>('');
  const [connectionStatus, setConnectionStatus] = useState<ConnectionStatus>('connecting');

  const lastSeqRef = useRef<number>(0);
  const refreshTimerRef = useRef<number | null>(null);

  const scope = workspace ? `?workspace=${encodeURIComponent(workspace)}` : '?all=1';

  // 1. Authoritative snapshot fetch (Consolidated endpoint with graceful fallback)
  const fetchSnapshot = useCallback(async () => {
    try {
      const res = await fetch(`/api/mission-control/state${scope}`);
      if (res.ok) {
        const data = await res.json();
        setDaemon(data.daemon ?? { active: false, detail: 'unreachable' });
        setWorkspaces(data.workspaces ?? []);
        setVaultPath(data.vault ?? '');

        if (Array.isArray(data.tasks)) setKanbanTasks(data.tasks);
        if (Array.isArray(data.leases)) setFileLeases(data.leases);
        if (Array.isArray(data.handoffs)) setHandoffs(data.handoffs);
        if (Array.isArray(data.context)) setContextMessages(data.context);
        if (Array.isArray(data.logs)) setLogs(data.logs.slice(-500));
        if (Array.isArray(data.graph)) setGraphNodes(data.graph);
        if (Array.isArray(data.agents)) setAgents(data.agents);

        setApiOnline(true);
        setLastSuccessfulFetch(new Date().toLocaleTimeString());
        setConnectionStatus((prev) => (prev === 'offline' ? 'connected' : prev));
        return;
      }

      // Fallback: parallel fetch if consolidated endpoint returns non-200
      const responses = await Promise.all([
        fetch('/api/status'),
        fetch(`/api/tasks${scope}`),
        fetch(`/api/leases${scope}`),
        fetch(`/api/handoffs${scope}`),
        fetch(`/api/context${scope}`),
        fetch(`/api/logs${scope}`),
        fetch(`/api/graph${scope}`),
        fetch(`/api/agents${scope}`),
      ]);

      if (responses.some((r) => !r.ok)) {
        throw new Error('API unreachable');
      }

      const [
        statusData,
        tasksData,
        leasesData,
        handoffsData,
        contextData,
        logsData,
        graphData,
        agentsData,
      ] = await Promise.all(responses.map((r) => r.json()));

      setDaemon(statusData.daemon ?? { active: false, detail: 'unreachable' });
      setWorkspaces(statusData.workspaces ?? []);
      setVaultPath(statusData.vault ?? '');

      if (Array.isArray(tasksData)) setKanbanTasks(tasksData);
      if (Array.isArray(leasesData)) setFileLeases(leasesData);
      if (Array.isArray(handoffsData)) setHandoffs(handoffsData);
      if (Array.isArray(contextData)) setContextMessages(contextData);
      if (Array.isArray(logsData)) setLogs(logsData.slice(-500));
      if (Array.isArray(graphData)) setGraphNodes(graphData);
      if (Array.isArray(agentsData)) setAgents(agentsData);

      setApiOnline(true);
      setLastSuccessfulFetch(new Date().toLocaleTimeString());
      setConnectionStatus((prev) => (prev === 'offline' ? 'connected' : prev));
    } catch {
      setApiOnline(false);
      setConnectionStatus('offline');
      setKanbanTasks([]);
      setFileLeases([]);
      setHandoffs([]);
      setContextMessages([]);
      setLogs([]);
      setGraphNodes([]);
      setAgents([]);
    }
  }, [scope]);

  // Debounced snapshot refresh when event stream emits changes
  const scheduleRefresh = useCallback(() => {
    if (refreshTimerRef.current !== null) {
      window.clearTimeout(refreshTimerRef.current);
    }
    refreshTimerRef.current = window.setTimeout(() => {
      fetchSnapshot();
    }, 150);
  }, [fetchSnapshot]);

  // 2. Setup Server-Sent Events (SSE) stream with automatic polling fallback
  useEffect(() => {
    let cancelled = false;
    let pollInterval: number | null = null;
    let eventSource: EventSource | null = null;

    fetchSnapshot();

    const sseUrl = `/api/events/stream${scope}${
      lastSeqRef.current > 0 ? `&since=${lastSeqRef.current}` : ''
    }`;

    try {
      eventSource = new EventSource(sseUrl);

      eventSource.onopen = () => {
        if (cancelled) return;
        setConnectionStatus('connected');
        setApiOnline(true);
        if (pollInterval !== null) {
          window.clearInterval(pollInterval);
          pollInterval = null;
        }
      };

      eventSource.addEventListener('connected', (e: MessageEvent) => {
        try {
          const data = JSON.parse(e.data);
          if (data.last_seq) lastSeqRef.current = data.last_seq;
        } catch {}
      });

      // Handle live incoming domain events
      eventSource.onmessage = (e: MessageEvent) => {
        if (cancelled) return;
        try {
          const ev = JSON.parse(e.data);
          if (ev.sequence) {
            lastSeqRef.current = Math.max(lastSeqRef.current, ev.sequence);
          }
          scheduleRefresh();
        } catch {}
      };

      eventSource.onerror = () => {
        if (cancelled) return;
        setConnectionStatus('polling');
        if (pollInterval === null) {
          pollInterval = window.setInterval(fetchSnapshot, 4000);
        }
      };
    } catch {
      setConnectionStatus('polling');
      pollInterval = window.setInterval(fetchSnapshot, 4000);
    }

    return () => {
      cancelled = true;
      if (eventSource) {
        eventSource.close();
      }
      if (pollInterval !== null) {
        window.clearInterval(pollInterval);
      }
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
      }
    };
  }, [scope, fetchSnapshot, scheduleRefresh]);

  return {
    daemon,
    workspaces,
    vaultPath,
    kanbanTasks,
    fileLeases,
    handoffs,
    contextMessages,
    logs,
    graphNodes,
    agents,
    apiOnline,
    lastSuccessfulFetch,
    connectionStatus,
    setKanbanTasks,
    setFileLeases,
    setGraphNodes,
    setLogs,
    refresh: fetchSnapshot,
  };
}
