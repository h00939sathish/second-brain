import React from 'react';
import {
  BookOpen,
  Building,
  FileText,
  Globe,
  GitBranch,
  Headset,
  LayoutGrid,
  MessageSquare,
  Rocket,
  Share2,
  Terminal,
  TrendingUp,
} from 'lucide-react';
import { useReducedMotion } from 'motion/react';
import { ASSETS } from '../data/assets';
import { NavigationTab } from '../types';

interface SideNavBarProps {
  currentTab: NavigationTab;
  onSelectTab: (tab: NavigationTab) => void;
  onOpenDocs: () => void;
  onOpenSupport: () => void;
  brandVariant: 'secondBrain' | 'antigravity';
  daemon: { active: boolean; detail: string };
  activeAgentsCount: number;
}

export const SideNavBar: React.FC<SideNavBarProps> = ({
  currentTab,
  onSelectTab,
  onOpenDocs,
  onOpenSupport,
  brandVariant,
  daemon,
  activeAgentsCount,
}) => {
  const shouldReduceMotion = useReducedMotion();

  const navItems = [
    {
      tab: 'floor' as NavigationTab,
      label: 'Office Overview',
      icon: Building,
      badge: 'Pixel',
    },
    {
      tab: 'kanban' as NavigationTab,
      label: 'Kanban Board',
      icon: LayoutGrid,
    },
    {
      tab: 'deliberation' as NavigationTab,
      label: 'Squad & Deliberation',
      icon: MessageSquare,
    },
    {
      tab: 'graph' as NavigationTab,
      label: 'Knowledge Graph',
      icon: Share2,
    },
    {
      tab: 'logs' as NavigationTab,
      label: 'Execution Logs',
      icon: Terminal,
    },
    {
      tab: 'specs' as NavigationTab,
      label: 'Specifications',
      icon: FileText,
    },
    {
      tab: 'workflow' as NavigationTab,
      label: 'Workflow (Planned)',
      icon: GitBranch,
      planned: true,
    },
    {
      tab: 'telemetry' as NavigationTab,
      label: 'Telemetry (Planned)',
      icon: TrendingUp,
      planned: true,
    },
    {
      tab: 'network' as NavigationTab,
      label: 'Network (Planned)',
      icon: Globe,
      planned: true,
    },
  ];

  return (
    <aside
      aria-label="Engine status and navigation"
      className="fixed left-0 top-16 bottom-0 w-64 z-40 flex flex-col bg-[#050505] border-r border-white/10 hidden md:flex select-none"
    >
      {/* Daemon Status Card */}
      <div className="p-4 border-b border-white/10">
        <div className="flex items-center gap-3 p-3 bg-[#111111] border border-white/10 rounded-2xl">
          <div className="w-10 h-10 rounded-full bg-[#181818] border border-white/15 flex items-center justify-center text-[#C9A86A] relative overflow-hidden shrink-0">
            <img 
              src={ASSETS.logoAvatar} 
              alt="System Avatar" 
              className="w-full h-full object-cover rounded-full" 
            />
            {daemon.active && !shouldReduceMotion && (
              <div className="absolute inset-0 bg-[#C9A86A]/10 animate-pulse pointer-events-none"></div>
            )}
          </div>
          <div className="min-w-0">
            <div className="text-xs font-medium text-white uppercase tracking-[0.15em] leading-tight truncate">
              {brandVariant === 'secondBrain' ? 'Daemon Engine' : 'Core Engine'}
            </div>
            <div className="font-code-sm text-[10px] text-white/50 flex items-center gap-1.5 mt-1 tracking-wider">
              <span
                className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                  daemon.active
                    ? 'bg-[#C9A86A] shadow-[0_0_6px_#C9A86A]'
                    : 'bg-white/25'
                } ${daemon.active && !shouldReduceMotion ? 'animate-pulse' : ''}`}
              ></span>
              <span className="truncate" title={daemon.detail}>
                {daemon.detail}
              </span>
            </div>
          </div>
        </div>

        {/* No agent-creation endpoint exists; the control is disabled and
            labelled instead of pretending to deploy (spec-20261105-91a7f6). */}
        <button
          disabled
          title="Not implemented: no backend endpoint creates agent daemons"
          className="mt-3 w-full py-2 px-3 bg-white/5 text-white/40 border border-white/10 rounded-full text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-2 group cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] focus-visible:ring-offset-2 focus-visible:ring-offset-[#050505]"
        >
          <Rocket className="w-4 h-4" />
          Deploy unavailable
        </button>
      </div>

      {/* Nav List */}
      <nav aria-label="Primary views" className="flex-1 overflow-y-auto px-3 py-4 space-y-1.5">
        {navItems.map((item) => {
          const isActive = currentTab === item.tab;
          const ItemIcon = item.icon;
          return (
            <button
              key={item.tab}
              onClick={() => onSelectTab(item.tab)}
              aria-current={isActive ? 'page' : undefined}
              className={`w-full flex items-center gap-3.5 px-4 py-2.5 rounded-full text-[10px] uppercase tracking-[0.2em] transition-all text-left group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A] ${
                isActive
                  ? 'bg-white/10 text-white border border-white/20 font-medium shadow-sm backdrop-blur-md'
                  : item.planned
                  ? 'text-white/25 hover:text-white/50 hover:bg-white/5 border border-transparent'
                  : 'text-white/40 hover:text-white hover:bg-white/5 border border-transparent'
              }`}
            >
              <ItemIcon
                className={`w-[18px] h-[18px] shrink-0 transition-colors ${
                  isActive ? 'text-[#C9A86A]' : item.planned ? 'text-white/25' : 'text-white/40 group-hover:text-white'
                }`}
              />
              <span className="truncate">{item.label}</span>
              {item.badge && !isActive && (
                <span className="ml-auto text-[8px] px-1.5 py-0.5 rounded bg-[#C9A86A]/20 text-[#C9A86A] font-semibold border border-[#C9A86A]/30">
                  {item.badge}
                </span>
              )}
              {item.planned && !isActive && (
                <span className="ml-auto text-[8px] px-1.5 py-0.5 rounded bg-white/5 text-white/30 border border-white/10">
                  Planned
                </span>
              )}
              {isActive && (
                <span className="ml-auto w-1.5 h-1.5 rounded-full bg-[#C9A86A] shadow-[0_0_6px_#C9A86A]"></span>
              )}
            </button>
          );
        })}
      </nav>

      {/* Footer Navigation */}
      <div className="mt-auto px-4 py-4 border-t border-white/10 space-y-1.5 bg-[#080808]">
        <div className="px-3.5 py-2 mb-2 bg-[#111111] rounded-xl border border-white/5 flex items-center justify-between font-code-sm text-[9px] uppercase tracking-widest text-white/40">
          <div className="flex items-center gap-1.5">
            <div
              className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                daemon.active ? 'bg-[#C9A86A]' : 'bg-white/25'
              } ${daemon.active && !shouldReduceMotion ? 'animate-pulse' : ''}`}
            ></div>
            <span>Agents on floor</span>
          </div>
          <span className="text-white/80 font-semibold">{activeAgentsCount}</span>
        </div>

        <button
          onClick={onOpenDocs}
          className="w-full flex items-center gap-3 px-3.5 py-2 text-white/40 hover:text-white hover:bg-white/5 rounded-full text-[10px] uppercase tracking-[0.2em] transition-all text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A]"
        >
          <BookOpen className="w-4 h-4 text-white/40 shrink-0" />
          <span>Docs</span>
        </button>

        <button
          onClick={onOpenSupport}
          className="w-full flex items-center gap-3 px-3.5 py-2 text-white/40 hover:text-white hover:bg-white/5 rounded-full text-[10px] uppercase tracking-[0.2em] transition-all text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C9A86A]"
        >
          <Headset className="w-4 h-4 text-white/40 shrink-0" />
          <span>Support</span>
        </button>
      </div>
    </aside>
  );
};
