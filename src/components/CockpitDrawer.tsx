import React, { useEffect, useRef, useState, useCallback } from 'react';
import { KanbanTask, KanbanStatus } from '../types';
import { useReducedMotion } from 'motion/react';
import { useLiveLogStream } from '../hooks/useLiveLogStream';

interface CockpitData {
  tasks: any[];
  sessions: any[];
  leases: any[];
  receipts: any[];
  claims: any[];
  provenance: string;
  freshness: string;
}

interface DiffData {
  path: string;
  diff: string;
  provenance: string;
  freshness: string;
  error?: string;
}

interface CockpitDrawerProps {
  task: KanbanTask | null;
  isOpen: boolean;
  onClose: () => void;
  workspace: string;
  onStatusChange?: (newStatus: KanbanStatus) => void;
  onTerminate?: (taskId: string) => void;
}

const FOCUSABLE_SELECTOR = [
  'input:not([disabled])',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'select:not([disabled])',
  'a[href]',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

export const CockpitDrawer: React.FC<CockpitDrawerProps> = ({
  task,
  isOpen,
  onClose,
  workspace,
  onStatusChange,
  onTerminate,
}) => {
  const [activeTab, setActiveTab] = useState<'overview' | 'diffs' | 'sessions' | 'evidence' | 'logs'>('overview');
  const [cockpitData, setCockpitData] = useState<CockpitData | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [diffData, setDiffData] = useState<DiffData | null>(null);
  const [loadingCockpit, setLoadingCockpit] = useState<boolean>(false);
  const [loadingDiff, setLoadingDiff] = useState<boolean>(false);

  const logStream = useLiveLogStream(task?.id, workspace, isOpen && activeTab === 'logs');

  const drawerRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const shouldReduceMotion = useReducedMotion();

  // Focus trap and keyboard control (Escape to close, Tab cycle)
  useEffect(() => {
    if (!isOpen) return;

    previousFocusRef.current = document.activeElement as HTMLElement | null;
    const focusTimer = window.setTimeout(() => {
      const first = drawerRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
      first?.focus();
    }, 0);

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== 'Tab' || !drawerRef.current) return;

      const focusable = Array.from(
        drawerRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
      ).filter((el) => el.getClientRects().length > 0);

      if (focusable.length === 0) {
        event.preventDefault();
        return;
      }

      const first = focusable[0];
      const last = focusable[focusable.length - 1];

      if (!drawerRef.current.contains(document.activeElement)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
        return;
      }
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.clearTimeout(focusTimer);
      document.removeEventListener('keydown', handleKeyDown, true);
      previousFocusRef.current?.focus();
    };
  }, [isOpen, onClose]);

  // Fetch cockpit data whenever task or workspace changes
  const fetchCockpitData = useCallback(async () => {
    if (!task) return;
    setLoadingCockpit(true);
    try {
      const scope = workspace ? `workspace=${encodeURIComponent(workspace)}` : 'all=1';
      const res = await fetch(`/api/workspace/cockpit?${scope}&task_id=${encodeURIComponent(task.id)}`);
      if (res.ok) {
        const data = await res.json();
        setCockpitData(data);
        // Default selected file to first task file if available
        const taskRecord = data.tasks?.find((t: any) => t.id === task.id);
        const files = taskRecord?.fm?.files || [];
        if (files.length > 0 && !selectedFile) {
          setSelectedFile(files[0]);
        }
      }
    } catch {
      setCockpitData(null);
    } finally {
      setLoadingCockpit(false);
    }
  }, [task, workspace, selectedFile]);

  useEffect(() => {
    if (isOpen && task) {
      fetchCockpitData();
    } else {
      setCockpitData(null);
      setSelectedFile(null);
      setDiffData(null);
    }
  }, [isOpen, task, fetchCockpitData]);

  // Fetch diff when selected file changes
  useEffect(() => {
    if (!selectedFile) return;
    let isCancelled = false;
    setLoadingDiff(true);

    const fetchDiff = async () => {
      try {
        const scope = workspace ? `workspace=${encodeURIComponent(workspace)}` : 'all=1';
        const res = await fetch(`/api/workspace/diff?${scope}&path=${encodeURIComponent(selectedFile)}`);
        if (res.ok && !isCancelled) {
          const data = await res.json();
          setDiffData(data);
        }
      } catch {
        if (!isCancelled) setDiffData(null);
      } finally {
        if (!isCancelled) setLoadingDiff(false);
      }
    };

    fetchDiff();
    return () => {
      isCancelled = true;
    };
  }, [selectedFile, workspace]);

  if (!isOpen || !task) return null;

  const currentTaskRecord = cockpitData?.tasks?.find((t: any) => t.id === task.id);
  const taskFiles: string[] = currentTaskRecord?.fm?.files || [];
  const taskSessions = (cockpitData?.sessions || []).filter(
    (s: any) => s.taskId === task.id || s.fm?.project === task.id
  );
  const taskReceipts = cockpitData?.receipts || [];
  const taskClaims = cockpitData?.claims || [];

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/70 backdrop-blur-xs transition-opacity"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={drawerRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="cockpit-drawer-title"
        data-testid="cockpit-drawer"
        className={`w-full max-w-2xl bg-[#0C0C0E] border-l border-[#26262B] h-full flex flex-col shadow-2xl relative ${
          shouldReduceMotion ? '' : 'animate-in slide-in-from-right duration-200'
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-[#26262B] bg-[#121215]">
          <div className="flex items-center gap-3">
            <span className="font-mono text-xs font-semibold text-[#C9A86A] bg-[#C9A86A]/10 px-2 py-0.5 rounded-md border border-[#C9A86A]/30">
              {task.id}
            </span>
            <span
              className="px-2.5 py-0.5 rounded-full font-mono text-[10px] font-semibold uppercase tracking-wider"
              style={{
                backgroundColor: `${task.assignee.color}20`,
                color: task.assignee.color,
                border: `1px solid ${task.assignee.color}40`,
              }}
            >
              [{task.status}]
            </span>
            {cockpitData?.provenance && (
              <span className="text-[10px] font-mono text-emerald-400/80 bg-emerald-950/30 px-2 py-0.5 rounded border border-emerald-800/40">
                authoritative
              </span>
            )}
          </div>
          <button
            onClick={onClose}
            aria-label="Close drawer"
            className="text-white/40 hover:text-white p-1.5 rounded-lg hover:bg-white/5 transition-colors cursor-pointer"
          >
            <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Title & Metadata Header */}
        <div className="px-6 py-4 border-b border-[#1E1E24] bg-[#0E0E11]">
          <h2 id="cockpit-drawer-title" className="text-base font-semibold text-white leading-snug">
            {task.title}
          </h2>
          <div className="flex items-center gap-4 mt-2 text-xs font-mono text-[#A1A1AA]">
            <span>
              Assignee: <strong className="text-white">{task.assignee.name}</strong>
            </span>
            <span>
              Workspace: <strong className="text-white">{workspace || 'all'}</strong>
            </span>
            {cockpitData?.freshness && (
              <span className="text-[#71717A] text-[11px]">
                Updated: {new Date(cockpitData.freshness).toLocaleTimeString()}
              </span>
            )}
          </div>
        </div>

        {/* Tab Navigation */}
        <div className="flex border-b border-[#26262B] px-6 bg-[#121215] text-xs font-mono">
          {(
            [
              { id: 'overview', label: 'Overview' },
              { id: 'diffs', label: `Diffs (${taskFiles.length})` },
              { id: 'sessions', label: `Sessions (${taskSessions.length})` },
              { id: 'evidence', label: `Evidence (${taskReceipts.length})` },
              { id: 'logs', label: `Logs (${logStream.lines.length > 0 ? logStream.lines.length : logStream.status})` },
            ] as const
          ).map((tab) => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`py-3 px-4 font-medium transition-colors border-b-2 cursor-pointer ${
                activeTab === tab.id
                  ? 'border-[#C9A86A] text-[#F5F5F5] bg-white/5'
                  : 'border-transparent text-[#A1A1AA] hover:text-white hover:bg-white/5'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {/* Tab Content */}
        <div className="flex-1 overflow-y-auto p-6 font-mono text-xs">
          {loadingCockpit ? (
            <div className="flex items-center justify-center py-12 text-[#A1A1AA]">
              <span>Hydrating cockpit records...</span>
            </div>
          ) : (
            <>
              {/* Tab 1: Overview */}
              {activeTab === 'overview' && (
                <div className="space-y-5">
                  <div>
                    <label className="text-[10px] text-[#A1A1AA] uppercase tracking-wider block mb-1">
                      Execution Directives & Description
                    </label>
                    <div className="p-4 rounded-xl bg-[#141418] border border-[#26262B] text-white/80 leading-relaxed whitespace-pre-wrap">
                      {task.description || currentTaskRecord?.body || 'No extended task description recorded.'}
                    </div>
                  </div>

                  <div>
                    <label className="text-[10px] text-[#A1A1AA] uppercase tracking-wider block mb-1.5">
                      Change Task Status
                    </label>
                    <div className="grid grid-cols-5 gap-2 p-1.5 bg-[#141418] border border-[#26262B] rounded-xl">
                      {(
                        [
                          { label: 'Backlog', value: 'backlog', color: '#64748b' },
                          { label: 'Planning', value: 'planning', color: '#a855f7' },
                          { label: 'Running', value: 'running', color: '#10b981' },
                          { label: 'Review', value: 'review', color: '#06b6d4' },
                          { label: 'Done', value: 'done', color: '#22c55e' },
                        ] as const
                      ).map((st) => (
                        <button
                          key={st.value}
                          onClick={() => onStatusChange?.(st.value)}
                          className={`py-1.5 px-2 rounded-lg text-[11px] font-medium transition-all cursor-pointer text-center truncate ${
                            task.status === st.value
                              ? 'bg-white/20 text-white font-bold border border-white/30'
                              : 'text-white/40 hover:text-white hover:bg-white/5'
                          }`}
                        >
                          {st.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  {taskFiles.length > 0 && (
                    <div>
                      <label className="text-[10px] text-[#A1A1AA] uppercase tracking-wider block mb-1">
                        Impacted / Leased Files
                      </label>
                      <div className="space-y-1.5">
                        {taskFiles.map((file) => (
                          <div
                            key={file}
                            onClick={() => {
                              setSelectedFile(file);
                              setActiveTab('diffs');
                            }}
                            className="flex items-center justify-between p-2.5 rounded-lg bg-[#141418] border border-[#26262B] hover:border-[#C9A86A]/50 cursor-pointer transition-colors"
                          >
                            <span className="text-[#F5F5F5]">{file}</span>
                            <span className="text-[10px] text-[#C9A86A] underline">View Diff →</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Tab 2: Diffs */}
              {activeTab === 'diffs' && (
                <div className="space-y-4">
                  {taskFiles.length > 0 ? (
                    <div>
                      <div className="flex gap-2 overflow-x-auto pb-2 mb-3">
                        {taskFiles.map((file) => (
                          <button
                            key={file}
                            onClick={() => setSelectedFile(file)}
                            className={`px-3 py-1.5 rounded-lg text-xs transition-colors cursor-pointer shrink-0 ${
                              selectedFile === file
                                ? 'bg-[#C9A86A]/20 text-[#C9A86A] border border-[#C9A86A]/40 font-semibold'
                                : 'bg-[#141418] text-[#A1A1AA] hover:text-white border border-[#26262B]'
                            }`}
                          >
                            {file.split('/').pop()}
                          </button>
                        ))}
                      </div>

                      <div className="rounded-xl border border-[#26262B] bg-[#0A0A0C] overflow-hidden">
                        <div className="flex items-center justify-between px-4 py-2 bg-[#141418] border-b border-[#26262B]">
                          <span className="text-white/90 font-semibold">{selectedFile}</span>
                          {diffData?.provenance && (
                            <span className="text-[10px] text-emerald-400">provenance: {diffData.provenance}</span>
                          )}
                        </div>

                        {loadingDiff ? (
                          <div className="p-8 text-center text-[#A1A1AA]">Loading git diff...</div>
                        ) : diffData?.diff ? (
                          <pre className="p-4 text-[11px] font-mono overflow-x-auto max-h-[500px] leading-relaxed">
                            {diffData.diff.split('\n').map((line, idx) => {
                              let colorClass = 'text-white/70';
                              let bgClass = '';
                              if (line.startsWith('+') && !line.startsWith('+++')) {
                                colorClass = 'text-emerald-400 font-semibold';
                                bgClass = 'bg-emerald-950/20';
                              } else if (line.startsWith('-') && !line.startsWith('---')) {
                                colorClass = 'text-rose-400 line-through';
                                bgClass = 'bg-rose-950/20';
                              } else if (line.startsWith('@@')) {
                                colorClass = 'text-cyan-400 font-bold';
                              }
                              return (
                                <div key={idx} className={`${colorClass} ${bgClass} px-2 py-0.5 rounded-xs`}>
                                  {line || ' '}
                                </div>
                              );
                            })}
                          </pre>
                        ) : (
                          <div className="p-8 text-center text-[#71717A]">
                            No unstaged or committed diff changes recorded for this path.
                          </div>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div className="p-8 text-center text-[#71717A]">
                      No files declared in task frontmatter.
                    </div>
                  )}
                </div>
              )}

              {/* Tab 3: Sessions */}
              {activeTab === 'sessions' && (
                <div className="space-y-3">
                  {taskSessions.length > 0 ? (
                    taskSessions.map((session: any) => (
                      <div
                        key={session.id || session.fm?.id}
                        className="p-4 rounded-xl bg-[#141418] border border-[#26262B] space-y-2"
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-[#C9A86A] font-semibold">{session.id || session.fm?.id}</span>
                          <span
                            className={`px-2 py-0.5 rounded-full text-[10px] uppercase font-semibold ${
                              session.status === 'running' || session.fm?.status === 'running'
                                ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30'
                                : 'bg-white/10 text-white/60'
                            }`}
                          >
                            {session.status || session.fm?.status || 'ended'}
                          </span>
                        </div>
                        <div className="text-[#A1A1AA] text-xs">
                          Agent: <strong className="text-white">{session.agent || session.fm?.agent}</strong>
                        </div>
                        {session.tests && (
                          <div className="text-[11px] text-emerald-400 bg-emerald-950/20 p-2 rounded-lg border border-emerald-800/30">
                            Tests: {session.tests}
                          </div>
                        )}
                      </div>
                    ))
                  ) : (
                    <div className="p-8 text-center text-[#71717A]">
                      No sessions recorded for this task.
                    </div>
                  )}
                </div>
              )}

              {/* Tab 4: Evidence & Receipts */}
              {activeTab === 'evidence' && (
                <div className="space-y-3">
                  {taskReceipts.length > 0 ? (
                    taskReceipts.map((rcpt: any) => (
                      <div
                        key={rcpt.receipt_id || rcpt.id}
                        className="p-4 rounded-xl bg-[#141418] border border-[#26262B] space-y-2"
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-emerald-400 font-semibold">{rcpt.receipt_id || rcpt.id}</span>
                          <span className="text-[10px] text-white/60">
                            Exit Code: <strong className="text-white">{rcpt.exit_code ?? 0}</strong>
                          </span>
                        </div>
                        <div className="text-[#A1A1AA] text-xs font-mono break-all bg-black/40 p-2 rounded border border-white/5">
                          {rcpt.command || rcpt.cmd}
                        </div>
                        <div className="text-[11px] text-[#71717A] flex justify-between">
                          <span>Witness: {rcpt.witness || 'in-process'}</span>
                          <span>Duration: {rcpt.duration_ms ?? 0}ms</span>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="p-8 text-center text-[#71717A]">
                      No execution receipts recorded for this workspace.
                    </div>
                  )}
                </div>
              )}

              {/* Tab 5: Live Task Execution Logs */}
              {activeTab === 'logs' && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between p-3 rounded-lg bg-[#141418] border border-[#26262B]">
                    <div className="flex items-center gap-2">
                      <span
                        className={`w-2 h-2 rounded-full ${
                          logStream.status === 'streaming'
                            ? 'bg-emerald-400 animate-pulse'
                            : logStream.status === 'waiting'
                            ? 'bg-amber-400'
                            : logStream.status === 'connecting'
                            ? 'bg-blue-400 animate-ping'
                            : 'bg-zinc-600'
                        }`}
                      />
                      <span className="font-mono text-xs uppercase tracking-wider text-white/80">
                        Status: <strong className="text-white">{logStream.status}</strong>
                      </span>
                      {logStream.logFile && (
                        <span className="font-mono text-[10px] text-[#A1A1AA] bg-black/40 px-2 py-0.5 rounded border border-white/5">
                          {logStream.logFile}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      <label className="flex items-center gap-1.5 text-[11px] text-[#A1A1AA] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={logStream.isAutoScroll}
                          onChange={(e) => logStream.setIsAutoScroll(e.target.checked)}
                          className="rounded border-[#26262B] bg-black/40 text-[#C9A86A] focus:ring-0"
                        />
                        Auto-scroll
                      </label>
                      <button
                        onClick={logStream.clear}
                        className="px-2 py-1 rounded text-[11px] text-[#A1A1AA] hover:text-white hover:bg-white/5 border border-white/10"
                      >
                        Clear
                      </button>
                      <button
                        onClick={() => {
                          const text = logStream.lines.map((l) => l.line).join('\n');
                          navigator.clipboard?.writeText(text);
                        }}
                        className="px-2 py-1 rounded text-[11px] text-[#C9A86A] hover:bg-[#C9A86A]/10 border border-[#C9A86A]/30"
                      >
                        Copy All
                      </button>
                    </div>
                  </div>

                  <div
                    ref={logStream.scrollRef}
                    className="p-4 rounded-xl bg-black/90 border border-[#26262B] font-mono text-[11px] text-[#A1A1AA] overflow-y-auto max-h-[500px] min-h-[320px] space-y-1 select-text"
                  >
                    {logStream.lines.length > 0 ? (
                      logStream.lines.map((log) => (
                        <div key={log.id} className="flex gap-3 leading-relaxed hover:bg-white/[0.02] px-1 rounded">
                          <span className="text-[#52525B] select-none text-[10px] min-w-[55px]">{log.timestamp}</span>
                          <span className="text-white/90 whitespace-pre-wrap break-all">{log.line}</span>
                        </div>
                      ))
                    ) : (
                      <div className="flex flex-col items-center justify-center h-64 text-[#71717A] text-center space-y-2">
                        <div className="w-6 h-6 border-2 border-[#C9A86A]/30 border-t-[#C9A86A] rounded-full animate-spin" />
                        <span>
                          {logStream.status === 'waiting'
                            ? `Waiting for execution logs for task [${task.id}]...`
                            : 'Listening to /api/logs/stream SSE feed...'}
                        </span>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        {/* Drawer Footer Actions */}
        <div className="p-4 border-t border-[#26262B] bg-[#121215] flex justify-between items-center">
          <button
            onClick={() => {
              if (window.confirm(`Halt running agent and release leases on [${task.id}]?`)) {
                onTerminate?.(task.id);
                onClose();
              }
            }}
            className="px-3 py-1.5 rounded-lg border border-red-500/30 text-red-400 hover:bg-red-500/10 font-mono text-xs cursor-pointer transition-colors"
          >
            Halt / Release Leases
          </button>
          <button
            onClick={onClose}
            className="px-4 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-white font-mono text-xs font-semibold cursor-pointer transition-colors"
          >
            Close Drawer
          </button>
        </div>
      </div>
    </div>
  );
};
