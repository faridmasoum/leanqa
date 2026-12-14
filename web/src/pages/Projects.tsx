import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { FolderPlus, Globe, Play, Plus } from "lucide-react";
import { api, isActive, SEVERITIES, type ProjectListItem } from "../api";
import AddProjectDialog from "../components/AddProjectDialog";
import { Empty, ErrorBox, Loading, PageHeader, SeverityBadge, Spinner, StatusPill, Time } from "../components/ui";
import { useLiveEvents } from "../live";
import { useAction, useAsync, useDocumentTitle } from "../lib/hooks";

function ProjectCard({ project }: { project: ProjectListItem }) {
  const navigate = useNavigate();
  const start = useAction(async () => {
    const run = await api.startRun(project.id);
    navigate(`/runs/${run.id}`);
  });
  const a = project.analysis;
  const languages = Object.entries(a.languages || {}).sort((x, y) => y[1] - x[1]).map(([n]) => n);
  const tags = [...(a.frameworks || []), ...languages, ...(a.test_frameworks || [])];
  const last = project.last_run;
  const bySeverity = last?.summary?.issues?.by_severity || {};
  const running = last && isActive(last.status);

  return (
    <article className="card flex flex-col p-4" aria-labelledby={`p-${project.id}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 id={`p-${project.id}`} className="truncate text-base font-semibold" dir="auto">
            <Link to={`/projects/${project.id}`} className="hover:underline">{project.name}</Link>
          </h2>
          <div className="mt-0.5 flex items-center gap-1 truncate text-xs text-muted">
            <Globe className="h-3 w-3 shrink-0" aria-hidden="true" />
            {project.base_url ? <span className="truncate" dir="ltr">{project.base_url}</span> : <span className="italic">No URL yet</span>}
          </div>
        </div>
        {last && <StatusPill status={last.status} />}
      </div>

      <div className="mt-3 flex min-h-[1.5rem] flex-wrap gap-1">
        {tags.length === 0 && <span className="text-xs text-faint">{project.path ? "No stack detected" : "URL-only project"}</span>}
        {tags.slice(0, 6).map((tag) => (
          <span key={tag} className="rounded bg-raised px-1.5 py-0.5 text-xs text-muted">{tag}</span>
        ))}
      </div>

      <dl className="mt-3 grid grid-cols-3 gap-2 text-center">
        <div className="rounded-md bg-raised px-2 py-1.5">
          <dt className="text-[11px] text-faint">Scenarios</dt>
          <dd className="font-semibold tabular-nums">{project.scenario_count}</dd>
        </div>
        <div className="rounded-md bg-raised px-2 py-1.5">
          <dt className="text-[11px] text-faint">Routes</dt>
          <dd className="font-semibold tabular-nums">{a.routes}</dd>
        </div>
        <div className="rounded-md bg-raised px-2 py-1.5">
          <dt className="text-[11px] text-faint">Pages seen</dt>
          <dd className="font-semibold tabular-nums">{a.pages}</dd>
        </div>
      </dl>

      <div className="mt-3 min-h-[3rem] text-xs text-muted">
        {last ? (
          <>
            <div>
              Last run <Link to={`/runs/${last.id}`} className="kbd-link"><Time ts={last.created_at} /></Link>
              {last.summary?.issues && <> · {last.summary.issues.total} issue{last.summary.issues.total === 1 ? "" : "s"}</>}
            </div>
            <div className="mt-1.5 flex flex-wrap gap-1">
              {SEVERITIES.filter((s) => bySeverity[s]).map((s) => (
                <SeverityBadge key={s} severity={s} count={bySeverity[s]} />
              ))}
              {last.summary?.issues && last.summary.issues.total === 0 && <span className="text-emerald-700 dark:text-emerald-400">No issues found</span>}
            </div>
          </>
        ) : (
          <span>Not tested yet.</span>
        )}
      </div>

      <div className="mt-auto flex items-center gap-2 pt-3">
        {running ? (
          <Link to={`/runs/${last.id}`} className="btn-secondary flex-1">View live run</Link>
        ) : (
          <button
            type="button"
            className="btn-primary flex-1"
            onClick={() => start.run()}
            disabled={start.pending || !project.base_url}
            title={project.base_url ? undefined : "Set a base URL first"}
          >
            {start.pending ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />} Run tests
          </button>
        )}
        <Link to={`/projects/${project.id}`} className="btn-secondary">Open</Link>
      </div>
      {start.error && <div className="mt-2"><ErrorBox message={start.error} /></div>}
    </article>
  );
}

export default function ProjectsPage() {
  useDocumentTitle("Projects");
  const projects = useAsync(() => api.projects(), []);
  const [adding, setAdding] = useState(false);
  useLiveEvents((event) => {
    if (event.type === "run.status") void projects.reload();
  });

  return (
    <>
      <PageHeader
        title="Projects"
        subtitle="Web apps LeanQA knows how to test."
        actions={
          <button type="button" className="btn-primary" onClick={() => setAdding(true)}>
            <Plus className="h-4 w-4" aria-hidden="true" /> Add project
          </button>
        }
      />
      <ErrorBox message={projects.error} onRetry={projects.reload} />
      {projects.loading && !projects.data && <Loading />}
      {projects.data && projects.data.length === 0 && (
        <Empty
          icon={<FolderPlus className="h-10 w-10" aria-hidden="true" />}
          title="Add your first project"
          action={<button type="button" className="btn-primary" onClick={() => setAdding(true)}><Plus className="h-4 w-4" aria-hidden="true" /> Add project</button>}
        >
          <ol className="mt-3 space-y-2 text-left">
            <li><strong className="text-ink">1. Add a project.</strong> Pick its source folder, the URL where it runs, or both.</li>
            <li><strong className="text-ink">2. Review the scenarios.</strong> LeanQA imports your own end-to-end tests and adds smart checks that need no AI.</li>
            <li><strong className="text-ink">3. Run the tests.</strong> Watch a real browser work through your app; every defect is listed with a screenshot.</li>
          </ol>
        </Empty>
      )}
      {projects.data && projects.data.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {projects.data.map((p) => <ProjectCard key={p.id} project={p} />)}
        </div>
      )}
      <AddProjectDialog open={adding} onClose={() => setAdding(false)} onCreated={() => void projects.reload()} />
    </>
  );
}
