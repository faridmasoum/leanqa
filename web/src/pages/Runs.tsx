import { useMemo, useState } from "react";
import { PlayCircle } from "lucide-react";
import { Link } from "react-router-dom";
import { api, isActive, type Run } from "../api";
import RunsTable from "../components/RunsTable";
import { Empty, ErrorBox, Loading, PageHeader } from "../components/ui";
import { useLiveEvents, useOnReconnect } from "../live";
import { type AsyncState, useAsync, useDocumentTitle } from "../lib/hooks";

/** Keep a list of runs current from live `run.status` events. */
export function useLiveRuns(runs: AsyncState<Run[]>, projectId?: string) {
  useLiveEvents((event) => {
    if (event.type !== "run.status") return;
    if (projectId && event.project_id !== projectId) return;
    const known = runs.data?.some((r) => r.id === event.run_id);
    if (!known || !isActive(event.status)) {
      void runs.reload(); // a new run, or a finished one whose summary we want in full
      return;
    }
    runs.setData((list) =>
      list?.map((r) =>
        r.id === event.run_id
          ? { ...r, status: event.status, started_at: r.started_at ?? (event.status === "starting" ? event.ts : null) }
          : r,
      ),
    );
  });
  useOnReconnect(() => void runs.reload());
}

export default function RunsPage() {
  useDocumentTitle("Runs");
  const runs = useAsync(() => api.runs({ limit: 200 }), []);
  const projects = useAsync(() => api.projects(), []);
  const [project, setProject] = useState("");
  const [status, setStatus] = useState("");
  useLiveRuns(runs);

  const filtered = useMemo(
    () =>
      (runs.data || []).filter(
        (r) =>
          (!project || r.project_id === project) &&
          (!status || (status === "active" ? isActive(r.status) : r.status === status)),
      ),
    [runs.data, project, status],
  );
  const activeCount = (runs.data || []).filter((r) => isActive(r.status)).length;

  return (
    <>
      <PageHeader
        title="Runs"
        subtitle={activeCount ? `${activeCount} running now` : "Every test run, newest first."}
      />
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <div>
          <label className="label" htmlFor="runs-project">Project</label>
          <select id="runs-project" className="input w-48" value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">All projects</option>
            {(projects.data || []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="runs-status">Status</label>
          <select id="runs-status" className="input w-44" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Any status</option>
            <option value="active">In progress</option>
            <option value="passed">Passed</option>
            <option value="failed">Failed</option>
            <option value="incomplete">Incomplete</option>
            <option value="interrupted">Interrupted</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>
      </div>
      <ErrorBox message={runs.error} onRetry={runs.reload} />
      {runs.loading && !runs.data && <Loading />}
      {runs.data && runs.data.length === 0 && (
        <Empty icon={<PlayCircle className="h-10 w-10" aria-hidden="true" />} title="No runs yet" action={<Link className="btn-primary" to="/">Go to projects</Link>}>
          Start a run from a project card. Runs started by coding agents appear here too.
        </Empty>
      )}
      {runs.data && runs.data.length > 0 && (
        <div className="card">
          {filtered.length === 0 ? (
            <p className="p-4 text-sm text-muted">No runs match these filters.</p>
          ) : (
            <RunsTable runs={filtered} onDeleted={() => void runs.reload()} />
          )}
        </div>
      )}
    </>
  );
}
