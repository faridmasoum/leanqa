import { type ReactNode, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, Check, Gauge, Pencil, Play, RefreshCw, Sparkles, X } from "lucide-react";
import { api, type Project, type ProjectSettings } from "../api";
import { IssuesBrowser } from "../components/Issues";
import LoadTestDialog from "../components/LoadTestDialog";
import RunsTable from "../components/RunsTable";
import ScenariosTab, { ValidationView, useYamlValidation } from "../components/Scenarios";
import {
  ConfirmDialog, Empty, ErrorBox, Loading, Section, Spinner, Tabs, Toggle, cx,
} from "../components/ui";
import { useApp } from "../context";
import { useAction, useAsync, useDocumentTitle } from "../lib/hooks";
import { useLiveRuns } from "./Runs";

type Tab = "overview" | "scenarios" | "runs" | "issues" | "settings";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "scenarios", label: "Scenarios" },
  { id: "runs", label: "Runs" },
  { id: "issues", label: "Issues" },
  { id: "settings", label: "Settings" },
];

function EditableValue({
  label, value, onSave, placeholder, mono, help, inputType = "text",
}: { label: string; value: string; onSave: (v: string) => Promise<unknown>; placeholder?: string; mono?: boolean; help?: ReactNode; inputType?: string }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const save = useAction(async () => {
    await onSave(draft.trim());
    setEditing(false);
  });
  const id = `edit-${label.replace(/\W+/g, "-").toLowerCase()}`;
  useEffect(() => setDraft(value), [value]);
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      {editing ? (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save.run();
          }}
        >
          <input
            id={id}
            className={cx("input", mono && "font-mono text-xs")}
            type={inputType}
            value={draft}
            placeholder={placeholder}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setEditing(false);
                setDraft(value);
              }
            }}
            dir="auto"
            autoFocus
          />
          <button type="submit" className="btn-primary px-2" aria-label={`Save ${label}`} disabled={save.pending}>
            {save.pending ? <Spinner /> : <Check className="h-4 w-4" aria-hidden="true" />}
          </button>
          <button type="button" className="btn-secondary px-2" aria-label="Cancel" onClick={() => { setEditing(false); setDraft(value); }}>
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </form>
      ) : (
        <div className="flex items-center gap-2">
          <span id={id} className={cx("min-w-0 flex-1 truncate", mono && "font-mono text-xs", !value && "italic text-faint")} dir="auto">
            {value || placeholder || "Not set"}
          </span>
          <button type="button" className="btn-ghost btn-sm" onClick={() => setEditing(true)} aria-label={`Edit ${label}`}>
            <Pencil className="h-3.5 w-3.5" aria-hidden="true" /> Edit
          </button>
        </div>
      )}
      {help && <p className="help">{help}</p>}
      <ErrorBox message={save.error} />
    </div>
  );
}

function Overview({ project, onChange }: { project: Project; onChange: (p: Project) => void }) {
  const { meta } = useApp();
  const runs = useAsync(() => api.runs({ project_id: project.id, limit: 5 }), [project.id]);
  useLiveRuns(runs, project.id);
  const analyse = useAction(async () => {
    await api.analyze(project.id);
    onChange(await api.project(project.id));
  });
  const askAi = useAction(async () => {
    await api.resolve(project.id);
    onChange(await api.project(project.id));
  });
  const a = project.analysis || {};
  const runtime = a.runtime;
  const source = project.settings?.base_url_source ?? "auto";
  const languages = Object.entries(a.languages || {}).sort((x, y) => y[1] - x[1]);
  const save = async (values: { base_url?: string; start_command?: string; name?: string }) => {
    const updated = await api.updateProject(project.id, values);
    const fresh = await api.project(updated.id).catch(() => updated);
    onChange(fresh);
  };
  const imported = a.tests?.scenarios?.length ?? 0;

  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <Section
          title="Application"
          actions={
            project.path ? (
              <div className="flex gap-2">
                <button type="button" className="btn-secondary btn-sm" onClick={() => askAi.run()} disabled={askAi.pending || meta?.text_ai === false}
                  title={meta?.text_ai === false ? "Add an AI model in Settings → Models to use this" : "Ask the configured AI model where this app runs"}>
                  {askAi.pending ? <Spinner className="h-3.5 w-3.5" /> : <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />} Ask AI
                </button>
                <button type="button" className="btn-secondary btn-sm" onClick={() => analyse.run()} disabled={analyse.pending}>
                  {analyse.pending ? <Spinner className="h-3.5 w-3.5" /> : <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />} Re-analyse
                </button>
              </div>
            ) : undefined
          }
        >
          <div className="space-y-4">
            <EditableValue label="Name" value={project.name} onSave={(v) => save({ name: v })} />
            <EditableValue
              label="Base URL"
              value={project.base_url}
              inputType="url"
              placeholder="http://localhost:3000"
              mono
              onSave={(v) => save({ base_url: v })}
              help={
                project.base_url ? (
                  <span className={cx("inline-flex items-center gap-1.5", project.reachable ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400")} data-testid="reachable">
                    <span className={cx("h-2 w-2 rounded-full", project.reachable ? "bg-emerald-500" : "bg-amber-500")} aria-hidden="true" />
                    {project.reachable ? "This app answers right now" : project.reachable_note ? project.reachable_note : project.start_command && project.path ? "Not answering; LeanQA will ask to start it with the start command" : "Not answering right now"}
                  </span>
                ) : "Required before tests can run."
              }
            />
            <EditableValue
              label="Start command"
              value={project.start_command}
              mono
              placeholder="e.g. npm run dev"
              onSave={(v) => save({ start_command: v })}
              help={project.path ? "Used to start the app when nothing answers at the base URL. LeanQA asks before running it." : "Only used for projects with a folder."}
            />
            {project.path && (runtime || source !== "auto") && (
              <div data-testid="detected">
                <div className="label">How this URL was chosen</div>
                <p className="text-xs text-muted" dir="auto">
                  {source === "user" ? "You set it; re-analysing keeps it." : source === "ai" ? `AI: ${runtime?.ai?.reason || "suggested by the model"}` : (
                    <>
                      <span className="font-medium">{runtime?.confidence ?? "unknown"} confidence</span>
                      {runtime?.evidence?.length ? ` · ${runtime.evidence.join("; ")}` : ""}
                    </>
                  )}
                </p>
                {(runtime?.asset_servers?.length ?? 0) > 0 && (
                  <p className="mt-1 text-xs text-faint">
                    Not the app: {runtime!.asset_servers.map((s) => `port ${s.port} (${s.source})`).join(", ")}
                  </p>
                )}
              </div>
            )}
            <ErrorBox message={askAi.error} />
            {project.path && (
              <div>
                <div className="label">Folder</div>
                <div className="break-all font-mono text-xs" dir="auto">{project.path}</div>
              </div>
            )}
            <ErrorBox message={analyse.error} />
          </div>
        </Section>

        <Section title="Stack">
          {!project.path ? (
            <p className="text-sm text-muted">This project has no source folder, so LeanQA tests it from the outside only.</p>
          ) : (
            <dl className="space-y-3 text-sm">
              <div>
                <dt className="label">Frameworks</dt>
                <dd className="flex flex-wrap gap-1">
                  {(a.frameworks || []).length === 0 && <span className="text-faint">None recognised</span>}
                  {(a.frameworks || []).map((f) => <span key={f} className="rounded bg-raised px-1.5 py-0.5 text-xs">{f}</span>)}
                </dd>
              </div>
              <div>
                <dt className="label">Languages (files)</dt>
                <dd className="flex flex-wrap gap-1">
                  {languages.length === 0 && <span className="text-faint">None</span>}
                  {languages.map(([l, n]) => <span key={l} className="rounded bg-raised px-1.5 py-0.5 text-xs">{l} <span className="text-faint">{n}</span></span>)}
                </dd>
              </div>
              <div>
                <dt className="label">Test frameworks</dt>
                <dd>{(a.test_frameworks || []).join(", ") || <span className="text-faint">None found</span>}</dd>
              </div>
              {(a.start || []).length > 0 && (
                <div>
                  <dt className="label">Start commands found</dt>
                  <dd>
                    <ul className="space-y-1">
                      {(a.start || []).map((s, i) => (
                        <li key={i} className="text-xs"><code className="rounded bg-raised px-1 py-0.5">{s.command}</code> <span className="text-faint">→ {s.base_url} · {s.source}{s.confidence ? ` · ${s.confidence}` : ""}</span></li>
                      ))}
                    </ul>
                  </dd>
                </div>
              )}
              <div>
                <dt className="label">Files analysed</dt>
                <dd className="tabular-nums">{a.files ?? 0}</dd>
              </div>
            </dl>
          )}
        </Section>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Section title={`Routes found in code (${a.routes?.length ?? 0})`}>
          {(a.routes || []).length === 0 ? (
            <p className="text-sm text-faint">{project.path ? "No routes were recognised. LeanQA will discover pages by crawling." : "No folder to read routes from."}</p>
          ) : (
            <div className="max-h-80 overflow-auto">
              <table className="table-base">
                <thead><tr><th scope="col">Method</th><th scope="col">Path</th><th scope="col">File</th></tr></thead>
                <tbody>
                  {(a.routes || []).map((r, i) => (
                    <tr key={i}>
                      <td className="font-mono text-xs">{r.method}</td>
                      <td className="font-mono text-xs" dir="ltr">{r.path}</td>
                      <td className="truncate text-xs text-muted" title={r.file}>{r.file}{r.framework ? ` · ${r.framework}` : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
        <Section title="Tests found">
          {!a.tests ? (
            <p className="text-sm text-faint">No tests were looked for (no folder).</p>
          ) : (
            <div className="space-y-2 text-sm">
              <p>
                <strong className="tabular-nums">{imported}</strong> test{imported === 1 ? "" : "s"} imported as scenarios from{" "}
                <strong className="tabular-nums">{a.tests.e2e_files.length}</strong> end-to-end file{a.tests.e2e_files.length === 1 ? "" : "s"}.
                {a.tests.other_files > 0 && <> {a.tests.other_files} other test files (unit tests) were not imported.</>}
              </p>
              {a.tests.e2e_files.length > 0 && (
                <ul className="space-y-0.5 font-mono text-xs text-muted">
                  {a.tests.e2e_files.map((f) => <li key={f} dir="auto">{f}</li>)}
                </ul>
              )}
              {a.tests.names.length > 0 && (
                <details>
                  <summary className="cursor-pointer text-xs text-muted">Test names ({a.tests.names.length})</summary>
                  <ul className="mt-1 list-disc pl-5 text-xs">{a.tests.names.map((n, i) => <li key={i} dir="auto">{n}</li>)}</ul>
                </details>
              )}
            </div>
          )}
        </Section>
      </div>

      {(a.sitemap || []).length > 0 && (
        <Section title={`Pages discovered while testing (${a.sitemap?.length})`}>
          <ul className="grid gap-1 text-xs sm:grid-cols-2">
            {(a.sitemap || []).slice(0, 40).map((p) => (
              <li key={p.url} className="truncate">
                <span className="font-mono" dir="ltr">{p.url}</span>
                {p.title && <span className="text-faint" dir="auto"> · {p.title}</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}

      <Section title="Recent runs" actions={<Link to={`/projects/${project.id}/runs`} className="kbd-link text-xs">All runs</Link>}>
        <ErrorBox message={runs.error} onRetry={runs.reload} />
        {runs.loading && !runs.data && <Loading />}
        {runs.data && runs.data.length === 0 && <p className="text-sm text-faint">No runs yet.</p>}
        {runs.data && runs.data.length > 0 && <div className="-m-4"><RunsTable runs={runs.data} showProject={false} /></div>}
      </Section>
    </div>
  );
}

function RunsTab({ project }: { project: Project }) {
  const runs = useAsync(() => api.runs({ project_id: project.id, limit: 200 }), [project.id]);
  useLiveRuns(runs, project.id);
  if (runs.error) return <ErrorBox message={runs.error} onRetry={runs.reload} />;
  if (!runs.data) return <Loading />;
  if (runs.data.length === 0) return <Empty title="No runs yet">Use “Run tests” to start the first one.</Empty>;
  return <div className="card"><RunsTable runs={runs.data} showProject={false} onDeleted={() => void runs.reload()} /></div>;
}

const AUDIT_HELP: Record<string, string> = {
  a11y: "Accessibility (axe rules)",
  perf: "Performance timings",
  layout: "Sideways scrolling, overlaps, tiny tap targets",
  images: "Broken or oversized images",
  links: "Broken links",
  seo: "Title, description, headings",
  security: "Security headers, mixed content",
  i18n: "Broken text encoding, untranslated keys",
  visual: "Visual changes against an approved baseline",
};

function TriState({ id, label, value, onChange, help }: {
  id: string; label: string; value: boolean | undefined; onChange: (v: boolean | undefined) => void; help?: string;
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <select id={id} className="input w-64" value={value === undefined ? "" : value ? "on" : "off"}
        onChange={(e) => onChange(e.target.value === "" ? undefined : e.target.value === "on")}>
        <option value="">Global setting</option>
        <option value="on">On</option>
        <option value="off">Off</option>
      </select>
      {help && <p className="help">{help}</p>}
    </div>
  );
}

function NumberOverride({ id, label, value, onChange, step }: {
  id: string; label: string; value: number | undefined; onChange: (v: number | undefined) => void; step: number;
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <input id={id} className="input w-40" type="number" min={0} step={step} placeholder="Global setting" value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />
    </div>
  );
}

function SettingsTab({ project, onChange }: { project: Project; onChange: (p: Project) => void }) {
  const { meta } = useApp();
  const navigate = useNavigate();
  const [s, setS] = useState<ProjectSettings>(project.settings || {});
  const [saved, setSaved] = useState(false);
  const [confirm, setConfirm] = useState(false);
  useEffect(() => setS(project.settings || {}), [project.settings]);
  const setupYaml = s.setup_steps ?? "";
  const signinYaml = s.signin_steps ?? "";
  const signinCheck = useYamlValidation(signinYaml, (text) => `name: signin\nsteps:\n${text.split("\n").map((l) => `  ${l}`).join("\n")}`);
  const setupCheck = useYamlValidation(setupYaml, (text) => `name: setup\nsteps:\n${text.split("\n").map((l) => `  ${l}`).join("\n")}`);

  const save = useAction(async () => {
    const clean: ProjectSettings = { ...s };
    if (!clean.setup_steps?.trim()) delete clean.setup_steps;
    if (!clean.signin_steps?.trim()) delete clean.signin_steps;
    if (clean.signin) {
      // An empty password box means "keep the saved one": it is never sent back by the server.
      const { password, password_set: _set, ...rest } = clean.signin;
      clean.signin = password ? { ...rest, password } : rest;
    }
    const updated = await api.updateProject(project.id, { settings: clean });
    onChange({ ...project, ...updated, reachable: project.reachable });
    setSaved(true);
    window.setTimeout(() => setSaved(false), 2000);
  });
  const del = useAction(async () => {
    await api.deleteProject(project.id);
    navigate("/");
  });
  const update = <K extends keyof ProjectSettings>(key: K, value: ProjectSettings[K]) => setS((prev) => ({ ...prev, [key]: value }));
  const allAudits = meta?.audits ?? Object.keys(AUDIT_HELP);
  const selectedAudits = s.audits && s.audits.length ? s.audits : allAudits;

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save.run();
      }}
    >
      <Section title="Sign in (once per run)">
        <p className="help">
          LeanQA recognises sign-in screens by itself (email or username and password, or phone number and a
          one-time code) and asks for what it does not know while the run is going. Fill these in to never be asked.
        </p>
        <div className="grid gap-4 sm:grid-cols-3">
          <div>
            <label className="label" htmlFor="signin-identifier">Username, email or phone</label>
            <input id="signin-identifier" className="input" dir="ltr" autoComplete="off"
              value={s.signin?.identifier ?? ""}
              onChange={(e) => update("signin", { ...s.signin, identifier: e.target.value })} />
          </div>
          <div>
            <label className="label" htmlFor="signin-password">Password</label>
            <input id="signin-password" className="input" dir="ltr" type="password" autoComplete="new-password"
              placeholder={s.signin?.password_set ? "•••••••• (saved; type to replace)" : ""}
              value={s.signin?.password ?? ""}
              onChange={(e) => update("signin", { ...s.signin, password: e.target.value })} />
          </div>
          <div>
            <label className="label" htmlFor="signin-otp">Fixed verification code</label>
            <input id="signin-otp" className="input" dir="ltr" autoComplete="off" placeholder="only for test environments"
              value={s.signin?.otp ?? ""}
              onChange={(e) => update("signin", { ...s.signin, otp: e.target.value })} />
          </div>
        </div>
        <p className="help">Stored in LeanQA's local database on this computer. The password is never shown again.</p>
        <label className="mt-2 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={s.auto_signin !== false} onChange={(e) => update("auto_signin", e.target.checked ? undefined : false)} />
          Sign in automatically when a page asks for it
        </label>
        <label className="mt-2 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={s.close_dialogs !== false} onChange={(e) => update("close_dialogs", e.target.checked ? undefined : false)} />
          Close harmless dialogs (install prompts, cookie banners, newsletters) so the page under them is tested
        </label>
        <label className="label mt-3" htmlFor="pace">Pace</label>
        <select id="pace" className="input w-64" value={s.pace ?? ""} onChange={(e) => update("pace", (e.target.value || undefined) as typeof s.pace)}>
          <option value="">Default (0.5 s between pages)</option>
          <option value="fast">Fast (no pause)</option>
          <option value="normal">Normal (0.5 s)</option>
          <option value="gentle">Gentle (2 s, for rate-limited or fragile apps)</option>
        </select>
        <p className="help">LeanQA also slows down by itself when the app answers “too many requests” (HTTP 429).</p>
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">Advanced: sign-in steps</summary>
        <label className="label mt-2" htmlFor="signin-steps">Sign-in steps (YAML list)</label>
        <div className="grid gap-3 lg:grid-cols-2">
          <textarea
            id="signin-steps"
            className="input min-h-[140px] font-mono text-xs"
            spellCheck={false}
            value={signinYaml}
            onChange={(e) => update("signin_steps", e.target.value)}
            placeholder={"- goto: /login\n- fill: {target: {label: Phone}, value: \"9120000000\"}\n- click: {role: button, name: Send code}\n- fill: {target: {css: \"input[type=tel]\"}, value: \"123456\"}\n- wait: 2000"}
          />
          <ValidationView result={signinYaml.trim() ? signinCheck.result : null} checking={!!signinYaml.trim() && signinCheck.checking} emptyText="Optional. Needed when most pages are behind sign-in." />
        </div>
        <p className="help">For unusual sign-in screens. When set, these steps run instead of the automatic sign-in, once at the start of a run.</p>
        </details>
      </Section>

      <Section title="Before every scenario">
        <label className="label" htmlFor="setup-steps">Setup steps (YAML list)</label>
        <div className="grid gap-3 lg:grid-cols-2">
          <textarea
            id="setup-steps"
            className="input min-h-[140px] font-mono text-xs"
            spellCheck={false}
            value={setupYaml}
            onChange={(e) => update("setup_steps", e.target.value)}
            placeholder={"- goto: /login\n- fill: {target: {label: Email}, value: test@example.com}\n- fill: {target: {label: Password}, value: secret}\n- click: {role: button, name: Sign in}"}
          />
          <ValidationView result={setupYaml.trim() ? setupCheck.result : null} checking={!!setupYaml.trim() && setupCheck.checking} emptyText="Optional. Typical use: sign in, accept cookies, pick a language." />
        </div>
        <p className="help">Steps run at the start of every scenario, for example to sign in. Same format as scenario steps.</p>
      </Section>

      <Section title="Browser">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="locale">Locale</label>
            <input id="locale" className="input" value={s.locale ?? ""} placeholder="e.g. en-US, fa-IR, de-DE" onChange={(e) => update("locale", e.target.value || undefined)} />
            <p className="help">Language the browser reports to your app. Empty uses the default.</p>
          </div>
          <div>
            <label className="label" htmlFor="timezone">Timezone</label>
            <input id="timezone" className="input" value={s.timezone ?? ""} placeholder="e.g. Europe/Berlin, Asia/Tehran" onChange={(e) => update("timezone", e.target.value || undefined)} />
            <p className="help">Time zone the browser pretends to be in.</p>
          </div>
        </div>
      </Section>

      <Section title="This project only (overrides the global settings)">
        <p className="help mb-3">Empty means: use the global setting. Coding agents can change these too (MCP: update_project_settings).</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <TriState id="real-input" label="Use the mouse and wheel like a person" value={s.real_input} onChange={(v) => update("real_input", v)}
            help="Off: instant clicks and script scrolling." />
          <TriState id="click-links" label="Open pages by clicking their link" value={s.click_links} onChange={(v) => update("click_links", v)}
            help="Off: every page is opened by its address." />
          <TriState id="headless" label="Hide the Chrome window" value={s.headless} onChange={(v) => update("headless", v)} />
          <TriState id="show-bar" label="Show the testing bar on the site" value={s.show_bar} onChange={(v) => update("show_bar", v)} />
          <TriState id="lock-input" label="Keep the test window watch-only during a run" value={s.lock_input} onChange={(v) => update("lock_input", v)}
            help="Your mouse and keyboard do not reach the test's tab; pausing the run gives it back." />
          <TriState id="check-api" label="Check the app's API calls" value={s.check_api} onChange={(v) => update("check_api", v)}
            help="Errors, leaked stack traces or secrets, and data served without sign-in." />
          <div>
            <label className="label" htmlFor="ai-mode">AI mode</label>
            <select id="ai-mode" className="input w-64" value={s.ai_mode ?? ""} onChange={(e) => update("ai_mode", (e.target.value || undefined) as typeof s.ai_mode)}>
              <option value="">Global setting</option>
              <option value="off">Off (local checks only)</option>
              <option value="minimal">Minimal (only when unsure)</option>
              <option value="full">Full (adds a visual review)</option>
            </select>
          </div>
          <NumberOverride id="budget" label="AI budget per run (USD)" step={0.01} value={s.ai_budget_usd} onChange={(v) => update("ai_budget_usd", v)} />
          <NumberOverride id="agent-questions" label="Requests to the coding agent per run" step={1} value={s.agent_max_questions} onChange={(v) => update("agent_max_questions", v)} />
          <NumberOverride id="step-timeout" label="Step timeout (ms)" step={500} value={s.step_timeout_ms} onChange={(v) => update("step_timeout_ms", v)} />
          <NumberOverride id="nav-timeout" label="Page load timeout (ms)" step={1000} value={s.nav_timeout_ms} onChange={(v) => update("nav_timeout_ms", v)} />
        </div>
      </Section>

      <Section title="Checks on every page">
        <div className="space-y-3">
          <Toggle checked={s.auto_audit ?? true} onChange={(v) => update("auto_audit", v)} label="Audit every page a scenario visits" />
          <fieldset disabled={s.auto_audit === false} className="disabled:opacity-50">
            <legend className="label">Audits to run</legend>
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {allAudits.map((audit) => (
                <label key={audit} className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="mt-0.5 h-4 w-4 accent-[rgb(var(--accent))]"
                    checked={selectedAudits.includes(audit)}
                    onChange={(e) => {
                      const next = e.target.checked ? [...new Set([...selectedAudits, audit])] : selectedAudits.filter((x) => x !== audit);
                      update("audits", next.length === allAudits.length ? undefined : next);
                    }}
                  />
                  <span><span className="font-medium">{audit}</span><span className="block text-xs text-faint">{AUDIT_HELP[audit] ?? ""}</span></span>
                </label>
              ))}
            </div>
            {selectedAudits.length === 0 && <p className="help text-amber-700 dark:text-amber-400">With nothing selected LeanQA falls back to all audits.</p>}
          </fieldset>
          <div>
            <label className="label" htmlFor="visual-threshold">Visual change threshold</label>
            <div className="flex items-center gap-3">
              <input
                id="visual-threshold"
                type="range"
                min={0.005}
                max={0.2}
                step={0.005}
                value={s.visual_threshold ?? 0.03}
                onChange={(e) => update("visual_threshold", Number(e.target.value))}
                className="w-64 accent-[rgb(var(--accent))]"
              />
              <span className="tabular-nums text-sm">{((s.visual_threshold ?? 0.03) * 100).toFixed(1)}%</span>
            </div>
            <p className="help">A page is reported as visually changed when more than this share of its pixels differ from the approved baseline.</p>
          </div>
        </div>
      </Section>

      <Section title="Side effects">
        <div className="space-y-3">
          <div>
            <Toggle checked={!!s.allow_destructive} onChange={(v) => update("allow_destructive", v)} label="Allow submitting forms that look destructive" />
            <p className="help">Off: forms that look like delete, pay or unsubscribe are never submitted by the form checks, and buttons like delete, pay, sign out or send code are never clicked. Turn on only for a test environment.</p>
          </div>
          <div>
            <Toggle checked={s.explore_clicks !== false} onChange={(v) => update("explore_clicks", v ? undefined : false)} label="Click through every page while exploring" />
            <p className="help">On: the explore scenario clicks each page's buttons, tabs, menus and dialogs one by one, checks what opens, and tests forms inside dialogs. Off: pages are only opened and audited.</p>
          </div>
          <div>
            <Toggle checked={!!s.check_external_links} onChange={(v) => update("check_external_links", v)} label="Check links to other websites" />
            <p className="help">Off: only links inside your app are followed and verified.</p>
          </div>
          <div>
            <Toggle checked={!!s.keep_app_running} onChange={(v) => update("keep_app_running", v)} label="Keep the app running after a run" />
            <p className="help">When LeanQA started your app with the start command, leave it running instead of stopping it at the end.</p>
          </div>
          <div>
            <label className="label" htmlFor="start-timeout">Start timeout (seconds)</label>
            <input id="start-timeout" className="input w-32" type="number" min={5} max={1800} value={s.start_timeout_s ?? 120} onChange={(e) => update("start_timeout_s", Number(e.target.value) || undefined)} />
            <p className="help">How long to wait for the app to answer after starting it.</p>
          </div>
        </div>
      </Section>

      <div className="flex items-center gap-3">
        <button type="submit" className="btn-primary" disabled={save.pending}>{save.pending && <Spinner />} Save settings</button>
        {saved && <span className="text-sm text-emerald-700 dark:text-emerald-400" role="status">Saved</span>}
      </div>
      <ErrorBox message={save.error} />

      <section className="rounded-lg border border-red-200 p-4 dark:border-red-500/30">
        <h3 className="text-sm font-semibold text-red-800 dark:text-red-300">Delete project</h3>
        <p className="mt-1 text-sm text-muted">Removes the project, its scenarios, runs, issues and screenshots from LeanQA. Your source folder is not touched.</p>
        <button type="button" className="btn-danger mt-3" onClick={() => setConfirm(true)}>Delete project</button>
      </section>
      <ConfirmDialog
        open={confirm}
        title={`Delete ${project.name}?`}
        message="This cannot be undone. Your source code is not affected."
        confirmLabel="Delete project"
        onClose={() => setConfirm(false)}
        onConfirm={() => del.run()}
        pending={del.pending}
        error={del.error}
      />
    </form>
  );
}

export default function ProjectDetailPage() {
  const { id = "", tab } = useParams();
  const navigate = useNavigate();
  const current: Tab = (TABS.some((t) => t.id === tab) ? tab : "overview") as Tab;
  const project = useAsync(() => api.project(id), [id]);
  useDocumentTitle(project.data?.name ?? "Project");
  const [loadOpen, setLoadOpen] = useState(false);
  const start = useAction(async () => {
    const run = await api.startRun(id);
    navigate(`/runs/${run.id}`);
  });

  if (project.error && !project.data) {
    return (
      <div className="space-y-3">
        <Link to="/" className="kbd-link inline-flex items-center gap-1 text-sm"><ArrowLeft className="h-4 w-4" aria-hidden="true" /> Projects</Link>
        <ErrorBox message={project.error} onRetry={project.reload} />
      </div>
    );
  }
  if (!project.data) return <Loading />;
  const p = project.data;
  const setProject = (next: Project) => project.setData(next);

  return (
    <div className="space-y-4">
      <Link to="/" className="kbd-link inline-flex items-center gap-1 text-sm"><ArrowLeft className="h-4 w-4" aria-hidden="true" /> Projects</Link>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="truncate text-xl font-semibold tracking-tight" dir="auto">{p.name}</h1>
          <div className="mt-0.5 text-sm text-muted" dir="ltr">{p.base_url || "No base URL yet"}</div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="btn-secondary" onClick={() => setLoadOpen(true)} disabled={!p.base_url}>
            <Gauge className="h-4 w-4" aria-hidden="true" /> Load test
          </button>
          <button type="button" className="btn-primary" onClick={() => start.run()} disabled={start.pending || !p.base_url}>
            {start.pending ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />} Run tests
          </button>
        </div>
      </div>
      {loadOpen && <LoadTestDialog projectId={p.id} onClose={() => setLoadOpen(false)} />}
      <ErrorBox message={start.error} />
      <Tabs label="Project sections" tabs={TABS} value={current} onChange={(t) => navigate(t === "overview" ? `/projects/${id}` : `/projects/${id}/${t}`)} />
      <div role="tabpanel" aria-label={TABS.find((t) => t.id === current)?.label}>
        {current === "overview" && <Overview project={p} onChange={setProject} />}
        {current === "scenarios" && <ScenariosTab project={p} />}
        {current === "runs" && <RunsTab project={p} />}
        {current === "issues" && <IssuesBrowser projectId={p.id} />}
        {current === "settings" && <SettingsTab project={p} onChange={setProject} />}
      </div>
    </div>
  );
}
