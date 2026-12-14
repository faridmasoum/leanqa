import { type FormEvent, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Pencil, Plus, Trash2 } from "lucide-react";
import {
  api, type AiMode, type EditableSettings, type Model, type ModelInput, type ModelKind, type Permission,
} from "../api";
import {
  ConfirmDialog, Dialog, ErrorBox, IconButton, Loading, PageHeader, Section, Spinner, Tabs, Time, Toggle, cx,
} from "../components/ui";
import { useApp } from "../context";
import { useAction, useAsync, useDocumentTitle } from "../lib/hooks";

type Tab = "general" | "models" | "permissions";
const TABS: { id: Tab; label: string }[] = [
  { id: "general", label: "General" },
  { id: "models", label: "Models" },
  { id: "permissions", label: "Permissions" },
];

const AI_MODES: { id: AiMode; label: string; help: string }[] = [
  { id: "off", label: "Off", help: "Never calls a model; everything runs on local methods only." },
  { id: "minimal", label: "Minimal", help: "Calls a model only when local methods are not confident, for example to find a moved button." },
  { id: "full", label: "Full", help: "Like minimal, plus a vision review of how each page looks." },
];

function General() {
  const { reloadMeta } = useApp();
  const settings = useAsync(() => api.settings(), []);
  const [form, setForm] = useState<EditableSettings | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    const s = settings.data;
    if (s) {
      setForm({
        ai_mode: s.ai_mode, ai_budget_usd: s.ai_budget_usd, headless: s.headless, extension: s.extension, show_bar: s.show_bar ?? true,
        lock_input: s.lock_input ?? true,
        max_parallel: s.max_parallel, agent_help: s.agent_help, step_timeout_ms: s.step_timeout_ms, trace: s.trace,
        record_video: s.record_video, real_input: s.real_input ?? true, click_links: s.click_links ?? true,
      });
    }
  }, [settings.data]);
  const save = useAction(async () => {
    if (!form) return;
    settings.setData(await api.saveSettings(form));
    reloadMeta();
    setSaved(true);
    window.setTimeout(() => setSaved(false), 2000);
  });

  if (settings.error) return <ErrorBox message={settings.error} onRetry={settings.reload} />;
  if (!form) return <Loading />;
  const set = <K extends keyof EditableSettings>(key: K, value: EditableSettings[K]) => setForm((f) => (f ? { ...f, [key]: value } : f));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void save.run();
  };

  return (
    <form className="space-y-4" onSubmit={submit}>
      <Section title="AI">
        <fieldset>
          <legend className="label">AI mode</legend>
          <div className="grid gap-2 sm:grid-cols-3">
            {AI_MODES.map((m) => (
              <label
                key={m.id}
                className={cx(
                  "cursor-pointer rounded-md border p-3 text-sm transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent",
                  form.ai_mode === m.id ? "border-accent bg-accent/5" : "border-line hover:bg-raised",
                )}
              >
                <input type="radio" name="ai_mode" value={m.id} checked={form.ai_mode === m.id} onChange={() => set("ai_mode", m.id)} className="sr-only" />
                <span className="font-semibold">{m.label}</span>
                <span className="mt-1 block text-xs text-muted">{m.help}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="budget">AI budget per run (USD)</label>
            <input id="budget" className="input w-40" type="number" min={0} step={0.01} value={form.ai_budget_usd} onChange={(e) => set("ai_budget_usd", Number(e.target.value))} />
            <p className="help">A run stops calling models once it has spent this much.</p>
          </div>
          <div>
            <Toggle checked={form.agent_help} onChange={(v) => set("agent_help", v)} label="Ask the requesting agent as a last resort" />
            <p className="help">When a coding agent started the run and no model could help, LeanQA pauses and asks that agent (or you) a short question.</p>
          </div>
        </div>
      </Section>

      <Section title="Browser and runs">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Toggle checked={form.headless} onChange={(v) => set("headless", v)} label="Hide the Chrome window while testing" />
            <p className="help">Tests run in a hidden window. Progress and the live view stay here in the panel.</p>
          </div>
          <div>
            <Toggle checked={form.show_bar} onChange={(v) => set("show_bar", v)} label="Show the testing bar on the site" disabled={form.headless || !form.extension} />
            <p className="help">A bar in the tested page with progress and Pause / Cancel buttons. When it is off, progress shows only here in the panel. Needs a visible window and the companion extension.</p>
          </div>
          <div>
            <Toggle checked={form.lock_input} onChange={(v) => set("lock_input", v)} label="Keep the test window watch-only during a run" disabled={form.headless} />
            <p className="help">You can watch the test, but your mouse, wheel and keyboard do not reach its tab, so they cannot disturb it. Pause the run here to use the window; it is yours again when the run ends.</p>
          </div>
          <div>
            <Toggle checked={form.extension} onChange={(v) => set("extension", v)} label="Load the companion extension" />
            <p className="help">Draws the testing bar and records clicks as scenarios. Each project keeps one Chrome window, reused by all its runs.</p>
          </div>
          <div>
            <label className="label" htmlFor="parallel">Max parallel runs</label>
            <input id="parallel" className="input w-28" type="number" min={1} max={16} value={form.max_parallel} onChange={(e) => set("max_parallel", Math.max(1, Number(e.target.value) || 1))} />
            <p className="help">More runs wait in the queue.</p>
          </div>
          <div>
            <label className="label" htmlFor="timeout">Step timeout (ms)</label>
            <input id="timeout" className="input w-32" type="number" min={500} step={500} value={form.step_timeout_ms} onChange={(e) => set("step_timeout_ms", Number(e.target.value) || 8000)} />
            <p className="help">How long one step may wait for an element before it fails.</p>
          </div>
          <div>
            <Toggle checked={form.trace} onChange={(v) => set("trace", v)} label="Keep a trace of failed scenarios" />
            <p className="help">A Playwright trace file (timeline, DOM snapshots, network) for each failed scenario.</p>
          </div>
          <div>
            <Toggle checked={form.record_video} onChange={(v) => set("record_video", v)} label="Record video" />
            <p className="help">Larger artifacts; useful when a failure is hard to reproduce.</p>
          </div>
          <div>
            <Toggle checked={form.real_input} onChange={(v) => set("real_input", v)} label="Use the mouse and wheel like a person" />
            <p className="help">The mouse moves to what it clicks and pages scroll with the wheel. Some front-end frameworks only react to real pointer and wheel events. Off: instant clicks and script scrolling (a little faster).</p>
          </div>
          <div>
            <Toggle checked={form.click_links} onChange={(v) => set("click_links", v)} label="Open pages by clicking their link" />
            <p className="help">Pages are reached by clicking the link that leads there, as a person would; client-side routers only work that way. Off: every page is opened by its address. Each project can override both.</p>
          </div>
        </div>
      </Section>
      <div className="flex items-center gap-3">
        <button type="submit" className="btn-primary" disabled={save.pending}>{save.pending && <Spinner />} Save settings</button>
        {saved && <span className="text-sm text-emerald-700 dark:text-emerald-400" role="status">Saved</span>}
      </div>
      <ErrorBox message={save.error} />
    </form>
  );
}

const PRESETS: { name: string; base_url: string }[] = [
  { name: "Google Gemini", base_url: "https://generativelanguage.googleapis.com/v1beta/openai" },
  { name: "OpenAI", base_url: "https://api.openai.com/v1" },
  { name: "OpenRouter", base_url: "https://openrouter.ai/api/v1" },
  { name: "Groq", base_url: "https://api.groq.com/openai/v1" },
  { name: "DeepSeek", base_url: "https://api.deepseek.com/v1" },
  { name: "Mistral", base_url: "https://api.mistral.ai/v1" },
  { name: "Ollama (local)", base_url: "http://localhost:11434/v1" },
  { name: "LM Studio (local)", base_url: "http://localhost:1234/v1" },
];

const EMPTY_MODEL: ModelInput = { name: "", kind: "text", base_url: "", api_key: "", model: "", price_in: 0, price_out: 0, enabled: true };

function ModelDialog({ model, open, onClose, onSaved }: { model: Model | null; open: boolean; onClose: () => void; onSaved: () => void }) {
  const [form, setForm] = useState<ModelInput>(EMPTY_MODEL);
  useEffect(() => {
    if (!open) return;
    setForm(model ? { name: model.name, kind: model.kind, base_url: model.base_url, api_key: "", model: model.model, price_in: model.price_in, price_out: model.price_out, enabled: model.enabled } : EMPTY_MODEL);
  }, [open, model]);
  const save = useAction(async () => {
    if (model) await api.updateModel(model.id, form);
    else await api.addModel(form);
    onSaved();
    onClose();
  });
  useEffect(() => {
    if (open) save.setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const set = <K extends keyof ModelInput>(key: K, value: ModelInput[K]) => setForm((f) => ({ ...f, [key]: value }));
  const local = /localhost|127\.0\.0\.1|host\.docker\.internal/.test(form.base_url);
  const valid = form.name.trim() && form.base_url.trim() && form.model.trim();

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={model ? "Edit model" : "Add a model"}
      size="lg"
      footer={
        <>
          <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form="model-form" className="btn-primary" disabled={!valid || save.pending}>{save.pending && <Spinner />} Save</button>
        </>
      }
    >
      <form
        id="model-form"
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) void save.run();
        }}
      >
        {!model && (
          <div>
            <div className="label">Provider preset</div>
            <div className="flex flex-wrap gap-1.5">
              {PRESETS.map((p) => (
                <button
                  key={p.name}
                  type="button"
                  className={cx("btn-sm btn", form.base_url === p.base_url ? "border-accent bg-accent/10 text-accent" : "border-line bg-surface text-muted hover:bg-raised")}
                  onClick={() => setForm((f) => ({ ...f, base_url: p.base_url, name: f.name || p.name }))}
                >
                  {p.name}
                </button>
              ))}
            </div>
            <p className="help">Any OpenAI-compatible endpoint works. A preset only fills in the address.</p>
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="m-name">Display name</label>
            <input id="m-name" className="input" value={form.name} onChange={(e) => set("name", e.target.value)} required />
          </div>
          <div>
            <label className="label" htmlFor="m-kind">Used for</label>
            <select id="m-kind" className="input" value={form.kind} onChange={(e) => set("kind", e.target.value as ModelKind)}>
              <option value="text">Text (finding elements, planning)</option>
              <option value="vision">Vision (looking at screenshots)</option>
              <option value="both">Both</option>
            </select>
          </div>
          <div className="sm:col-span-2">
            <label className="label" htmlFor="m-url">Base URL</label>
            <input id="m-url" className="input font-mono text-xs" type="url" value={form.base_url} onChange={(e) => set("base_url", e.target.value)} placeholder="https://…/v1" required />
          </div>
          <div>
            <label className="label" htmlFor="m-model">Model id</label>
            <input id="m-model" className="input font-mono text-xs" value={form.model} onChange={(e) => set("model", e.target.value)} placeholder="as listed by the provider" required />
          </div>
          <div>
            <label className="label" htmlFor="m-key">API key</label>
            <input
              id="m-key"
              className="input font-mono text-xs"
              type="password"
              autoComplete="off"
              value={form.api_key}
              onChange={(e) => set("api_key", e.target.value)}
              placeholder={model ? `leave empty to keep ${model.api_key || "the current key"}` : local ? "not needed for local servers" : ""}
            />
          </div>
          <div>
            <label className="label" htmlFor="m-pin">Price in (USD per 1M tokens)</label>
            <input id="m-pin" className="input" type="number" min={0} step="any" value={form.price_in} onChange={(e) => set("price_in", Number(e.target.value))} />
          </div>
          <div>
            <label className="label" htmlFor="m-pout">Price out (USD per 1M tokens)</label>
            <input id="m-pout" className="input" type="number" min={0} step="any" value={form.price_out} onChange={(e) => set("price_out", Number(e.target.value))} />
          </div>
        </div>
        <p className="help">Prices decide the order of the ladder and the cost shown in Analytics. Copy them from the provider’s pricing page; leave 0 for free or local models.</p>
        <Toggle checked={form.enabled} onChange={(v) => set("enabled", v)} label="Enabled" />
        <ErrorBox message={save.error} />
      </form>
    </Dialog>
  );
}

function ModelRow({ model, onEdit, onDelete, onToggle }: { model: Model; onEdit: () => void; onDelete: () => void; onToggle: (v: boolean) => void }) {
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const run = useAction(async () => {
    const r = await api.testModel(model.id);
    setTest({ ok: r.ok, text: r.ok ? `Replied: ${r.reply ?? "ok"}` : r.error ?? "failed" });
  });
  const env = model.source === "env";
  return (
    <tr>
      <td>
        <div className="font-medium" dir="auto">{model.name}</div>
        {env && <span className="mt-0.5 inline-block rounded bg-raised px-1.5 py-0.5 font-mono text-[11px] text-muted" title="Defined in the environment (.env); edit it there">.env</span>}
      </td>
      <td className="capitalize">{model.kind}</td>
      <td className="font-mono text-xs">{model.model}</td>
      <td className="max-w-[16rem] truncate font-mono text-xs text-muted" title={model.base_url}>{model.base_url}</td>
      <td className="whitespace-nowrap text-right tabular-nums text-xs">${model.price_in} / ${model.price_out}</td>
      <td><Toggle checked={model.enabled} onChange={onToggle} label={`Enable ${model.name}`} hideLabel disabled={env} /></td>
      <td>
        <div className="flex items-center justify-end gap-1">
          <button type="button" className="btn-secondary btn-sm" onClick={() => run.run()} disabled={run.pending}>{run.pending && <Spinner className="h-3 w-3" />} Test</button>
          {!env && (
            <>
              <IconButton label={`Edit ${model.name}`} onClick={onEdit}><Pencil className="h-4 w-4" aria-hidden="true" /></IconButton>
              <IconButton label={`Delete ${model.name}`} onClick={onDelete}><Trash2 className="h-4 w-4" aria-hidden="true" /></IconButton>
            </>
          )}
        </div>
        {(test || run.error) && (
          <div className={cx("mt-1 max-w-xs break-words text-right text-xs", test?.ok ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400")} role="status">
            {run.error || test?.text}
          </div>
        )}
      </td>
    </tr>
  );
}

function Models() {
  const { reloadMeta } = useApp();
  const models = useAsync(() => api.models(), []);
  const [editing, setEditing] = useState<{ model: Model | null } | null>(null);
  const [deleting, setDeleting] = useState<Model | null>(null);
  const [error, setError] = useState<string | null>(null);
  const changed = () => {
    void models.reload();
    reloadMeta();
  };
  const del = useAction(async (id: string) => {
    await api.deleteModel(id);
    setDeleting(null);
    changed();
  });
  const toggle = async (m: Model, enabled: boolean) => {
    try {
      models.setData(await api.updateModel(m.id, { enabled }));
      reloadMeta();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="space-y-4">
      <section className="card p-4 text-sm text-muted">
        <h2 className="mb-1 text-sm font-semibold text-ink">The AI ladder</h2>
        <p>
          LeanQA tries the cheapest model first and only climbs to a more expensive one when an answer is unusable.
          Most runs need no model at all. Models are listed cheapest first; this order is the ladder.
        </p>
      </section>
      <div className="flex justify-end">
        <button type="button" className="btn-primary" onClick={() => setEditing({ model: null })}><Plus className="h-4 w-4" aria-hidden="true" /> Add model</button>
      </div>
      <ErrorBox message={models.error || error} onRetry={models.reload} />
      {models.loading && !models.data && <Loading />}
      {models.data && models.data.length === 0 && (
        <div className="rounded-lg border border-dashed border-line p-6 text-center text-sm text-muted">
          No models configured. LeanQA still works: AI-only features (healing moved elements with a model, suggestions, vision review) are skipped.
        </div>
      )}
      {models.data && models.data.length > 0 && (
        <div className="card overflow-x-auto">
          <table className="table-base">
            <thead>
              <tr>
                <th scope="col">Name</th><th scope="col">Kind</th><th scope="col">Model id</th><th scope="col">Base URL</th>
                <th scope="col" className="text-right">Price in / out</th><th scope="col">Enabled</th><th scope="col"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {models.data.map((m) => (
                <ModelRow key={m.id} model={m} onEdit={() => setEditing({ model: m })} onDelete={() => setDeleting(m)} onToggle={(v) => void toggle(m, v)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ModelDialog model={editing?.model ?? null} open={!!editing} onClose={() => setEditing(null)} onSaved={changed} />
      <ConfirmDialog
        open={!!deleting}
        title="Delete this model?"
        message={<>“{deleting?.name}” will be removed from the ladder.</>}
        onClose={() => setDeleting(null)}
        onConfirm={() => deleting && del.run(deleting.id)}
        pending={del.pending}
        error={del.error}
      />
    </div>
  );
}

const KIND_TEXT: Record<string, string> = { run_command: "Start the app", submit_forms: "Submit forms" };

function Permissions() {
  const list = useAsync(async () => {
    const [allowed, denied] = await Promise.all([api.permissions("allowed"), api.permissions("denied")]);
    return [...allowed, ...denied].filter((p) => p.remember).sort((a, b) => b.created_at - a.created_at);
  }, []);
  const forget = useAction(async (p: Permission) => {
    await api.forgetPermission(p.id);
    list.setData((l) => l?.filter((x) => x.id !== p.id));
  });
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted">
        Decisions you asked LeanQA to remember. Forget one and LeanQA asks again the next time.
      </p>
      <ErrorBox message={list.error || forget.error} onRetry={list.reload} />
      {list.loading && !list.data && <Loading />}
      {list.data && list.data.length === 0 && (
        <div className="rounded-lg border border-dashed border-line p-6 text-center text-sm text-muted">
          No remembered decisions. Choose “Always allow for this project” on a permission request to add one.
        </div>
      )}
      {list.data && list.data.length > 0 && (
        <div className="card overflow-x-auto">
          <table className="table-base">
            <thead><tr><th scope="col">Project</th><th scope="col">Action</th><th scope="col">Detail</th><th scope="col">Decision</th><th scope="col">When</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {list.data.map((p) => (
                <tr key={p.id}>
                  <td dir="auto">{p.project_name || p.project_id}</td>
                  <td>{KIND_TEXT[p.kind] ?? p.kind}</td>
                  <td className="max-w-md break-words text-xs" dir="auto">{p.detail}</td>
                  <td>
                    <span className={cx("rounded px-1.5 py-0.5 text-xs font-medium", p.status === "allowed" ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300" : "bg-red-100 text-red-800 dark:bg-red-500/15 dark:text-red-300")}>
                      {p.status === "allowed" ? "Always allow" : "Always deny"}
                    </span>
                  </td>
                  <td className="whitespace-nowrap text-xs"><Time ts={p.created_at} /></td>
                  <td className="text-right"><button type="button" className="btn-secondary btn-sm" onClick={() => forget.run(p)} disabled={forget.pending}>Forget</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function SettingsPage() {
  useDocumentTitle("Settings");
  const { tab } = useParams();
  const navigate = useNavigate();
  const current: Tab = (TABS.some((t) => t.id === tab) ? tab : "general") as Tab;
  return (
    <>
      <PageHeader title="Settings" subtitle="Saved on this machine; they apply to every project." />
      <Tabs label="Settings sections" tabs={TABS} value={current} onChange={(t) => navigate(t === "general" ? "/settings" : `/settings/${t}`)} />
      <div className="mt-4" role="tabpanel">
        {current === "general" && <General />}
        {current === "models" && <Models />}
        {current === "permissions" && <Permissions />}
      </div>
    </>
  );
}
