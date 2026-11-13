import React, { useState, useEffect, useRef, useMemo } from 'react';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Building,
  CheckCircle2,
  ChevronRight,
  Clock,
  ExternalLink,
  FileCode,
  Folder,
  Layers,
  Lock,
  Mail,
  RotateCcw,
  Search,
  Sparkles,
  Terminal,
  User,
  X,
} from 'lucide-react';
import { motion, AnimatePresence, useReducedMotion } from 'motion/react';
import { AgentPresence, AgentPresenceStatus, AgentPresenceTask } from '../types';

interface FloorViewProps {
  agents: AgentPresence[];
  workspace: string;
  workspaces: string[];
  onSelectWorkspace: (workspace: string) => void;
  onNavigateToTask?: (task: AgentPresenceTask) => void;
  onOpenDeliberation?: () => void;
}

const FOCUSABLE_SELECTOR = [
  'input:not([disabled])',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'select:not([disabled])',
  'a[href]',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

const STATUS_CONFIG: Record<
  AgentPresenceStatus,
  {
    label: string;
    ringColor: string;
    glowColor: string;
    badgeBg: string;
    badgeText: string;
    dotColor: string;
    icon: React.ComponentType<{ className?: string }>;
  }
> = {
  running: {
    label: 'RUNNING',
    ringColor: '#10b981',
    glowColor: 'rgba(16, 185, 129, 0.35)',
    badgeBg: 'rgba(16, 185, 129, 0.12)',
    badgeText: '#34d399',
    dotColor: '#10b981',
    icon: Activity,
  },
  blocked: {
    label: 'BLOCKED',
    ringColor: '#ef4444',
    glowColor: 'rgba(239, 68, 68, 0.4)',
    badgeBg: 'rgba(239, 68, 68, 0.12)',
    badgeText: '#f87171',
    dotColor: '#ef4444',
    icon: AlertTriangle,
  },
  review: {
    label: 'IN REVIEW',
    ringColor: '#06b6d4',
    glowColor: 'rgba(6, 182, 212, 0.35)',
    badgeBg: 'rgba(6, 182, 212, 0.12)',
    badgeText: '#38bdf8',
    dotColor: '#06b6d4',
    icon: CheckCircle2,
  },
  idle: {
    label: 'IDLE',
    ringColor: '#64748b',
    glowColor: 'rgba(100, 116, 139, 0.2)',
    badgeBg: 'rgba(100, 116, 139, 0.12)',
    badgeText: '#94a3b8',
    dotColor: '#64748b',
    icon: Clock,
  },
  stale: {
    label: 'STALE',
    ringColor: '#52525b',
    glowColor: 'rgba(82, 82, 91, 0.15)',
    badgeBg: 'rgba(82, 82, 91, 0.12)',
    badgeText: '#a1a1aa',
    dotColor: '#71717a',
    icon: AlertCircle,
  },
};

function formatRelativeTime(isoString?: string): string {
  if (!isoString) return 'never';
  try {
    const then = new Date(isoString).getTime();
    if (isNaN(then)) return isoString;
    const now = Date.now();
    const diffSec = Math.floor((now - then) / 1000);
    if (diffSec < 0) return 'just now';
    if (diffSec < 60) return `${diffSec}s ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHour = Math.floor(diffMin / 60);
    if (diffHour < 24) return `${diffHour}h ago`;
    const diffDays = Math.floor(diffHour / 24);
    return `${diffDays}d ago`;
  } catch {
    return isoString;
  }
}

export const FloorView: React.FC<FloorViewProps> = ({
  agents,
  workspace,
  workspaces,
  onSelectWorkspace,
  onNavigateToTask,
  onOpenDeliberation,
}) => {
  const shouldReduceMotion = useReducedMotion();
  const [selectedAgentKey, setSelectedAgentKey] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<'all' | AgentPresenceStatus>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [displayLimit, setDisplayLimit] = useState<number>(48);
  const detailPanelRef = useRef<HTMLDivElement>(null);
  const lastActiveElementRef = useRef<HTMLElement | null>(null);

  const handleSelectDesk = useCallback((agentKey: string, el: HTMLElement) => {
    lastActiveElementRef.current = el;
    setSelectedAgentKey(agentKey);
  }, []);

  // Derived selected agent
  const selectedAgent = useMemo(() => {
    if (!selectedAgentKey) return null;
    return (
      agents.find((a) => `${a.workspace}:${a.id}` === selectedAgentKey) ?? null
    );
  }, [agents, selectedAgentKey]);

  // Status counts for overview banner
  const counts = useMemo(() => {
    const summary = {
      total: agents.length,
      running: 0,
      blocked: 0,
      review: 0,
      idle: 0,
      stale: 0,
    };
    for (const a of agents) {
      if (a.status in summary) {
        summary[a.status as AgentPresenceStatus]++;
      }
    }
    return summary;
  }, [agents]);

  // Filtered agent list
  const filteredAgents = useMemo(() => {
    return agents.filter((agent) => {
      const matchesStatus =
        statusFilter === 'all' || agent.status === statusFilter;
      const q = searchQuery.toLowerCase().trim();
      const matchesSearch =
        !q ||
        agent.name.toLowerCase().includes(q) ||
        agent.id.toLowerCase().includes(q) ||
        agent.workspace.toLowerCase().includes(q) ||
        (agent.currentTask?.title &&
          agent.currentTask.title.toLowerCase().includes(q));
      return matchesStatus && matchesSearch;
    });
  }, [agents, statusFilter, searchQuery]);

  const displayedAgents = useMemo(() => {
    return filteredAgents.slice(0, displayLimit);
  }, [filteredAgents, displayLimit]);

  // Handle panel close and keyboard Escape
  const handleCloseDetail = () => {
    setSelectedAgentKey(null);
    if (lastActiveElementRef.current) {
      lastActiveElementRef.current.focus();
    }
  };

  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && selectedAgentKey) {
        handleCloseDetail();
      }
    };
    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [selectedAgentKey]);

  // Initial focus and Tab containment while the detail drawer is open
  useEffect(() => {
    if (!selectedAgentKey) return;
    const panel = detailPanelRef.current;
    if (!panel) return;

    const focusTimer = window.setTimeout(() => {
      const closeBtn = panel.querySelector<HTMLButtonElement>(
        'button[data-close-button="true"]'
      );
      (closeBtn ?? panel.querySelector<HTMLElement>(FOCUSABLE_SELECTOR))?.focus();
    }, 0);

    const handleTabKey = (e: KeyboardEvent) => {
      if (e.key !== 'Tab') return;

      const focusable = Array.from(
        panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
      ).filter((el) => el.getClientRects().length > 0);

      if (focusable.length === 0) {
        e.preventDefault();
        return;
      }

      const first = focusable[0];
      const last = focusable[focusable.length - 1];

      if (!panel.contains(document.activeElement)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleTabKey, true);
    return () => {
      window.clearTimeout(focusTimer);
      document.removeEventListener('keydown', handleTabKey, true);
    };
  }, [selectedAgentKey]);

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      {/* Header Banner */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 p-5 bg-[#0a0a0a] border border-white/10 rounded-3xl shadow-xl backdrop-blur-md">
        <div>
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-xl bg-[#C9A86A]/10 border border-[#C9A86A]/30 flex items-center justify-center text-[#C9A86A]">
              <Building className="w-4 h-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-semibold text-white tracking-wide">
                  Agent Floor
                </h1>
                <span className="font-code-sm text-[10px] uppercase tracking-widest px-2 py-0.5 rounded-full bg-white/5 border border-white/10 text-[#C9A86A]">
                  Live Presence
                </span>
              </div>
              <p className="text-xs text-white/50 mt-0.5">
                Physical desk topography & real-time agent presence across
                vault workspaces.
              </p>
            </div>
          </div>
        </div>

        {/* Quick status pills */}
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => setStatusFilter('all')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'all'
                ? 'bg-white/15 text-white border border-white/25 shadow-sm'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            All <span className="ml-1 text-white/40">({counts.total})</span>
          </button>
          <button
            onClick={() => setStatusFilter('running')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'running'
                ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 shadow-[0_0_10px_rgba(16,185,129,0.2)]'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-emerald-400"></span>
            Running{' '}
            <span className="text-emerald-400/60 font-semibold">
              ({counts.running})
            </span>
          </button>
          <button
            onClick={() => setStatusFilter('blocked')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'blocked'
                ? 'bg-red-500/20 text-red-300 border border-red-500/40 shadow-[0_0_10px_rgba(239,68,68,0.2)]'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-red-400"></span>
            Blocked{' '}
            <span className="text-red-400/60 font-semibold">
              ({counts.blocked})
            </span>
          </button>
          <button
            onClick={() => setStatusFilter('review')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'review'
                ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 shadow-[0_0_10px_rgba(6,182,212,0.2)]'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-cyan-400"></span>
            Review{' '}
            <span className="text-cyan-400/60 font-semibold">
              ({counts.review})
            </span>
          </button>
          <button
            onClick={() => setStatusFilter('idle')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'idle'
                ? 'bg-slate-500/20 text-slate-300 border border-slate-500/40'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-slate-400"></span>
            Idle{' '}
            <span className="text-slate-400/60 font-semibold">
              ({counts.idle})
            </span>
          </button>
          <button
            onClick={() => setStatusFilter('stale')}
            className={`px-3 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
              statusFilter === 'stale'
                ? 'bg-zinc-600/25 text-zinc-300 border border-zinc-500/40'
                : 'bg-white/5 text-white/60 hover:text-white hover:bg-white/10 border border-white/5'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-zinc-500"></span>
            Stale{' '}
            <span className="text-zinc-400/60 font-semibold">
              ({counts.stale})
            </span>
          </button>
          {onOpenDeliberation && (
            <button
              onClick={onOpenDeliberation}
              className="px-3.5 py-1.5 rounded-full font-code-sm text-xs transition-all cursor-pointer flex items-center gap-1.5 bg-[#C9A86A]/10 text-[#C9A86A] hover:bg-[#C9A86A]/20 border border-[#C9A86A]/40 shadow-[0_0_12px_rgba(201,168,106,0.15)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A]"
            >
              <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse" />
              <span>Deliberation Room</span>
            </button>
          )}
        </div>
      </div>

      {/* Filter and Search Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
        <div className="relative flex-1 max-w-md">
          <Search className="w-4 h-4 text-white/40 absolute left-3.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            placeholder="Filter agents by name, ID, or task..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full bg-[#0d0d0d] border border-white/10 focus:border-[#C9A86A]/50 rounded-full pl-10 pr-4 py-2 text-xs font-code-sm text-white placeholder:text-white/30 focus:outline-none focus:ring-1 focus:ring-[#C9A86A]/50 transition-all"
          />
          {searchQuery && (
            <button
              onClick={() => setSearchQuery('')}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-white/40 hover:text-white"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>

        <div className="flex items-center gap-2 text-xs text-white/40 font-code-sm">
          <span>
            Scope:{' '}
            <span className="text-[#C9A86A] font-semibold">
              {workspace ? workspace : 'all workspaces'}
            </span>
          </span>
          <span className="text-white/20">•</span>
          <span>{filteredAgents.length} desks displayed</span>
        </div>
      </div>

      {/* Main Floor Grid or Empty State */}
      {filteredAgents.length === 0 ? (
        <EmptyFloorState
          workspace={workspace}
          workspaces={workspaces}
          hasSearch={!!searchQuery || statusFilter !== 'all'}
          onResetFilter={() => {
            setSearchQuery('');
            setStatusFilter('all');
          }}
          onSelectWorkspace={onSelectWorkspace}
        />
      ) : (
        <>
          <ul
            aria-label="Agent Floor Desks"
            className="grid list-none m-0 p-0 grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5"
          >
            {displayedAgents.map((agent) => {
              const agentKey = `${agent.workspace}:${agent.id}`;
              const isSelected = selectedAgentKey === agentKey;
              return (
                <DeskTile
                  key={agentKey}
                  agentKey={agentKey}
                  agent={agent}
                  isSelected={isSelected}
                  shouldReduceMotion={!!shouldReduceMotion}
                  onSelect={handleSelectDesk}
                />
              );
            })}
          </ul>
          {filteredAgents.length > displayLimit && (
            <div className="flex justify-center mt-6">
              <button
                type="button"
                onClick={() => setDisplayLimit((prev) => prev + 48)}
                className="px-6 py-2.5 rounded-full bg-[#111111] hover:bg-[#1a1a1a] border border-white/10 hover:border-[#C9A86A]/40 text-xs font-code-sm text-white/80 transition-all cursor-pointer"
              >
                Show More Desks ({displayedAgents.length} of {filteredAgents.length})
              </button>
            </div>
          )}
        </>
      )}

      {/* Side Panel Drawer for Agent Detail */}
      <AnimatePresence>
        {selectedAgent && (
          <>
            {/* Backdrop overlay */}
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{
                duration: shouldReduceMotion ? 0 : 0.2,
              }}
              onClick={handleCloseDetail}
              className="fixed inset-0 bg-black/60 backdrop-blur-xs z-50 cursor-pointer"
            />

            {/* Slide-out drawer panel */}
            <motion.aside
              ref={detailPanelRef}
              role="dialog"
              aria-modal="true"
              aria-label={`Agent Detail: ${selectedAgent.name}`}
              initial={{ x: '100%' }}
              animate={{ x: 0 }}
              exit={{ x: '100%' }}
              transition={{
                type: 'spring',
                damping: 28,
                stiffness: 280,
                duration: shouldReduceMotion ? 0 : 0.25,
              }}
              className="fixed top-0 right-0 bottom-0 w-full sm:w-[500px] md:w-[540px] z-50 bg-[#080808] border-l border-white/10 shadow-2xl flex flex-col overflow-hidden"
            >
              <AgentDetailContent
                agent={selectedAgent}
                onClose={handleCloseDetail}
                onNavigateToTask={onNavigateToTask}
              />
            </motion.aside>
          </>
        )}
      </AnimatePresence>
    </div>
  );
};

/* =========================================================================
   Desk Tile Component (Architectural Workstation Tile)
   ========================================================================= */

interface DeskTileProps {
  agent: AgentPresence;
  agentKey: string;
  isSelected: boolean;
  shouldReduceMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}

const DeskTile = React.memo<DeskTileProps>(({
  agent,
  agentKey,
  isSelected,
  shouldReduceMotion,
  onSelect,
}) => {
  const cfg = STATUS_CONFIG[agent.status] || STATUS_CONFIG.idle;

  return (
    <li className="list-none">
      <button
        type="button"
        onClick={(e) => onSelect(agentKey, e.currentTarget)}
        aria-label={`Desk of ${agent.name}, status: ${agent.status}, leases: ${agent.leases.length}, unread: ${agent.unreadCount}`}
        aria-haspopup="dialog"
        aria-expanded={isSelected}
        className={`group relative w-full h-full rounded-3xl p-5 bg-[#0d0d0d] border transition-all duration-200 cursor-pointer text-left select-none outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] focus-visible:ring-offset-2 focus-visible:ring-offset-[#050505] ${
          isSelected
            ? 'border-[#C9A86A] shadow-[0_0_25px_rgba(201,168,106,0.18)] bg-[#111111]'
            : 'border-white/10 hover:border-white/25 hover:bg-[#121212]'
        }`}
      >
      {/* Decorative Architectural Desk SVG Grid Background */}
      <svg
        className="absolute inset-0 w-full h-full pointer-events-none opacity-[0.035] group-hover:opacity-[0.06] transition-opacity"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          <pattern
            id={`grid-${agent.workspace}-${agent.id}`}
            width="24"
            height="24"
            patternUnits="userSpaceOnUse"
          >
            <path
              d="M 24 0 L 0 0 0 24"
              fill="none"
              stroke="#C9A86A"
              strokeWidth="0.8"
            />
          </pattern>
        </defs>
        <rect
          width="100%"
          height="100%"
          fill={`url(#grid-${agent.workspace}-${agent.id})`}
        />
      </svg>

      {/* Desk Top Bar: Avatar with status ring + Agent metadata */}
      <div className="relative flex items-start justify-between gap-3">
        <div className="flex items-center gap-3.5">
          {/* Avatar with Status Color Ring */}
          <div className="relative shrink-0">
            {/* Ambient status glow */}
            <div
              className={`absolute -inset-1 rounded-2xl opacity-40 blur-xs transition-opacity ${
                agent.status === 'running' && !shouldReduceMotion
                  ? 'animate-pulse'
                  : ''
              }`}
              style={{ backgroundColor: cfg.glowColor }}
            />

            {/* Desk Avatar Box */}
            <div
              className="relative w-12 h-12 rounded-2xl bg-[#161616] border flex items-center justify-center font-code-sm text-sm font-bold tracking-wider transition-colors"
              style={{
                borderColor: cfg.ringColor,
                color: cfg.ringColor,
                boxShadow: `0 0 12px ${cfg.glowColor}`,
              }}
            >
              {agent.code || agent.id.slice(0, 2).toUpperCase()}

              {/* Status Indicator Dot on Corner */}
              <span
                className={`absolute -bottom-1 -right-1 w-3.5 h-3.5 rounded-full border-2 border-[#0d0d0d] flex items-center justify-center ${
                  agent.status === 'running' && !shouldReduceMotion
                    ? 'animate-pulse'
                    : ''
                }`}
                style={{ backgroundColor: cfg.dotColor }}
                title={`Status: ${cfg.label}`}
              />
            </div>
          </div>

          {/* Agent Identity */}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-white tracking-wide truncate group-hover:text-[#C9A86A] transition-colors">
                {agent.name}
              </h2>
            </div>
            <div className="flex items-center gap-1.5 mt-0.5">
              <span className="font-code-sm text-[10px] text-white/40 tracking-wider">
                ID: {agent.id}
              </span>
              <span className="text-white/20">•</span>
              <span className="font-code-sm text-[10px] uppercase tracking-widest text-[#C9A86A]/80 bg-[#C9A86A]/10 px-1.5 py-0.2 rounded">
                {agent.workspace}
              </span>
            </div>
          </div>
        </div>

        {/* Status Pill Badge */}
        <div
          className="shrink-0 px-2.5 py-1 rounded-full font-code-sm text-[10px] uppercase tracking-wider font-semibold border flex items-center gap-1.5"
          style={{
            backgroundColor: cfg.badgeBg,
            borderColor: cfg.ringColor,
            color: cfg.badgeText,
          }}
        >
          <cfg.icon className="w-3 h-3" />
          <span>{cfg.label}</span>
        </div>
      </div>

      {/* Desk Surface / Workstation Architectural Illustration (DOM/SVG) */}
      <div className="relative my-3.5 p-3 rounded-2xl bg-[#090909] border border-white/5 space-y-2.5">
        {/* Current Task Section */}
        <div className="flex items-start gap-2">
          <Terminal className="w-3.5 h-3.5 text-[#C9A86A] shrink-0 mt-0.5" />
          <div className="min-w-0 flex-1">
            <div className="text-[10px] font-code-sm uppercase tracking-wider text-white/40 flex items-center justify-between">
              <span>Active Work</span>
              {agent.currentTask && (
                <span className="text-[#C9A86A] font-semibold truncate max-w-[120px]">
                  {agent.currentTask.id}
                </span>
              )}
            </div>
            <p className="text-xs text-white/80 line-clamp-2 mt-0.5 leading-relaxed">
              {agent.currentTask?.title ?? (
                <span className="text-white/30 italic">
                  Desk idle — no active task claimed
                </span>
              )}
            </p>
          </div>
        </div>

        {/* Desk Footprint Metrics: Leases & Unread Badges */}
        <div className="pt-2 border-t border-white/5 flex items-center justify-between font-code-sm text-[11px]">
          {/* File Leases */}
          <div className="flex items-center gap-1.5 text-white/50">
            <Lock className="w-3 h-3 text-[#C9A86A]" />
            <span>
              {agent.leases.length}{' '}
              {agent.leases.length === 1 ? 'lease' : 'leases'}
            </span>
          </div>

          {/* Unread Inbox Badge */}
          {agent.unreadCount > 0 ? (
            <div className={`flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-[#C9A86A]/20 border border-[#C9A86A]/50 text-[#dfc188] font-bold text-[10px] ${shouldReduceMotion ? '' : 'animate-pulse'}`}>
              <Mail className="w-3 h-3" />
              <span>{agent.unreadCount} unread</span>
            </div>
          ) : (
            <div className="flex items-center gap-1 text-white/30 text-[10px]">
              <Mail className="w-3 h-3" />
              <span>inbox clear</span>
            </div>
          )}
        </div>
      </div>

      {/* Desk Footer: Last activity & Chevron prompt */}
      <div className="relative flex items-center justify-between pt-1 font-code-sm text-[10px] text-white/40">
        <div className="flex items-center gap-1.5">
          <Clock className="w-3 h-3 text-white/30" />
          <span>Active: {formatRelativeTime(agent.lastEventAt)}</span>
        </div>
        <div className="flex items-center gap-1 text-[#C9A86A] opacity-80 group-hover:opacity-100 group-hover:translate-x-0.5 transition-all">
          <span>Inspect desk</span>
          <ChevronRight className="w-3.5 h-3.5" />
        </div>
      </div>
      </button>
    </li>
  );
});
DeskTile.displayName = 'DeskTile';

/* =========================================================================
   Empty Workspace Guidance Component
   ========================================================================= */

interface EmptyFloorStateProps {
  workspace: string;
  workspaces: string[];
  hasSearch: boolean;
  onResetFilter: () => void;
  onSelectWorkspace: (workspace: string) => void;
}

const EmptyFloorState: React.FC<EmptyFloorStateProps> = ({
  workspace,
  workspaces,
  hasSearch,
  onResetFilter,
  onSelectWorkspace,
}) => {
  const shouldReduceMotion = useReducedMotion();

  return (
    <div className="p-8 sm:p-12 bg-[#0a0a0a] border border-white/10 rounded-3xl text-center space-y-6">
      {/* Blueprint SVG Icon */}
      <div className="relative mx-auto w-20 h-20 rounded-3xl bg-[#121212] border border-[#C9A86A]/30 flex items-center justify-center text-[#C9A86A] shadow-[0_0_30px_rgba(201,168,106,0.1)]">
        <Building className="w-9 h-9 text-[#C9A86A]" />
        {!shouldReduceMotion && (
          <div className="absolute inset-0 rounded-3xl border border-[#C9A86A]/20 animate-ping pointer-events-none opacity-20" />
        )}
      </div>

      <div className="max-w-md mx-auto space-y-2">
        <h3 className="text-base sm:text-lg font-semibold text-white tracking-wide">
          {hasSearch
            ? 'No Agent Desks Match Query'
            : workspace
            ? `No Active Desks in Workspace "${workspace}"`
            : 'No Agent Presence Found Across Workspaces'}
        </h3>
        <p className="text-xs text-white/50 leading-relaxed">
          {hasSearch
            ? 'Try clearing your search query or status filter to see all active desks.'
            : 'Desks on the Agent Floor are populated automatically when agents open sessions, claim tasks, or lease files in Second Brain.'}
        </p>
      </div>

      {hasSearch ? (
        <button
          onClick={onResetFilter}
          className="px-4 py-2 bg-[#C9A86A] hover:bg-[#dfc188] text-black font-semibold rounded-full text-xs font-code-sm uppercase tracking-wider transition-all cursor-pointer shadow-[0_0_15px_rgba(201,168,106,0.2)]"
        >
          Reset Filters
        </button>
      ) : (
        <div className="max-w-lg mx-auto p-4 rounded-2xl bg-[#080808] border border-white/5 text-left space-y-3 font-code-sm text-xs">
          <div className="text-[11px] uppercase tracking-widest text-[#C9A86A] font-semibold flex items-center gap-2">
            <Sparkles className="w-3.5 h-3.5" />
            <span>How to populate the Agent Floor</span>
          </div>

          <div className="space-y-2 text-white/70">
            <div className="flex items-start gap-2.5">
              <span className="w-5 h-5 rounded-full bg-white/10 text-white flex items-center justify-center text-[10px] shrink-0 font-bold">
                1
              </span>
              <p className="text-[11px]">
                <strong className="text-white">Start an agent session:</strong>{' '}
                run{' '}
                <code className="text-[#C9A86A] bg-white/5 px-1 py-0.5 rounded">
                  brain start --agent &lt;name&gt; --task &quot;...&quot;
                </code>{' '}
                in your terminal.
              </p>
            </div>

            <div className="flex items-start gap-2.5">
              <span className="w-5 h-5 rounded-full bg-white/10 text-white flex items-center justify-center text-[10px] shrink-0 font-bold">
                2
              </span>
              <p className="text-[11px]">
                <strong className="text-white">Assign Kanban cards:</strong>{' '}
                tasks assigned to an agent appear on their desk tile with live
                progress.
              </p>
            </div>

            <div className="flex items-start gap-2.5">
              <span className="w-5 h-5 rounded-full bg-white/10 text-white flex items-center justify-center text-[10px] shrink-0 font-bold">
                3
              </span>
              <p className="text-[11px]">
                <strong className="text-white">Switch workspace scope:</strong>{' '}
                view other active workspaces from the selector.
              </p>
            </div>
          </div>

          {/* Quick action to switch workspace if scoped */}
          {workspace && (
            <div className="pt-2 border-t border-white/5 flex items-center justify-between">
              <span className="text-[10px] text-white/40">
                Currently scoped to: {workspace}
              </span>
              <button
                onClick={() => onSelectWorkspace('')}
                className="px-3 py-1 bg-white/10 hover:bg-white/20 text-white rounded-full text-[10px] uppercase tracking-widest transition-all cursor-pointer"
              >
                View All Workspaces
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

/* =========================================================================
   Agent Detail Content Component (Slide-out Side Panel)
   ========================================================================= */

interface AgentDetailContentProps {
  agent: AgentPresence;
  onClose: () => void;
  onNavigateToTask?: (task: AgentPresenceTask) => void;
}

const AgentDetailContent: React.FC<AgentDetailContentProps> = ({
  agent,
  onClose,
  onNavigateToTask,
}) => {
  const [activeTab, setActiveTab] = useState<
    'overview' | 'tasks' | 'leases' | 'sessions' | 'messages'
  >('overview');
  const cfg = STATUS_CONFIG[agent.status] || STATUS_CONFIG.idle;

  return (
    <div className="flex flex-col h-full bg-[#080808] text-white">
      {/* Drawer Header */}
      <div className="p-5 border-b border-white/10 bg-[#0c0c0c] flex items-start justify-between gap-4">
        <div className="flex items-center gap-3.5">
          {/* Avatar */}
          <div
            className="w-12 h-12 rounded-2xl bg-[#141414] border flex items-center justify-center font-code-sm text-sm font-bold tracking-wider shrink-0"
            style={{
              borderColor: cfg.ringColor,
              color: cfg.ringColor,
              boxShadow: `0 0 15px ${cfg.glowColor}`,
            }}
          >
            {agent.code || agent.id.slice(0, 2).toUpperCase()}
          </div>

          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-semibold text-white tracking-wide">
                {agent.name}
              </h2>
            </div>
            <div className="flex items-center gap-2 mt-0.5">
              <span className="font-code-sm text-xs text-white/50">
                agent:{agent.id}
              </span>
              <span className="text-white/20">•</span>
              <span className="font-code-sm text-[10px] uppercase tracking-widest text-[#C9A86A] bg-[#C9A86A]/10 px-2 py-0.5 rounded-full border border-[#C9A86A]/20">
                {agent.workspace}
              </span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Status Badge */}
          <div
            className="px-2.5 py-1 rounded-full font-code-sm text-[10px] uppercase tracking-wider font-semibold border flex items-center gap-1.5"
            style={{
              backgroundColor: cfg.badgeBg,
              borderColor: cfg.ringColor,
              color: cfg.badgeText,
            }}
          >
            <cfg.icon className="w-3 h-3" />
            <span>{cfg.label}</span>
          </div>

          {/* Close button */}
          <button
            data-close-button="true"
            onClick={onClose}
            aria-label="Close detail panel"
            className="p-1.5 rounded-full text-white/40 hover:text-white hover:bg-white/10 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A]"
          >
            <X className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-1 px-4 py-2 border-b border-white/10 bg-[#0a0a0a] overflow-x-auto">
        <button
          onClick={() => setActiveTab('overview')}
          className={`px-3 py-1.5 rounded-full font-code-sm text-xs uppercase tracking-wider whitespace-nowrap transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
            activeTab === 'overview'
              ? 'bg-[#C9A86A] text-black font-semibold'
              : 'text-white/60 hover:text-white hover:bg-white/5'
          }`}
        >
          Overview
        </button>
        <button
          onClick={() => setActiveTab('tasks')}
          className={`px-3 py-1.5 rounded-full font-code-sm text-xs uppercase tracking-wider whitespace-nowrap transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
            activeTab === 'tasks'
              ? 'bg-[#C9A86A] text-black font-semibold'
              : 'text-white/60 hover:text-white hover:bg-white/5'
          }`}
        >
          Cards ({agent.tasks.length})
        </button>
        <button
          onClick={() => setActiveTab('leases')}
          className={`px-3 py-1.5 rounded-full font-code-sm text-xs uppercase tracking-wider whitespace-nowrap transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
            activeTab === 'leases'
              ? 'bg-[#C9A86A] text-black font-semibold'
              : 'text-white/60 hover:text-white hover:bg-white/5'
          }`}
        >
          Leases ({agent.leases.length})
        </button>
        <button
          onClick={() => setActiveTab('sessions')}
          className={`px-3 py-1.5 rounded-full font-code-sm text-xs uppercase tracking-wider whitespace-nowrap transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
            activeTab === 'sessions'
              ? 'bg-[#C9A86A] text-black font-semibold'
              : 'text-white/60 hover:text-white hover:bg-white/5'
          }`}
        >
          Sessions ({agent.sessions.length})
        </button>
        <button
          onClick={() => setActiveTab('messages')}
          className={`px-3 py-1.5 rounded-full font-code-sm text-xs uppercase tracking-wider whitespace-nowrap transition-all cursor-pointer flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
            activeTab === 'messages'
              ? 'bg-[#C9A86A] text-black font-semibold'
              : 'text-white/60 hover:text-white hover:bg-white/5'
          }`}
        >
          <span>Inbox</span>
          {agent.unreadCount > 0 && (
            <span className="w-4 h-4 rounded-full bg-red-500 text-white text-[9px] font-bold flex items-center justify-center">
              {agent.unreadCount}
            </span>
          )}
        </button>
      </div>

      {/* Drawer Body */}
      <div className="flex-1 overflow-y-auto p-5 space-y-6">
        {/* OVERVIEW TAB */}
        {activeTab === 'overview' && (
          <div className="space-y-5">
            {/* Active Card Card */}
            <div className="p-4 rounded-2xl bg-[#111111] border border-white/10 space-y-2.5">
              <div className="flex items-center justify-between text-[11px] font-code-sm uppercase tracking-wider text-white/50">
                <span className="flex items-center gap-1.5 text-[#C9A86A]">
                  <Terminal className="w-3.5 h-3.5" />
                  Current Active Card
                </span>
                {agent.currentTask && (
                  <span className="px-2 py-0.5 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 font-semibold text-[10px]">
                    {agent.currentTask.status}
                  </span>
                )}
              </div>

              {agent.currentTask ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-code-sm text-xs text-[#C9A86A] font-semibold">
                      {agent.currentTask.id}
                    </span>
                    <button
                      type="button"
                      onClick={() => onNavigateToTask?.(agent.currentTask!)}
                      className="px-2.5 py-1 rounded-md bg-[#C9A86A]/20 hover:bg-[#C9A86A]/30 text-[#C9A86A] border border-[#C9A86A]/40 text-[10px] font-mono font-semibold cursor-pointer transition-colors flex items-center gap-1"
                    >
                      <span>Open Cockpit Drawer</span>
                      <ChevronRight className="w-3 h-3" />
                    </button>
                  </div>
                  <p className="text-sm text-white font-medium leading-snug">
                    {agent.currentTask.title}
                  </p>
                  <div className="font-code-sm text-[10px] text-white/40 pt-1">
                    Updated:{' '}
                    {formatRelativeTime(agent.currentTask.updatedAt)} (
                    {agent.currentTask.updatedAt || 'n/a'})
                  </div>
                </div>
              ) : (
                <p className="text-xs text-white/40 italic py-2">
                  No active card assigned. This agent desk is currently idle.
                </p>
              )}
            </div>

            {/* Quick stats grid */}
            <div className="grid grid-cols-2 gap-3 font-code-sm">
              <div className="p-3.5 rounded-xl bg-[#111111] border border-white/5">
                <div className="text-[10px] uppercase tracking-wider text-white/40">
                  Total Cards
                </div>
                <div className="text-xl font-bold text-white mt-1">
                  {agent.tasks.length}
                </div>
              </div>
              <div className="p-3.5 rounded-xl bg-[#111111] border border-white/5">
                <div className="text-[10px] uppercase tracking-wider text-white/40">
                  File Leases
                </div>
                <div className="text-xl font-bold text-[#C9A86A] mt-1">
                  {agent.leases.length}
                </div>
              </div>
              <div className="p-3.5 rounded-xl bg-[#111111] border border-white/5">
                <div className="text-[10px] uppercase tracking-wider text-white/40">
                  Unread Messages
                </div>
                <div className="text-xl font-bold text-red-400 mt-1">
                  {agent.unreadCount}
                </div>
              </div>
              <div className="p-3.5 rounded-xl bg-[#111111] border border-white/5">
                <div className="text-[10px] uppercase tracking-wider text-white/40">
                  Recorded Sessions
                </div>
                <div className="text-xl font-bold text-cyan-400 mt-1">
                  {agent.sessions.length}
                </div>
              </div>
            </div>

            {/* Active leases preview */}
            <div className="p-4 rounded-2xl bg-[#111111] border border-white/10 space-y-2">
              <div className="flex items-center justify-between text-[11px] font-code-sm uppercase tracking-wider text-white/50">
                <span className="flex items-center gap-1.5 text-white/70">
                  <Lock className="w-3.5 h-3.5 text-[#C9A86A]" />
                  Active File Leases
                </span>
                <span className="text-white/40">{agent.leases.length} files</span>
              </div>
              {agent.leases.length > 0 ? (
                <div className="space-y-1 pt-1">
                  {agent.leases.map((file) => (
                    <div
                      key={file}
                      className="flex items-center gap-2 p-2 rounded-lg bg-[#080808] border border-white/5 font-code-sm text-xs text-white/90"
                    >
                      <FileCode className="w-3.5 h-3.5 text-[#C9A86A] shrink-0" />
                      <span className="truncate">{file}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-white/40 italic py-2">
                  No active file locks held.
                </p>
              )}
            </div>
          </div>
        )}

        {/* TASKS TAB */}
        {activeTab === 'tasks' && (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-code-sm text-white/40">
              <span>All Tasks Assigned to {agent.name}</span>
              <span>{agent.tasks.length} total</span>
            </div>

            {agent.tasks.length === 0 ? (
              <div className="p-8 text-center text-white/40 font-code-sm text-xs bg-[#111111] rounded-2xl border border-white/5">
                No tasks assigned to this agent in workspace &ldquo;{agent.workspace}&rdquo;.
              </div>
            ) : (
              agent.tasks.map((t) => (
                <button
                  type="button"
                  key={t.id}
                  onClick={() => onNavigateToTask?.(t)}
                  aria-label={`Open task ${t.id}: ${t.title}`}
                  className="block w-full text-left p-3.5 rounded-xl bg-[#111111] border border-white/5 hover:border-white/20 transition-all space-y-1.5 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-code-sm text-xs text-[#C9A86A] font-semibold">
                      {t.id}
                    </span>
                    <span className="px-2 py-0.5 rounded-full font-code-sm text-[10px] uppercase tracking-wider bg-white/5 border border-white/10 text-white/70">
                      {t.status}
                    </span>
                  </div>
                  <h4 className="text-xs text-white font-medium leading-relaxed">
                    {t.title}
                  </h4>
                  <div className="font-code-sm text-[10px] text-white/30 pt-1">
                    Updated: {formatRelativeTime(t.updatedAt)}
                  </div>
                </button>
              ))
            )}
          </div>
        )}

        {/* LEASES TAB */}
        {activeTab === 'leases' && (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-code-sm text-white/40">
              <span>File Locks Held by {agent.id}</span>
              <span>{agent.leases.length} locks</span>
            </div>

            {agent.leases.length === 0 ? (
              <div className="p-8 text-center text-white/40 font-code-sm text-xs bg-[#111111] rounded-2xl border border-white/5">
                No file leases currently held by {agent.name}.
              </div>
            ) : (
              agent.leases.map((lease) => (
                <div
                  key={lease}
                  className="p-3 rounded-xl bg-[#111111] border border-white/10 flex items-center gap-3 font-code-sm text-xs"
                >
                  <div className="w-8 h-8 rounded-lg bg-[#C9A86A]/10 border border-[#C9A86A]/30 flex items-center justify-center text-[#C9A86A] shrink-0">
                    <Lock className="w-4 h-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="text-white font-medium truncate">{lease}</div>
                    <div className="text-[10px] text-[#C9A86A] mt-0.5">
                      Protected write clearance on {agent.workspace}
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* SESSIONS TAB */}
        {activeTab === 'sessions' && (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-code-sm text-white/40">
              <span>Recent Coordination Sessions</span>
              <span>{agent.sessions.length} sessions</span>
            </div>

            {agent.sessions.length === 0 ? (
              <div className="p-8 text-center text-white/40 font-code-sm text-xs bg-[#111111] rounded-2xl border border-white/5">
                No session history recorded for this agent.
              </div>
            ) : (
              agent.sessions.map((s) => (
                <div
                  key={s.id}
                  className="p-3.5 rounded-xl bg-[#111111] border border-white/5 space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Terminal className="w-3.5 h-3.5 text-[#C9A86A]" />
                      <span className="font-code-sm text-xs text-white font-semibold">
                        {s.id}
                      </span>
                    </div>
                    <span
                      className={`px-2 py-0.5 rounded-full font-code-sm text-[10px] uppercase tracking-wider font-semibold ${
                        s.status === 'active'
                          ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/40'
                          : 'bg-white/5 text-white/50 border border-white/10'
                      }`}
                    >
                      {s.status}
                    </span>
                  </div>

                  <p className="text-xs text-white/80 leading-relaxed font-sans">
                    {s.task || 'No task title recorded'}
                  </p>

                  <div className="font-code-sm text-[10px] text-white/40 flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 border-t border-white/5">
                    <span>Started: {formatRelativeTime(s.started)}</span>
                    {s.ended && <span>Ended: {formatRelativeTime(s.ended)}</span>}
                    {s.taskId && <span>Card: {s.taskId}</span>}
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* MESSAGES TAB */}
        {activeTab === 'messages' && (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs font-code-sm text-white/40">
              <span>Inbox &amp; Messages for {agent.name}</span>
              <span>{agent.messages.length} messages</span>
            </div>

            {agent.messages.length === 0 ? (
              <div className="p-8 text-center text-white/40 font-code-sm text-xs bg-[#111111] rounded-2xl border border-white/5">
                No messages found in inbox for this agent.
              </div>
            ) : (
              agent.messages.map((m) => (
                <div
                  key={m.id}
                  className={`p-3.5 rounded-xl border space-y-2 ${
                    m.read === false
                      ? 'bg-[#15120d] border-[#C9A86A]/40 shadow-sm'
                      : 'bg-[#111111] border-white/5'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Mail
                        className={`w-3.5 h-3.5 ${
                          m.read === false ? 'text-[#C9A86A]' : 'text-white/40'
                        }`}
                      />
                      <span className="font-code-sm text-xs text-white font-medium">
                        From: {m.from || 'unknown'}
                      </span>
                    </div>
                    <span className="font-code-sm text-[10px] text-white/40">
                      {formatRelativeTime(m.created)}
                    </span>
                  </div>

                  <p className="text-xs text-white/80 whitespace-pre-line leading-relaxed font-sans bg-[#080808] p-2.5 rounded-lg border border-white/5">
                    {m.body}
                  </p>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );
};
