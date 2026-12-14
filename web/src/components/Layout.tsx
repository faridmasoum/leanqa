import { useEffect, useRef, useState } from "react";
import { Attention } from "./Attention";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import {
  BarChart3, Bell, Bot, Bug, FolderKanban, Menu, Monitor, Moon, PlayCircle, Settings as SettingsIcon, Sun, X,
} from "lucide-react";
import { useApp } from "../context";
import { useConnectionState } from "../live";
import { useTheme, type ThemeChoice } from "../lib/theme";
import { PermissionCard, QuestionCard, SignInCard } from "./Prompts";
import { cx } from "./ui";

const NAV = [
  { to: "/", label: "Projects", icon: FolderKanban, end: true },
  { to: "/runs", label: "Runs", icon: PlayCircle },
  { to: "/issues", label: "Issues", icon: Bug },
  { to: "/analytics", label: "Analytics", icon: BarChart3 },
  { to: "/agents", label: "Agents", icon: Bot },
  { to: "/settings", label: "Settings", icon: SettingsIcon },
];

function Logo() {
  return (
    <div className="flex items-center gap-2 px-2">
      <svg viewBox="0 0 32 32" className="h-7 w-7" aria-hidden="true">
        <rect width="32" height="32" rx="8" className="fill-teal-700 dark:fill-teal-500" />
        <path d="M10 9v14h12" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
        <circle cx="21" cy="12" r="3" fill="#99f6e4" />
      </svg>
      <span className="text-base font-semibold tracking-tight">LeanQA</span>
    </div>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { meta, questions } = useApp();
  return (
    <div className="flex h-full flex-col gap-4 py-4">
      <Logo />
      <nav aria-label="Main" className="flex flex-col gap-0.5 px-2">
        {NAV.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            onClick={onNavigate}
            className={({ isActive }) =>
              cx(
                "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium transition-colors",
                isActive ? "bg-accent/10 text-accent" : "text-muted hover:bg-raised hover:text-ink",
              )
            }
          >
            <Icon className="h-4 w-4" aria-hidden="true" />
            <span className="flex-1">{label}</span>
            {to === "/agents" && questions.length > 0 && (
              <span className="rounded-full bg-sky-600 px-1.5 text-xs font-semibold text-white">{questions.length}</span>
            )}
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto px-4 text-xs text-faint">{meta ? `Version ${meta.version}` : ""}</div>
    </div>
  );
}

function ConnectionIndicator() {
  const state = useConnectionState();
  const label = state === "open" ? "Live" : state === "connecting" ? "Connecting…" : "Offline, reconnecting";
  return (
    <div className="flex items-center gap-1.5 text-xs text-muted" role="status" aria-live="polite" data-connection={state}>
      <span
        className={cx(
          "h-2 w-2 rounded-full",
          state === "open" ? "bg-emerald-500" : state === "connecting" ? "animate-pulse bg-amber-500" : "bg-red-500",
        )}
        aria-hidden="true"
      />
      <span className="hidden sm:inline">{label}</span>
      <span className="sr-only sm:hidden">{label}</span>
    </div>
  );
}

function ThemeSwitch() {
  const [theme, setTheme] = useTheme();
  const next: Record<ThemeChoice, ThemeChoice> = { system: "light", light: "dark", dark: "system" };
  const Icon = theme === "light" ? Sun : theme === "dark" ? Moon : Monitor;
  const label = `Theme: ${theme === "system" ? "follow system" : theme}. Switch to ${next[theme] === "system" ? "system" : next[theme]}`;
  return (
    <button type="button" className="btn-ghost p-1.5" onClick={() => setTheme(next[theme])} aria-label={label} title={label}>
      <Icon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

function Notifications() {
  const { permissions, questions, signins } = useApp();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const count = permissions.length + questions.length + signins.length;
  const location = useLocation();

  useEffect(() => setOpen(false), [location.pathname]);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        className={cx("btn-ghost relative p-1.5", count > 0 && "text-amber-600 dark:text-amber-400")}
        aria-label={count ? `${count} waiting for you` : "Nothing waiting for you"}
        aria-expanded={open}
        aria-haspopup="true"
        onClick={() => setOpen((v) => !v)}
        data-testid="bell"
      >
        <Bell className="h-4 w-4" aria-hidden="true" />
        {count > 0 && (
          <span className="absolute -right-0.5 -top-0.5 min-w-[1.1rem] rounded-full bg-amber-500 px-1 text-[10px] font-bold leading-[1.1rem] text-white">
            {count}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-line bg-surface p-3 shadow-pop">
          <div className="mb-2 text-sm font-semibold">Waiting for you</div>
          {count === 0 ? (
            <p className="text-sm text-muted">No permission requests or questions right now.</p>
          ) : (
            <div className="max-h-[70vh] space-y-3 overflow-y-auto">
              {signins.map((r) => <SignInCard key={r.id} request={r} compact />)}
              {permissions.map((p) => <PermissionCard key={p.id} permission={p} compact />)}
              {questions.map((q) => <QuestionCard key={q.id} question={q} compact />)}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function Layout() {
  const [drawer, setDrawer] = useState(false);
  const location = useLocation();
  const { meta, metaError, reloadMeta } = useApp();
  useEffect(() => setDrawer(false), [location.pathname]);

  return (
    <div className="flex min-h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-surface focus:px-3 focus:py-2">
        Skip to content
      </a>
      <aside className="hidden w-56 shrink-0 border-r border-line bg-surface lg:block">
        <div className="sticky top-0 h-screen">
          <Sidebar />
        </div>
      </aside>
      {drawer && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setDrawer(false)} aria-hidden="true" />
          <aside className="absolute inset-y-0 left-0 w-60 border-r border-line bg-surface shadow-pop">
            <button type="button" className="btn-ghost absolute right-2 top-3 p-1.5" onClick={() => setDrawer(false)} aria-label="Close menu">
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
            <Sidebar onNavigate={() => setDrawer(false)} />
          </aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-12 shrink-0 items-center gap-3 border-b border-line bg-surface/90 px-4 backdrop-blur">
          <button type="button" className="btn-ghost p-1.5 lg:hidden" onClick={() => setDrawer(true)} aria-label="Open menu">
            <Menu className="h-4 w-4" aria-hidden="true" />
          </button>
          <div className="lg:hidden"><Logo /></div>
          <div className="flex-1" />
          <ConnectionIndicator />
          <Notifications />
          <ThemeSwitch />
        </header>
        <main id="main" className="min-w-0 flex-1">
          {metaError && (
            <div className="border-b border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300">
              Cannot load server information: {metaError}{" "}
              <button type="button" className="underline" onClick={reloadMeta}>Retry</button>
            </div>
          )}
          {meta && !meta.text_ai && meta.ai_mode !== "off" && !location.pathname.startsWith("/settings/models") && (
            <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200" role="status">
              <strong>No AI model is added.</strong> Every local check still runs. The few decisions LeanQA cannot make
              alone (an unclear sign-in screen, an unknown dialog, form values) go to the coding agent that started the
              run, or are skipped and listed as notices. A cheap or free local model (Ollama) answers them here instead
              and saves the agent&apos;s tokens.{" "}
              <Link to="/settings/models" className="font-medium underline">Add a model</Link>
            </div>
          )}
          <div className="mx-auto w-full max-w-7xl p-4 sm:p-6">
            <Outlet />
          </div>
          <Attention />
        </main>
      </div>
    </div>
  );
}
