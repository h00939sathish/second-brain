import React, { useState, useEffect, useRef } from 'react';
import { LogEntry } from '../types';
import { useTrackComponentRender } from '../hooks/usePerformanceProfiler';

interface LiveTerminalLogsViewProps {
  logs: LogEntry[];
  onClearLogs: () => void;
}

export const LiveTerminalLogsView: React.FC<LiveTerminalLogsViewProps> = ({
  logs,
  onClearLogs,
}) => {
  useTrackComponentRender('LiveTerminalLogsView');
  const [autoScroll, setAutoScroll] = useState(true);
  const [filterLevel, setFilterLevel] = useState<string>('ALL');
  const [expandedJson, setExpandedJson] = useState<Record<string, boolean>>({});
  const terminalEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (autoScroll) {
      terminalEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs, autoScroll]);

  const filteredLogs = logs.filter((log) => filterLevel === 'ALL' || log.level === filterLevel);

  const handleExport = () => {
    const text = logs
      .map(
        (l) =>
          `[${l.timestamp}] [${l.level}] ${l.tag} ${l.message} ${
            l.jsonPayload ? JSON.stringify(l.jsonPayload) : ''
          }`
      )
      .join('\n');
    navigator.clipboard.writeText(text);
    alert('Log history copied to clipboard!');
  };

  const toggleJson = (id: string) => {
    setExpandedJson((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <div className="space-y-4 pb-12">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 p-4 bg-[#111111] border border-white/10 rounded-3xl">
        <div className="flex items-center gap-2 font-code-sm text-xs text-[#C9A86A]">
          <span className="material-symbols-outlined text-[16px]">folder_open</span>
          <span className="text-white font-medium">Live log snapshot from /api/logs</span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Level Filter */}
          <div className="flex items-center gap-1 bg-[#161616] border border-white/10 p-1 rounded-full font-code-sm text-[10px]">
            {(['ALL', 'INFO', 'OK', 'WARN', 'ERR', 'SYS'] as const).map((lvl) => (
              <button
                key={lvl}
                onClick={() => setFilterLevel(lvl)}
                className={`px-3 py-1 rounded-full transition-all cursor-pointer ${
                  filterLevel === lvl
                    ? 'bg-[#C9A86A] text-black font-semibold shadow-[0_0_8px_rgba(201,168,106,0.3)]'
                    : 'text-white/40 hover:text-white hover:bg-white/5'
                }`}
              >
                {lvl}
              </button>
            ))}
          </div>

          {/* Auto scroll toggle */}
          <button
            onClick={() => setAutoScroll(!autoScroll)}
            className={`px-3.5 py-1.5 rounded-full font-code-sm text-xs flex items-center gap-1.5 border transition-colors cursor-pointer ${
              autoScroll
                ? 'bg-white/10 text-white border-white/20 font-medium shadow-sm'
                : 'bg-[#161616] text-white/40 border-white/10'
            }`}
          >
            <span className="material-symbols-outlined text-[14px]">
              {autoScroll ? 'check_circle' : 'radio_button_unchecked'}
            </span>
            Auto-Scroll
          </button>

          {/* Export Log */}
          <button
            onClick={handleExport}
            className="px-3.5 py-1.5 bg-[#161616] hover:bg-white/10 text-white/70 hover:text-white border border-white/10 rounded-full font-code-sm text-xs flex items-center gap-1.5 transition-colors cursor-pointer"
          >
            <span className="material-symbols-outlined text-[14px]">content_copy</span>
            Export
          </button>

          {/* Clear Log */}
          <button
            onClick={onClearLogs}
            className="px-3.5 py-1.5 bg-[#161616] hover:bg-[#E5A93C]/20 text-[#E5A93C] border border-white/10 rounded-full font-code-sm text-xs flex items-center gap-1.5 transition-colors cursor-pointer"
          >
            <span className="material-symbols-outlined text-[14px]">delete</span>
            Clear
          </button>
        </div>
      </div>

      {/* Terminal Console */}
      <div className="bg-[#090909] border border-white/10 rounded-3xl flex flex-col h-[560px] overflow-hidden crt-overlay">
        {/* Console Header */}
        <div className="px-5 py-3 bg-[#111111] border-b border-white/10 flex items-center justify-between relative z-10">
          <div className="flex items-center gap-2">
            <span className="w-2.5 h-2.5 rounded-full bg-white/20"></span>
            <span className="w-2.5 h-2.5 rounded-full bg-white/30"></span>
            <span className="w-2.5 h-2.5 rounded-full bg-[#C9A86A]/80"></span>
            <span className="font-code-sm text-xs text-white/40 ml-2">mission control log stream</span>
          </div>
          <span className="font-code-sm text-[10px] text-white/40 tracking-wider">
            {logs.length} entries
          </span>
        </div>

          {/* Logs Output Area */}
          <div className="flex-1 p-5 overflow-y-auto font-code-sm text-xs space-y-2.5 relative z-10 select-text">
            {filteredLogs.length === 0 && (
              <div className="text-white/30">No log entries.</div>
            )}
            {filteredLogs.map((log) => {
              const levelColor =
                log.level === 'ERR'
                  ? 'text-[#E5A93C] bg-[#E5A93C]/10 border-[#E5A93C]/30'
                  : log.level === 'WARN'
                  ? 'text-[#E5A93C] bg-[#E5A93C]/10 border-[#E5A93C]/30'
                  : log.level === 'OK'
                  ? 'text-[#4ADE80] bg-[#4ADE80]/10 border-[#4ADE80]/30'
                  : log.level === 'SYS'
                  ? 'text-white/80 bg-white/5 border-white/20'
                  : 'text-[#C9A86A] bg-[#C9A86A]/10 border-[#C9A86A]/30';

              return (
                <div key={log.id} className="leading-relaxed hover:bg-white/[0.03] px-2 py-1 rounded-lg">
                  <span className="text-white/30 mr-2">[{log.timestamp}]</span>
                  <span className={`px-2 py-0.5 text-[9px] border rounded-full font-semibold mr-2 ${levelColor}`}>
                    {log.level}
                  </span>
                  <span className="font-medium mr-2" style={{ color: log.sourceColor }}>
                    {log.tag}
                  </span>
                  <span className="text-white/80">{log.message}</span>

                  {log.errorCode && (
                    <span className="ml-2 font-semibold text-[#E5A93C] bg-[#E5A93C]/20 px-2 py-0.5 rounded-full border border-[#E5A93C]/40">
                      {log.errorCode}
                    </span>
                  )}

                  {/* JSON Payload preview if present */}
                  {log.jsonPayload && (
                    <div className="mt-2 ml-4 p-3 bg-[#111111] border border-white/10 rounded-xl text-[11px]">
                      <button
                        onClick={() => toggleJson(log.id)}
                        className="text-[#C9A86A] hover:underline flex items-center gap-1 font-medium mb-1.5 cursor-pointer"
                      >
                        <span className="material-symbols-outlined text-[14px]">
                          {expandedJson[log.id] ? 'expand_more' : 'chevron_right'}
                        </span>
                        {expandedJson[log.id] ? 'Hide Payload' : 'Inspect JSON Payload'}
                      </button>

                      {expandedJson[log.id] && (
                        <pre className="text-white/70 bg-[#050505] p-3 rounded-lg border border-white/5 overflow-x-auto text-[10px]">
                          {JSON.stringify(log.jsonPayload, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
            <div ref={terminalEndRef} />
          </div>
        </div>
      </div>
  );
};
