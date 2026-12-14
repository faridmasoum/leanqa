import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Gauge, SkipForward, TimerReset, TriangleAlert } from "lucide-react";
import {
  api, errorMessage, type LoadChange, type LoadLive, type LoadPoint, type LoadResult, type LoadStats, type RunDetail,
} from "../api";
import { useLiveEvents, useOnReconnect } from "../live";
import { duration, num } from "../lib/format";
import { ErrorBox, Spinner, cx } from "./ui";

// --- numbers ------------------------------------------------------------------------------------------------------

const ms = (v: number | null | undefined) => (v === null || v === undefined ? "–" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${Math.round(v)} ms`);
const rate = (v: number | null | undefined) => (v === null || v === undefined ? "–" : v === 0 ? "0%" : v < 0.001 ? "<0.1%" : `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}%`);
const secs = (t: number) => (t < 60 ? `${t}s` : `${Math.floor(t / 60)}m${(t % 60).toString().padStart(2, "0")}s`);

/** A rounded top for an axis: 1, 2, 5 × 10^n. */
function niceMax(value: number): number {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 5, 10]) if (value <= step * power) return step * power;
  return 10 * power;
}

function useWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

// --- one chart: a single measure over time ------------------------------------------------------------------------

type Measure = {
  key: "users" | "rps" | "p95_ms" | "error_rate";
  title: string;
  format: (v: number | null) => string;
  axis: (v: number) => string;
};

const MEASURES: Measure[] = [
  { key: "users", title: "Visitors", format: (v) => (v === null ? "–" : num(v)), axis: (v) => num(v) },
  { key: "rps", title: "Requests per second", format: (v) => (v === null ? "–" : v.toFixed(1)), axis: (v) => num(v) },
  { key: "p95_ms", title: "Response time (p95)", format: ms, axis: (v) => (v >= 1000 ? `${v / 1000}s` : `${v} ms`) },
  { key: "error_rate", title: "Failed requests", format: rate, axis: (v) => `${+(v * 100).toFixed(1)}%` },
];

const HEIGHT = 132;
const PAD = { top: 8, right: 8, bottom: 20, left: 40 };

function LineChart({ measure, points, end, marks, threshold, hoverT, onHover }: {
  measure: Measure;
  points: LoadPoint[];
  end: number;
  marks: number[];
  threshold?: number | null;
  hoverT: number | null;
  onHover: (t: number | null) => void;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const values = points.map((p) => p[measure.key]);
  const present = values.filter((v): v is number => v !== null && v !== undefined);
  const top = niceMax(Math.max(...present, (threshold ?? 0) * 1.25, measure.key === "error_rate" ? 0.01 : 1));
  const plotW = Math.max(10, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const span = Math.max(1, end);
  const x = (t: number) => PAD.left + (t / span) * plotW;
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;

  // A gap where a second had no answer to measure (p95 of no requests).
  const path = useMemo(() => {
    let d = "";
    let pen = false;
    for (const p of points) {
      const v = p[measure.key];
      if (v === null || v === undefined) {
        pen = false;
        continue;
      }
      d += `${pen ? "L" : "M"}${x(p.t).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    }
    return d;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, measure.key, width, top, span]);

  const hovered = hoverT === null ? null : points.reduce<LoadPoint | null>(
    (best, p) => (best === null || Math.abs(p.t - hoverT) < Math.abs(best.t - hoverT) ? p : best), null);
  const latest = points.length ? points[points.length - 1] : null;
  const shown = hovered ?? latest;
  const shownValue = shown ? shown[measure.key] : null;

  const onMove = (event: React.PointerEvent<SVGRectElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const t = ((event.clientX - box.left) / box.width) * span;
    onHover(Math.max(0, Math.min(span, Math.round(t))));
  };

  const ticks = [0, top / 2, top];
  const summary = present.length
    ? `${measure.title}: from ${measure.format(present[0])} to ${measure.format(present[present.length - 1])}, highest ${measure.format(Math.max(...present))}, over ${secs(span)}`
    : `${measure.title}: no data yet`;

  return (
    <figure className="min-w-0" data-testid={`load-chart-${measure.key}`}>
      <figcaption className="flex items-baseline justify-between gap-2 px-1">
        <span className="text-xs font-medium text-muted">{measure.title}</span>
        <span className="text-sm font-semibold tabular-nums text-ink">
          {measure.format(shownValue ?? null)}
          {shown && <span className="ml-1 text-xs font-normal text-faint">{hovered ? `at ${secs(shown.t)}` : "now"}</span>}
        </span>
      </figcaption>
      <div ref={ref} className="relative">
        {width > 0 && (
          <svg width={width} height={HEIGHT} role="img" aria-label={summary} className="block">
            {ticks.map((v) => (
              <g key={v}>
                <line x1={PAD.left} x2={PAD.left + plotW} y1={y(v)} y2={y(v)} className="stroke-gray-200 dark:stroke-white/10" strokeWidth={1} />
                <text x={PAD.left - 6} y={y(v)} dy="0.32em" textAnchor="end" className="fill-gray-500 text-[10px] tabular-nums dark:fill-gray-400">{measure.axis(v)}</text>
              </g>
            ))}
            {marks.filter((t) => t > 0 && t < span).map((t) => (
              <line key={`m${t}`} x1={x(t)} x2={x(t)} y1={PAD.top} y2={PAD.top + plotH} className="stroke-gray-300 dark:stroke-white/15" strokeWidth={1} strokeDasharray="2 3" />
            ))}
            {threshold ? (
              <g>
                <line x1={PAD.left} x2={PAD.left + plotW} y1={y(threshold)} y2={y(threshold)} className="stroke-gray-500 dark:stroke-gray-400" strokeWidth={1} strokeDasharray="5 4" />
                <text x={PAD.left + plotW} y={y(threshold) - 4} textAnchor="end" className="fill-gray-600 text-[10px] dark:fill-gray-300">limit {measure.format(threshold)}</text>
              </g>
            ) : null}
            <path d={path} fill="none" className="stroke-sky-600 dark:stroke-sky-400" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
            {[0, span / 2, span].map((t, i) => (
              <text key={`x${i}`} x={x(t)} y={HEIGHT - 6} textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"} className="fill-gray-500 text-[10px] tabular-nums dark:fill-gray-400">{secs(Math.round(t))}</text>
            ))}
            {hovered && (
              <g pointerEvents="none">
                <line x1={x(hovered.t)} x2={x(hovered.t)} y1={PAD.top} y2={PAD.top + plotH} className="stroke-gray-400 dark:stroke-gray-500" strokeWidth={1} />
                {hovered[measure.key] !== null && hovered[measure.key] !== undefined && (
                  <circle cx={x(hovered.t)} cy={y(hovered[measure.key] as number)} r={4.5} className="fill-sky-600 stroke-white dark:fill-sky-400 dark:stroke-gray-900" strokeWidth={2} />
                )}
              </g>
            )}
            <rect x={PAD.left} y={0} width={plotW} height={HEIGHT} fill="transparent" onPointerMove={onMove} onPointerLeave={() => onHover(null)} />
          </svg>
        )}
      </div>
    </figure>
  );
}

// --- tiles --------------------------------------------------------------------------------------------------------

function Tile({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: "bad" }) {
  return (
    <div className="min-w-0">
      <div className="text-xs font-medium uppercase tracking-wide text-faint">{label}</div>
      <div className={cx("mt-0.5 text-xl font-semibold tabular-nums", tone === "bad" && "text-red-700 dark:text-red-400")}>{value}</div>
      {sub && <div className="truncate text-xs text-muted">{sub}</div>}
    </div>
  );
}

// --- controls -----------------------------------------------------------------------------------------------------

function Controls({ runId, live, onChanged }: { runId: string; live: LoadLive; onChanged: (c: LoadChange) => void }) {
  const [users, setUsers] = useState("");
  const [rps, setRps] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const send = async (what: string, change: Parameters<typeof api.adjustLoad>[1]) => {
    setPending(what);
    setError(null);
    try {
      const answer = await api.adjustLoad(runId, change);
      onChanged(answer.change);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setPending(null);
    }
  };
  const submitUsers = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(users);
    if (Number.isFinite(n) && n >= 0) void send("users", { users: Math.round(n) });
  };
  const submitRps = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(rps);
    if (Number.isFinite(n) && n > 0) void send("rps", { rps: n });
  };
  const busy = pending !== null;

  return (
    <div className="space-y-2 border-t border-line px-4 py-3" data-testid="load-controls">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
        <form onSubmit={submitUsers} className="flex items-end gap-1.5">
          <label className="text-xs text-muted">
            <span className="block">Hold visitors at</span>
            <input type="number" min={0} inputMode="numeric" className="input mt-0.5 w-24" value={users} placeholder={String(live.users)} onChange={(e) => setUsers(e.target.value)} />
          </label>
          <button type="submit" className="btn-secondary btn-sm" disabled={busy || users === ""}>{pending === "users" ? <Spinner /> : "Set"}</button>
          {live.manual_users !== null && (
            <button type="button" className="btn-ghost btn-sm" disabled={busy} onClick={() => void send("plan", { users: -1 })}>Back to plan</button>
          )}
        </form>
        <form onSubmit={submitRps} className="flex items-end gap-1.5">
          <label className="text-xs text-muted">
            <span className="block">Cap requests/s</span>
            <input type="number" min={0} step="any" className="input mt-0.5 w-24" value={rps} placeholder={live.rps_cap ? String(live.rps_cap) : "no cap"} onChange={(e) => setRps(e.target.value)} />
          </label>
          <button type="submit" className="btn-secondary btn-sm" disabled={busy || rps === ""}>{pending === "rps" ? <Spinner /> : "Cap"}</button>
          {live.rps_cap ? <button type="button" className="btn-ghost btn-sm" disabled={busy} onClick={() => void send("nocap", { rps: 0 })}>No cap</button> : null}
        </form>
        <div className="flex items-end gap-1.5">
          <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={() => void send("extend", { extend_s: 60 })}>
            <TimerReset className="h-3.5 w-3.5" aria-hidden="true" /> 1 min longer
          </button>
          <button type="button" className="btn-secondary btn-sm" disabled={busy || live.stage >= live.stages} onClick={() => void send("next", { next_stage: true })}>
            <SkipForward className="h-3.5 w-3.5" aria-hidden="true" /> Next stage
          </button>
        </div>
      </div>
      <p className="text-xs text-faint">Pause, Resume and Cancel above work as for any run. A change made here is reported to the agent that started the test.</p>
      <ErrorBox message={error} />
    </div>
  );
}

// --- the result ---------------------------------------------------------------------------------------------------

function ResultDetails({ result }: { result: LoadResult }) {
  return (
    <div className="space-y-3 border-t border-line px-4 py-3">
      {result.broke && (
        <p className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300" data-testid="load-broke">
          <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>Breaking point: stage {result.broke.stage}, {num(result.broke.users)} visitors ({result.broke.why}); {result.broke.rps} req/s, p95 {ms(result.broke.p95_ms)}, {rate(result.broke.error_rate)} failed.</span>
        </p>
      )}
      {result.rate_limited && (
        <p className="text-sm text-muted">
          Rate limited (HTTP 429) from {secs(result.rate_limited.at_s)} at {num(result.rate_limited.users)} visitors, after about {result.rate_limited.rps_before} req/s
          {Object.keys(result.rate_limited.headers).length > 0 && (
            <span className="font-mono text-xs"> ({Object.entries(result.rate_limited.headers).map(([k, v]) => `${k}: ${v}`).join(", ")})</span>
          )}.
        </p>
      )}
      {result.aborted && result.aborted !== "stopped" && <p className="text-sm text-amber-700 dark:text-amber-400">Stopped early: {result.aborted}</p>}
      {result.stages.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm tabular-nums" data-testid="load-stages">
            <caption className="sr-only">Results per stage</caption>
            <thead className="text-left text-xs text-faint">
              <tr>
                <th className="py-1 pr-3 font-medium">Stage</th>
                <th className="py-1 pr-3 text-right font-medium">Visitors</th>
                <th className="py-1 pr-3 text-right font-medium">Requests</th>
                <th className="py-1 pr-3 text-right font-medium">Req/s</th>
                <th className="py-1 pr-3 text-right font-medium">p50</th>
                <th className="py-1 pr-3 text-right font-medium">p95</th>
                <th className="py-1 pr-3 text-right font-medium">p99</th>
                <th className="py-1 pr-3 text-right font-medium">Failed</th>
                <th className="py-1 text-right font-medium">429</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {result.stages.map((s) => (
                <tr key={s.index} className={cx(result.broke?.stage === s.index && "text-red-700 dark:text-red-400")}>
                  <td className="py-1 pr-3">{s.index}</td>
                  <td className="py-1 pr-3 text-right">{num(s.users)}</td>
                  <td className="py-1 pr-3 text-right">{num(s.requests)}</td>
                  <td className="py-1 pr-3 text-right">{s.rps}</td>
                  <td className="py-1 pr-3 text-right">{ms(s.p50_ms)}</td>
                  <td className="py-1 pr-3 text-right">{ms(s.p95_ms)}</td>
                  <td className="py-1 pr-3 text-right">{ms(s.p99_ms)}</td>
                  <td className="py-1 pr-3 text-right">{rate(s.error_rate)}</td>
                  <td className="py-1 text-right">{num(s.limited)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result.burst && (
        <div>
          <h3 className="text-xs font-medium text-muted">Burst: {result.burst.target}</h3>
          <ul className="mt-1 space-y-0.5 text-sm tabular-nums">
            {result.burst.rounds.map((r) => (
              <li key={r.round}>Round {r.round}: {r.accepted} of {r.sent} accepted <span className="text-xs text-faint">({Object.entries(r.statuses).map(([k, v]) => `${k}×${v}`).join(", ")})</span></li>
            ))}
          </ul>
        </div>
      )}
      {result.changes.length > 0 && (
        <p className="text-xs text-faint">Changed while running: {result.changes.map(describeChange).join("; ")}</p>
      )}
    </div>
  );
}

function describeChange(c: LoadChange): string {
  const parts: string[] = [];
  if (c.users !== undefined) parts.push(c.users === "plan" ? "visitors back to the plan" : `visitors ${c.users}`);
  if (c.rps !== undefined) parts.push(typeof c.rps === "number" ? `cap ${c.rps} req/s` : "no cap");
  if (c.extend_s) parts.push(`${c.extend_s}s longer`);
  if (c.next_stage) parts.push("next stage");
  return parts.join(", ");
}

// --- the panel ----------------------------------------------------------------------------------------------------

/** A load test's live view: numbers, charts over time, controls; the result per stage once it ended. */
export default function LoadPanel({ run, active }: { run: RunDetail; active: boolean }) {
  const [stats, setStats] = useState<LoadStats | null>(null);
  const [live, setLive] = useState<LoadLive | null>(null);
  const [points, setPoints] = useState<LoadPoint[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [hoverT, setHoverT] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const answer = await api.loadStats(run.id);
      setStats(answer);
      setLive(answer.live ?? null);
      setPoints(answer.result?.timeline ?? answer.timeline ?? []);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [run.id]);

  useEffect(() => void load(), [load, active]);
  useOnReconnect(() => void load());
  useLiveEvents((event) => {
    if (event.type !== "load") return;
    setLive(event.live);
    const point = event.live.point;
    if (!point) return;
    setPoints((list) => {
      const last = list[list.length - 1];
      if (last && last.t === point.t) return [...list.slice(0, -1), point];
      if (last && last.t > point.t) return list;
      return [...list, point];
    });
  }, run.id);

  const result = !active ? stats?.result ?? null : null;
  const plan = result?.plan ?? stats?.plan ?? [];
  const planned = live?.planned_s ?? plan.reduce((sum, s) => sum + s.duration_s, 0);
  const lastT = points.length ? points[points.length - 1].t : 0;
  const end = Math.max(1, active ? Math.max(planned, lastT) : lastT);
  const marks = useMemo(() => {
    if (result) return result.stages.map((s) => s.start_s);
    let at = 0;
    return plan.map((s) => (at += s.duration_s) - s.duration_s);
  }, [result, plan]);
  const thresholds = run.options?.load?.thresholds ?? null;

  const window = live?.last_10s ?? null;
  const total = result?.total ?? live?.total ?? null;
  const kind = result?.kind ?? live?.kind ?? run.options?.load?.kind ?? "load";

  return (
    <section className="card" aria-labelledby="load-h" data-testid="load-panel">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2.5">
        <h2 id="load-h" className="flex items-center gap-2 text-sm font-semibold">
          <Gauge className="h-4 w-4" aria-hidden="true" /> Load test <span className="font-normal text-muted">({kind})</span>
        </h2>
        <span className="text-xs tabular-nums text-muted">
          {live && active ? <>Stage {live.stage}/{live.stages} · {secs(live.elapsed_s)} of about {secs(Math.round(planned))}{live.paused ? " · paused, visitors at 0" : ""}</>
            : total ? <>{num(total.requests)} requests in {duration(total.seconds * 1000)}</> : null}
        </span>
      </div>
      <ErrorBox message={error} onRetry={load} />

      <div className="grid grid-cols-2 gap-4 px-4 py-3 sm:grid-cols-3 lg:grid-cols-6" data-testid="load-tiles">
        {active ? (
          <>
            <Tile label="Visitors" value={num(live?.users ?? 0)} sub={live ? (live.manual_users !== null ? `held at ${live.manual_users}` : `plan: ${live.stage_users}`) : undefined} />
            <Tile label="Requests/s" value={window ? window.rps.toFixed(1) : "–"} sub={live?.rps_cap ? `cap ${live.rps_cap}` : "last 10 s"} />
            <Tile label="p95" value={ms(window?.p95_ms)} sub={window ? `p50 ${ms(window.p50_ms)} · p99 ${ms(window.p99_ms)}` : undefined} />
            <Tile label="Failed" value={rate(window?.error_rate)} sub={window ? `${num(window.failed)} in 10 s` : undefined} tone={window && window.error_rate > (thresholds?.error_rate ?? 0.05) ? "bad" : undefined} />
            <Tile label="HTTP 429" value={num(window?.limited ?? 0)} sub="last 10 s" />
            <Tile label="Requests" value={num(total?.requests ?? 0)} sub="in all" />
          </>
        ) : total ? (
          <>
            <Tile label="Requests" value={num(total.requests)} sub={`${total.rps} per second`} />
            <Tile label="Peak visitors" value={num(Math.max(0, ...points.map((p) => p.users)))} />
            <Tile label="p95" value={ms(total.p95_ms)} sub={`p50 ${ms(total.p50_ms)} · p99 ${ms(total.p99_ms)}`} />
            <Tile label="Slowest" value={ms(total.max_ms)} />
            <Tile label="Failed" value={rate(total.error_rate)} sub={`${num(total.failed)} requests`} tone={total.error_rate > (thresholds?.error_rate ?? 0.05) ? "bad" : undefined} />
            <Tile label="HTTP 429" value={num(total.limited)} />
          </>
        ) : (
          <p className="col-span-full text-sm text-faint">{active ? "Starting…" : "No numbers were recorded."}</p>
        )}
      </div>

      {kind !== "burst" && (
        <div className="grid gap-x-6 gap-y-3 px-4 pb-3 md:grid-cols-2">
          {MEASURES.map((m) => (
            <LineChart
              key={m.key}
              measure={m}
              points={points}
              end={end}
              marks={marks}
              threshold={m.key === "p95_ms" ? thresholds?.p95_ms ?? null : m.key === "error_rate" ? thresholds?.error_rate ?? null : null}
              hoverT={hoverT}
              onHover={setHoverT}
            />
          ))}
        </div>
      )}

      {active && live && <Controls runId={run.id} live={live} onChanged={() => void load()} />}
      {result && <ResultDetails result={result} />}
    </section>
  );
}
