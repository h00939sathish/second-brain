import React, { useEffect, useRef, useState, useCallback } from 'react';
import { useReducedMotion } from 'motion/react';

interface DeliberationSummary {
  task_id: string;
  title?: string;
  status?: string;
  decision_status?: string | null;
  rounds?: number;
  participants?: string[];
  created_at?: string;
}

interface DeliberationMessage {
  message_id: string;
  task_id: string;
  round: number;
  timestamp: string;
  sender: string;
  type: string;
  severity: string;
  body: string;
  references?: string[];
}

interface DeliberationProposal {
  proposal_id: string;
  task_id: string;
  round: number;
  agent: string;
  timestamp: string;
  plan: string[];
  files_expected?: string[];
  risks?: string[];
  status: string;
}

interface DeliberationDecision {
  decision_id: string;
  task_id: string;
  status: string;
  timestamp: string;
  round: number;
  participants: string[];
  agreed_plan: string[];
  authorized_files: string[];
  adjudicator: string;
}

interface DeliberationRoomDetail {
  context: {
    task_id: string;
    title: string;
    workspace: string;
    project: string;
    risk: string;
    mode: string;
    status: string;
    current_round: number;
    required_participants: string[];
  };
  proposals: DeliberationProposal[];
  messages: DeliberationMessage[];
  decision?: DeliberationDecision;
}

interface DeliberationModalProps {
  isOpen: boolean;
  onClose: () => void;
  workspace: string;
  initialTaskId?: string | null;
}

const FOCUSABLE_SELECTOR = [
  'input:not([disabled])',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'select:not([disabled])',
  'a[href]',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

export const DeliberationModal: React.FC<DeliberationModalProps> = ({
  isOpen,
  onClose,
  workspace,
  initialTaskId,
}) => {
  const [rooms, setRooms] = useState<DeliberationSummary[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(initialTaskId || null);
  const [roomDetail, setRoomDetail] = useState<DeliberationRoomDetail | null>(null);
  const [loadingRooms, setLoadingRooms] = useState<boolean>(false);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);

  const modalRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const shouldReduceMotion = useReducedMotion();

  // Focus trap and ESC key handling
  useEffect(() => {
    if (!isOpen) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;

    const timer = window.setTimeout(() => {
      const first = modalRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
      first?.focus();
    }, 0);

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key !== 'Tab' || !modalRef.current) return;

      const focusable = Array.from(
        modalRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
      ).filter((el) => el.getClientRects().length > 0);

      if (focusable.length === 0) {
        e.preventDefault();
        return;
      }

      const first = focusable[0];
      const last = focusable[focusable.length - 1];

      if (!modalRef.current.contains(document.activeElement)) {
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

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('keydown', handleKeyDown);
      previousFocusRef.current?.focus();
    };
  }, [isOpen, onClose]);

  // Load all rooms when opened
  useEffect(() => {
    if (!isOpen) return;
    setLoadingRooms(true);
    fetch(`/api/deliberation?workspace=${encodeURIComponent(workspace || 'second-brain')}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && Array.isArray(data.rooms)) {
          setRooms(data.rooms);
          if (!selectedTaskId && data.rooms.length > 0) {
            setSelectedTaskId(data.rooms[0].task_id);
          }
        }
      })
      .catch(() => {})
      .finally(() => setLoadingRooms(false));
  }, [isOpen, workspace]);

  // Load details when a room is selected
  useEffect(() => {
    if (!isOpen || !selectedTaskId) return;
    setLoadingDetail(true);
    fetch(`/api/deliberation?workspace=${encodeURIComponent(workspace || 'second-brain')}&task=${encodeURIComponent(selectedTaskId)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && data.context) {
          setRoomDetail(data as DeliberationRoomDetail);
        }
      })
      .catch(() => {})
      .finally(() => setLoadingDetail(false));
  }, [isOpen, selectedTaskId, workspace]);

  if (!isOpen) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="deliberation-room-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={modalRef}
        tabIndex={-1}
        className={`w-full max-w-5xl h-[85vh] rounded-2xl bg-[#0F0F12] border border-[#26262B] shadow-2xl flex flex-col overflow-hidden outline-none ${
          shouldReduceMotion ? '' : 'animate-in fade-in zoom-in-95 duration-150'
        }`}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-[#26262B] bg-[#141418]">
          <div className="flex items-center gap-3">
            <span className="w-2.5 h-2.5 rounded-full bg-amber-400 animate-pulse" />
            <h2 id="deliberation-room-title" className="text-base font-semibold text-white tracking-wide">
              Council Deliberation Room
            </h2>
            <span className="text-[10px] font-mono text-[#C9A86A] bg-[#C9A86A]/10 border border-[#C9A86A]/30 px-2 py-0.5 rounded-full uppercase tracking-wider">
              Authoritative Quorum
            </span>
          </div>

          <button
            onClick={onClose}
            aria-label="Close deliberation room"
            className="text-white/40 hover:text-white p-1.5 rounded-lg hover:bg-white/5 transition-colors cursor-pointer"
          >
            <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Body Split */}
        <div className="flex flex-1 overflow-hidden">
          {/* Left: Rooms list */}
          <div className="w-80 border-r border-[#26262B] bg-[#111114] flex flex-col">
            <div className="p-3 border-b border-[#26262B] text-xs font-mono text-[#A1A1AA] uppercase tracking-wider">
              Deliberation Topics ({rooms.length})
            </div>

            <div className="flex-1 overflow-y-auto p-2 space-y-1.5 font-mono text-xs">
              {loadingRooms ? (
                <div className="p-4 text-center text-[#71717A]">Loading rooms...</div>
              ) : rooms.length === 0 ? (
                <div className="p-4 text-center text-[#71717A]">No active council rooms.</div>
              ) : (
                rooms.map((r) => {
                  const isSelected = selectedTaskId === r.task_id;
                  return (
                    <button
                      key={r.task_id}
                      onClick={() => setSelectedTaskId(r.task_id)}
                      className={`w-full text-left p-3 rounded-xl border transition-all cursor-pointer ${
                        isSelected
                          ? 'bg-[#1C1C22] border-[#C9A86A] text-white shadow-sm'
                          : 'bg-[#141418] border-transparent text-[#A1A1AA] hover:bg-white/5 hover:text-white'
                      }`}
                    >
                      <div className="flex items-center justify-between mb-1">
                        <span className="font-semibold text-[#C9A86A]">{r.task_id}</span>
                        <span
                          className={`text-[9px] px-1.5 py-0.5 rounded uppercase ${
                            r.decision_status === 'AUTHORIZED'
                              ? 'bg-emerald-950/60 text-emerald-400 border border-emerald-800/40'
                              : 'bg-amber-950/60 text-amber-400 border border-amber-800/40'
                          }`}
                        >
                          {r.decision_status || r.status || 'OPEN'}
                        </span>
                      </div>
                      <div className="text-[11px] text-white/80 truncate mb-1">
                        {r.title || r.task_id}
                      </div>
                      <div className="text-[10px] text-[#71717A] flex justify-between">
                        <span>Round {r.rounds ?? 1}</span>
                        {r.created_at && (
                          <span>{new Date(r.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
                        )}
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </div>

          {/* Right: Room detail */}
          <div className="flex-1 flex flex-col bg-[#0A0A0D] overflow-y-auto p-6 font-mono text-xs">
            {loadingDetail ? (
              <div className="flex-1 flex items-center justify-center text-[#A1A1AA]">
                <span>Hydrating deliberation debate transcript...</span>
              </div>
            ) : !roomDetail ? (
              <div className="flex-1 flex items-center justify-center text-[#71717A]">
                Select a topic from the left to inspect the multi-agent deliberation.
              </div>
            ) : (
              <div className="space-y-6">
                {/* Topic Card */}
                <div className="p-4 rounded-xl bg-[#141418] border border-[#26262B] space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-[#C9A86A] font-semibold text-sm">
                      {roomDetail.context.task_id}
                    </span>
                    <span className="px-2 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider bg-emerald-950/50 text-emerald-400 border border-emerald-800/40">
                      {roomDetail.context.status}
                    </span>
                  </div>
                  <h3 className="text-white text-sm font-semibold leading-relaxed">
                    {roomDetail.context.title}
                  </h3>
                  <div className="flex flex-wrap gap-2 pt-2 border-t border-white/5 text-[11px]">
                    <span className="text-[#71717A]">Quorum:</span>
                    {roomDetail.context.required_participants.map((p) => (
                      <span key={p} className="px-2 py-0.5 rounded bg-white/5 text-[#E4E4E7] border border-white/10">
                        {p}
                      </span>
                    ))}
                  </div>
                </div>

                {/* Proposals Section */}
                {roomDetail.proposals.length > 0 && (
                  <div>
                    <h4 className="text-[11px] uppercase tracking-wider text-[#A1A1AA] mb-2 font-semibold">
                      Architectural Proposals ({roomDetail.proposals.length})
                    </h4>
                    <div className="space-y-2">
                      {roomDetail.proposals.map((prop) => (
                        <div
                          key={prop.proposal_id}
                          className="p-4 rounded-xl bg-[#141418] border border-blue-900/30 space-y-2"
                        >
                          <div className="flex items-center justify-between">
                            <span className="text-blue-400 font-semibold">{prop.proposal_id} by {prop.agent}</span>
                            <span className="text-[10px] text-[#71717A]">Round {prop.round}</span>
                          </div>
                          <ul className="list-disc list-inside space-y-1 text-white/90 text-[11px]">
                            {prop.plan.map((step, idx) => (
                              <li key={idx}>{step}</li>
                            ))}
                          </ul>
                          {prop.files_expected && prop.files_expected.length > 0 && (
                            <div className="text-[10px] text-[#A1A1AA] pt-1">
                              Files: {prop.files_expected.join(', ')}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Debate Transcript */}
                <div>
                  <h4 className="text-[11px] uppercase tracking-wider text-[#A1A1AA] mb-2 font-semibold">
                    Council Debate Transcript ({roomDetail.messages.length} rounds/arguments)
                  </h4>
                  <div className="space-y-2.5">
                    {roomDetail.messages.map((msg) => {
                      const typeColor =
                        msg.type === 'OBJECTION'
                          ? 'border-red-500/40 bg-red-950/20 text-red-300'
                          : msg.type === 'CRITIQUE'
                          ? 'border-amber-500/40 bg-amber-950/20 text-amber-300'
                          : msg.type === 'PROPOSAL'
                          ? 'border-blue-500/40 bg-blue-950/20 text-blue-300'
                          : 'border-purple-500/40 bg-purple-950/20 text-purple-300';

                      return (
                        <div
                          key={msg.message_id}
                          className="p-3.5 rounded-xl bg-[#121215] border border-[#26262B] space-y-2"
                        >
                          <div className="flex items-center justify-between text-[11px]">
                            <div className="flex items-center gap-2">
                              <span className="font-semibold text-white">{msg.sender}</span>
                              <span className={`text-[9px] px-1.5 py-0.5 rounded border uppercase ${typeColor}`}>
                                {msg.type}
                              </span>
                            </div>
                            <span className="text-[10px] text-[#71717A]">
                              {new Date(msg.timestamp).toLocaleTimeString()}
                            </span>
                          </div>
                          <div className="text-white/85 text-[11px] whitespace-pre-wrap leading-relaxed">
                            {msg.body}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Final Decision Record */}
                {roomDetail.decision && (
                  <div className="p-4 rounded-xl bg-emerald-950/20 border border-emerald-600/40 space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span className="text-emerald-400 font-semibold text-sm">
                          {roomDetail.decision.decision_id}
                        </span>
                        <span className="text-[10px] bg-emerald-900/50 text-emerald-300 px-2 py-0.5 rounded border border-emerald-700/50">
                          {roomDetail.decision.status}
                        </span>
                      </div>
                      <span className="text-[11px] text-[#A1A1AA]">
                        Adjudicated by <strong className="text-white">{roomDetail.decision.adjudicator}</strong>
                      </span>
                    </div>

                    <div>
                      <span className="text-[10px] text-[#A1A1AA] uppercase tracking-wider block mb-1">
                        Agreed Execution Plan:
                      </span>
                      <ol className="list-decimal list-inside space-y-1 text-white/90 text-[11px]">
                        {roomDetail.decision.agreed_plan.map((step, idx) => (
                          <li key={idx}>{step}</li>
                        ))}
                      </ol>
                    </div>

                    {roomDetail.decision.authorized_files && (
                      <div className="text-[10px] text-emerald-400/80 pt-1">
                        Authorized Files: {roomDetail.decision.authorized_files.join(', ')}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
