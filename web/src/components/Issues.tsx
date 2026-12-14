import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bug, CheckCircle2, ExternalLink, EyeOff, ImageOff, RotateCcw, Search, ZoomIn } from "lucide-react";
import {
  api, artifactUrl, ISSUE_KINDS, SEVERITIES, type Issue, type IssueStatus, type ProjectListItem,
} from "../api";
import { KIND_LABEL, SEVERITY_BAR, hostPath } from "../lib/format";
import { useAction, useAsync } from "../lib/hooks";
import { Dialog, Empty, ErrorBox, Loading, SeverityBadge, Spinner, Time, cx } from "./ui";

const SEV_ORDER: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };

export function sortIssues(list: Issue[]): Issue[] {
  return [...list].sort((a, b) => (SEV_ORDER[a.severity] ?? 5) - (SEV_ORDER[b.severity] ?? 5) || b.created_at - a.created_at);
}

function StatusChip({ status }: { status: IssueStatus }) {
  if (status === "open") return null;
  return (
    <span className={cx(
      "rounded px-1.5 py-0.5 text-[11px] font-medium",
      status === "fixed" ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300" : "bg-gray-100 text-gray-600 dark:bg-gray-500/15 dark:text-gray-400",
    )}>
      {status === "fixed" ? "Fixed" : "Ignored"}
    </span>
  );
}

export function IssueRow({ issue, onOpen, isNew }: { issue: Issue; onOpen: (issue: Issue) => void; isNew?: boolean }) {
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(issue)}
        className={cx(
          "group flex w-full items-start gap-3 px-3 py-2.5 text-left transition-colors hover:bg-raised",
          issue.status !== "open" && "opacity-60",
          isNew && "bg-amber-50/60 dark:bg-amber-500/5",
        )}
      >
        <span className={cx("mt-1.5 h-2 w-2 shrink-0 rounded-full", SEVERITY_BAR[issue.severity] ?? SEVERITY_BAR.info)} aria-hidden="true" />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-1.5">
            <SeverityBadge severity={issue.severity} />
            <span className="text-xs text-faint">{KIND_LABEL[issue.kind] ?? issue.kind}</span>
            <StatusChip status={issue.status} />
            {Number(issue.details?.occurrences) > 1 && (
              <span className="text-xs text-faint">×{String(issue.details.occurrences)}</span>
            )}
          </span>
          <span className="mt-0.5 block font-medium group-hover:underline" dir="auto">{issue.title}</span>
          <span className="mt-0.5 block truncate text-xs text-muted">
            {issue.url && <span dir="ltr">{hostPath(issue.url)}</span>}
            {issue.scenario && <> · <span dir="auto">{issue.scenario}</span></>}
          </span>
        </span>
        {issue.screenshot && (
          <img
            src={artifactUrl(issue.screenshot)}
            alt=""
            loading="lazy"
            className="hidden h-12 w-20 shrink-0 rounded border border-line object-cover object-top sm:block"
          />
        )}
      </button>
    </li>
  );
}

function Lightbox({ src, alt, onClose }: { src: string; alt: string; onClose: () => void }) {
  return (
    <Dialog open onClose={onClose} title={alt} size="xl">
      <img src={src} alt={alt} className="mx-auto max-w-full" />
      <div className="mt-2 text-center">
        <a href={src} target="_blank" rel="noreferrer" className="kbd-link text-xs">Open full size in a new tab</a>
      </div>
    </Dialog>
  );
}

function Shot({ path, label, onZoom }: { path: string; label: string; onZoom: (src: string, alt: string) => void }) {
  const [broken, setBroken] = useState(false);
  const src = artifactUrl(path);
  if (broken) {
    return (
      <div className="flex h-40 flex-col items-center justify-center gap-1 rounded-md border border-dashed border-line text-xs text-faint">
        <ImageOff className="h-5 w-5" aria-hidden="true" /> {label}: image no longer available
      </div>
    );
  }
  return (
    <button type="button" className="group relative block w-full overflow-hidden rounded-md border border-line bg-raised" onClick={() => onZoom(src, label)} aria-label={`Zoom: ${label}`}>
      <img src={src} alt={label} className="max-h-[420px] w-full object-contain object-top" onError={() => setBroken(true)} data-testid="issue-screenshot" />
      <span className="absolute right-2 top-2 rounded bg-black/60 p-1 text-white opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">
        <ZoomIn className="h-4 w-4" aria-hidden="true" />
      </span>
    </button>
  );
}

function VisualCompare({ issue, onZoom }: { issue: Issue; onZoom: (src: string, alt: string) => void }) {
  const d = issue.details;
  const images = ([["baseline", "Baseline (approved look)"], ["current", "Current"], ["diff", "Difference"]] as const).filter(
    ([key]) => typeof d[key] === "string" && d[key],
  );
  const [mode, setMode] = useState<"side" | string>("side");
  if (images.length === 0) return null;
  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-1" role="group" aria-label="Compare view">
        {[["side", "Side by side"], ...images.map(([k, l]) => [k, l.split(" ")[0]])].map(([key, label]) => (
          <button
            key={key}
            type="button"
            aria-pressed={mode === key}
            onClick={() => setMode(key)}
            className={cx("btn-sm btn", mode === key ? "border-accent bg-accent/10 text-accent" : "border-line bg-surface text-muted hover:bg-raised")}
          >
            {label}
          </button>
        ))}
        {typeof d.ratio === "number" && <span className="ml-auto text-xs text-muted">{(d.ratio * 100).toFixed(1)}% of pixels changed</span>}
      </div>
      {mode === "side" ? (
        <div className="grid gap-2 sm:grid-cols-3">
          {images.map(([key, label]) => (
            <figure key={key}>
              <Shot path={String(d[key])} label={label} onZoom={onZoom} />
              <figcaption className="mt-1 text-center text-xs text-muted">{label}</figcaption>
            </figure>
          ))}
        </div>
      ) : (
        <Shot path={String(d[mode])} label={images.find(([k]) => k === mode)?.[1] ?? mode} onZoom={onZoom} />
      )}
    </div>
  );
}

export function IssueDrawer({
  issue, onClose, onChange, projectName,
}: { issue: Issue | null; onClose: () => void; onChange: (issue: Issue) => void; projectName?: string }) {
  const [zoom, setZoom] = useState<{ src: string; alt: string } | null>(null);
  const update = useAction(async (status: IssueStatus) => {
    if (!issue) return;
    const updated = await api.updateIssue(issue.id, status);
    onChange({ ...issue, ...updated });
  });
  const accept = useAction(async () => {
    if (!issue) return;
    await api.acceptBaseline(issue.id);
    onChange({ ...issue, status: "fixed" });
  });
  useEffect(() => {
    update.setError(null);
    accept.setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [issue?.id]);

  if (!issue) return null;
  const d = issue.details || {};
  const isVisual = issue.kind === "visual" && (d.baseline || d.current || d.diff);
  const busy = update.pending || accept.pending;

  return (
    <>
      <Dialog
        open
        side
        onClose={onClose}
        title={<span dir="auto">{issue.title}</span>}
        footer={
          <>
            {issue.status === "open" ? (
              <>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => update.run("ignored")}>
                  <EyeOff className="h-4 w-4" aria-hidden="true" /> Ignore
                </button>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => update.run("fixed")}>
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" /> Mark fixed
                </button>
              </>
            ) : (
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => update.run("open")}>
                <RotateCcw className="h-4 w-4" aria-hidden="true" /> Reopen
              </button>
            )}
            {isVisual && (
              <button type="button" className="btn-primary" disabled={busy} onClick={() => accept.run()}>
                {accept.pending && <Spinner />} Accept new look as baseline
              </button>
            )}
          </>
        }
      >
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={issue.severity} />
            <span className="rounded bg-raised px-1.5 py-0.5 text-xs text-muted">{KIND_LABEL[issue.kind] ?? issue.kind}</span>
            <StatusChip status={issue.status} />
            <span className="text-xs text-faint">Found <Time ts={issue.created_at} /></span>
          </div>
          <ErrorBox message={update.error || accept.error} />

          {isVisual ? (
            <VisualCompare issue={issue} onZoom={(src, alt) => setZoom({ src, alt })} />
          ) : issue.screenshot ? (
            <Shot path={issue.screenshot} label="Screenshot" onZoom={(src, alt) => setZoom({ src, alt })} />
          ) : null}

          {issue.description && (
            <div className="whitespace-pre-wrap break-words text-sm leading-relaxed" dir="auto">{issue.description}</div>
          )}

          <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1.5 text-sm">
            {issue.url && (
              <>
                <dt className="text-muted">Page</dt>
                <dd className="min-w-0 break-all">
                  <a href={issue.url} target="_blank" rel="noreferrer" className="kbd-link inline-flex items-center gap-1" dir="ltr">
                    {issue.url} <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
                  </a>
                </dd>
              </>
            )}
            {issue.scenario && (<><dt className="text-muted">Scenario</dt><dd dir="auto">{issue.scenario}</dd></>)}
            {d.viewport && (<><dt className="text-muted">Viewport</dt><dd className="break-words">{String(d.viewport)}</dd></>)}
            {Number(d.occurrences) > 1 && (<><dt className="text-muted">Seen</dt><dd>{String(d.occurrences)} times</dd></>)}
            {projectName && (<><dt className="text-muted">Project</dt><dd dir="auto">{projectName}</dd></>)}
            <dt className="text-muted">Run</dt>
            <dd><Link to={`/runs/${issue.run_id}`} className="kbd-link font-mono text-xs">{issue.run_id}</Link></dd>
          </dl>

          <details className="rounded-md border border-line">
            <summary className="cursor-pointer px-3 py-2 text-sm font-medium">Raw details</summary>
            <pre className="overflow-x-auto border-t border-line bg-raised p-3 font-mono text-xs" dir="ltr">
              {JSON.stringify({ ...d, fingerprint: issue.fingerprint }, null, 2)}
            </pre>
          </details>
        </div>
      </Dialog>
      {zoom && <Lightbox src={zoom.src} alt={zoom.alt} onClose={() => setZoom(null)} />}
    </>
  );
}

interface Filters { project: string; severity: string; kind: string; status: string; text: string }

/** Filterable issue list with a detail drawer. With `projectId` the list is that project's latest finished run. */
export function IssuesBrowser({ projectId, runId }: { projectId?: string; runId?: string }) {
  const [filters, setFilters] = useState<Filters>({ project: "", severity: "", kind: "", status: "open", text: "" });
  const [selected, setSelected] = useState<Issue | null>(null);
  const projects = useAsync<ProjectListItem[]>(() => (projectId ? Promise.resolve([]) : api.projects()), [projectId]);
  const effectiveProject = projectId || filters.project;

  const issues = useAsync<Issue[]>(async () => {
    const params = { severity: filters.severity, kind: filters.kind, status: filters.status };
    if (runId) return api.issues({ ...params, run_id: runId });
    if (effectiveProject) return api.issues({ ...params, project_id: effectiveProject });
    // All projects: the current issues of each project, i.e. those of its latest finished run.
    const list = projects.data ?? (await api.projects());
    const perProject = await Promise.all(list.map((p) => api.issues({ ...params, project_id: p.id })));
    return sortIssues(perProject.flat());
  }, [runId, effectiveProject, filters.severity, filters.kind, filters.status, projects.data?.length]);

  const projectNames = useMemo(() => Object.fromEntries((projects.data || []).map((p) => [p.id, p.name])), [projects.data]);
  const shown = useMemo(() => {
    const needle = filters.text.trim().toLocaleLowerCase();
    const list = issues.data || [];
    if (!needle) return list;
    return list.filter((i) =>
      [i.title, i.description, i.url, i.scenario, i.kind].some((v) => (v || "").toLocaleLowerCase().includes(needle)),
    );
  }, [issues.data, filters.text]);

  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const i of shown) c[i.severity] = (c[i.severity] || 0) + 1;
    return c;
  }, [shown]);

  const set = (key: keyof Filters) => (value: string) => setFilters((f) => ({ ...f, [key]: value }));
  const onChange = (issue: Issue) => {
    issues.setData((list) => list?.map((i) => (i.id === issue.id ? issue : i)));
    setSelected(issue);
  };

  return (
    <div>
      <div className="mb-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        {!projectId && !runId && (
          <div>
            <label className="label" htmlFor="f-project">Project</label>
            <select id="f-project" className="input" value={filters.project} onChange={(e) => set("project")(e.target.value)}>
              <option value="">All projects</option>
              {(projects.data || []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </div>
        )}
        <div>
          <label className="label" htmlFor="f-severity">Severity</label>
          <select id="f-severity" className="input" value={filters.severity} onChange={(e) => set("severity")(e.target.value)}>
            <option value="">Any severity</option>
            {SEVERITIES.map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="f-kind">Kind</label>
          <select id="f-kind" className="input" value={filters.kind} onChange={(e) => set("kind")(e.target.value)}>
            <option value="">Any kind</option>
            {ISSUE_KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k] ?? k}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="f-status">Status</label>
          <select id="f-status" className="input" value={filters.status} onChange={(e) => set("status")(e.target.value)}>
            <option value="">Any status</option>
            <option value="open">Open</option>
            <option value="ignored">Ignored</option>
            <option value="fixed">Fixed</option>
          </select>
        </div>
        <div className={cx(projectId || runId ? "lg:col-span-2" : "")}>
          <label className="label" htmlFor="f-text">Search</label>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-faint" aria-hidden="true" />
            <input id="f-text" className="input pl-8" type="search" dir="auto" placeholder="Title, page, scenario…" value={filters.text} onChange={(e) => set("text")(e.target.value)} />
          </div>
        </div>
      </div>

      <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs text-muted">
        <span>{shown.length} issue{shown.length === 1 ? "" : "s"}</span>
        {SEVERITIES.filter((s) => counts[s]).map((s) => <SeverityBadge key={s} severity={s} count={counts[s]} />)}
        {issues.loading && issues.data && <Spinner className="h-3.5 w-3.5" />}
        {!runId && <span className="ml-auto text-faint">Showing the latest finished run of {projectId ? "this project" : "each project"}.</span>}
      </div>

      <ErrorBox message={issues.error} onRetry={issues.reload} />
      {issues.loading && !issues.data && <Loading />}
      {issues.data && shown.length === 0 && (
        <Empty icon={<Bug className="h-10 w-10" aria-hidden="true" />} title={issues.data.length === 0 ? "No issues" : "Nothing matches"}>
          {issues.data.length === 0
            ? filters.status || filters.severity || filters.kind
              ? "No issues match these filters. Try clearing them."
              : "No issues were found yet. Run the tests of a project to find some."
            : "No issue matches the search text."}
        </Empty>
      )}
      {shown.length > 0 && (
        <ul className="card divide-y divide-line overflow-hidden" data-testid="issue-list">
          {shown.map((issue) => <IssueRow key={issue.id} issue={issue} onOpen={setSelected} />)}
        </ul>
      )}
      <IssueDrawer issue={selected} onClose={() => setSelected(null)} onChange={onChange} projectName={selected ? projectNames[selected.project_id] : undefined} />
    </div>
  );
}
