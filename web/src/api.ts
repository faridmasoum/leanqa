// Typed client for the LeanQA HTTP API (see docs/api.md).

export type Severity = "critical" | "high" | "medium" | "low" | "info";
export type IssueKind =
  | "console" | "network" | "a11y" | "layout" | "image" | "link" | "form" | "security" | "seo" | "perf"
  | "i18n" | "visual" | "assertion" | "locator" | "coverage" | "overlay" | "interaction" | "api" | "load"
  | "environment" | "state";
export type IssueStatus = "open" | "ignored" | "fixed";
export type RunStatus =
  | "queued" | "starting" | "running" | "waiting_permission" | "waiting_agent" | "waiting_signin" | "paused"
  | "passed" | "failed" | "incomplete" | "cancelled" | "interrupted";
export type StepStatus = "running" | "passed" | "healed" | "failed" | "skipped" | "not_reached";
export type ScenarioSource = "project-test" | "smart" | "ai" | "agent" | "manual";

export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "info"];
export const ISSUE_KINDS: IssueKind[] = [
  "console", "network", "a11y", "layout", "image", "link", "form", "security", "seo", "perf", "i18n", "visual",
  "assertion", "locator", "coverage", "overlay", "interaction", "api", "load", "environment", "state",
];
export const ACTIVE_STATUSES: RunStatus[] = [
  "queued", "starting", "running", "waiting_permission", "waiting_agent", "waiting_signin", "paused",
];
export const isActive = (status: string): boolean => (ACTIVE_STATUSES as string[]).includes(status);

export interface ProjectSettings {
  audits?: string[];
  auto_audit?: boolean;
  locale?: string;
  timezone?: string;
  setup_steps?: string;
  signin_steps?: string;
  /** Sign-in details used when LeanQA signs in by itself. The password is write-only: the API never returns it. */
  signin?: { identifier?: string; password?: string; otp?: string; password_set?: boolean };
  auto_signin?: boolean;
  /** Time between pages and form submissions: fast 0s, normal 0.5s, gentle 2s. */
  pace?: "fast" | "normal" | "gentle";
  close_dialogs?: boolean;
  allow_destructive?: boolean;
  /** Click buttons, tabs, menus and dialogs while exploring (default on). */
  explore_clicks?: boolean;
  /** Most clicks per run while exploring (default 200). */
  max_clicks?: number;
  /** Test data for forms: a word of a field's name or label -> the value to type. */
  form_values?: Record<string, string>;
  check_external_links?: boolean;
  visual_threshold?: number;
  keep_app_running?: boolean;
  start_timeout_s?: number;
  base_url_source?: "auto" | "user" | "ai";
  /** Overrides of the global settings for this project only (unset: the global value). */
  ai_mode?: AiMode;
  ai_budget_usd?: number;
  agent_max_questions?: number;
  headless?: boolean;
  show_bar?: boolean;
  /** Keep the visible test window watch-only during a run (pausing gives it back). */
  lock_input?: boolean;
  step_timeout_ms?: number;
  nav_timeout_ms?: number;
  /** Move the real mouse and scroll with the wheel like a person (off: instant clicks). */
  real_input?: boolean;
  /** Open pages by clicking their link like a person (off: open every page by its address). */
  click_links?: boolean;
  /** Check the app's own API calls (errors, leaked internals or secrets, answers without sign-in). */
  check_api?: boolean;
}

export interface StartCandidate {
  command: string; port?: number; base_url: string; source: string;
  kind?: "command" | "compose" | "url"; confidence?: "high" | "medium" | "low"; evidence?: string[];
}
export interface Runtime {
  confidence: "high" | "medium" | "low" | "none";
  evidence: string[];
  asset_servers: { port: number; source: string }[];
  compose: { files: string[]; services: { name: string; role: string; ports: string[] }[] } | null;
  ai?: { base_url: string; start_command: string; reason: string; suggested_command?: string };
}
export interface Route { path: string; method: string; file: string; framework: string }
export interface SitemapEntry { url: string; title?: string; status?: number; forms?: number; depth?: number }

export interface Analysis {
  languages?: Record<string, number>;
  frameworks?: string[];
  test_frameworks?: string[];
  start?: StartCandidate[];
  runtime?: Runtime;
  files?: number;
  routes?: Route[];
  tests?: { e2e_files: string[]; other_files: number; names: string[]; scenarios: unknown[] };
  outline?: { available: boolean; files: number; symbols: { name: string; kind: string; file: string }[] };
  sitemap?: SitemapEntry[];
}

export interface SlimAnalysis {
  languages: Record<string, number>;
  frameworks: string[];
  test_frameworks: string[];
  routes: number;
  pages: number;
}

/** Something LeanQA was not sure about or had to give up on, said plainly. */
export interface Notice {
  code: string;
  title: string;
  detail: string;
  needs_model: "" | "text" | "vision";
  url: string;
  pages: string[];
  screenshot: string;
  count: number;
  scenario: string;
}

export interface RunSummary {
  status?: string;
  notices?: Notice[];
  needs_model?: string[];
  scenarios?: { total: number; passed: number; failed: number };
  issues?: { total: number; by_severity: Partial<Record<Severity, number>>; by_kind: Record<string, number> };
  pages?: number;
  /** What clicking through pages did. */
  actions?: { clicked?: number; dialogs?: number; forms?: number; skipped?: number; inert?: number };
  /** Wall time of the run; `active_ms` is the part spent testing, `waited_ms` the part spent waiting for an answer. */
  duration_ms?: number;
  active_ms?: number;
  waited_ms?: number;
  ai?: { calls: number; cached: number; cost_usd: number; tokens_in: number; tokens_out: number };
}

interface ProjectBase {
  id: string;
  name: string;
  path: string;
  base_url: string;
  start_command: string;
  settings: ProjectSettings;
  created_at: number;
}

export interface Project extends ProjectBase {
  analysis: Analysis;
  reachable?: boolean;
  reachable_note?: string;
}

export interface ProjectListItem extends ProjectBase {
  analysis: SlimAnalysis;
  last_run: { id: string; status: RunStatus; summary: RunSummary; created_at: number } | null;
  scenario_count: number;
}

export interface Scenario {
  id: string;
  project_id: string;
  name: string;
  source: ScenarioSource | string;
  enabled: boolean;
  yaml: string;
  origin: string;
  created_at: number;
}

export interface RunOptions {
  scenarios?: string[];
  ai_mode?: string | null;
  headless?: boolean | null;
  auto_approve?: boolean;
  agent?: boolean;
  goal?: string;
  /** "load" for a load or stress test. */
  kind?: string;
  load?: { kind?: string; users?: number; duration_s?: number; thresholds?: Partial<LoadThresholds> | null };
}

export interface Run {
  id: string;
  project_id: string;
  status: RunStatus;
  options: RunOptions;
  summary: RunSummary;
  error: string;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  project_name?: string;
  build?: { label?: string; same_as_previous?: boolean };
}

export interface Step {
  index: number;
  label: string;
  status: StepStatus;
  duration_ms: number;
  error: string;
  note: string;
  screenshot?: string;
}

export interface Result {
  id: string;
  run_id: string;
  scenario_id: string;
  name: string;
  source: string;
  status: string;
  duration_ms: number;
  steps: Step[];
  error: string;
}

export interface IssueDetails {
  viewport?: string;
  occurrences?: number;
  baseline?: string;
  current?: string;
  diff?: string;
  ratio?: number;
  [key: string]: unknown;
}

export interface Issue {
  id: string;
  run_id: string;
  project_id: string;
  scenario: string;
  severity: Severity;
  kind: IssueKind | string;
  title: string;
  description: string;
  url: string;
  screenshot: string;
  details: IssueDetails;
  fingerprint: string;
  status: IssueStatus;
  created_at: number;
  /** own: the project under test; third_party: other plugins, the theme, trackers; site: the site as a whole. */
  origin?: IssueOrigin;
  third_party?: boolean;
}

export type IssueOrigin = "own" | "third_party" | "site";

export function issueOrigin(issue: Issue): IssueOrigin {
  const value = issue.origin ?? (issue.details?.origin as IssueOrigin | undefined);
  return value === "third_party" || value === "site" ? value : "own";
}

export interface Permission {
  id: string;
  project_id: string;
  run_id: string;
  kind: "run_command" | "submit_forms" | string;
  detail: string;
  status: "pending" | "allowed" | "denied";
  remember: boolean;
  created_at: number;
  project_name?: string;
  /** The run was started by a coding agent: the request goes to it, the panel does not interrupt the person. */
  agent?: boolean;
}

export interface Question {
  id: string;
  run_id: string;
  project_id: string;
  purpose: string;
  question: string;
  status: "pending" | "answered" | "declined" | "expired";
  answer: string;
  created_at: number;
}

export interface SignInField {
  kind: "identifier" | "password" | "otp" | "extra";
  label: string;
  secret: boolean;
}

export interface SignInRequest {
  id: string;
  run_id: string;
  project_id: string;
  project_name: string;
  url: string;
  fields: SignInField[];
  note: string;
  created_at: number;
  /** The run was started by a coding agent: the request goes to it, the panel does not interrupt the person. */
  agent?: boolean;
}

/** How far a run is (engine.progress): never goes down; eta_s is null while unknown. */
export interface RunProgress {
  percent: number;
  phase: string;
  scenario: string;
  scenario_index: number;
  scenario_total: number;
  step_index: number;
  step_total: number;
  /** Testing time: what the run spent waiting for an answer (or paused) is not in it. */
  elapsed_s: number;
  eta_s: number | null;
  /** Seconds spent waiting so far (a wait in progress included), and what it waits for now ("" when it does not). */
  waited_s?: number;
  waiting_for?: string;
}

// --- load tests ---------------------------------------------------------------------------------

export interface LoadThresholds { p95_ms: number | null; error_rate: number; abort_error_rate: number }

/** Totals over a span of seconds. */
export interface LoadWindow {
  seconds: number; requests: number; rps: number; failed: number; limited: number; error_rate: number;
  p50_ms: number | null; p95_ms: number | null; p99_ms: number | null; max_ms: number | null; users: number;
  statuses: Record<string, number>; errors: Record<string, number>;
}

/** One second (or a group of seconds in a long test) of the timeline. */
export interface LoadPoint { t: number; users: number; rps: number; p95_ms: number | null; error_rate: number; limited: number }

export interface LoadBreak { stage: number; users: number; why: string; at_s: number; rps: number; p95_ms: number | null; error_rate: number }
export interface LoadChange { at: number; users?: number | string; rps?: number | string; extend_s?: number; next_stage?: boolean }

export interface LoadLive {
  kind: string; stage: number; stages: number; stage_users: number; users: number; wanted: number;
  elapsed_s: number; planned_s: number; paused: boolean; manual_users: number | null; rps_cap: number | null;
  last_10s: LoadWindow; total?: LoadWindow; broke: LoadBreak | null; point?: LoadPoint;
}

export interface LoadResult {
  kind: string;
  plan: { users: number; duration_s: number }[];
  targets: string[];
  stages: (LoadWindow & { index: number; users: number; start_s: number; end_s: number | null })[];
  total: LoadWindow;
  timeline: LoadPoint[];
  broke: LoadBreak | null;
  rate_limited: { at_s: number; users: number; rps_before: number; headers: Record<string, string> } | null;
  aborted: string;
  changes: LoadChange[];
  burst?: { target: string; rounds: { round: number; sent: number; accepted: number; statuses: Record<string, number> }[] };
}

export interface LoadStats {
  status: RunStatus;
  live?: LoadLive | null;
  timeline?: LoadPoint[];
  plan?: { users: number; duration_s: number }[];
  changes?: LoadChange[];
  result?: LoadResult | null;
}

/** The kinds of load test, in the order the server lists them. */
export type LoadKind = "smoke" | "load" | "stress" | "spike" | "soak" | "burst";

/** Body of POST /api/projects/{id}/load. Empty users or duration_s: the kind's default. */
export interface LoadStartBody {
  kind: LoadKind;
  users?: number;
  duration_s?: number;
  paths?: string[];
  /** The person agreed to load a host that is not local, or to writes. */
  user_confirmed: boolean;
}

export interface LoadKindInfo { kind: LoadKind; help: string; users: number; duration_s: number }

/** GET /api/load/defaults: duration_s is 0 for a burst (it has rounds, not a duration). */
export interface LoadDefaults { kinds: LoadKindInfo[]; max_users: number; max_duration_s: number }

export interface LoadAdjust { users?: number; rps?: number; extend_s?: number; next_stage?: boolean }

/** Who paused a run: "user:bar" (the bar in the page), "user:panel", "user:window_closed", "agent". */
export interface RunPause {
  by: string;
  reason: string;
  at: number;
  progress?: RunProgress;
  scenario?: string;
}

export interface RunDetail extends Run {
  progress?: RunProgress;
  paused?: RunPause | null;
  results: Result[];
  issues: Issue[];
  questions: Question[];
  permissions: Permission[];
  signin_requests: SignInRequest[];
  project: { id: string; name: string; base_url: string } | null;
}

export type ModelKind = "text" | "vision" | "both";

export interface Model {
  id: string;
  name: string;
  kind: ModelKind;
  base_url: string;
  api_key: string;
  model: string;
  price_in: number;
  price_out: number;
  enabled: boolean;
  source: "env" | "panel";
}

export interface ModelInput {
  name: string;
  kind: ModelKind;
  base_url: string;
  api_key: string;
  model: string;
  price_in: number;
  price_out: number;
  enabled: boolean;
}

export type AiMode = "off" | "minimal" | "full";

export interface Settings {
  ai_mode: AiMode;
  ai_budget_usd: number;
  headless: boolean;
  extension: boolean;
  show_bar: boolean;
  lock_input: boolean;
  max_parallel: number;
  agent_help: boolean;
  step_timeout_ms: number;
  trace: boolean;
  record_video: boolean;
  real_input: boolean;
  click_links: boolean;
  [key: string]: unknown;
}

export type EditableSettings = Pick<
  Settings,
  "ai_mode" | "ai_budget_usd" | "headless" | "extension" | "show_bar" | "lock_input" | "max_parallel" | "agent_help" | "step_timeout_ms" | "trace" | "record_video" | "real_input" | "click_links"
>;

export interface Meta {
  version: string;
  panel_url: string;
  mcp_url: string;
  actions: string[];
  audits: string[];
  viewports: Record<string, { width: number; height: number }>;
  dsl_reference: string;
  agent_guide: string;
  text_ai: boolean;
  vision_ai: boolean;
  ai_mode?: AiMode;
  in_docker: boolean;
}

export interface FsListing {
  path: string;
  parent: string | null;
  folders: { name: string; path: string }[];
  looks_like_project: boolean;
}

export interface Analytics {
  runs: { total: number; passed: number; failed: number; pass_rate: number | null };
  trend: {
    run_id: string;
    at: number;
    status: RunStatus;
    issues: number;
    by_severity: Partial<Record<Severity, number>>;
    duration_ms: number;
    ai_cost_usd: number;
  }[];
  open_issues: {
    total: number;
    by_severity: Partial<Record<Severity, number>>;
    by_kind: Record<string, number>;
    worst_pages: [string, number][];
  };
  flaky: { name: string; runs: number; failed: number }[];
  ai: {
    by_model: {
      tier: "text" | "vision" | "agent" | string;
      model: string;
      calls: number;
      cached: number | null;
      cost: number | null;
      tokens_in: number | null;
      tokens_out: number | null;
    }[];
    total_cost_usd: number;
    calls: number;
    cached: number;
  };
}

export type ValidateResult = { ok: true; name: string; steps: string[] } | { ok: false; error: string };

// --- live events -------------------------------------------------------------------------------

interface EventBase { run_id: string; ts: number }

export type LiveEvent = EventBase & (
  | { type: "run.status"; project_id: string; status: RunStatus; summary?: RunSummary; error?: string }
  | { type: "log"; level: "info" | "warning" | "error"; message: string }
  | { type: "scenario.start"; name: string; index: number; total: number; source: string; steps: string[] }
  | {
      type: "step"; scenario: string; index: number; total: number; label: string; status: StepStatus;
      duration_ms: number; error: string; note: string; screenshot?: string;
    }
  | { type: "scenario.end"; name: string; status: string; index: number; total: number; duration_ms: number; error: string; trace: string }
  | { type: "issue"; issue: Issue }
  | { type: "page"; url: string; index: number; queued: number }
  | { type: "screen"; action: string }
  | { type: "artifact"; kind: string; path: string; name: string }
  | { type: "permission.request"; project_id: string; permission: Permission }
  | { type: "permission.answered"; permission_id: string; allowed: boolean }
  | { type: "question"; project_id: string; question: Question }
  | { type: "question.answered"; question_id: string; status: "answered" | "declined" | "expired" }
  | { type: "signin.request"; project_id: string; request: SignInRequest }
  | { type: "notice"; notice: Notice }
  | { type: "signin.answered"; request_id: string }
  | ({ type: "run.progress" } & RunProgress)
  | { type: "run.paused"; project_id: string; pause: RunPause }
  | { type: "run.resumed"; project_id: string }
  | { type: "load"; live: LoadLive }
);

// --- transport ---------------------------------------------------------------------------------

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function detailMessage(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : String(d)))
        .join("; ");
    }
  }
  return fallback;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Cannot reach the LeanQA server. Is it still running?");
  }
  const type = response.headers.get("content-type") || "";
  const data: unknown = type.includes("application/json") ? await response.json().catch(() => null) : await response.text();
  if (!response.ok) {
    throw new ApiError(response.status, detailMessage(data, `${response.status} ${response.statusText}`));
  }
  return data as T;
}

const q = (params: Record<string, string | number | undefined | null>): string => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
};

const enc = encodeURIComponent;

export const api = {
  health: () => request<{ ok: boolean; version: string }>("GET", "/api/health"),
  meta: () => request<Meta>("GET", "/api/meta"),

  settings: () => request<Settings>("GET", "/api/settings"),
  saveSettings: (values: Partial<EditableSettings>) => request<Settings>("PUT", "/api/settings", values),

  models: () => request<Model[]>("GET", "/api/models"),
  addModel: (body: ModelInput) => request<Model>("POST", "/api/models", body),
  updateModel: (id: string, body: Partial<ModelInput>) => request<Model[]>("PATCH", `/api/models/${enc(id)}`, body),
  deleteModel: (id: string) => request<{ ok: boolean }>("DELETE", `/api/models/${enc(id)}`),
  testModel: (id: string) =>
    request<{ ok: boolean; reply?: string; error?: string }>("POST", `/api/models/${enc(id)}/test`),

  fs: (path?: string) => request<FsListing>("GET", `/api/fs${q({ path })}`),

  projects: () => request<ProjectListItem[]>("GET", "/api/projects"),
  project: (id: string) => request<Project>("GET", `/api/projects/${enc(id)}`),
  createProject: (body: { path?: string; base_url?: string; name?: string; start_command?: string; settings?: ProjectSettings }) =>
    request<Project>("POST", "/api/projects", body),
  updateProject: (id: string, body: { name?: string; base_url?: string; start_command?: string; settings?: ProjectSettings }) =>
    request<Project>("PATCH", `/api/projects/${enc(id)}`, body),
  deleteProject: (id: string) => request<{ ok: boolean }>("DELETE", `/api/projects/${enc(id)}`),
  analyze: (id: string) => request<Project>("POST", `/api/projects/${enc(id)}/analyze`),
  resolve: (id: string) =>
    request<{ project: Project; answer: { base_url: string; reason: string } }>("POST", `/api/projects/${enc(id)}/resolve`),

  scenarios: (projectId: string) => request<Scenario[]>("GET", `/api/projects/${enc(projectId)}/scenarios`),
  addScenario: (projectId: string, yaml: string, enabled?: boolean) =>
    request<Scenario>("POST", `/api/projects/${enc(projectId)}/scenarios`, { yaml, enabled }),
  suggestScenarios: (projectId: string, goal: string) =>
    request<Scenario[]>("POST", `/api/projects/${enc(projectId)}/scenarios/suggest`, { goal }),
  validateScenario: (yaml: string) => request<ValidateResult>("POST", "/api/scenarios/validate", { yaml }),
  updateScenario: (id: string, body: { yaml?: string; enabled?: boolean }) =>
    request<Scenario>("PATCH", `/api/scenarios/${enc(id)}`, body),
  deleteScenario: (id: string) => request<{ ok: boolean }>("DELETE", `/api/scenarios/${enc(id)}`),

  startRun: (projectId: string, body: { scenario_ids?: string[]; ai_mode?: AiMode; headless?: boolean; auto_approve?: boolean } = {}) =>
    request<Run>("POST", `/api/projects/${enc(projectId)}/runs`, body),
  startLoadTest: (projectId: string, body: LoadStartBody) =>
    request<Run>("POST", `/api/projects/${enc(projectId)}/load`, body),
  loadDefaults: () => request<LoadDefaults>("GET", "/api/load/defaults"),
  runs: (params: { project_id?: string; limit?: number } = {}) => request<Run[]>("GET", `/api/runs${q(params)}`),
  run: (id: string) => request<RunDetail>("GET", `/api/runs/${enc(id)}`),
  runEvents: (id: string) => request<LiveEvent[]>("GET", `/api/runs/${enc(id)}/events`),
  cancelRun: (id: string) => request<{ ok: boolean }>("POST", `/api/runs/${enc(id)}/cancel`, { by: "panel" }),
  pauseRun: (id: string) => request<{ ok: boolean }>("POST", `/api/runs/${enc(id)}/pause`, { by: "panel" }),
  resumeRun: (id: string) => request<{ ok: boolean }>("POST", `/api/runs/${enc(id)}/resume`, { by: "panel" }),
  loadStats: (id: string) => request<LoadStats>("GET", `/api/runs/${enc(id)}/load`),
  adjustLoad: (id: string, change: LoadAdjust) =>
    request<{ ok: boolean; change: LoadChange }>("POST", `/api/runs/${enc(id)}/load`, { ...change, by: "panel" }),
  deleteRun: (id: string) => request<{ ok: boolean }>("DELETE", `/api/runs/${enc(id)}`),
  reportUrl: (id: string, fmt: "html" | "xml" | "json") => `/api/runs/${enc(id)}/report.${fmt}`,

  issues: (params: { project_id?: string; run_id?: string; severity?: string; kind?: string; status?: string } = {}) =>
    request<Issue[]>("GET", `/api/issues${q(params)}`),
  updateIssue: (id: string, status: IssueStatus) => request<Issue>("PATCH", `/api/issues/${enc(id)}`, { status }),
  acceptBaseline: (id: string) => request<{ ok: boolean }>("POST", `/api/issues/${enc(id)}/accept-baseline`),

  permissions: (status: "pending" | "allowed" | "denied" = "pending") =>
    request<Permission[]>("GET", `/api/permissions${q({ status })}`),
  decide: (id: string, allow: boolean, remember = false) =>
    request<Permission>("POST", `/api/permissions/${enc(id)}`, { allow, remember }),
  forgetPermission: (id: string) => request<{ ok: boolean }>("DELETE", `/api/permissions/${enc(id)}`),

  questions: (status: "pending" | "answered" | "expired" = "pending") =>
    request<Question[]>("GET", `/api/questions${q({ status })}`),
  answer: (id: string, answer: string) => request<Question>("POST", `/api/questions/${enc(id)}`, { answer }),
  signinRequests: () => request<SignInRequest[]>("GET", "/api/signin-requests"),
  answerSignin: (id: string, values: Record<string, string> | null, remember = false) =>
    request<{ ok: boolean; skipped: boolean }>("POST", `/api/signin-requests/${enc(id)}`, { values, remember }),

  analytics: (projectId?: string) => request<Analytics>("GET", `/api/analytics${q({ project_id: projectId })}`),
};

export const artifactUrl = (path: string): string =>
  `/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`;

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}
