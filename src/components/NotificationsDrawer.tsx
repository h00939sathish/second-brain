import React from 'react';

interface NotificationsDrawerProps {
  isOpen: boolean;
  onClose: () => void;
}

export const NotificationsDrawer: React.FC<NotificationsDrawerProps> = ({
  isOpen,
  onClose,
}) => {
  if (!isOpen) return null;

  // No alert source exists on the backend; showing a list of invented
  // incidents was removed rather than maintained (spec-20261105-91a7f6).
  return (
    <div className="fixed inset-y-0 right-0 z-50 w-full max-w-sm bg-[#111111] border-l border-white/10 shadow-2xl flex flex-col animate-in slide-in-from-right duration-200">
      <div className="p-5 border-b border-white/10 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="material-symbols-outlined text-[#C9A86A] text-[20px]">notifications</span>
          <h2 className="text-sm font-medium text-white">Mesh Alert Center</h2>
        </div>
        <button
          onClick={onClose}
          className="text-white/40 hover:text-white p-1 rounded-full cursor-pointer transition-colors"
        >
          <span className="material-symbols-outlined text-[18px]">close</span>
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-3 font-code-sm text-xs flex items-center justify-center">
        <div className="h-28 w-full border border-dashed border-white/10 rounded-2xl flex items-center justify-center text-white/30">
          No live notification source - not implemented.
        </div>
      </div>

      <div className="p-4 bg-[#161616] border-t border-white/10 flex justify-end items-center text-[10px] font-code-sm text-white/40">
        <button
          onClick={onClose}
          className="px-3.5 py-1.5 bg-white/10 text-white rounded-full hover:bg-white/20 cursor-pointer transition-colors"
        >
          Close
        </button>
      </div>
    </div>
  );
};
