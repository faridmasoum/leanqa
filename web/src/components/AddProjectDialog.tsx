import { type FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { CheckCircle2, ChevronRight, Folder, FolderOpen, Home, Sparkles } from "lucide-react";
import { api, errorMessage, type FsListing, type Project } from "../api";
import { useAction } from "../lib/hooks";
import { Dialog, ErrorBox, Spinner, cx } from "./ui";

function splitPath(path: string): { name: string; path: string }[] {
  const windows = /^[A-Za-z]:\\/.test(path);
  const sep = windows ? "\\" : "/";
  const parts = path.split(sep).filter(Boolean);
  const crumbs: { name: string; path: string }[] = [];
  let acc = windows ? "" : "/";
  if (!windows) crumbs.push({ name: "/", path: "/" });
  parts.forEach((part, i) => {
    acc = windows ? (i === 0 ? `${part}\\` : `${acc}${acc.endsWith("\\") ? "" : "\\"}${part}`) : `${acc}${acc.endsWith("/") ? "" : "/"}${part}`;
    crumbs.push({ name: part, path: acc });
  });
  return crumbs;
}

export function FolderPicker({ value, onChange }: { value: string; onChange: (path: string) => void }) {
  const [listing, setListing] = useState<FsListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [manual, setManual] = useState("");

  const open = async (path?: string) => {
    setLoading(true);
    try {
      const result = await api.fs(path);
      setListing(result);
      setManual(result.path);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void open(value || undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const selected = listing && value === listing.path;

  return (
    <div className="rounded-md border border-line">
      <div className="flex gap-2 border-b border-line p-2">
        <label htmlFor="manual-path" className="sr-only">Folder path</label>
        <input
          id="manual-path"
          className="input font-mono text-xs"
          value={manual}
          onChange={(e) => setManual(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              if (manual.trim()) void open(manual.trim());
            }
          }}
          placeholder="/path/to/your/project"
          dir="auto"
        />
        <button type="button" className="btn-secondary" onClick={() => manual.trim() && void open(manual.trim())}>Go</button>
      </div>
      {listing && (
        <nav aria-label="Folder path" className="flex flex-wrap items-center gap-0.5 border-b border-line px-2 py-1.5 text-xs">
          <button type="button" className="btn-ghost btn-sm px-1" onClick={() => open()} aria-label="Home folder">
            <Home className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          {splitPath(listing.path).map((crumb, i, all) => (
            <span key={crumb.path} className="flex items-center gap-0.5">
              {i > 0 && <ChevronRight className="h-3 w-3 text-faint" aria-hidden="true" />}
              <button
                type="button"
                className={cx("rounded px-1 py-0.5 hover:bg-raised", i === all.length - 1 && "font-semibold")}
                onClick={() => open(crumb.path)}
                dir="auto"
              >
                {crumb.name}
              </button>
            </span>
          ))}
        </nav>
      )}
      <div className="h-56 overflow-y-auto p-1" aria-busy={loading}>
        {error && <div className="p-2"><ErrorBox message={error} /></div>}
        {loading && !listing && <div className="flex items-center gap-2 p-3 text-muted"><Spinner /> Reading folder…</div>}
        {listing && (
          <ul className="space-y-0.5">
            {listing.parent && (
              <li>
                <button type="button" className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-raised" onClick={() => open(listing.parent ?? undefined)}>
                  <FolderOpen className="h-4 w-4 text-faint" aria-hidden="true" /> ..
                </button>
              </li>
            )}
            {listing.folders.length === 0 && <li className="px-2 py-3 text-sm text-faint">No sub-folders here.</li>}
            {listing.folders.map((folder) => (
              <li key={folder.path}>
                <button
                  type="button"
                  className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-raised"
                  onClick={() => open(folder.path)}
                >
                  <Folder className="h-4 w-4 shrink-0 text-accent" aria-hidden="true" />
                  <span className="truncate" dir="auto">{folder.name}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      {listing && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line p-2">
          <div className="min-w-0 text-xs">
            {listing.looks_like_project ? (
              <span className="inline-flex items-center gap-1 text-emerald-700 dark:text-emerald-400">
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" /> This looks like a project folder
              </span>
            ) : (
              <span className="text-faint">No project files (package.json, pyproject.toml, …) in this folder</span>
            )}
          </div>
          <button
            type="button"
            className={selected ? "btn-secondary" : "btn-primary"}
            onClick={() => onChange(selected ? "" : listing.path)}
            aria-pressed={!!selected}
          >
            {selected ? <><CheckCircle2 className="h-4 w-4" aria-hidden="true" /> Selected</> : "Use this folder"}
          </button>
        </div>
      )}
    </div>
  );
}

function Detected({ project }: { project: Project }) {
  const a = project.analysis || {};
  const languages = Object.entries(a.languages || {}).sort((x, y) => y[1] - x[1]).map(([name]) => name);
  const stack = [...(a.frameworks || []), ...languages];
  const imported = a.tests?.scenarios?.length ?? 0;
  const rows: [string, string][] = [
    ["Stack", stack.length ? stack.join(", ") : project.path ? "Nothing recognised" : "Not analysed (URL only)"],
    ["Test frameworks", (a.test_frameworks || []).join(", ") || "None found"],
    ["Start command", project.start_command || "None detected"],
    ["Base URL", project.base_url || "Not set yet"],
    ["Routes found in code", String(a.routes?.length ?? 0)],
    ["Tests imported as scenarios", `${imported}${a.tests?.e2e_files?.length ? ` from ${a.tests.e2e_files.length} file(s)` : ""}`],
  ];
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-emerald-700 dark:text-emerald-400">
        <CheckCircle2 className="h-5 w-5" aria-hidden="true" />
        <span className="font-semibold" dir="auto">{project.name} was added</span>
      </div>
      <dl className="divide-y divide-line rounded-md border border-line">
        {rows.map(([label, value]) => (
          <div key={label} className="grid grid-cols-3 gap-2 px-3 py-2 text-sm">
            <dt className="text-muted">{label}</dt>
            <dd className="col-span-2 break-words font-medium" dir="auto">{value}</dd>
          </div>
        ))}
      </dl>
      {!project.base_url && (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          LeanQA needs the address of the running app before it can test. Set the base URL on the project page.
        </p>
      )}
    </div>
  );
}

export default function AddProjectDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: () => void }) {
  const navigate = useNavigate();
  const [path, setPath] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [name, setName] = useState("");
  const [created, setCreated] = useState<Project | null>(null);
  const create = useAction(async () => {
    const project = await api.createProject({ path: path || undefined, base_url: baseUrl.trim() || undefined, name: name.trim() || undefined });
    setCreated(project);
    onCreated();
    return project;
  });
  const start = useAction(async (id: string) => {
    const run = await api.startRun(id);
    navigate(`/runs/${run.id}`);
  });

  useEffect(() => {
    if (open) {
      setPath("");
      setBaseUrl("");
      setName("");
      setCreated(null);
      create.setError(null);
      start.setError(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const urlInvalid = baseUrl.trim() !== "" && !/^https?:\/\/\S+$/i.test(baseUrl.trim());
  const canSubmit = (path || baseUrl.trim()) && !urlInvalid && !create.pending;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (canSubmit) void create.run();
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={created ? "Project added" : "Add a project"}
      size="lg"
      footer={
        created ? (
          <>
            <button type="button" className="btn-secondary" onClick={() => navigate(`/projects/${created.id}`)}>Open project</button>
            <button type="button" className="btn-primary" disabled={!created.base_url || start.pending} onClick={() => start.run(created.id)}>
              {start.pending && <Spinner />} Run tests now
            </button>
          </>
        ) : (
          <>
            <button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
            <button type="submit" form="add-project" className="btn-primary" disabled={!canSubmit}>
              {create.pending && <Spinner />} {create.pending ? "Analysing…" : "Add project"}
            </button>
          </>
        )
      }
    >
      {created ? (
        <>
          <Detected project={created} />
          {start.error && <div className="mt-3"><ErrorBox message={start.error} /></div>}
        </>
      ) : (
        <form id="add-project" onSubmit={submit} className="space-y-4">
          <p className="text-sm text-muted">
            Choose the source folder, the address of the running app, or both. With a folder LeanQA reads your code to
            find routes, the start command and existing tests. With only a URL it tests what it can reach.
          </p>
          <div>
            <div className="label">Source folder <span className="font-normal text-faint">(optional)</span></div>
            <FolderPicker value={path} onChange={setPath} />
            <p className="help" dir="auto">{path ? <>Selected: <span className="font-mono">{path}</span></> : "No folder selected."}</p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="base-url">
                Base URL {path ? <span className="font-normal text-faint">(optional, detected from the code)</span> : null}
              </label>
              <input
                id="base-url"
                className="input"
                type="url"
                inputMode="url"
                placeholder="http://localhost:3000"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                aria-invalid={urlInvalid}
                aria-describedby="base-url-help"
              />
              <p id="base-url-help" className={cx("help", urlInvalid && "text-red-600 dark:text-red-400")}>
                {urlInvalid ? "Start with http:// or https://" : "Where the app answers when it is running."}
              </p>
            </div>
            <div>
              <label className="label" htmlFor="project-name">Name <span className="font-normal text-faint">(optional)</span></label>
              <input id="project-name" className="input" dir="auto" value={name} onChange={(e) => setName(e.target.value)} placeholder="Defaults to the folder or host name" />
            </div>
          </div>
          <ErrorBox message={create.error} />
        </form>
      )}
    </Dialog>
  );
}
