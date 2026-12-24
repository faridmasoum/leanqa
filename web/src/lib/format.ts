import type { RunStatus, Severity } from "../api";

export function relativeTime(seconds: number, now = Date.now() / 1000): string {
  const diff = now - seconds;
  const abs = Math.abs(diff);
  const suffix = diff >= 0 ? "ago" : "from now";
  if (abs < 10) return "just now";
  if (abs < 60) return `${Math.round(abs)}s ${suffix}`;
  if (abs < 3600) return `${Math.round(abs / 60)} min ${suffix}`;
  if (abs < 86400) return `${Math.round(abs / 3600)} h ${suffix}`;
  if (abs < 86400 * 30) return `${Math.round(abs / 86400)} d ${suffix}`;
  return absoluteTime(seconds, false);
}

export function absoluteTime(seconds: number, withTime = true): string {
  const date = new Date(seconds * 1000);
  return withTime
    ? date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" })
    : date.toLocaleDateString(undefined, { dateStyle: "medium" });
}

export function clockTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "–";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const m = Math.floor(s / 60);
  const rest = Math.round(s % 60);
  if (m < 60) return `${m} min ${rest.toString().padStart(2, "0")} s`;
  return `${Math.floor(m / 60)} h ${(m % 60).toString().padStart(2, "0")} min`;
}

export function usd(value: number | null | undefined): string {
  const v = Number(value || 0);
  if (v === 0) return "$0.00";
  if (v < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

export function num(value: number | null | undefined): string {
  return Number(value || 0).toLocaleString();
}

export function pct(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return `${Math.round(value * 100)}%`;
}

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Critical", high: "High", medium: "Medium", low: "Low", info: "Info",
};

/** Badge classes per severity: red tones for critical/high, amber medium, blue low, gray info. */
export const SEVERITY_BADGE: Record<Severity, string> = {
  critical: "bg-red-700 text-white dark:bg-red-600",
  high: "bg-red-100 text-red-800 ring-1 ring-inset ring-red-200 dark:bg-red-500/15 dark:text-red-300 dark:ring-red-500/30",
  medium: "bg-amber-100 text-amber-900 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/15 dark:text-amber-300 dark:ring-amber-500/30",
  low: "bg-blue-100 text-blue-800 ring-1 ring-inset ring-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:ring-blue-500/30",
  info: "bg-gray-100 text-gray-700 ring-1 ring-inset ring-gray-200 dark:bg-gray-500/15 dark:text-gray-300 dark:ring-gray-500/30",
};

/** Solid fills for charts (SVG fill values), readable in light and dark themes. */
export const SEVERITY_FILL: Record<Severity, string> = {
  critical: "#991b1b",
  high: "#ef4444",
  medium: "#f59e0b",
  low: "#3b82f6",
  info: "#9ca3af",
};

export const SEVERITY_BAR: Record<Severity, string> = {
  critical: "bg-red-700",
  high: "bg-red-500",
  medium: "bg-amber-500",
  low: "bg-blue-500",
  info: "bg-gray-400",
};

export const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "Queued",
  starting: "Starting",
  running: "Running",
  waiting_permission: "Needs permission",
  waiting_agent: "Waiting for answer",
  waiting_signin: "Needs sign-in details",
  paused: "Paused",
  passed: "Passed",
  failed: "Failed",
  incomplete: "Incomplete",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
};

export const STATUS_PILL: Record<RunStatus, string> = {
  queued: "bg-gray-100 text-gray-700 dark:bg-gray-500/15 dark:text-gray-300",
  starting: "bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-300",
  running: "bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-300",
  waiting_permission: "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300",
  waiting_agent: "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300",
  waiting_signin: "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300",
  paused: "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300",
  passed: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300",
  failed: "bg-red-100 text-red-800 dark:bg-red-500/15 dark:text-red-300",
  incomplete: "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300",
  cancelled: "bg-gray-100 text-gray-600 dark:bg-gray-500/15 dark:text-gray-400",
  interrupted: "bg-orange-100 text-orange-900 dark:bg-orange-500/15 dark:text-orange-300",
};

export const STATUS_FILL: Record<RunStatus, string> = {
  queued: "#9ca3af",
  starting: "#0ea5e9",
  running: "#0ea5e9",
  waiting_permission: "#f59e0b",
  waiting_agent: "#f59e0b",
  waiting_signin: "#f59e0b",
  paused: "#f59e0b",
  passed: "#10b981",
  failed: "#ef4444",
  incomplete: "#f59e0b",
  cancelled: "#9ca3af",
  interrupted: "#f97316",
};

export const SOURCE_LABEL: Record<string, string> = {
  "project-test": "From your tests",
  smart: "Smart checks",
  ai: "AI suggestions",
  agent: "From agents",
  manual: "Manual",
  adhoc: "Ad hoc",
};

export const KIND_LABEL: Record<string, string> = {
  console: "Console error",
  network: "Network",
  a11y: "Accessibility",
  layout: "Layout",
  image: "Image",
  link: "Link",
  form: "Form",
  security: "Security",
  seo: "SEO",
  perf: "Performance",
  i18n: "Text / i18n",
  visual: "Visual change",
  assertion: "Failed check",
  locator: "Element not found",
  coverage: "Not tested",
  overlay: "Dialog",
  interaction: "Interaction",
  api: "API access",
  load: "Load test",
  environment: "Environment",
  state: "Lost state",
};

export function hostPath(url: string): string {
  try {
    const u = new URL(url);
    return `${u.pathname}${u.search}` || "/";
  } catch {
    return url;
  }
}
