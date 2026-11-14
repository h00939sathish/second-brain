import React from 'react';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Clock,
  Lock,
  Mail,
  Terminal,
} from 'lucide-react';
import { AgentPresence, AgentPresenceStatus } from '../types';

export const STATUS_CONFIG: Record<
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

export function formatRelativeTime(isoString?: string): string {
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

export interface DeskTileProps {
  agent: AgentPresence;
  agentKey: string;
  isSelected: boolean;
  shouldReduceMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}

export const DeskTile = React.memo<DeskTileProps>(({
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

export default DeskTile;
