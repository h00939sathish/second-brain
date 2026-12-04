import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import {
  KanbanTask,
  FileLease,
  AgentHandoff,
  ContextStreamMessage,
  LogEntry,
  GraphNode,
  AgentPresence,
} from '../types';
import { useSSE, SSEConnectionStatus } from './useSSE';

export type ConnectionStatus = SSEConnectionStatus;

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
  trustCapability: string;
  trustMode: string;
  health: { ok: boolean; status: string; detail?: string } | null;
  apiOnline: boolean | null;
  lastSuccessfulFetch: string;
  connectionStatus: ConnectionStatus;
  setKanbanTasks: React.Dispatch<React.SetStateAction<KanbanTask[]>>;
  setFileLeases: React.Dispatch<React.SetStateAction<FileLease[]>>;
  setGraphNodes: React.Dispatch<React.SetStateAction<GraphNode[]>>;
  setLogs: React.Dispatch<React.SetStateAction<LogEntry[]>>;
  refresh: () => Promise<void>;
}

function getInitialSnapshot(scopeKey: string): any {
  if (typeof window === 'undefined') return null;
  try {
    const raw = localStorage.getItem(`mc_snapshot_${scopeKey}`);
    if (raw) return JSON.parse(raw);
  } catch {
    // Ignore storage parse errors
  }
  return null;
}

export function useMissionControlState(workspace: string): UseMissionControlStateResult {
  const scopeKey = workspace || 'all';
  const initialSnap = useMemo(() => getInitialSnapshot(scopeKey), [scopeKey]);

  const [daemon, setDaemon] = useState<{ active: boolean; detail: string; pid?: number }>(
    initialSnap?.daemon ?? {
      active: false,
      detail: 'connecting',
    }
  );
  const [workspaces, setWorkspaces] = useState<string[]>(initialSnap?.workspaces ?? []);
  const [vaultPath, setVaultPath] = useState(initialSnap?.vault ?? '');
  const [kanbanTasks, setKanbanTasks] = useState<KanbanTask[]>(initialSnap?.tasks ?? []);
  const [fileLeases, setFileLeases] = useState<FileLease[]>(initialSnap?.leases ?? []);
  const [handoffs, setHandoffs] = useState<AgentHandoff[]>(initialSnap?.handoffs ?? []);
  const [contextMessages, setContextMessages] = useState<ContextStreamMessage[]>(initialSnap?.context ?? []);
  const [logs, setLogs] = useState<LogEntry[]>(initialSnap?.logs ?? []);
  const [graphNodes, setGraphNodes] = useState<GraphNode[]>(initialSnap?.graph ?? []);
  const [agents, setAgents] = useState<AgentPresence[]>(initialSnap?.agents ?? []);
  const [trustCapability, setTrustCapability] = useState<string>(initialSnap?.trust_capability || 'bootstrap');
  const [trustMode, setTrustMode] = useState<string>(initialSnap?.trust_mode || 'bootstrap');
  const [health, setHealth] = useState<{ ok: boolean; status: string; detail?: string } | null>(initialSnap?.health || null);
  const [apiOnline, setApiOnline] = useState<boolean | null>(initialSnap ? true : null);
  const [lastSuccessfulFetch, setLastSuccessfulFetch] = useState<string>('');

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
        setTrustCapability(data.trust_capability || 'bootstrap');
        setTrustMode(data.trust_mode || 'bootstrap');
        setHealth(data.health || null);

        if (Array.isArray(data.tasks)) setKanbanTasks(data.tasks);
        if (Array.isArray(data.leases)) setFileLeases(data.leases);
        if (Array.isArray(data.handoffs)) setHandoffs(data.handoffs);
        if (Array.isArray(data.context)) setContextMessages(data.context);
        if (Array.isArray(data.logs)) setLogs(data.logs.slice(-500));
        if (Array.isArray(data.graph)) setGraphNodes(data.graph);
        if (Array.isArray(data.agents)) setAgents(data.agents);

        try {
          localStorage.setItem(`mc_snapshot_${scopeKey}`, JSON.stringify(data));
        } catch {
          // Ignore storage quota errors
        }

        setApiOnline(true);
        setLastSuccessfulFetch(new Date().toLocaleTimeString());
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
    } catch {
      setApiOnline(false);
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

  // Initial fetch on mount or scope switch
  useEffect(() => {
    fetchSnapshot();
  }, [fetchSnapshot]);

  // 2. Setup Server-Sent Events (SSE) stream via useSSE
  const sseEndpoint = `/api/events/stream${scope}`;
  const sse = useSSE({
    endpoint: sseEndpoint,
    enabled: true,
    fallbackPollInterval: 4000,
    onPollFallback: fetchSnapshot,
    onEvent: () => {
      scheduleRefresh();
    },
    onConnected: () => {
      setApiOnline(true);
    },
  });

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
    trustCapability,
    trustMode,
    health,
    apiOnline,
    lastSuccessfulFetch,
    connectionStatus: sse.status,
    setKanbanTasks,
    setFileLeases,
    setGraphNodes,
    setLogs,
    refresh: fetchSnapshot,
  };
}
