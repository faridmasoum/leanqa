import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ChevronDown, ChevronRight, ListChecks, Pencil, Play, Plus, Sparkles, Trash2 } from "lucide-react";
import { api, type Project, type Scenario, type ValidateResult } from "../api";
import { useApp } from "../context";
import { SOURCE_LABEL } from "../lib/format";
import { useAction, useAsync, useDebounced } from "../lib/hooks";
import { ConfirmDialog, Dialog, Empty, ErrorBox, IconButton, Loading, Spinner, Toggle, cx } from "./ui";

const GROUPS: { source: string; help: string }[] = [
  { source: "project-test", help: "Translated from the end-to-end tests already in your repository." },
  { source: "smart", help: "Built-in checks that need no AI: crawling, layouts, forms, keyboard use, slow networks." },
  { source: "ai", help: "Flows a text model proposed after reading your project." },
  { source: "agent", help: "Saved by coding agents that delegated testing to LeanQA." },
  { source: "manual", help: "Written by hand." },
];

const NEW_SCENARIO = `name: My new scenario
steps:
  - goto: /
  - expect_visible: {role: heading}
`;

/** Validate YAML on the server while the user types. */
export function useYamlValidation(yaml: string, wrap?: (text: string) => string) {
  const debounced = useDebounced(yaml, 400);
  const [result, setResult] = useState<ValidateResult | null>(null);
  const [checking, setChecking] = useState(false);
  useEffect(() => {
    if (!debounced.trim()) {
      setResult(null);
      return;
    }
    let stale = false;
    setChecking(true);
    api.validateScenario(wrap ? wrap(debounced) : debounced).then(
      (r) => !stale && setResult(r),
      (e: Error) => !stale && setResult({ ok: false, error: e.message }),
    ).finally(() => !stale && setChecking(false));
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);
  return { result, checking: checking || debounced !== yaml };
}

export function ValidationView({ result, checking, emptyText = "Steps will be listed here once the YAML is valid." }: { result: ValidateResult | null; checking: boolean; emptyText?: string }) {
  return (
    <div className="rounded-md border border-line bg-raised p-3 text-sm" aria-live="polite" data-testid="validation">
      <div className="mb-1.5 flex items-center gap-2 text-xs font-medium text-muted">
        Validation {checking && <Spinner className="h-3 w-3" />}
      </div>
      {!result && <p className="text-xs text-faint">{emptyText}</p>}
      {result && !result.ok && <p className="whitespace-pre-wrap break-words text-xs text-red-700 dark:text-red-400">{result.error}</p>}
      {result && result.ok && (
        <>
          <p className="text-xs text-emerald-700 dark:text-emerald-400">Valid · <span dir="auto">{result.name}</span> · {result.steps.length} step{result.steps.length === 1 ? "" : "s"}</p>
          <ol className="mt-1.5 list-decimal space-y-0.5 pl-5 font-mono text-xs">
            {result.steps.map((s, i) => <li key={i} dir="auto" className="break-words">{s}</li>)}
          </ol>
        </>
      )}
    </div>
  );
}

export function DslReference() {
  const { meta } = useApp();
  return (
    <details className="rounded-md border border-line">
      <summary className="cursor-pointer px-3 py-2 text-sm font-medium">Scenario format reference</summary>
      <pre className="max-h-80 overflow-auto border-t border-line bg-raised p-3 font-mono text-[11px] leading-relaxed" dir="ltr">
        {meta?.dsl_reference ?? "Loading…"}
      </pre>
    </details>
  );
}

function ScenarioEditor({
  projectId, scenario, open, onClose, onSaved,
}: { projectId: string; scenario: Scenario | null; open: boolean; onClose: () => void; onSaved: (s: Scenario) => void }) {
  const [yaml, setYaml] = useState("");
  const { result, checking } = useYamlValidation(yaml);
  useEffect(() => {
    if (open) setYaml(scenario?.yaml ?? NEW_SCENARIO);
  }, [open, scenario]);
  const save = useAction(async () => {
    const saved = scenario ? await api.updateScenario(scenario.id, { yaml }) : await api.addScenario(projectId, yaml, true);
    onSaved(saved);
    onClose();
  });
  useEffect(() => {
    if (open) save.setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="xl"
      title={scenario ? <>Edit scenario <span className="font-normal text-muted" dir="auto">{scenario.name}</span></> : "New scenario"}
      footer={
        <>
          <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary" disabled={save.pending || !yaml.trim() || (result !== null && !result.ok)} onClick={() => save.run()}>
            {save.pending && <Spinner />} Save
          </button>
        </>
      }
    >
      <div className="grid gap-4 lg:grid-cols-5">
        <div className="lg:col-span-3">
          <label htmlFor="yaml-editor" className="label">Scenario YAML</label>
          <textarea
            id="yaml-editor"
            className="input min-h-[360px] font-mono text-xs leading-relaxed"
            spellCheck={false}
            value={yaml}
            onChange={(e) => setYaml(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Tab" && !e.shiftKey) {
                // Two spaces instead of leaving the field; Escape then Tab still moves focus away.
                e.preventDefault();
                const el = e.currentTarget;
                const start = el.selectionStart;
                const next = `${yaml.slice(0, start)}  ${yaml.slice(el.selectionEnd)}`;
                setYaml(next);
                requestAnimationFrame(() => el.setSelectionRange(start + 2, start + 2));
              }
            }}
            data-autofocus
          />
          <p className="help">Tab inserts two spaces. Press Shift+Tab to leave the editor.</p>
        </div>
        <div className="space-y-3 lg:col-span-2">
          <ValidationView result={result} checking={checking} />
          <DslReference />
          <ErrorBox message={save.error} />
        </div>
      </div>
    </Dialog>
  );
}

function SuggestDialog({ projectId, open, onClose, onDone }: { projectId: string; open: boolean; onClose: () => void; onDone: (n: number) => void }) {
  const { meta } = useApp();
  const [goal, setGoal] = useState("");
  const suggest = useAction(async () => {
    const created = await api.suggestScenarios(projectId, goal.trim());
    onDone(created.length);
    onClose();
  });
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Suggest scenarios with AI"
      footer={
        <>
          <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary" disabled={!meta?.text_ai || suggest.pending} onClick={() => suggest.run()}>
            {suggest.pending && <Spinner />} Suggest
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-muted">
          A text model reads what LeanQA learned about this project (routes, pages, forms) and proposes user flows to test.
          This is one of the few places LeanQA spends AI on purpose.
        </p>
        <div>
          <label className="label" htmlFor="goal">What should be covered? <span className="font-normal text-faint">(optional)</span></label>
          <textarea id="goal" dir="auto" className="input min-h-[80px]" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="e.g. checkout with a discount code, password reset" />
        </div>
        <ErrorBox message={suggest.error} />
      </div>
    </Dialog>
  );
}

function ScenarioRow({
  scenario, onToggle, onEdit, onDelete, onRun, running,
}: {
  scenario: Scenario; onToggle: (v: boolean) => void; onEdit: () => void; onDelete: () => void; onRun: () => void; running: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<ValidateResult | null>(null);
  useEffect(() => {
    if (open && !preview) api.validateScenario(scenario.yaml).then(setPreview, (e: Error) => setPreview({ ok: false, error: e.message }));
  }, [open, preview, scenario.yaml]);
  useEffect(() => setPreview(null), [scenario.yaml]);
  const description = useMemo(() => {
    const m = scenario.yaml.match(/^description:\s*(.+(?:\n {2,}.+)*)/m);
    return m ? m[1].replace(/\n\s+/g, " ").replace(/^['"]|['"]$/g, "") : "";
  }, [scenario.yaml]);

  return (
    <li className="px-3 py-2" data-testid="scenario-row">
      <div className="flex items-center gap-3">
        <Toggle checked={scenario.enabled} onChange={onToggle} label={`Enable ${scenario.name}`} hideLabel />
        <button type="button" className="flex min-w-0 flex-1 items-center gap-1.5 text-left" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? <ChevronDown className="h-4 w-4 shrink-0 text-faint" aria-hidden="true" /> : <ChevronRight className="h-4 w-4 shrink-0 text-faint" aria-hidden="true" />}
          <span className="min-w-0">
            <span className={cx("block truncate font-medium", !scenario.enabled && "text-muted")} dir="auto">{scenario.name}</span>
            {(description || scenario.origin) && (
              <span className="block truncate text-xs text-faint" dir="auto">{description || scenario.origin}</span>
            )}
          </span>
        </button>
        <div className="flex shrink-0 items-center">
          <IconButton label={`Run “${scenario.name}” only`} onClick={onRun} disabled={running}>
            {running ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />}
          </IconButton>
          <IconButton label={`Edit “${scenario.name}”`} onClick={onEdit}><Pencil className="h-4 w-4" aria-hidden="true" /></IconButton>
          <IconButton label={`Delete “${scenario.name}”`} onClick={onDelete}><Trash2 className="h-4 w-4" aria-hidden="true" /></IconButton>
        </div>
      </div>
      {open && (
        <div className="ml-12 mt-2">
          {!preview && <Spinner />}
          {preview && !preview.ok && <p className="text-xs text-red-700 dark:text-red-400">{preview.error}</p>}
          {preview && preview.ok && (
            <ol className="list-decimal space-y-0.5 pl-5 font-mono text-xs text-muted">
              {preview.steps.map((s, i) => <li key={i} dir="auto" className="break-words">{s}</li>)}
            </ol>
          )}
          {scenario.origin && <p className="mt-1 text-xs text-faint">Origin: <span className="font-mono" dir="auto">{scenario.origin}</span></p>}
        </div>
      )}
    </li>
  );
}

export default function ScenariosTab({ project }: { project: Project }) {
  const { meta } = useApp();
  const navigate = useNavigate();
  const scenarios = useAsync(() => api.scenarios(project.id), [project.id]);
  const [editing, setEditing] = useState<{ scenario: Scenario | null } | null>(null);
  const [deleting, setDeleting] = useState<Scenario | null>(null);
  const [suggesting, setSuggesting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const toggle = async (s: Scenario, enabled: boolean) => {
    scenarios.setData((list) => list?.map((x) => (x.id === s.id ? { ...x, enabled } : x)));
    try {
      await api.updateScenario(s.id, { enabled });
    } catch (e) {
      setActionError((e as Error).message);
      void scenarios.reload();
    }
  };
  const runOne = async (s: Scenario) => {
    setRunningId(s.id);
    setActionError(null);
    try {
      const run = await api.startRun(project.id, { scenario_ids: [s.id] });
      navigate(`/runs/${run.id}`);
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setRunningId(null);
    }
  };
  const runAll = useAction(async () => {
    const run = await api.startRun(project.id);
    navigate(`/runs/${run.id}`);
  });
  const del = useAction(async (id: string) => {
    await api.deleteScenario(id);
    setDeleting(null);
    void scenarios.reload();
  });

  const grouped = useMemo(() => {
    const list = scenarios.data || [];
    const known = new Set(GROUPS.map((g) => g.source));
    const groups = GROUPS.map((g) => ({ ...g, items: list.filter((s) => s.source === g.source) }));
    const other = list.filter((s) => !known.has(s.source));
    if (other.length) groups.push({ source: "other", help: "Other scenarios.", items: other });
    return groups;
  }, [scenarios.data]);
  const enabledCount = (scenarios.data || []).filter((s) => s.enabled).length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">
          {scenarios.data ? `${scenarios.data.length} scenarios, ${enabledCount} enabled. A run executes every enabled scenario.` : ""}
        </p>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setSuggesting(true)}
            disabled={!meta?.text_ai}
            title={meta?.text_ai ? undefined : "Needs a text model: add one in Settings → Models"}
          >
            <Sparkles className="h-4 w-4" aria-hidden="true" /> Suggest with AI
          </button>
          <button type="button" className="btn-secondary" onClick={() => setEditing({ scenario: null })}>
            <Plus className="h-4 w-4" aria-hidden="true" /> New scenario
          </button>
          <button type="button" className="btn-primary" onClick={() => runAll.run()} disabled={runAll.pending || enabledCount === 0 || !project.base_url}>
            {runAll.pending ? <Spinner /> : <Play className="h-4 w-4" aria-hidden="true" />} Run enabled
          </button>
        </div>
      </div>
      {meta && !meta.text_ai && (
        <p className="rounded-md bg-raised px-3 py-2 text-xs text-muted">
          AI suggestions need a text model. LeanQA works fully without one; to enable suggestions add a model in{" "}
          <Link to="/settings/models" className="kbd-link">Settings → Models</Link>.
        </p>
      )}
      {notice && <p className="rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-300" role="status">{notice}</p>}
      <ErrorBox message={actionError || runAll.error} />
      <ErrorBox message={scenarios.error} onRetry={scenarios.reload} />
      {scenarios.loading && !scenarios.data && <Loading />}
      {scenarios.data && scenarios.data.length === 0 && (
        <Empty icon={<ListChecks className="h-10 w-10" aria-hidden="true" />} title="No scenarios" action={<button type="button" className="btn-primary" onClick={() => setEditing({ scenario: null })}>New scenario</button>}>
          Re-analyse the project to recreate the smart checks, or write your own scenario.
        </Empty>
      )}
      {grouped.filter((g) => g.items.length > 0).map((g) => (
        <section key={g.source} className="card" aria-labelledby={`g-${g.source}`}>
          <div className="border-b border-line px-4 py-2.5">
            <h3 id={`g-${g.source}`} className="text-sm font-semibold">
              {SOURCE_LABEL[g.source] ?? "Other"} <span className="font-normal text-faint">({g.items.length})</span>
            </h3>
            <p className="text-xs text-faint">{g.help}</p>
          </div>
          <ul className="divide-y divide-line">
            {g.items.map((s) => (
              <ScenarioRow
                key={s.id}
                scenario={s}
                running={runningId === s.id}
                onToggle={(v) => void toggle(s, v)}
                onEdit={() => setEditing({ scenario: s })}
                onDelete={() => setDeleting(s)}
                onRun={() => void runOne(s)}
              />
            ))}
          </ul>
        </section>
      ))}
      <ScenarioEditor
        projectId={project.id}
        scenario={editing?.scenario ?? null}
        open={!!editing}
        onClose={() => setEditing(null)}
        onSaved={() => void scenarios.reload()}
      />
      <SuggestDialog
        projectId={project.id}
        open={suggesting}
        onClose={() => setSuggesting(false)}
        onDone={(n) => {
          setNotice(`${n} scenario${n === 1 ? "" : "s"} suggested and added under “AI suggestions”.`);
          void scenarios.reload();
        }}
      />
      <ConfirmDialog
        open={!!deleting}
        title="Delete this scenario?"
        message={<>“<span dir="auto">{deleting?.name}</span>” will be removed. Generated scenarios come back when the project is re-analysed.</>}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && del.run(deleting.id)}
        pending={del.pending}
        error={del.error}
      />
    </div>
  );
}
