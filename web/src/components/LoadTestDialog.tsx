import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Gauge } from "lucide-react";
import { api, type LoadKind } from "../api";
import { useAction, useAsync } from "../lib/hooks";
import { Dialog, ErrorBox, Loading, Spinner } from "./ui";

/** A whole number above zero from what was typed, or null. */
function wholeNumber(text: string): number | null {
  const n = Number(text);
  return text.trim() !== "" && Number.isInteger(n) && n > 0 ? n : null;
}

/** A number above zero from what was typed, or null. */
function positiveNumber(text: string): number | null {
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) && n > 0 ? n : null;
}

/** Start a load test of a project: many simulated visitors requesting its pages at once. */
export default function LoadTestDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const navigate = useNavigate();
  const defaults = useAsync(() => api.loadDefaults(), []);
  const [kind, setKind] = useState<LoadKind>("smoke");
  // null: not edited, the field shows the kind's default and follows it when the kind changes
  const [usersText, setUsersText] = useState<string | null>(null);
  const [durationText, setDurationText] = useState<string | null>(null);
  const [pathsText, setPathsText] = useState("");
  const [confirmed, setConfirmed] = useState(false);

  const info = defaults.data?.kinds.find((k) => k.kind === kind);
  const users = usersText ?? String(info?.users ?? "");
  const duration = durationText ?? String(info?.duration_s ?? "");
  const hasDuration = kind !== "burst";
  const usersOk = wholeNumber(users) !== null;
  const durationOk = !hasDuration || positiveNumber(duration) !== null;

  const start = useAction(async () => {
    const paths = pathsText.split("\n").map((p) => p.trim()).filter(Boolean);
    const run = await api.startLoadTest(projectId, {
      kind,
      users: wholeNumber(users) ?? undefined,
      duration_s: hasDuration ? (positiveNumber(duration) ?? undefined) : undefined,
      paths: paths.length > 0 ? paths : undefined,
      user_confirmed: confirmed,
    });
    navigate(`/runs/${run.id}`);
  });

  const canSubmit = !!info && usersOk && durationOk && confirmed && !start.pending;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (canSubmit) void start.run();
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title="Start a load test"
      footer={
        <>
          <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form="load-test" className="btn-primary" disabled={!canSubmit}>
            {start.pending ? <Spinner /> : <Gauge className="h-4 w-4" aria-hidden="true" />} Start load test
          </button>
        </>
      }
    >
      {defaults.error && !defaults.data ? (
        <ErrorBox message={defaults.error} onRetry={defaults.reload} />
      ) : !defaults.data || !info ? (
        <Loading />
      ) : (
        <form id="load-test" onSubmit={submit} className="space-y-4">
          <p className="text-sm text-muted">
            Many simulated visitors request the pages of this project at the same time. It runs like any test run and
            shows its numbers live on the run page.
          </p>
          <div>
            <label className="label" htmlFor="load-kind">Kind</label>
            <select id="load-kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as LoadKind)} data-autofocus>
              {defaults.data.kinds.map((k) => <option key={k.kind} value={k.kind}>{k.kind}</option>)}
            </select>
            <p className="help">{info.help}</p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="load-users">{kind === "burst" ? "Simultaneous requests" : "Visitors at the peak"}</label>
              <input
                id="load-users"
                className="input"
                type="number"
                min={1}
                step={1}
                inputMode="numeric"
                value={users}
                onChange={(e) => setUsersText(e.target.value)}
                aria-invalid={!usersOk}
              />
              <p className="help">Default for {kind}: {info.users}. At most {defaults.data.max_users}; more is cut to that.</p>
            </div>
            {hasDuration && (
              <div>
                <label className="label" htmlFor="load-duration">Duration (seconds)</label>
                <input
                  id="load-duration"
                  className="input"
                  type="number"
                  min={1}
                  step="any"
                  inputMode="decimal"
                  value={duration}
                  onChange={(e) => setDurationText(e.target.value)}
                  aria-invalid={!durationOk}
                />
                <p className="help">Default for {kind}: {info.duration_s} s. At most {defaults.data.max_duration_s} s; more is cut to that.</p>
              </div>
            )}
          </div>
          <div>
            <label className="label" htmlFor="load-paths">Pages <span className="font-normal text-faint">(optional, one per line)</span></label>
            <textarea
              id="load-paths"
              className="input min-h-[80px] font-mono text-xs"
              value={pathsText}
              onChange={(e) => setPathsText(e.target.value)}
              placeholder={"/\n/shop"}
              dir="ltr"
              spellCheck={false}
            />
            <p className="help">Left empty, LeanQA requests the public pages it knows of.</p>
          </div>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-0.5" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            This is my own site or I am allowed to load-test it
          </label>
          <ErrorBox message={start.error} />
        </form>
      )}
    </Dialog>
  );
}
