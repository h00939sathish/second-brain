import React, { useMemo } from 'react';
import type { AgentPresence } from '../../types';
import { presenceToPose } from './presenceToPose';
import { officeLayout } from './officeLayout';
import { PixelAgent } from './PixelAgent';
import './pixel-office.css';

export interface PixelOfficeProps {
  agents: AgentPresence[];
  displayLimit: number;
  reducedMotion: boolean;
  onSelect: (agentKey: string, el: HTMLElement) => void;
}

export const PixelOffice: React.FC<PixelOfficeProps> = ({
  agents,
  displayLimit,
  reducedMotion,
  onSelect,
}) => {
  const layout = useMemo(() => {
    return officeLayout(agents, displayLimit);
  }, [agents, displayLimit]);

  const agentMap = useMemo(() => {
    const map = new Map<string, AgentPresence>();
    for (const a of agents) {
      map.set(`${a.workspace}:${a.id}`, a);
    }
    return map;
  }, [agents]);

  // Derive active status counts for live announcements
  const statusSummary = useMemo(() => {
    const running = agents.filter((a) => a.status === 'running').length;
    const review = agents.filter((a) => a.status === 'review').length;
    const blocked = agents.filter((a) => a.status === 'blocked').length;
    const idle = agents.filter((a) => a.status === 'idle').length;
    return `${agents.length} agents on floor: ${running} running, ${review} in review, ${blocked} blocked, ${idle} idle`;
  }, [agents]);

  if (agents.length === 0) {
    return (
      <div className="pixel-office-container p-12 text-center text-white/40 font-mono text-xs flex flex-col items-center justify-center min-h-[400px]">
        <div className="w-12 h-12 rounded-2xl bg-[#16161a] border border-white/10 flex items-center justify-center mb-4">
          <span className="pixel-sprite pixel-static" />
        </div>
        <p className="text-white/80 font-semibold mb-1">Office Floor Empty</p>
        <p className="text-white/40 max-w-sm">
          No agent seats reported for this workspace. Dispatch a task or register seats to see activity on the floor.
        </p>
      </div>
    );
  }

  return (
    <div className="pixel-office-container">
      {/* Polite Screen-Reader Live Region for Floor Presence Changes */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {statusSummary}
      </div>

      {/* Office Floor Header Legend */}
      <div className="flex items-center justify-between px-6 py-3 border-b border-white/10 bg-[#0e0e12]/80 backdrop-blur-xs font-mono text-xs text-[#A1A1AA]">
        <div className="flex items-center gap-3">
          <span className="font-semibold text-white">Office Overview</span>
          <span className="text-[#C9A86A] bg-[#C9A86A]/10 border border-[#C9A86A]/30 px-2 py-0.5 rounded text-[10px]">
            {layout.slots.length} visible
          </span>
          {layout.overflow > 0 && (
            <span className="text-amber-300 text-[10px]">
              +{layout.overflow} in overflow
            </span>
          )}
        </div>
        <div className="flex items-center gap-4 text-[11px] hidden sm:flex">
          <span className="flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full bg-emerald-400" />
            <span>Desks (Active)</span>
          </span>
          <span className="flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full bg-slate-400" />
            <span>Lounge (Idle)</span>
          </span>
        </div>
      </div>

      {/* Pixel Art Tilemap Canvas Area */}
      <div className="pixel-tilemap relative">
        {layout.slots.map((slot) => {
          const agent = agentMap.get(slot.agentKey);
          if (!agent) return null;
          const descriptor = presenceToPose(agent);

          return (
            <PixelAgent
              key={slot.agentKey}
              presence={agent}
              descriptor={descriptor}
              slot={slot}
              reducedMotion={reducedMotion}
              onSelect={onSelect}
            />
          );
        })}
      </div>
    </div>
  );
};

export default PixelOffice;
