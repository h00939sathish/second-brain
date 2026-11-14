import React, { useState } from 'react';
import {
  RotateCcw,
  Play,
  Pause,
  XCircle,
  CheckCircle,
  AlertTriangle,
  RefreshCw,
} from 'lucide-react';
import { KanbanTask } from '../types';

export interface DeskControlsProps {
  task: KanbanTask | null;
  workspace?: string;
  trustCapability?: string;
  onActionComplete?: (action: string, result: any) => void;
  onError?: (error: string) => void;
}

export const DeskControls: React.FC<DeskControlsProps> = ({
  task,
  workspace = '',
  trustCapability = 'bootstrap',
  onActionComplete,
  onError,
}) => {
  const [loadingAction, setLoadingAction] = useState<string | null>(null);

  if (!task) {
    return null;
  }

  const isBootstrap = trustCapability === 'bootstrap';
  const isRunning = task.status === 'running';
  const isReview = task.status === 'review';

  const executeControl = async (endpoint: string, actionName: string, body: object = {}) => {
    setLoadingAction(actionName);
    try {
      const res = await fetch(`/api/tasks/${task.id}/${endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workspace, ...body }),
      });
      const data = await res.json().catch(() => null);
      if (res.ok) {
        onActionComplete?.(actionName, data);
      } else {
        const msg = data?.error || `Control action '${actionName}' failed (HTTP ${res.status})`;
        onError?.(msg);
      }
    } catch {
      onError?.(`Control action '${actionName}' failed: server unreachable`);
    } finally {
      setLoadingAction(null);
    }
  };

  return (
    <div
      role="region"
      aria-label={`Authorized Controls for task ${task.id}`}
      className="p-3 bg-[#111114] border border-[#26262B] rounded-2xl space-y-2.5 font-mono text-xs"
    >
      <div className="flex items-center justify-between text-[11px] text-[#A1A1AA] border-b border-[#26262B] pb-2">
        <span className="font-semibold text-white/90">Authorized Controls</span>
        <span
          className={`text-[10px] px-2 py-0.5 rounded border uppercase tracking-wider ${
            isBootstrap
              ? 'text-amber-400 bg-amber-950/20 border-amber-800/40'
              : 'text-emerald-400 bg-emerald-950/20 border-emerald-800/40'
          }`}
        >
          {trustCapability} trust
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {/* Terminate Control */}
        <button
          type="button"
          disabled={!isRunning || loadingAction !== null}
          onClick={() => executeControl('terminate', 'terminate')}
          className={`px-3 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isRunning
              ? 'bg-rose-950/30 text-rose-400 border border-rose-800/40 hover:bg-rose-900/40'
              : 'bg-white/5 text-white/20 border border-white/5 cursor-not-allowed'
          }`}
          title={isRunning ? 'Halt active execution and release leases' : 'Task is not running'}
        >
          <XCircle className="w-3.5 h-3.5" />
          <span>{loadingAction === 'terminate' ? 'Halting...' : 'Terminate'}</span>
        </button>

        {/* Pause Control */}
        <button
          type="button"
          disabled={!isRunning || loadingAction !== null}
          onClick={() => executeControl('pause', 'pause')}
          className={`px-3 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isRunning
              ? 'bg-amber-950/30 text-amber-400 border border-amber-800/40 hover:bg-amber-900/40'
              : 'bg-white/5 text-white/20 border border-white/5 cursor-not-allowed'
          }`}
          title={isRunning ? 'Pause execution session' : 'Task is not running'}
        >
          <Pause className="w-3.5 h-3.5" />
          <span>{loadingAction === 'pause' ? 'Pausing...' : 'Pause'}</span>
        </button>

        {/* Rerun Control */}
        <button
          type="button"
          disabled={loadingAction !== null}
          onClick={() => executeControl('rerun', 'rerun')}
          className="px-3 py-2 rounded-xl bg-blue-950/30 text-blue-400 border border-blue-800/40 hover:bg-blue-900/40 flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
          title="Re-run clean session"
        >
          <Play className="w-3.5 h-3.5" />
          <span>{loadingAction === 'rerun' ? 'Starting...' : 'Rerun'}</span>
        </button>

        {/* Retry Control (Capability-gated) */}
        <button
          type="button"
          disabled={loadingAction !== null}
          onClick={() => executeControl('retry', 'retry', { force: true })}
          className={`px-3 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isBootstrap
              ? 'bg-zinc-900/60 text-zinc-400 border border-zinc-700/50 hover:bg-zinc-800'
              : 'bg-emerald-950/30 text-emerald-400 border border-emerald-800/40 hover:bg-emerald-900/40'
          }`}
          title={
            isBootstrap
              ? 'Retry under bootstrap trust (requires operator force)'
              : 'Witness-backed automatic retry'
          }
        >
          <RotateCcw className="w-3.5 h-3.5" />
          <span>{loadingAction === 'retry' ? 'Retrying...' : isBootstrap ? 'Force Retry' : 'Retry'}</span>
        </button>

        {/* Approve Control (Review gate) */}
        <button
          type="button"
          disabled={!isReview || loadingAction !== null}
          onClick={() => executeControl('approve', 'approve')}
          className={`px-3 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isReview
              ? 'bg-emerald-950/40 text-emerald-300 border border-emerald-600/50 hover:bg-emerald-800/50 font-semibold'
              : 'bg-white/5 text-white/20 border border-white/5 cursor-not-allowed'
          }`}
          title={isReview ? 'Approve reviewed task and close as done' : 'Task is not in review'}
        >
          <CheckCircle className="w-3.5 h-3.5" />
          <span>{loadingAction === 'approve' ? 'Approving...' : 'Approve'}</span>
        </button>

        {/* Reject Control (Review gate) */}
        <button
          type="button"
          disabled={!isReview || loadingAction !== null}
          onClick={() => executeControl('reject', 'reject', { reason: 'review revision requested' })}
          className={`px-3 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isReview
              ? 'bg-rose-950/40 text-rose-300 border border-rose-600/50 hover:bg-rose-800/50'
              : 'bg-white/5 text-white/20 border border-white/5 cursor-not-allowed'
          }`}
          title={isReview ? 'Reject review and return to ready for revision' : 'Task is not in review'}
        >
          <AlertTriangle className="w-3.5 h-3.5" />
          <span>{loadingAction === 'reject' ? 'Rejecting...' : 'Reject'}</span>
        </button>

        {/* Revalidate Control */}
        <button
          type="button"
          disabled={loadingAction !== null}
          onClick={() => executeControl('revalidate', 'revalidate')}
          className="col-span-2 sm:col-span-3 px-3 py-2 rounded-xl bg-purple-950/30 text-purple-400 border border-purple-800/40 hover:bg-purple-900/40 flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
          title="Flag claims and task for revalidation"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          <span>{loadingAction === 'revalidate' ? 'Revalidating...' : 'Revalidate Claims & State'}</span>
        </button>
      </div>
    </div>
  );
};

export default DeskControls;
