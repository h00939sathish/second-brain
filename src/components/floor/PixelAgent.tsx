import React from 'react';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Lock,
  Mail,
} from 'lucide-react';
import type { AgentPresence } from '../../types';
import type { PoseDescriptor } from './presenceToPose';
import type { DeskSlot } from './officeLayout';

export interface PixelAgentProps {
  presence: AgentPresence;
  descriptor: PoseDescriptor;
  slot: DeskSlot;
  reducedMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}

const BADGE_CONFIG = {
  RUNNING: {
    icon: Activity,
    bg: 'rgba(16, 185, 129, 0.15)',
    border: 'rgba(16, 185, 129, 0.4)',
    text: '#34d399',
  },
  REVIEW: {
    icon: CheckCircle2,
    bg: 'rgba(6, 182, 212, 0.15)',
    border: 'rgba(6, 182, 212, 0.4)',
    text: '#38bdf8',
  },
  BLOCKED: {
    icon: AlertTriangle,
    bg: 'rgba(239, 68, 68, 0.15)',
    border: 'rgba(239, 68, 68, 0.4)',
    text: '#f87171',
  },
  IDLE: {
    icon: Clock,
    bg: 'rgba(100, 116, 139, 0.15)',
    border: 'rgba(100, 116, 139, 0.4)',
    text: '#94a3b8',
  },
  STALE: {
    icon: AlertCircle,
    bg: 'rgba(82, 82, 91, 0.15)',
    border: 'rgba(82, 82, 91, 0.4)',
    text: '#a1a1aa',
  },
};

function formatRelativeTime(isoString?: string): string {
  if (!isoString) return 'never';
  try {
    const then = new Date(isoString).getTime();
    if (isNaN(then)) return isoString;
    const diffSec = Math.floor((Date.now() - then) / 1000);
    if (diffSec < 0) return 'just now';
    if (diffSec < 60) return `${diffSec}s ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHour = Math.floor(diffMin / 60);
    if (diffHour < 24) return `${diffHour}h ago`;
    return `${Math.floor(diffHour / 24)}d ago`;
  } catch {
    return isoString;
  }
}

export const PixelAgent: React.FC<PixelAgentProps> = React.memo(({
  presence,
  descriptor,
  slot,
  reducedMotion,
  onSelect,
}) => {
  const badgeCfg = BADGE_CONFIG[descriptor.badge as keyof typeof BADGE_CONFIG] || BADGE_CONFIG.IDLE;
  const BadgeIcon = badgeCfg.icon;

  // Compute position coordinates based on region and slot index
  let stylePosition: React.CSSProperties = {};
  if (slot.region === 'desk') {
    const cols = 4;
    const col = slot.index % cols;
    const row = Math.floor(slot.index / cols);
    stylePosition = {
      left: `${6 + col * 23.5}%`,
      top: `${8 + row * 18}%`,
    };
  } else {
    // Lounge zone
    const cols = 5;
    const col = slot.index % cols;
    const row = Math.floor(slot.index / cols);
    stylePosition = {
      left: `${8 + col * 18.5}%`,
      top: `${68 + row * 14}%`,
    };
  }

  const animClass = (descriptor.static || reducedMotion)
    ? 'pixel-static'
    : descriptor.animationClass;

  return (
    <button
      type="button"
      onClick={(e) => onSelect(slot.agentKey, e.currentTarget)}
      aria-label={descriptor.ariaLabel}
      style={stylePosition}
      className="pixel-agent-btn group flex flex-col items-center"
    >
      {/* Top Identity / Status Pill Tag */}
      <div className="flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-[#141418]/90 border border-white/10 shadow-md backdrop-blur-xs mb-1">
        <span className="font-mono text-[10px] font-bold text-white tracking-wider">
          {presence.name}
        </span>
        <span
          className="flex items-center gap-0.5 text-[9px] font-mono uppercase px-1 py-0.2 rounded font-semibold"
          style={{
            backgroundColor: badgeCfg.bg,
            border: `1px solid ${badgeCfg.border}`,
            color: badgeCfg.text,
          }}
        >
          <BadgeIcon className="w-2.5 h-2.5" />
          <span>{descriptor.badge}</span>
        </span>
        {presence.leases.length > 0 && (
          <span className="flex items-center text-[9px] text-[#C9A86A] font-mono">
            <Lock className="w-2.5 h-2.5" />
          </span>
        )}
        {presence.unreadCount > 0 && (
          <span className="flex items-center text-[9px] text-amber-300 font-mono">
            <Mail className="w-2.5 h-2.5" />
          </span>
        )}
      </div>

      {/* 32x32 Pixel Character Sprite */}
      <div className="relative">
        <span className={`pixel-sprite ${animClass}`} />
      </div>

      {/* Relative activity timestamp */}
      <span className="text-[9px] font-mono text-white/40 mt-0.5 group-hover:text-white/70 transition-colors">
        {formatRelativeTime(presence.lastEventAt)}
      </span>
    </button>
  );
});

PixelAgent.displayName = 'PixelAgent';

export default PixelAgent;
