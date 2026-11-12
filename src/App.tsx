import React, { useState, useEffect } from 'react';
import {
  NavigationTab,
  KanbanTask,
  LogEntry,
  InferenceRecord,
  ModelConsumptionPoint,
  QueueTask,
  WorkflowPipeline,
  AgentPresence,
  KanbanStatus,
} from './types';
import { TopAppBar } from './components/TopAppBar';
import { SideNavBar } from './components/SideNavBar';
import { FloorView } from './components/FloorView';
import { WorkflowOrchestratorView } from './components/WorkflowOrchestratorView';
import { TokenTelemetryView } from './components/TokenTelemetryView';
import { KanbanBoardView } from './components/KanbanBoardView';
import { LiveTerminalLogsView } from './components/LiveTerminalLogsView';
import { KnowledgeGraphView } from './components/KnowledgeGraphView';
import { SpecsEditorView } from './components/SpecsEditorView';
import { NetworkLoadBalancerView } from './components/NetworkLoadBalancerView';
import { ChatroomDeliberationView } from './components/ChatroomDeliberationView';
import { SearchModal } from './components/SearchModal';
import { SettingsModal } from './components/SettingsModal';
import { NotificationsDrawer } from './components/NotificationsDrawer';
import { TaskDetailModal } from './components/TaskDetailModal';
import { CreateTaskModal, DocsSupportModal } from './components/CreateTaskModal';

// Empty by construction (spec-20261105-91a7f6): every panel shows only what the
// API actually reports. The fabricated fixtures live unreferenced in
// data/demoInitialData.ts and must stay there. Inference/consumption/queue/
// daemon-load surfaces have no reporting endpoint yet, so they stay empty
// until one exists.
const EMPTY_CONSUMPTION: ModelConsumptionPoint[] = [];
const EMPTY_INFERENCES: InferenceRecord[] = [];
const EMPTY_QUEUE: QueueTask[] = [];
const EMPTY_PIPELINE: WorkflowPipeline = {
  id: '',
  name: '',
  description: 'No pipeline configured yet - add stages to build one.',
  activeStageId: null,
  isRunning: false,
  currentStepIndex: 0,
  stages: [],
};

export const App: React.FC = () => {
  // Navigation & Brand state - default to Pixel Agents-style Office overview
  const [currentTab, setCurrentTab] = useState<NavigationTab>('floor');
  const [brandVariant, setBrandVariant] = useState<'secondBrain' | 'antigravity'>('secondBrain');

  // Scope: '' means "everything" (the API's ?all=1 view). Reported by the backend,
  // never guessed here.
  const [workspace, setWorkspace] = useState<string>('');
  const [workspaces, setWorkspaces] = useState<string[]>([]);
  const [daemon, setDaemon] = useState<{ active: boolean; detail: string }>({
    active: false,
    detail: 'unknown',
  });
  const [vaultPath, setVaultPath] = useState<string>('');

  // Connectivity truth. apiOnline is null until the first poll answered, so the
  // banner never claims anything it has not observed.
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [lastSuccessfulFetch, setLastSuccessfulFetch] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);

  // Workflow pipeline: starts empty and is operator-configured in the editor.
  const [pipeline, setPipeline] = useState<WorkflowPipeline>(EMPTY_PIPELINE);

  // Core domain states, all empty until the API reports real values.
  const [inferences] = useState<InferenceRecord[]>(EMPTY_INFERENCES);
  const [consumptionData] = useState<ModelConsumptionPoint[]>(EMPTY_CONSUMPTION);
  const [kanbanTasks, setKanbanTasks] = useState<KanbanTask[]>([]);
  const [fileLeases, setFileLeases] = useState([]);
  const [handoffs, setHandoffs] = useState([]);
  const [contextMessages, setContextMessages] = useState([]);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [graphNodes, setGraphNodes] = useState([]);
  const [queueTasks] = useState<QueueTask[]>(EMPTY_QUEUE);
  const [daemonLoads, setDaemonLoads] = useState([]);
  const [agents, setAgents] = useState<AgentPresence[]>([]);

  // Modal / Drawer state
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [isNotificationsOpen, setIsNotificationsOpen] = useState(false);
  const [isCreateTaskOpen, setIsCreateTaskOpen] = useState(false);
  const [docsSupportType, setDocsSupportType] = useState<'docs' | 'support' | null>(null);
  const [selectedTask, setSelectedTask] = useState<KanbanTask | null>(null);

  // Live Second Brain Backend API Polling. Every request is scoped to the selected
  // workspace so the board, leases and logs cannot disagree with each other.
  useEffect(() => {
    const scope = workspace
      ? `?workspace=${encodeURIComponent(workspace)}`
      : '?all=1';
    let cancelled = false;
    const fetchLiveVaultData = async () => {
      try {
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
        // A request that fails or does not return OK counts as unreachable:
        // panels go empty instead of keeping rows the backend could not confirm.
        if (responses.some((r) => !r.ok)) {
          throw new Error('api unreachable');
        }
        if (cancelled) return;
        const [statusData, tasksData, leasesData, handoffsData, contextData, logsData, graphData, agentsData] =
          await Promise.all(responses.map((r) => r.json()));

        setDaemon(statusData.daemon ?? { active: false, detail: 'unreachable' });
        setWorkspaces(statusData.workspaces ?? []);
        setVaultPath(statusData.vault ?? '');

        if (Array.isArray(tasksData)) setKanbanTasks(tasksData);
        if (Array.isArray(leasesData)) setFileLeases(leasesData);
        if (Array.isArray(handoffsData)) setHandoffs(handoffsData);
        if (Array.isArray(contextData)) setContextMessages(contextData);
        // Live snapshot replacement: logs the backend no longer reports
        // disappear instead of accumulating unverified entries.
        if (Array.isArray(logsData)) setLogs(logsData.slice(-500));
        if (Array.isArray(graphData)) setGraphNodes(graphData);
        if (Array.isArray(agentsData)) setAgents(agentsData);

        setApiOnline(true);
        setLastSuccessfulFetch(new Date().toLocaleTimeString());
      } catch {
        if (cancelled) return;
        setApiOnline(false);
        setKanbanTasks([]);
        setFileLeases([]);
        setHandoffs([]);
        setContextMessages([]);
        setLogs([]);
        setGraphNodes([]);
        setAgents([]);
      }
    };

    fetchLiveVaultData();
    const interval = setInterval(fetchLiveVaultData, 3000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [workspace]);

  // The served dashboard picks up its mutation credential (loopback session
  // cookie) from this handshake; without it every mutation is refused.
  useEffect(() => {
    fetch('/api/session').catch(() => null);
  }, []);

  // Keyboard shortcut for Cmd+K Search
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault();
        setIsSearchOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  // Shared mutation helper: send, await the response, and surface errors.
  // Returns { error: null, data } on success or { error, data: null } on
  // failure; no state anywhere changes before the backend has confirmed.
  const postMutation = async (
    url: string,
    body: object,
    method: 'POST' | 'DELETE' = 'POST'
  ): Promise<{ error: string | null; data: any }> => {
    try {
      const res = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => null);
      if (res.ok) return { error: null, data };
      return { error: (data && data.error) || `request failed (HTTP ${res.status})`, data: null };
    } catch {
      return { error: 'API unreachable - request not sent', data: null };
    }
  };

  const showMutationError = (message: string) => setMutationError(message);

  const handleAddTask = async (newTask: KanbanTask) => {
    const assigneeStr = (newTask.assignee?.name || '').toLowerCase();
    let agentId = 'opencode';
    if (assigneeStr.includes('codex')) agentId = 'codex';
    else if (assigneeStr.includes('claude')) agentId = 'claude';
    else if (assigneeStr.includes('antigravity') || assigneeStr.includes('agy')) agentId = 'antigravity';
    else if (assigneeStr.includes('hermes')) agentId = 'hermes';

    const { error, data } = await postMutation('/api/tasks', {
      title: newTask.title,
      project: newTask.tags?.[0] || 'Default',
      spec_id: newTask.specLink || '',
      agent: agentId,
    });
    if (error) {
      showMutationError(`Task not created: ${error}`);
      return;
    }
    // The backend confirmed creation; show it now under its real id and let
    // the poll bring the full record in.
    setKanbanTasks((prev) => [
      { ...newTask, id: data?.id || newTask.id },
      ...prev,
    ]);
  };

  const handleTerminateTask = async (taskId: string) => {
    const { error } = await postMutation(`/api/tasks/${taskId}/terminate`, {});
    if (error) {
      showMutationError(`Terminate not applied: ${error}`);
      return;
    }
    setKanbanTasks((prev) =>
      prev.map((t) => (t.id === taskId ? { ...t, status: 'done', warningMessage: 'Terminated by Operator' } : t))
    );
    if (selectedTask?.id === taskId) {
      setSelectedTask((prev) => (prev ? { ...prev, status: 'done', warningMessage: 'Terminated by Operator' } : null));
    }
  };

  const handleDeleteTask = async (taskId: string) => {
    const { error } = await postMutation(`/api/tasks/${taskId}`, {}, 'DELETE');
    if (error) {
      showMutationError(`Delete not applied: ${error}`);
      return;
    }
    setKanbanTasks((prev) => prev.filter((t) => t.id !== taskId));
    if (selectedTask?.id === taskId) {
      setSelectedTask(null);
    }
  };

  const handleDispatchTask = async (taskId: string) => {
    const { error } = await postMutation('/api/dispatch', { task_id: taskId });
    if (error) {
      showMutationError(`Dispatch failed: ${error}`);
      return;
    }
    setKanbanTasks((prev) =>
      prev.map((t) => (t.id === taskId ? { ...t, status: 'running' } : t))
    );
    if (selectedTask?.id === taskId) {
      setSelectedTask((prev) => (prev ? { ...prev, status: 'running' } : null));
    }
  };

  // Move a card from the board (drag or arrows). Returns null on success so
  // the board can show its own error when the backend refused.
  const handleMoveTask = async (taskId: string, newStatus: KanbanStatus): Promise<string | null> => {
    const { error } = await postMutation(`/api/tasks/${taskId}/move`, { status: newStatus });
    if (error) return error;
    setKanbanTasks((prev) => prev.map((t) => (t.id === taskId ? { ...t, status: newStatus } : t)));
    if (selectedTask?.id === taskId) {
      setSelectedTask((prev) => (prev ? { ...prev, status: newStatus } : prev));
    }
    return null;
  };

  return (
    <div className="min-h-screen bg-[#050505] text-[#F5F5F5] flex flex-col font-sans selection:bg-[#C9A86A]/30 selection:text-[#F5F5F5]">
      {/* Top App Bar */}
      <TopAppBar
        currentTab={currentTab}
        onSelectTab={setCurrentTab}
        onOpenSearch={() => setIsSearchOpen(true)}
        onOpenSettings={() => setIsSettingsOpen(true)}
        onOpenNotifications={() => setIsNotificationsOpen(true)}
        daemon={daemon}
        workspaces={workspaces}
        workspace={workspace}
        onSelectWorkspace={setWorkspace}
        brandVariant={brandVariant}
      />

      {/* Connectivity + mutation banners. Static, never animating. */}
      {(apiOnline === false || mutationError) && (
        <div className="fixed top-16 inset-x-0 z-40 flex flex-col items-center gap-1.5 px-4 pt-2 pointer-events-none">
          {apiOnline === false && (
            <div
              role="alert"
              className="pointer-events-auto max-w-3xl w-full px-4 py-2 font-code-sm text-xs bg-[#E5A93C]/15 border border-[#E5A93C]/40 text-[#E5A93C] rounded-2xl flex items-center gap-2"
            >
              <span className="material-symbols-outlined text-[15px]">wifi_off</span>
              <span>
                Mission Control API unreachable - no live data
                {lastSuccessfulFetch ? `, stale, last updated ${lastSuccessfulFetch}` : ''}. Panels show empty
                states until the API responds.
              </span>
            </div>
          )}
          {mutationError && (
            <div
              role="alert"
              className="pointer-events-auto max-w-3xl w-full px-4 py-2 font-code-sm text-xs bg-[#f87171]/10 border border-[#f87171]/40 text-[#f87171] rounded-2xl flex items-center gap-2"
            >
              <span className="material-symbols-outlined text-[15px]">error</span>
              <span className="flex-1">{mutationError}</span>
              <button
                onClick={() => setMutationError(null)}
                className="px-2.5 py-0.5 rounded-full border border-[#f87171]/40 hover:bg-[#f87171]/20 font-semibold cursor-pointer"
              >
                Dismiss
              </button>
            </div>
          )}
        </div>
      )}

      <div className="flex flex-1 pt-14">
        {/* Side Navigation Bar (Desktop) */}
        <SideNavBar
          currentTab={currentTab}
          onSelectTab={setCurrentTab}
          onOpenDocs={() => setDocsSupportType('docs')}
          onOpenSupport={() => setDocsSupportType('support')}
          brandVariant={brandVariant}
          daemon={daemon}
          activeAgentsCount={agents.filter((a) => a.status === 'running').length}
        />

        {/* Main Content Area */}
        <main className="flex-1 md:ml-64 p-4 md:p-6 lg:p-8 min-w-0 max-w-7xl overflow-x-hidden">
          {currentTab === 'floor' && (
            <FloorView
              agents={agents}
              workspace={workspace}
              workspaces={workspaces}
              onSelectWorkspace={setWorkspace}
              onNavigateToTask={(task) => {
                setCurrentTab('kanban');
                setSelectedTask(kanbanTasks.find((t) => t.id === task.id) ?? null);
              }}
            />
          )}

          {currentTab === 'workflow' && (
            <div className="p-8 max-w-2xl mx-auto text-center mt-12 bg-[#111111] border border-white/10 rounded-2xl">
              <div className="w-12 h-12 rounded-full bg-[#E5A93C]/10 border border-[#E5A93C]/30 flex items-center justify-center text-[#E5A93C] mx-auto mb-4 text-xl">
                ⚠️
              </div>
              <h2 className="text-base font-semibold text-white uppercase tracking-wider mb-2 font-code-sm">
                Workflow Orchestrator Deferred
              </h2>
              <p className="text-white/60 text-xs leading-relaxed mb-6 font-code-sm">
                Speculative drag-to-form team orchestration, autonomous handoffs, and unbacked pipelines have been removed per the Mission Control Rebuild Plan (spec-20261112-1f8063). Real execution order is authoritative in Second Brain DAG dependencies.
              </p>
              <button
                onClick={() => setCurrentTab('floor')}
                className="px-5 py-2 rounded-full bg-[#C9A86A] text-black font-semibold text-xs tracking-wider uppercase hover:bg-[#dfc188] transition-all cursor-pointer"
              >
                Return to Office Overview
              </button>
            </div>
          )}

          {currentTab === 'kanban' && (
            <KanbanBoardView
              tasks={kanbanTasks}
              onMoveTask={handleMoveTask}
              fileLeases={fileLeases}
              handoffs={handoffs}
              contextMessages={contextMessages}
              onOpenTaskModal={(task) => setSelectedTask(task)}
              onAddTask={() => setIsCreateTaskOpen(true)}
              onTerminateTask={handleTerminateTask}
              onDeleteTask={handleDeleteTask}
              onDispatchTask={handleDispatchTask}
              dataUnavailable={apiOnline === false}
              dataLoading={apiOnline === null}
            />
          )}

          {currentTab === 'deliberation' && (
            <ChatroomDeliberationView
              workspace={workspace}
              workspaces={workspaces}
              tasks={kanbanTasks}
            />
          )}

          {currentTab === 'telemetry' && (
            <div className="p-8 max-w-2xl mx-auto text-center mt-12 bg-[#111111] border border-white/10 rounded-2xl">
              <div className="w-12 h-12 rounded-full bg-[#E5A93C]/10 border border-[#E5A93C]/30 flex items-center justify-center text-[#E5A93C] mx-auto mb-4 text-xl">
                ⚠️
              </div>
              <h2 className="text-base font-semibold text-white uppercase tracking-wider mb-2 font-code-sm">
                Token Telemetry Deferred
              </h2>
              <p className="text-white/60 text-xs leading-relaxed mb-6 font-code-sm">
                Decorative token cost charts and unbacked consumption graphs have been removed per the Rebuild Plan. Real telemetry requires durable cryptographic provenance anchors from local process executors.
              </p>
              <button
                onClick={() => setCurrentTab('floor')}
                className="px-5 py-2 rounded-full bg-[#C9A86A] text-black font-semibold text-xs tracking-wider uppercase hover:bg-[#dfc188] transition-all cursor-pointer"
              >
                Return to Office Overview
              </button>
            </div>
          )}

          {currentTab === 'graph' && (
            <KnowledgeGraphView
              nodes={graphNodes}
              onUpdateNodes={setGraphNodes}
            />
          )}

          {currentTab === 'logs' && (
            <LiveTerminalLogsView
              logs={logs}
              onClearLogs={() => setLogs([])}
            />
          )}

          {currentTab === 'specs' && (
            <SpecsEditorView />
          )}

          {currentTab === 'network' && (
            <div className="p-8 max-w-2xl mx-auto text-center mt-12 bg-[#111111] border border-white/10 rounded-2xl">
              <div className="w-12 h-12 rounded-full bg-[#E5A93C]/10 border border-[#E5A93C]/30 flex items-center justify-center text-[#E5A93C] mx-auto mb-4 text-xl">
                ⚠️
              </div>
              <h2 className="text-base font-semibold text-white uppercase tracking-wider mb-2 font-code-sm">
                Network Load Balancer Deferred
              </h2>
              <p className="text-white/60 text-xs leading-relaxed mb-6 font-code-sm">
                Speculative remote worker balancing has been quarantined. Local multi-agent topology routing is governed by meta/topology.yaml and Second Brain deliberation records.
              </p>
              <button
                onClick={() => setCurrentTab('floor')}
                className="px-5 py-2 rounded-full bg-[#C9A86A] text-black font-semibold text-xs tracking-wider uppercase hover:bg-[#dfc188] transition-all cursor-pointer"
              >
                Return to Office Overview
              </button>
            </div>
          )}
        </main>
      </div>

      {/* Modals & Drawers */}

      <SearchModal
        isOpen={isSearchOpen}
        onClose={() => setIsSearchOpen(false)}
        onNavigate={(tab) => {
          setCurrentTab(tab);
          setIsSearchOpen(false);
        }}
        tasks={kanbanTasks}
        onSelectTask={(task) => {
          setSelectedTask(task);
          setIsSearchOpen(false);
        }}
      />

      <SettingsModal
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        brandVariant={brandVariant}
        onToggleBrand={() =>
          setBrandVariant(brandVariant === 'secondBrain' ? 'antigravity' : 'secondBrain')
        }
      />

      <NotificationsDrawer
        isOpen={isNotificationsOpen}
        onClose={() => setIsNotificationsOpen(false)}
      />

      <TaskDetailModal
        task={selectedTask}
        isOpen={!!selectedTask}
        onClose={() => setSelectedTask(null)}
        onTerminate={handleTerminateTask}
        onDelete={handleDeleteTask}
        onStatusChange={async (newStatus) => {
          if (!selectedTask) return;
          const { error } = await postMutation(`/api/tasks/${selectedTask.id}/move`, { status: newStatus });
          if (error) {
            showMutationError(`Move not applied: ${error}`);
            return;
          }
          const updated = { ...selectedTask, status: newStatus };
          setKanbanTasks((prev) => prev.map((t) => (t.id === selectedTask.id ? updated : t)));
          setSelectedTask(updated);
        }}
      />

      <CreateTaskModal
        isOpen={isCreateTaskOpen}
        onClose={() => setIsCreateTaskOpen(false)}
        onAddTask={handleAddTask}
      />

      <DocsSupportModal
        type={docsSupportType}
        onClose={() => setDocsSupportType(null)}
      />
    </div>
  );
};

export default App;
