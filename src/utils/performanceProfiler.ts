// Real-time Performance Profiler Engine using the Web Performance API.

export interface ApiPerformanceEntry {
  id: string;
  name: string;
  url: string;
  initiatorType: string;
  duration: number; // in ms
  startTime: number;
  transferSize: number; // in bytes (0 = not observed)
  dnsTime?: number;
  tcpTime?: number;
  ttfb?: number;
  downloadTime?: number;
  status: number; // 0 = unknown / not observed
  timestamp: string;
}

export interface ComponentRenderMetric {
  componentName: string;
  renderCount: number;
  lastRenderTime: number; // ms
  avgRenderTime: number; // ms
  maxRenderTime: number; // ms
  minRenderTime: number; // ms
  totalDuration: number;
  lastUpdated: string;
}

export interface PerformanceMarkMetric {
  name: string;
  entryType: 'mark' | 'measure';
  startTime: number;
  duration: number;
  timestamp: string;
}

export interface CoreWebVitals {
  fcp?: number; // First Contentful Paint
  fp?: number; // First Paint
  domInteractive?: number;
  domContentLoaded?: number;
  loadComplete?: number;
  ttfb?: number;
}

export interface MemoryStats {
  usedJSHeapSize?: number;
  totalJSHeapSize?: number;
  jsHeapSizeLimit?: number;
}

// Global registry for listeners
type ProfilerListener = () => void;
const listeners = new Set<ProfilerListener>();

let apiEntries: ApiPerformanceEntry[] = [];
// No seeded metrics: every number here comes from a real measurement
// (PerformanceObserver / actual fetches). Empty means "no samples".
const componentMetrics: Record<string, ComponentRenderMetric> = {};

let customMarks: PerformanceMarkMetric[] = [];
let isRecording = true;

function notify() {
  listeners.forEach((l) => l());
}

// Initial hydration from performance.getEntriesByType
if (typeof window !== 'undefined' && window.performance) {
  try {
    const resources = window.performance.getEntriesByType('resource') as PerformanceResourceTiming[];
    resources.slice(-15).forEach((r) => {
      const isApi = r.name.includes('/api') || r.initiatorType === 'fetch' || r.initiatorType === 'xmlhttprequest';
      apiEntries.push({
        id: `res-${Math.random().toString(36).substring(2, 9)}`,
        name: r.name.split('/').pop() || r.name,
        url: r.name,
        initiatorType: isApi ? 'api' : r.initiatorType,
        duration: Math.max(0.1, Number(r.duration.toFixed(2))),
        startTime: Number(r.startTime.toFixed(2)),
        transferSize: r.transferSize || 0,
        dnsTime: Math.max(0, Number((r.domainLookupEnd - r.domainLookupStart).toFixed(2))),
        tcpTime: Math.max(0, Number((r.connectEnd - r.connectStart).toFixed(2))),
        ttfb: Math.max(0, Number((r.responseStart - r.requestStart).toFixed(2))),
        downloadTime: Math.max(0, Number((r.responseEnd - r.responseStart).toFixed(2))),
        status: (r as unknown as { responseStatus?: number }).responseStatus ?? 0,
        timestamp: new Date().toLocaleTimeString(),
      });
    });

    // Register PerformanceObserver for ongoing Resource Timings
    if ('PerformanceObserver' in window) {
      try {
        const observer = new PerformanceObserver((list) => {
          if (!isRecording) return;
          const entries = list.getEntries() as PerformanceResourceTiming[];
          entries.forEach((r) => {
            const isApi = r.name.includes('/api') || r.initiatorType === 'fetch' || r.initiatorType === 'xmlhttprequest';
            apiEntries.unshift({
              id: `obs-${Date.now()}-${Math.random().toString(36).substring(2, 6)}`,
              name: r.name.split('/').pop() || r.name,
              url: r.name,
              initiatorType: isApi ? 'api' : r.initiatorType,
              duration: Math.max(0.1, Number(r.duration.toFixed(2))),
              startTime: Number(r.startTime.toFixed(2)),
              transferSize: r.transferSize || 0,
              dnsTime: Math.max(0, Number((r.domainLookupEnd - r.domainLookupStart).toFixed(2))),
              tcpTime: Math.max(0, Number((r.connectEnd - r.connectStart).toFixed(2))),
              ttfb: Math.max(0, Number((r.responseStart - r.requestStart).toFixed(2))),
              downloadTime: Math.max(0, Number((r.responseEnd - r.responseStart).toFixed(2))),
              status: (r as unknown as { responseStatus?: number }).responseStatus ?? 0,
              timestamp: new Date().toLocaleTimeString(),
            });
            if (apiEntries.length > 50) apiEntries.pop();
          });
          notify();
        });
        observer.observe({ entryTypes: ['resource'] });
      } catch (e) {
        console.warn('PerformanceObserver resource timing not supported:', e);
      }
    }
  } catch (err) {
    console.warn('Error reading performance entries:', err);
  }
}

export const PerformanceProfiler = {
  subscribe(listener: ProfilerListener) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },

  getApiEntries(): ApiPerformanceEntry[] {
    return [...apiEntries];
  },

  getComponentMetrics(): ComponentRenderMetric[] {
    return Object.values(componentMetrics);
  },

  getCustomMarks(): PerformanceMarkMetric[] {
    return [...customMarks];
  },

  isRecording(): boolean {
    return isRecording;
  },

  setRecording(value: boolean) {
    isRecording = value;
    notify();
  },

  clear() {
    apiEntries = [];
    customMarks = [];
    notify();
  },

  // Record a component render time using Performance API
  recordComponentRender(componentName: string, durationMs: number) {
    if (!isRecording) return;
    const nowStr = new Date().toLocaleTimeString();
    const existing = componentMetrics[componentName];

    if (existing) {
      const newCount = existing.renderCount + 1;
      const newTotal = existing.totalDuration + durationMs;
      componentMetrics[componentName] = {
        componentName,
        renderCount: newCount,
        lastRenderTime: Number(durationMs.toFixed(2)),
        avgRenderTime: Number((newTotal / newCount).toFixed(2)),
        maxRenderTime: Number(Math.max(existing.maxRenderTime, durationMs).toFixed(2)),
        minRenderTime: Number(Math.min(existing.minRenderTime, durationMs).toFixed(2)),
        totalDuration: newTotal,
        lastUpdated: nowStr,
      };
    } else {
      componentMetrics[componentName] = {
        componentName,
        renderCount: 1,
        lastRenderTime: Number(durationMs.toFixed(2)),
        avgRenderTime: Number(durationMs.toFixed(2)),
        maxRenderTime: Number(durationMs.toFixed(2)),
        minRenderTime: Number(durationMs.toFixed(2)),
        totalDuration: durationMs,
        lastUpdated: nowStr,
      };
    }

    // Add mark to Performance timeline
    if (typeof window !== 'undefined' && window.performance && window.performance.mark) {
      try {
        const markName = `render:${componentName}:${Date.now()}`;
        window.performance.mark(markName);
        customMarks.unshift({
          name: `${componentName} Render`,
          entryType: 'measure',
          startTime: Number(performance.now().toFixed(2)),
          duration: Number(durationMs.toFixed(2)),
          timestamp: nowStr,
        });
        if (customMarks.length > 30) customMarks.pop();
      } catch {
        // ignore
      }
    }

    notify();
  },

  // Real API latency probe: fetch the endpoint for its actual flight time.
  // No jitter, no fabricated sub-timings: what is not observable is 0/absent.
  async runApiLatencyProbe(endpointName?: string) {
    const url = endpointName && endpointName.startsWith('/') ? endpointName : '/api/status';
    const t0 = performance.now();
    let status = 0;
    try {
      const res = await fetch(url);
      status = res.status;
    } catch {
      status = 0; // connection failed
    }
    const duration = Number((performance.now() - t0).toFixed(2));

    apiEntries.unshift({
      id: `probe-${Date.now()}-${Math.random().toString(36).substring(2, 6)}`,
      name: `GET ${url}`,
      url,
      initiatorType: 'api',
      duration,
      startTime: Number(t0.toFixed(2)),
      transferSize: 0,
      status,
      timestamp: new Date().toLocaleTimeString(),
    });

    if (apiEntries.length > 50) apiEntries.pop();
    notify();

    return duration;
  },

  // Get Core Web Vitals from Navigation Timing API & Paint Timings
  getCoreWebVitals(): CoreWebVitals {
    const vitals: CoreWebVitals = {};
    if (typeof window === 'undefined' || !window.performance) return vitals;

    try {
      // Paint timings
      const paintEntries = window.performance.getEntriesByType('paint');
      paintEntries.forEach((entry) => {
        if (entry.name === 'first-paint') {
          vitals.fp = Number(entry.startTime.toFixed(1));
        } else if (entry.name === 'first-contentful-paint') {
          vitals.fcp = Number(entry.startTime.toFixed(1));
        }
      });

      // Navigation timing
      const navEntries = window.performance.getEntriesByType('navigation') as PerformanceNavigationTiming[];
      if (navEntries.length > 0) {
        const nav = navEntries[0];
        vitals.domInteractive = Number(nav.domInteractive.toFixed(1));
        vitals.domContentLoaded = Number(nav.domContentLoadedEventEnd.toFixed(1));
        vitals.loadComplete = Number(nav.loadEventEnd.toFixed(1));
        vitals.ttfb = Number((nav.responseStart - nav.requestStart).toFixed(1));
      }
    } catch {
      // ignore
    }

    return vitals;
  },

  // Get Memory heap information (Chrome-only performance.memory). When the
  // browser does not expose it, return nothing - the panel shows "no samples".
  getMemoryStats(): MemoryStats {
    if (typeof window !== 'undefined' && 'memory' in window.performance) {
      const mem = (window.performance as unknown as { memory: MemoryStats }).memory;
      return {
        usedJSHeapSize: mem.usedJSHeapSize ? Math.round(mem.usedJSHeapSize / (1024 * 1024)) : undefined,
        totalJSHeapSize: mem.totalJSHeapSize ? Math.round(mem.totalJSHeapSize / (1024 * 1024)) : undefined,
        jsHeapSizeLimit: mem.jsHeapSizeLimit ? Math.round(mem.jsHeapSizeLimit / (1024 * 1024)) : undefined,
      };
    }
    return {};
  },
};
