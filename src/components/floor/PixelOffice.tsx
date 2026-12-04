import React, { useEffect, useRef, useState, useCallback, useMemo } from 'react';
import type { AgentPresence } from '../../types';
import { loadOfficeAssets } from './engine/assetLoader.ts';
import { syncAgentsToOffice, getAgentKey } from './engine/agentAdapter.ts';
import { OfficeState } from './office/engine/officeState.ts';
import { startGameLoop } from './office/engine/gameLoop.ts';
import { renderFrame, type SelectionRenderState } from './office/engine/renderer.ts';
import { TILE_SIZE, PAN_MARGIN_FRACTION, ZOOM_MAX, ZOOM_MIN } from './constants.ts';
import { Loader2, ZoomIn, ZoomOut, RotateCcw, Maximize2, Minimize2 } from 'lucide-react';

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
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [officeState, setOfficeState] = useState<OfficeState | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [zoom, setZoom] = useState<number>(2.5); // Default 2.5x zoom gives a crisp retro pixel scale
  const [isExpanded, setIsExpanded] = useState<boolean>(false);
  const panRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });
  const isDraggingPanRef = useRef(false);
  const panStartRef = useRef<{ mouseX: number; mouseY: number; panX: number; panY: number }>({
    mouseX: 0,
    mouseY: 0,
    panX: 0,
    panY: 0,
  });
  const offsetRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });

  // 1. Initial Asset Loading & OfficeState Instantiation
  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);

    loadOfficeAssets()
      .then((layout) => {
        if (cancelled) return;
        const state = new OfficeState(layout);
        setOfficeState(state);
        setIsLoading(false);
      })
      .catch((err) => {
        console.error('Failed to load pixel office assets:', err);
        if (!cancelled) {
          setLoadError(err instanceof Error ? err.message : 'Unknown asset load error');
          setIsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, []);

  // 2. Synchronize Live Presence Data to Office Characters
  useEffect(() => {
    if (!officeState) return;
    syncAgentsToOffice(officeState, agents, displayLimit);
  }, [officeState, agents, displayLimit]);

  // Clamp pan boundaries
  const clampPan = useCallback(
    (px: number, py: number): { x: number; y: number } => {
      const canvas = canvasRef.current;
      if (!canvas || !officeState) return { x: px, y: py };
      const layout = officeState.getLayout();
      const mapW = layout.cols * TILE_SIZE * zoom;
      const mapH = layout.rows * TILE_SIZE * zoom;
      const marginX = canvas.width * PAN_MARGIN_FRACTION;
      const marginY = canvas.height * PAN_MARGIN_FRACTION;
      const maxPanX = mapW / 2 + canvas.width / 2 - marginX;
      const maxPanY = mapH / 2 + canvas.height / 2 - marginY;
      return {
        x: Math.max(-maxPanX, Math.min(maxPanX, px)),
        y: Math.max(-maxPanY, Math.min(maxPanY, py)),
      };
    },
    [officeState, zoom],
  );

  // Resize canvas backing store to device pixels
  const resizeCanvas = useCallback(() => {
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!canvas || !container) return;
    const rect = container.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    canvas.style.width = `${rect.width}px`;
    canvas.style.height = `${rect.height}px`;
  }, []);

  // Handle Escape to exit expanded mode, and trigger resize when expanded toggles
  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isExpanded) {
        setIsExpanded(false);
      }
    };
    window.addEventListener('keydown', handleKey);
    const timer = setTimeout(() => {
      resizeCanvas();
    }, 50);
    return () => {
      window.removeEventListener('keydown', handleKey);
      clearTimeout(timer);
    };
  }, [isExpanded, resizeCanvas]);

  // Convert screen mouse coordinates to world coordinates
  const screenToWorld = useCallback(
    (clientX: number, clientY: number) => {
      const canvas = canvasRef.current;
      if (!canvas) return null;
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const cssX = clientX - rect.left;
      const cssY = clientY - rect.top;
      const deviceX = cssX * dpr;
      const deviceY = cssY * dpr;
      const worldX = (deviceX - offsetRef.current.x) / zoom;
      const worldY = (deviceY - offsetRef.current.y) / zoom;
      return { worldX, worldY, deviceX, deviceY };
    },
    [zoom],
  );

  // 3. Game & Render Loop
  useEffect(() => {
    if (!officeState) return;
    const canvas = canvasRef.current;
    if (!canvas) return;

    resizeCanvas();

    const loop = startGameLoop(canvas, {
      update: (dt) => {
        // When reduced motion is requested, advance clock slowly or freeze wandering
        const effectiveDt = reducedMotion ? 0 : dt;
        officeState.update(effectiveDt);
      },
      render: (ctx) => {
        const w = canvas.width;
        const h = canvas.height;
        const layout = officeState.getLayout();

        const selectionRender: SelectionRenderState = {
          selectedAgentId: officeState.selectedAgentId,
          hoveredAgentId: officeState.hoveredAgentId,
          hoveredTile: officeState.hoveredTile,
          seats: officeState.seats,
          characters: officeState.characters,
        };

        const { offsetX, offsetY } = renderFrame(
          ctx,
          w,
          h,
          officeState.tileMap,
          officeState.furniture,
          officeState.getCharacters(),
          zoom,
          panRef.current.x,
          panRef.current.y,
          selectionRender,
          undefined, // no editor state
          layout.tileColors,
          layout.cols,
          layout.rows,
          layout.carpetTiles,
          layout.areas,
          layout.areaTiles,
          false, // showAreas
          null, // activeAreaLabel
          officeState.pets,
        );

        offsetRef.current = { x: offsetX, y: offsetY };
      },
    });

    const observer = new ResizeObserver(() => {
      resizeCanvas();
      loop.redraw();
    });
    if (containerRef.current) {
      observer.observe(containerRef.current);
    }

    return () => {
      loop.stop();
      observer.disconnect();
    };
  }, [officeState, zoom, resizeCanvas, reducedMotion]);

  // Mouse Interaction: Wheel Zoom
  const handleWheel = useCallback(
    (e: React.WheelEvent) => {
      e.preventDefault();
      const zoomFactor = e.deltaY < 0 ? 1.15 : 0.87;
      setZoom((prev) => Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, prev * zoomFactor)));
    },
    [],
  );

  // Mouse Down: Start Pan Drag
  const handleMouseDown = useCallback(
    (e: React.MouseEvent) => {
      if (e.button === 0 || e.button === 1) {
        isDraggingPanRef.current = true;
        panStartRef.current = {
          mouseX: e.clientX,
          mouseY: e.clientY,
          panX: panRef.current.x,
          panY: panRef.current.y,
        };
      }
    },
    [],
  );

  // Mouse Move: Hover Detection & Pan Dragging
  const handleMouseMove = useCallback(
    (e: React.MouseEvent) => {
      if (isDraggingPanRef.current) {
        const dpr = window.devicePixelRatio || 1;
        const dx = (e.clientX - panStartRef.current.mouseX) * dpr;
        const dy = (e.clientY - panStartRef.current.mouseY) * dpr;
        panRef.current = clampPan(panStartRef.current.panX + dx, panStartRef.current.panY + dy);
        return;
      }

      if (!officeState) return;
      const pos = screenToWorld(e.clientX, e.clientY);
      if (!pos) return;

      const hitId = officeState.getCharacterAt(pos.worldX, pos.worldY);
      const canvas = canvasRef.current;
      if (hitId !== null) {
        officeState.hoveredAgentId = hitId;
        if (canvas) canvas.style.cursor = 'pointer';
      } else {
        officeState.hoveredAgentId = null;
        if (canvas) canvas.style.cursor = 'grab';
      }
    },
    [officeState, screenToWorld, clampPan],
  );

  // Mouse Up: Click & Selection Handling
  const handleMouseUp = useCallback(
    (e: React.MouseEvent) => {
      const dragDist =
        Math.hypot(
          e.clientX - panStartRef.current.mouseX,
          e.clientY - panStartRef.current.mouseY,
        );

      isDraggingPanRef.current = false;

      // If moved more than 6px, treat as pan gesture, not a click
      if (dragDist > 6 || !officeState) return;

      const pos = screenToWorld(e.clientX, e.clientY);
      if (!pos) return;

      const hitId = officeState.getCharacterAt(pos.worldX, pos.worldY);
      if (hitId !== null) {
        officeState.selectedAgentId = hitId;
        const key = getAgentKey(hitId);
        if (key && canvasRef.current) {
          onSelect(key, canvasRef.current);
        }
        return;
      }

      // Check pet hit for cute heart bubble
      const petId = officeState.getPetAt(pos.worldX, pos.worldY);
      if (petId !== null) {
        const pet = officeState.pets.find((p) => p.id === petId);
        if (pet?.bubbleType) {
          officeState.dismissPetBubble(petId);
        } else {
          officeState.showPetBubble(petId);
        }
        return;
      }

      // Clicked empty floor - deselect
      officeState.selectedAgentId = null;
    },
    [officeState, screenToWorld, onSelect],
  );

  // Live Screen Reader Announcement
  const statusSummary = useMemo(() => {
    const running = agents.filter((a) => a.status === 'running').length;
    const review = agents.filter((a) => a.status === 'review').length;
    const blocked = agents.filter((a) => a.status === 'blocked').length;
    const idle = agents.filter((a) => a.status === 'idle').length;
    return `${agents.length} agents on floor: ${running} running, ${review} in review, ${blocked} blocked, ${idle} idle`;
  }, [agents]);

  if (loadError) {
    return (
      <div className="p-12 text-center text-red-400 font-mono text-xs flex flex-col items-center justify-center min-h-[460px] bg-[#0c0c0e] rounded-3xl border border-red-500/20">
        <p className="font-semibold text-sm mb-1 text-red-300">Pixel Office Assets Failed to Load</p>
        <p className="text-white/40 max-w-sm mb-4">{loadError}</p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="px-4 py-1.5 rounded-full bg-white/10 text-white hover:bg-white/20 text-xs transition-colors"
        >
          Reload Page
        </button>
      </div>
    );
  }

  return (
    <div className="flex flex-col bg-[#0a0a0c] border border-white/10 rounded-3xl overflow-hidden shadow-2xl">
      {/* Screen-reader Live Region */}
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {statusSummary}
      </div>

      {/* Header Controls Bar */}
      <div className="flex items-center justify-between px-6 py-3.5 border-b border-white/10 bg-[#0e0e12]/90 backdrop-blur-md font-mono text-xs text-[#A1A1AA]">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2">
            <span className={`w-2 h-2 rounded-full bg-emerald-400 ${reducedMotion ? '' : 'animate-pulse'}`} />
            <span className="font-semibold text-white tracking-wide">Office Floor</span>
          </div>
          <span className="text-[#C9A86A] bg-[#C9A86A]/10 border border-[#C9A86A]/30 px-2 py-0.5 rounded text-[10px]">
            {Math.min(displayLimit, agents.length)} visible
          </span>
          {agents.length > displayLimit && (
            <span className="text-amber-300 text-[10px]">
              +{agents.length - displayLimit} overflow
            </span>
          )}
        </div>

        {/* Legend & Zoom Toolbar */}
        <div className="flex items-center gap-5">
          <div className="flex items-center gap-4 text-[11px] hidden md:flex">
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-emerald-400" />
              <span>Desks (Active)</span>
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-slate-400" />
              <span>Lounge (Idle)</span>
            </span>
          </div>

          <div className="flex items-center gap-1 bg-white/5 border border-white/10 rounded-lg p-0.5">
            <button
              type="button"
              onClick={() => setZoom((z) => Math.min(ZOOM_MAX, z * 1.25))}
              className="p-1 rounded text-white/60 hover:text-white hover:bg-white/10 transition-colors cursor-pointer"
              title="Zoom In"
            >
              <ZoomIn className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setZoom((z) => Math.max(ZOOM_MIN, z * 0.8))}
              className="p-1 rounded text-white/60 hover:text-white hover:bg-white/10 transition-colors cursor-pointer"
              title="Zoom Out"
            >
              <ZoomOut className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => {
                setZoom(2.5);
                panRef.current = { x: 0, y: 0 };
              }}
              className="p-1 rounded text-white/60 hover:text-white hover:bg-white/10 transition-colors cursor-pointer"
              title="Reset View"
            >
              <RotateCcw className="w-3.5 h-3.5" />
            </button>
            <div className="w-[1px] h-3.5 bg-white/10 my-auto mx-0.5" />
            <button
              type="button"
              onClick={() => setIsExpanded((e) => !e)}
              className={`p-1 rounded transition-colors cursor-pointer ${
                isExpanded
                  ? 'bg-[#C9A86A]/20 text-[#C9A86A] border border-[#C9A86A]/40'
                  : 'text-white/60 hover:text-white hover:bg-white/10'
              }`}
              title={isExpanded ? 'Collapse View (Esc)' : 'Expand Room (Theater Mode)'}
            >
              {isExpanded ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
            </button>
          </div>
        </div>
      </div>

      {/* Canvas Viewport Area */}
      <div
        ref={containerRef}
        className={`relative w-full bg-[#0c0c10] overflow-hidden select-none transition-all duration-200 ${
          isExpanded ? 'h-[calc(100vh-140px)] min-h-[600px]' : 'h-[640px] sm:h-[720px] lg:h-[800px]'
        }`}
        onWheel={handleWheel}
      >
        {isLoading && (
          <div className="absolute inset-0 z-20 flex flex-col items-center justify-center bg-[#0a0a0c]/80 backdrop-blur-xs font-mono text-xs text-white/60 gap-3">
            <Loader2 className={`w-6 h-6 text-[#C9A86A] ${reducedMotion ? '' : 'animate-spin'}`} />
            <span>Assembling Pixel Office...</span>
          </div>
        )}

        <canvas
          ref={canvasRef}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          tabIndex={0}
          aria-label="Interactive Pixel Office. Click an agent to open their cockpit drawer. Drag to pan, scroll to zoom."
          className="absolute inset-0 block focus:outline-none focus:ring-1 focus:ring-[#C9A86A]/40"
          style={{ cursor: 'grab' }}
        />
      </div>
    </div>
  );
};

export default PixelOffice;
