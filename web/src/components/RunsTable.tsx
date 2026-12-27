import { useState } from "react";
import { Link } from "react-router-dom";
import { Trash2 } from "lucide-react";
import { api, isActive, SEVERITIES, type Run } from "../api";
import { duration, usd } from "../lib/format";
import { useAction, useNow } from "../lib/hooks";
import { ConfirmDialog, IconButton, SeverityBadge, StatusPill, Time } from "./ui";

function Elapsed({ run }: { run: Run }) {
  const now = useNow();
  // The testing time; what the run spent waiting for an answer is only in the tooltip.
  const waited = run.summary?.waited_ms ?? 0;
  const title = waited > 0 ? `Plus ${duration(waited)} waiting for an answer` : undefined;
  if (run.summary?.duration_ms) return <span title={title}>{duration(run.summary.active_ms ?? run.summary.duration_ms)}</span>;
  if (!run.started_at) return <>–</>;
  const end = run.finished_at ?? now / 1000;
  return <>{duration((end - run.started_at) * 1000)}</>;
}

export default function RunsTable({
  runs, showProject = true, onDeleted,
}: { runs: Run[]; showProject?: boolean; onDeleted?: () => void }) {
  const [toDelete, setToDelete] = useState<Run | null>(null);
  const del = useAction(async (id: string) => {
    await api.deleteRun(id);
    setToDelete(null);
    onDeleted?.();
  });

  return (
    <div className="overflow-x-auto">
      <table className="table-base">
        <thead>
          <tr>
            <th scope="col">Run</th>
            {showProject && <th scope="col">Project</th>}
            <th scope="col">Status</th>
            <th scope="col">Scenarios</th>
            <th scope="col">Issues</th>
            <th scope="col">Duration</th>
            <th scope="col">AI cost</th>
            {onDeleted && <th scope="col"><span className="sr-only">Actions</span></th>}
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => {
            const s = run.summary || {};
            const bySeverity = s.issues?.by_severity || {};
            return (
              <tr key={run.id} className="hover:bg-raised/60">
                <td className="whitespace-nowrap">
                  <Link to={`/runs/${run.id}`} className="kbd-link font-medium"><Time ts={run.created_at} /></Link>
                  <div className="font-mono text-[11px] text-faint">{run.id}</div>
                </td>
                {showProject && (
                  <td className="max-w-[14rem] truncate" dir="auto">
                    <Link to={`/projects/${run.project_id}`} className="hover:underline">{run.project_name || run.project_id}</Link>
                  </td>
                )}
                <td>
                  <StatusPill status={run.status} />
                  {run.error && <div className="mt-1 max-w-xs truncate text-xs text-red-700 dark:text-red-400" title={run.error}>{run.error}</div>}
                </td>
                <td className="whitespace-nowrap tabular-nums">
                  {s.scenarios ? (
                    <>
                      <span className="text-emerald-700 dark:text-emerald-400">{s.scenarios.passed}</span>
                      {" / "}
                      {s.scenarios.total}
                      {s.scenarios.failed > 0 && <span className="text-red-700 dark:text-red-400"> ({s.scenarios.failed} failed)</span>}
                    </>
                  ) : (
                    <span className="text-faint">{run.options?.scenarios?.length ?? "–"}{isActive(run.status) ? " planned" : ""}</span>
                  )}
                </td>
                <td>
                  {s.issues ? (
                    <div className="flex flex-wrap gap-1">
                      {SEVERITIES.filter((sev) => bySeverity[sev]).map((sev) => (
                        <SeverityBadge key={sev} severity={sev} count={bySeverity[sev]} />
                      ))}
                      {s.issues.total === 0 && <span className="text-xs text-faint">None</span>}
                      {(s.notices?.length ?? 0) > 0 && (
                        <span
                          className="rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 dark:bg-amber-500/15 dark:text-amber-300"
                          title={s.notices!.map((n) => n.title).join("\n")}
                        >
                          {s.notices!.length} unsure
                        </span>
                      )}
                    </div>
                  ) : (
                    <span className="text-faint">–</span>
                  )}
                </td>
                <td className="whitespace-nowrap tabular-nums"><Elapsed run={run} /></td>
                <td className="whitespace-nowrap tabular-nums">{s.ai ? usd(s.ai.cost_usd) : "–"}</td>
                {onDeleted && (
                  <td className="text-right">
                    {!isActive(run.status) && (
                      <IconButton label="Delete run" onClick={() => setToDelete(run)}>
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </IconButton>
                    )}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      <ConfirmDialog
        open={!!toDelete}
        title="Delete this run?"
        message="Its results, issues and screenshots will be removed."
        onClose={() => setToDelete(null)}
        onConfirm={() => toDelete && del.run(toDelete.id)}
        pending={del.pending}
        error={del.error}
      />
    </div>
  );
}
