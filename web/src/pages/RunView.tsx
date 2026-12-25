import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft, CheckCircle2, ChevronDown, ChevronRight, Circle, CircleDashed, Download, FileWarning, Loader2,
  MinusCircle, Pause, Play, Sparkles, Square, Trash2, TriangleAlert, Wand2, XCircle,
} from "lucide-react";
import {
  api, artifactUrl, errorMessage, isActive, issueOrigin, SEVERITIES, type Issue, type IssueOrigin, type LiveEvent, type Notice, type Permission, type Question, type SignInRequest,
  type Result, type RunDetail, type RunProgress, type StepStatus,
} from "../api";
import { IssueDrawer, IssueRow, sortIssues } from "../components/Issues";
import LiveScreen from "../components/LiveScreen";
import LoadPanel from "../components/LoadPanel";
import { PermissionCard, QuestionCard, SignInCard } from "../components/Prompts";
import {
  ConfirmDialog, ErrorBox, Loading, SeverityBadge, Spinner, StatusPill, Time, cx,
} from "../components/ui";
import { useLiveEvents, useOnReconnect } from "../live";
import { SOURCE_LABEL, clockTime, duration, num, usd } from "../lib/format";
import { useAction, useDocumentTitle, useNow } from "../lib/hooks";

type StepView = { index: number; label: string; status: StepStatus | "pending"; duration_ms: number; error: string; note: string; screenshot?: string };
type ScenarioView = {
  key: string;
  name: string;
  index: number;
  source: string;
  status: string; // pending | running | passed | failed | ...
  steps: StepView[];
  duration_ms?: number;
  error?: string;
  trace?: string;
};

const eventKey = (e: LiveEvent) => `${e.type}|${e.ts}`;
const ORIGINS: [IssueOrigin | "all", string][] = [
  ["own", "The project's"], ["third_party", "Third-party"], ["site", "Site"], ["all", "All"],
];
// Statuses in which the run waits for a person or the agent: its time is not testing time.
const WAITING: string[] = ["waiting_signin", "waiting_permission", "waiting_agent", "paused"];
const TERMINAL_SCENARIO = ["passed", "failed", "incomplete", "interrupted", "skipped", "cancelled", "healed"];

function deriveScenarios(planned: string[], events: LiveEvent[], results: Result[]): ScenarioView[] {
  const list: ScenarioView[] = planned.map((name, i) => ({ key: `p${i}`, name, index: i + 1, source: "", status: "pending", steps: [] }));
  const byIndex = (index: number, name: string): ScenarioView => {
    let s = list.find((x) => x.index === index && x.name === name) ?? list.find((x) => x.name === name && x.status === "pending");
    if (!s) {
      s = { key: `e${index}-${name}`, name, index, source: "", status: "pending", steps: [] };
      list.push(s);
    }
    return s;
  };
  const running = new Map<string, ScenarioView>();
  for (const e of events) {
    if (e.type === "scenario.start") {
      const s = byIndex(e.index, e.name);
      s.status = "running";
      s.source = e.source;
      s.steps = e.steps.map((label, i) => ({ index: i + 1, label, status: "pending", duration_ms: 0, error: "", note: "" }));
      running.set(e.name, s);
    } else if (e.type === "step") {
      const s = running.get(e.scenario) ?? list.find((x) => x.name === e.scenario);
      if (!s) continue;
      const step: StepView = { index: e.index, label: e.label, status: e.status, duration_ms: e.duration_ms, error: e.error, note: e.note, screenshot: e.screenshot };
      const at = s.steps.findIndex((x) => x.index === e.index);
      if (at >= 0) s.steps[at] = { ...s.steps[at], ...step };
      else s.steps.push(step);
    } else if (e.type === "scenario.end") {
      const s = running.get(e.name) ?? byIndex(e.index, e.name);
      s.status = e.status;
      s.duration_ms = e.duration_ms;
      s.error = e.error;
      s.trace = e.trace;
      running.delete(e.name);
    }
  }
  for (const r of results) {
    const s = list.find((x) => x.name === r.name && (x.status === r.status || x.status === "running" || x.status === "pending")) ?? list.find((x) => x.name === r.name);
    if (!s) continue;
    s.status = r.status;
    s.source = s.source || r.source;
    s.duration_ms = r.duration_ms;
    s.error = r.error || s.error;
    if (r.steps?.length) s.steps = r.steps.map((st) => ({ ...st }));
  }
  return list.sort((a, b) => a.index - b.index);
}

function StepIcon({ status }: { status: string }) {
  const cls = "h-4 w-4 shrink-0";
  switch (status) {
    case "running": return <Loader2 className={cx(cls, "animate-spin text-sky-600 dark:text-sky-400")} aria-label="running" />;
    case "passed": return <CheckCircle2 className={cx(cls, "text-emerald-600 dark:text-emerald-400")} aria-label="passed" />;
    case "healed": return <Wand2 className={cx(cls, "text-violet-600 dark:text-violet-400")} aria-label="healed" />;
    case "failed": case "interrupted": return <XCircle className={cx(cls, "text-red-600 dark:text-red-400")} aria-label={status} />;
    case "incomplete": return <TriangleAlert className={cx(cls, "text-amber-600 dark:text-amber-400")} aria-label="incomplete" />;
    case "skipped": case "cancelled": case "not_reached": return <MinusCircle className={cx(cls, "text-gray-400")} aria-label={status} />;
    case "pending": return <CircleDashed className={cx(cls, "text-gray-400")} aria-label="waiting" />;
    default: return <Circle className={cx(cls, "text-gray-400")} aria-label={status} />;
  }
}

const SCENARIO_STATUS_TEXT: Record<string, string> = {
  pending: "waiting", running: "running", passed: "passed", failed: "failed", incomplete: "incomplete", healed: "healed", skipped: "skipped", not_reached: "not reached", interrupted: "interrupted", cancelled: "cancelled",
};

function ScenarioCard({ scenario, open, onToggle, runOver }: { scenario: ScenarioView; open: boolean; onToggle: () => void; runOver: boolean }) {
  const status = scenario.status === "pending" && runOver ? "skipped" : scenario.status;
  const done = scenario.steps.filter((s) => s.status !== "pending" && s.status !== "running").length;
  return (
    <li className={cx("rounded-md border", status === "running" ? "border-sky-300 dark:border-sky-500/50" : status === "failed" ? "border-red-200 dark:border-red-500/30" : "border-line")} data-testid="scenario" data-status={status}>
      <button type="button" className="flex w-full items-center gap-2 px-3 py-2 text-left" onClick={onToggle} aria-expanded={open}>
        {open ? <ChevronDown className="h-4 w-4 text-faint" aria-hidden="true" /> : <ChevronRight className="h-4 w-4 text-faint" aria-hidden="true" />}
        <StepIcon status={status} />
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium" dir="auto">{scenario.name}</span>
          <span className="block text-xs text-faint">
            {SOURCE_LABEL[scenario.source] ?? (scenario.source || "Scenario")}
            {scenario.steps.length > 0 && <> · {done}/{scenario.steps.length} steps</>}
          </span>
        </span>
        <span className="shrink-0 text-xs text-muted">
          {SCENARIO_STATUS_TEXT[status] ?? status}
          {scenario.duration_ms ? ` · ${duration(scenario.duration_ms)}` : ""}
        </span>
      </button>
      {open && (
        <div className="border-t border-line px-3 py-2">
          {scenario.error && (
            <div className="mb-2 whitespace-pre-wrap break-words rounded bg-red-50 px-2 py-1.5 text-xs text-red-800 dark:bg-red-500/10 dark:text-red-300" dir="auto">{scenario.error}</div>
          )}
          {scenario.steps.length === 0 ? (
            <p className="text-xs text-faint">{status === "pending" ? "Not started yet." : "No step details."}</p>
          ) : (
            <ol className="space-y-1">
              {scenario.steps.map((step) => (
                <li key={step.index} className="flex items-start gap-2 text-sm" data-testid="step" data-status={step.status}>
                  <span className="mt-0.5"><StepIcon status={step.status} /></span>
                  <span className="min-w-0 flex-1">
                    <span className="break-words font-mono text-xs" dir="auto">{step.label}</span>
                    {step.note && <span className="block text-xs text-violet-700 dark:text-violet-300" dir="auto">{step.note}</span>}
                    {step.error && <span className="block whitespace-pre-wrap break-words text-xs text-red-700 dark:text-red-400" dir="auto">{step.error}</span>}
                    {step.screenshot && (
                      <a className="kbd-link text-xs" href={artifactUrl(step.screenshot)} target="_blank" rel="noreferrer">screenshot</a>
                    )}
                  </span>
                  {step.duration_ms > 0 && <span className="shrink-0 text-xs tabular-nums text-faint">{duration(step.duration_ms)}</span>}
                </li>
              ))}
            </ol>
          )}
          {scenario.trace && (
            <a className="kbd-link mt-2 inline-block text-xs" href={artifactUrl(scenario.trace)} download>
              Download trace (open with Playwright trace viewer)
            </a>
          )}
        </div>
      )}
    </li>
  );
}

function ActivityLog({ events }: { events: LiveEvent[] }) {
  const lines = useMemo(() => {
    const out: { key: string; ts: number; tone: string; text: string }[] = [];
    for (const e of events) {
      let text = "";
      let tone = "text-muted";
      if (e.type === "log") {
        text = e.message;
        tone = e.level === "error" ? "text-red-700 dark:text-red-400" : e.level === "warning" ? "text-amber-700 dark:text-amber-400" : "text-ink";
      } else if (e.type === "page") {
        text = `page ${e.index}: ${e.url}${e.queued ? ` (${e.queued} queued)` : ""}`;
      } else if (e.type === "run.status") {
        text = `status → ${e.status}${e.error ? `: ${e.error}` : ""}`;
        tone = "text-sky-700 dark:text-sky-400";
      } else if (e.type === "scenario.start") {
        text = `▶ ${e.name} (${e.index}/${e.total})`;
        tone = "text-ink";
      } else if (e.type === "scenario.end") {
        text = `■ ${e.name}: ${e.status}`;
        tone = e.status === "failed" ? "text-red-700 dark:text-red-400"
          : e.status === "incomplete" ? "text-amber-700 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400";
      } else if (e.type === "permission.request") {
        text = `permission asked: ${e.permission.detail}`;
        tone = "text-amber-700 dark:text-amber-400";
      } else if (e.type === "permission.answered") {
        text = `permission ${e.allowed ? "allowed" : "denied"}`;
      } else if (e.type === "notice") {
        text = `⚠ not sure: ${e.notice.title}${e.notice.needs_model ? ` (a ${e.notice.needs_model} model would help)` : ""}`;
        tone = "text-amber-700 dark:text-amber-400";
      } else if (e.type === "question") {
        text = `question: ${e.question.question}`;
        tone = "text-sky-700 dark:text-sky-400";
      } else continue;
      out.push({ key: `${e.type}${e.ts}`, ts: e.ts, tone, text });
    }
    return out.reverse().slice(0, 300);
  }, [events]);
  if (lines.length === 0) return <p className="text-sm text-faint">Nothing yet.</p>;
  return (
    <ol className="max-h-80 space-y-0.5 overflow-y-auto font-mono text-xs" aria-live="off" data-testid="activity">
      {lines.map((l) => (
        <li key={l.key} className="flex gap-2">
          <span className="shrink-0 tabular-nums text-faint">{clockTime(l.ts)}</span>
          <span className={cx("min-w-0 break-words", l.tone)} dir="auto">{l.text}</span>
        </li>
      ))}
    </ol>
  );
}

function Notices({ notices, needsModel }: { notices: Notice[]; needsModel: string[] }) {
  if (!notices.length) return null;
  return (
    <section className="card border-amber-300 p-4 dark:border-amber-500/40" aria-labelledby="notices-h" data-testid="notices">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="notices-h" className="flex items-center gap-2 text-sm font-semibold text-amber-800 dark:text-amber-300">
          <TriangleAlert className="h-4 w-4" aria-hidden="true" />
          Needs your attention: LeanQA was not sure about {notices.length === 1 ? "one thing" : `${notices.length} things`}
        </h2>
        {needsModel.length > 0 && (
          <Link to="/settings/models" className="btn-secondary inline-flex items-center gap-1.5 text-xs">
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            Add a {needsModel.join(" and ")} model for better accuracy
          </Link>
        )}
      </div>
      <ul className="mt-3 space-y-3">
        {notices.map((n) => (
          <li key={n.code} className="flex gap-3">
            <div className="min-w-0 flex-1">
              <div className="text-sm font-medium" dir="auto">
                {n.title}
                {n.count > 1 && <span className="ml-1 text-xs text-faint">×{n.count}</span>}
                {n.needs_model && <span className="ml-2 rounded bg-sky-100 px-1.5 py-0.5 text-[11px] font-medium text-sky-800 dark:bg-sky-500/15 dark:text-sky-300">needs a {n.needs_model} model</span>}
              </div>
              <p className="mt-0.5 whitespace-pre-wrap break-words text-sm text-muted" dir="auto">{n.detail}</p>
              {n.pages.length > 0 && <p className="mt-0.5 truncate font-mono text-[11px] text-faint" title={n.pages.join("\n")}>{n.pages.slice(0, 3).join(" · ")}{n.pages.length > 3 ? ` +${n.pages.length - 3}` : ""}</p>}
            </div>
            {n.screenshot && (
              <a href={artifactUrl(n.screenshot)} target="_blank" rel="noreferrer" className="shrink-0">
                <img src={artifactUrl(n.screenshot)} alt="" className="h-16 w-24 rounded border border-line object-cover" loading="lazy" />
              </a>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Summary({ run }: { run: RunDetail }) {
  const s = run.summary;
  if (!s || !s.scenarios) return null;
  const bySev = s.issues?.by_severity || {};
  const items: [string, ReactNode][] = [
    ["Scenarios", <><span className="text-emerald-700 dark:text-emerald-400">{s.scenarios.passed} passed</span>{s.scenarios.failed > 0 && <span className="text-red-700 dark:text-red-400"> · {s.scenarios.failed} failed</span>}<span className="text-faint"> of {s.scenarios.total}</span></>],
    ["Pages visited", num(s.pages)],
    ...(s.actions?.clicked ? [["Clicked", <>{num(s.actions.clicked)} <span className="text-faint">({num(s.actions.dialogs ?? 0)} dialogs, {num(s.actions.forms ?? 0)} forms{s.actions.skipped ? `, ${num(s.actions.skipped)} left alone` : ""})</span></>] as [string, ReactNode]] : []),
    ["Duration", s.waited_ms ? <>{duration(s.active_ms ?? s.duration_ms)} <span className="text-faint">testing · {duration(s.waited_ms)} waiting</span></> : duration(s.duration_ms)],
    ["AI calls", s.ai ? <>{num(s.ai.calls)} <span className="text-faint">({num(s.ai.cached)} cached)</span></> : "0"],
    ["AI cost", usd(s.ai?.cost_usd)],
  ];
  return (
    <section className="card p-4" aria-label="Run summary" data-testid="summary">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-6">
        <div className="lg:col-span-1">
          <div className="text-xs font-medium uppercase tracking-wide text-faint">Issues</div>
          <div className="mt-1 text-2xl font-semibold tabular-nums">{s.issues?.total ?? 0}</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {SEVERITIES.filter((sev) => bySev[sev]).map((sev) => <SeverityBadge key={sev} severity={sev} count={bySev[sev]} />)}
          </div>
        </div>
        {items.map(([label, value]) => (
          <div key={label}>
            <div className="text-xs font-medium uppercase tracking-wide text-faint">{label}</div>
            <div className="mt-1 text-base font-semibold tabular-nums">{value}</div>
          </div>
        ))}
      </div>
    </section>
  );
}

const PAUSED_BY: Record<string, string> = {
  "user:bar": "the bar in the tested page",
  "user:panel": "this panel",
  "user:window_closed": "closing the test window",
  agent: "the coding agent",
  user: "a person",
};

// One page per run: the key remounts it when the address moves to another run, so the pending flags and the error
// text of cancel, pause and resume (useAction) and everything else the page holds never carry over to the next run.
// The origin filter is the reader's own choice, so it lives here and stays when the run changes.
export default function RunViewRoute() {
  const { id = "" } = useParams();
  const [originFilter, setOriginFilter] = useState<IssueOrigin | "all">("own");
  return <RunViewPage key={id} originFilter={originFilter} setOriginFilter={setOriginFilter} />;
}

function RunViewPage({ originFilter, setOriginFilter }: {
  originFilter: IssueOrigin | "all";
  setOriginFilter: (filter: IssueOrigin | "all") => void;
}) {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const now = useNow();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [permissions, setPermissions] = useState<Permission[]>([]);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [signins, setSignins] = useState<SignInRequest[]>([]);
  const [newIssueIds, setNewIssueIds] = useState<Set<string>>(new Set());
  const [selectedIssue, setSelectedIssue] = useState<Issue | null>(null);
  const shownIssues = originFilter === "all" ? issues : issues.filter((i) => issueOrigin(i) === originFilter);
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [liveProgress, setLiveProgress] = useState<RunProgress | null>(null);
  const historyReady = useRef(false);
  const buffer = useRef<LiveEvent[]>([]);
  // The run on screen now: an answer for a run we already left must not be applied (see useAsync's generation).
  const currentId = useRef(id);
  currentId.current = id;
  useDocumentTitle(run?.project ? `Run · ${run.project.name}` : "Run");

  const applyDetail = useCallback((detail: RunDetail) => {
    setRun(detail);
    // A fresher measure than the last tick: a wait that began since then is in it.
    if (detail.progress) setLiveProgress(detail.progress);
    setIssues((current) => {
      const map = new Map(current.map((i) => [i.id, i]));
      for (const i of detail.issues) map.set(i.id, i);
      return sortIssues([...map.values()]);
    });
    setPermissions(detail.permissions);
    setQuestions(detail.questions);
    setSignins(detail.signin_requests ?? []);
  }, []);

  const refreshDetail = useCallback(async () => {
    try {
      const detail = await api.run(id);
      if (id !== currentId.current) return;
      applyDetail(detail);
    } catch (e) {
      if (id === currentId.current) setLoadError(errorMessage(e));
    }
  }, [id, applyDetail]);

  const loadAll = useCallback(async () => {
    historyReady.current = false;
    buffer.current = [];
    try {
      const [detail, history] = await Promise.all([api.run(id), api.runEvents(id)]);
      if (id !== currentId.current) return;
      setLoadError(null);
      setIssues([]);
      applyDetail(detail);
      const seen = new Set(history.map(eventKey));
      const extra = buffer.current.filter((e) => !seen.has(eventKey(e)));
      setEvents([...history, ...extra]);
      historyReady.current = true;
      buffer.current = [];
    } catch (e) {
      if (id === currentId.current) setLoadError(errorMessage(e));
    }
  }, [id, applyDetail]);

  useEffect(() => {
    // The page is remounted per run (RunViewRoute), so its state starts empty for every run.
    void loadAll();
  }, [loadAll]);

  useLiveEvents((event) => {
    // Progress (about once a second) and load ticks only carry the latest numbers, and nothing derived from `events`
    // reads them (the load panel listens by itself): keeping them would grow the list and redo its memos every second.
    if (event.type !== "run.progress" && event.type !== "load") {
      if (!historyReady.current) buffer.current.push(event);
      else setEvents((list) => [...list, event]);
    }

    switch (event.type) {
      case "run.status":
        setRun((r) => (r ? { ...r, status: event.status, summary: event.summary ?? r.summary, error: event.error ?? r.error } : r));
        if (!isActive(event.status) || event.status === "running" || event.status === "starting" || WAITING.includes(event.status)) void refreshDetail();
        break;
      case "issue":
        setIssues((list) => (list.some((i) => i.id === event.issue.id) ? list : sortIssues([...list, event.issue])));
        setNewIssueIds((s) => new Set(s).add(event.issue.id));
        break;
      case "permission.request":
        setPermissions((list) => (list.some((p) => p.id === event.permission.id) ? list : [...list, event.permission]));
        break;
      case "permission.answered":
        setPermissions((list) => list.filter((p) => p.id !== event.permission_id));
        break;
      case "question":
        setQuestions((list) => (list.some((q) => q.id === event.question.id) ? list : [...list, event.question]));
        break;
      case "question.answered":
        setQuestions((list) => list.filter((q) => q.id !== event.question_id));
        break;
      case "signin.request":
        setSignins((list) => (list.some((r) => r.id === event.request.id) ? list : [...list, event.request]));
        break;
      case "signin.answered":
        setSignins((list) => list.filter((r) => r.id !== event.request_id));
        break;
      case "scenario.end":
        void refreshDetail();
        break;
      case "run.progress":
        setLiveProgress(event);
        break;
      case "run.paused":
      case "run.resumed":
        void refreshDetail();
        break;
      default:
        break;
    }
  }, id);
  useOnReconnect(() => void loadAll());

  // A waiting status with nothing to show means we missed the request: fetch it.
  useEffect(() => {
    if (run?.status === "waiting_permission" && permissions.length === 0) void refreshDetail();
    if (run?.status === "waiting_agent" && questions.length === 0) void refreshDetail();
    if (run?.status === "waiting_signin" && signins.length === 0) void refreshDetail();
  }, [run?.status, permissions.length, questions.length, signins.length, refreshDetail]);

  const cancel = useAction(() => api.cancelRun(id));
  const pause = useAction(() => api.pauseRun(id));
  const resume = useAction(() => api.resumeRun(id));
  const del = useAction(async () => {
    await api.deleteRun(id);
    navigate(run?.project ? `/projects/${run.project.id}/runs` : "/runs");
  });

  const scenarios = useMemo(
    () => deriveScenarios(run?.options?.scenarios ?? [], events, run?.results ?? []),
    [run?.options?.scenarios, run?.results, events],
  );

  // Notices arrive live while the run is going; the finished run's summary has the final counts.
  const notices = useMemo(() => {
    const byCode = new Map<string, Notice>();
    for (const e of events) if (e.type === "notice") byCode.set(e.notice.code, e.notice);
    for (const n of run?.summary?.notices ?? []) byCode.set(n.code, n);
    return [...byCode.values()];
  }, [events, run?.summary?.notices]);
  const needsModel = useMemo(
    () => [...new Set(notices.map((n) => n.needs_model).filter(Boolean))].sort(),
    [notices],
  );

  const currentUrl = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (e.type === "page") return e.url;
      if (e.type === "step" && e.label.startsWith("goto ") && run?.project?.base_url) {
        const path = e.label.slice(5).trim();
        return /^https?:/.test(path) ? path : `${run.project.base_url}${path.startsWith("/") ? "" : "/"}${path}`;
      }
      if (e.type === "issue" && e.issue.url) return e.issue.url;
    }
    return undefined;
  }, [events, run?.project?.base_url]);

  if (loadError && !run) {
    return (
      <div className="space-y-3">
        <Link to="/runs" className="kbd-link inline-flex items-center gap-1 text-sm"><ArrowLeft className="h-4 w-4" aria-hidden="true" /> All runs</Link>
        <ErrorBox message={loadError} onRetry={loadAll} />
      </div>
    );
  }
  if (!run) return <Loading label="Loading run…" />;

  const active = isActive(run.status);
  const total = Math.max(run.options?.scenarios?.length ?? 0, scenarios.length);
  const finished = scenarios.filter((s) => TERMINAL_SCENARIO.includes(s.status)).length;
  // The run's own measure (weighted by steps, never going down) when it is live; scenarios finished otherwise.
  const measured = liveProgress ?? run.progress ?? null;
  const progress = active ? (measured ? measured.percent / 100 : total ? finished / total : 0) : 1;
  const paused = run.status === "paused" ? run.paused ?? null : null;
  const started = run.started_at;
  const elapsedMs = started ? ((run.finished_at ?? (active ? now / 1000 : started)) - started) * 1000 : 0;
  // Testing time and waiting time (for a sign-in, a permission, the coding agent, a pause) are told apart: while the
  // run waits the testing figure stands still and the waiting one ticks.
  const waiting = active && WAITING.includes(run.status);
  let testingMs = elapsedMs;
  let waitedMs = 0;
  if (!active) {
    waitedMs = run.summary?.waited_ms ?? 0;
    testingMs = run.summary?.active_ms ?? elapsedMs;
  } else if (waiting && measured) {
    testingMs = measured.elapsed_s * 1000;
    waitedMs = Math.max(elapsedMs - testingMs, 0);
  } else {
    waitedMs = (measured?.waited_s ?? 0) * 1000;
    testingMs = Math.max(elapsedMs - waitedMs, 0);
  }
  const waitingReason = measured?.waiting_for || (run.status === "paused" ? "paused" : "");
  const waitingLabel = !waiting ? "Waiting" : waitingReason === "paused" ? "Paused" : `Waiting for ${waitingReason || "an answer"}`;
  const isLoad = run.options?.kind === "load";
  const isOpen = (s: ScenarioView) => toggled[s.key] ?? (s.status === "running" || s.status === "failed");

  return (
    <div className="space-y-4">
      <div>
        <Link
          to={run.project ? `/projects/${run.project.id}` : "/runs"}
          className="kbd-link inline-flex items-center gap-1 text-sm"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" /> {run.project ? <span dir="auto">{run.project.name}</span> : "All runs"}
        </Link>
      </div>

      <header className="card p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-xl font-semibold tracking-tight">
                Run of <span dir="auto">{run.project?.name ?? run.project_id}</span>
              </h1>
              <span data-testid="run-status" data-status={run.status}><StatusPill status={run.status} /></span>
            </div>
            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
              <span className="font-mono">{run.id}</span>
              <span>Started <Time ts={run.started_at ?? run.created_at} /></span>
              {started && waitedMs > 0 ? (
                <span data-testid="run-times">
                  Testing <span className="tabular-nums">{duration(testingMs)}</span>
                  {" · "}{waitingLabel} <span className="tabular-nums" data-testid="run-waited">{duration(waitedMs)}</span>
                </span>
              ) : (
                <span>Elapsed <span className="tabular-nums">{started ? duration(elapsedMs) : "–"}</span></span>
              )}
              {run.project?.base_url && <span dir="ltr">{run.project.base_url}</span>}
              {run.build?.label && <span dir="ltr" title="The build of the app this run tested">build {run.build.label}{run.build.same_as_previous ? " (same as the previous run)" : ""}</span>}
              {run.options?.auto_approve && <span>side effects pre-approved</span>}
              {run.options?.agent && <span>requested by an agent</span>}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {active ? (
              <>
                {run.status === "paused" ? (
                  <button type="button" className="btn-secondary" onClick={() => resume.run()} disabled={resume.pending}>
                    {resume.pending ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />} Resume
                  </button>
                ) : (
                  <button type="button" className="btn-secondary" onClick={() => pause.run()} disabled={pause.pending || run.status === "queued"}>
                    {pause.pending ? <Spinner /> : <Pause className="h-4 w-4" aria-hidden="true" />} Pause
                  </button>
                )}
                <button type="button" className="btn-secondary" onClick={() => cancel.run()} disabled={cancel.pending}>
                  {cancel.pending ? <Spinner /> : <Square className="h-4 w-4" aria-hidden="true" />} Cancel
                </button>
              </>
            ) : (
              <>
                {run.status === "interrupted" && (
                  <button type="button" className="btn-primary btn-sm" onClick={() => resume.run()} disabled={resume.pending}
                    title="Run only the scenarios that did not finish, in this run">
                    {resume.pending ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />} Resume
                  </button>
                )}
                <span className="text-xs text-muted">Report:</span>
                {(["html", "xml", "json"] as const).map((fmt) => (
                  <a key={fmt} className="btn-secondary btn-sm" href={api.reportUrl(run.id, fmt)} download={fmt !== "html" ? `leanqa-${run.id}.${fmt}` : undefined} target={fmt === "html" ? "_blank" : undefined} rel="noreferrer">
                    <Download className="h-3.5 w-3.5" aria-hidden="true" /> {fmt.toUpperCase()}
                  </a>
                ))}
                <button type="button" className="btn-ghost btn-sm" onClick={() => setConfirmDelete(true)} aria-label="Delete run">
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                </button>
              </>
            )}
          </div>
        </div>
        <div className="mt-3">
          <div
            className="h-2 overflow-hidden rounded-full bg-raised"
            role="progressbar"
            aria-label="Progress of the run"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress * 100)}
          >
            <div
              className={cx("h-full rounded-full transition-all", run.status === "failed" ? "bg-red-500" : run.status === "interrupted" || run.status === "incomplete" ? "bg-amber-500" : run.status === "passed" ? "bg-emerald-500" : paused ? "bg-amber-500" : "bg-sky-500")}
              style={{ width: `${Math.max(2, progress * 100)}%` }}
            />
          </div>
          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted" data-testid="run-progress">
            {active && measured ? (
              <>
                <span className="font-medium tabular-nums text-ink">{measured.percent}%</span>
                {measured.scenario_total > 0 && (
                  <span dir="auto">
                    Scenario {measured.scenario_index}/{measured.scenario_total}
                    {measured.scenario ? ` · ${measured.scenario}` : ""}
                  </span>
                )}
                {measured.step_total > 0 && <span>step {measured.step_index}/{measured.step_total}</span>}
                {measured.phase && measured.phase !== "scenarios" && <span>{measured.phase}</span>}
                {measured.eta_s !== null && !paused && <span>about {duration(measured.eta_s * 1000)} left</span>}
              </>
            ) : (
              <span>{finished} of {total} scenarios finished</span>
            )}
          </div>
          {paused && (
            <div className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300" role="status">
              <Pause className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                Paused by {PAUSED_BY[paused.by] ?? "a person"}{paused.reason ? `: ${paused.reason}` : ""}.
                {" "}It holds here until you resume or cancel it.
              </span>
            </div>
          )}
        </div>
        <ErrorBox message={cancel.error ?? pause.error ?? resume.error} />
      </header>

      {signins.length > 0 && (
        <div className="space-y-3" data-testid="signin-prompts">
          {signins.map((r) => (
            <SignInCard key={r.id} request={r} onDone={() => setSignins((list) => list.filter((x) => x.id !== r.id))} />
          ))}
        </div>
      )}
      {(permissions.length > 0 || run.status === "waiting_permission") && (
        <div className="space-y-3" data-testid="permission-prompts">
          {permissions.map((p) => (
            <PermissionCard key={p.id} permission={p} onDone={() => setPermissions((list) => list.filter((x) => x.id !== p.id))} />
          ))}
          {permissions.length === 0 && <p className="text-sm text-amber-700 dark:text-amber-400">Waiting for a permission decision… <Spinner className="inline h-3.5 w-3.5" /></p>}
        </div>
      )}
      {(questions.length > 0 || run.status === "waiting_agent") && (
        <div className="space-y-3">
          {questions.map((q) => (
            <QuestionCard key={q.id} question={q} onDone={() => setQuestions((list) => list.filter((x) => x.id !== q.id))} />
          ))}
          {questions.length === 0 && <p className="text-sm text-sky-700 dark:text-sky-400">The run is waiting for an answer from the requesting agent…</p>}
        </div>
      )}

      {run.error && (
        <div className="flex items-start gap-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300" role="alert">
          <FileWarning className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="whitespace-pre-wrap break-words" dir="auto">{run.error}</span>
        </div>
      )}

      {!active && <Summary run={run} />}
      <Notices notices={notices} needsModel={needsModel} />

      <div className="grid gap-4 lg:grid-cols-5">
        <div className={cx("space-y-4", isLoad ? "lg:col-span-5" : "lg:col-span-3")}>
          {run.options?.kind === "load"
            ? <LoadPanel run={run} active={active} />
            : <LiveScreen runId={run.id} active={active} url={currentUrl} />}
          <section className="card" aria-labelledby="scen-h">
            <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
              <h2 id="scen-h" className="text-sm font-semibold">Scenarios</h2>
              <span className="text-xs text-muted">{scenarios.length}</span>
            </div>
            <ol className="space-y-2 p-3">
              {scenarios.length === 0 && <li className="text-sm text-faint">No scenarios.</li>}
              {scenarios.map((s) => (
                <ScenarioCard key={s.key} scenario={s} runOver={!active} open={isOpen(s)} onToggle={() => setToggled((t) => ({ ...t, [s.key]: !isOpen(s) }))} />
              ))}
            </ol>
          </section>
        </div>
        <div className={cx("space-y-4", isLoad ? "lg:col-span-5 lg:grid lg:grid-cols-2 lg:gap-4 lg:space-y-0" : "lg:col-span-2")}>
          <section className="card" aria-labelledby="iss-h">
            <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
              <h2 id="iss-h" className="text-sm font-semibold">Issues <span className="font-normal text-muted">({shownIssues.length})</span></h2>
              {issues.length > 0 && <Link to={`/issues?run_id=${run.id}`} className="kbd-link text-xs">Open in Issues</Link>}
            </div>
            {issues.some((i) => issueOrigin(i) !== "own") && (
              <div className="flex flex-wrap gap-1 border-b border-line px-4 py-2" role="group" aria-label="Whose issues">
                {ORIGINS.map(([value, label]) => {
                  const count = value === "all" ? issues.length : issues.filter((i) => issueOrigin(i) === value).length;
                  return (
                    <button key={value} type="button" aria-pressed={originFilter === value}
                      className={cx("btn-sm", originFilter === value ? "btn-secondary" : "btn-ghost")}
                      onClick={() => setOriginFilter(value)}>
                      {label} <span className="tabular-nums text-muted">{count}</span>
                    </button>
                  );
                })}
              </div>
            )}
            {shownIssues.length === 0 ? (
              <p className="p-4 text-sm text-faint">{active ? "None so far. Issues appear here the moment they are found." : issues.length ? "None of the project's own: the rest are under the other tabs." : "No issues were found in this run."}</p>
            ) : (
              <ul className="max-h-[32rem] divide-y divide-line overflow-y-auto" aria-live="polite" data-testid="run-issues">
                {shownIssues.map((i) => <IssueRow key={i.id} issue={i} onOpen={setSelectedIssue} isNew={active && newIssueIds.has(i.id)} />)}
              </ul>
            )}
          </section>
          <section className="card" aria-labelledby="log-h">
            <div className="border-b border-line px-4 py-2.5">
              <h2 id="log-h" className="text-sm font-semibold">Activity</h2>
            </div>
            <div className="p-3"><ActivityLog events={events} /></div>
          </section>
        </div>
      </div>

      <IssueDrawer
        issue={selectedIssue}
        onClose={() => setSelectedIssue(null)}
        onChange={(issue) => {
          setIssues((list) => list.map((i) => (i.id === issue.id ? issue : i)));
          setSelectedIssue(issue);
        }}
        projectName={run.project?.name}
      />
      <ConfirmDialog
        open={confirmDelete}
        title="Delete this run?"
        message="Its results, issues and screenshots will be removed."
        onClose={() => setConfirmDelete(false)}
        onConfirm={() => del.run()}
        pending={del.pending}
        error={del.error}
      />
    </div>
  );
}
