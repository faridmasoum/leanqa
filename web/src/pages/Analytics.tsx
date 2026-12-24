import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { BarChart3 } from "lucide-react";
import { api, SEVERITIES, type Analytics, type Severity } from "../api";
import { Empty, ErrorBox, Loading, PageHeader, Section, SeverityBadge, Stat, cx } from "../components/ui";
import { useLiveEvents } from "../live";
import {
  KIND_LABEL, SEVERITY_BAR, SEVERITY_FILL, SEVERITY_LABEL, STATUS_FILL, STATUS_LABEL, absoluteTime, duration, num, pct, usd,
} from "../lib/format";
import { useAsync, useDocumentTitle } from "../lib/hooks";

type TrendPoint = Analytics["trend"][number];

function TrendChart({ trend }: { trend: TrendPoint[] }) {
  const navigate = useNavigate();
  const [hover, setHover] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(760);
  useEffect(() => {
    const node = box.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(320, Math.round(entry.contentRect.width))));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const height = 220;
  const pad = { top: 12, right: 12, bottom: 34, left: 36 };
  const innerW = width - pad.left - pad.right;
  const innerH = height - pad.top - pad.bottom;
  const max = Math.max(1, ...trend.map((t) => t.issues || SEVERITIES.reduce((n, s) => n + (t.by_severity[s] || 0), 0)));
  const niceMax = max <= 5 ? 5 : Math.ceil(max / 5) * 5;
  const slot = innerW / Math.max(trend.length, 1);
  const barW = Math.min(24, Math.max(6, slot * 0.6));
  const ticks = [0, niceMax / 2, niceMax].map((v) => Math.round(v));
  const y = (v: number) => pad.top + innerH - (v / niceMax) * innerH;
  const active = hover !== null ? trend[hover] : null;

  return (
    <div className="relative" ref={box}>
      <svg viewBox={`0 0 ${width} ${height}`} width={width} height={height} className="block max-w-full" role="img" aria-label="Issues found per run, stacked by severity, oldest run on the left">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.left} x2={width - pad.right} y1={y(t)} y2={y(t)} className="stroke-line" strokeWidth={1} />
            <text x={pad.left - 6} y={y(t)} textAnchor="end" dominantBaseline="middle" className="fill-faint text-[10px]">{t}</text>
          </g>
        ))}
        {trend.map((point, i) => {
          const cx0 = pad.left + slot * i + slot / 2;
          let acc = 0;
          const segments = SEVERITIES.filter((s) => point.by_severity[s]).map((s) => {
            const v = point.by_severity[s] || 0;
            const y1 = y(acc + v);
            const y0 = y(acc);
            acc += v;
            return { s, y: y1, h: Math.max(0, y0 - y1) };
          });
          return (
            <g
              key={point.run_id}
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              onClick={() => navigate(`/runs/${point.run_id}`)}
              onKeyDown={(e) => e.key === "Enter" && navigate(`/runs/${point.run_id}`)}
              tabIndex={0}
              role="link"
              aria-label={`Run ${absoluteTime(point.at)}: ${STATUS_LABEL[point.status] ?? point.status}, ${point.issues} issues`}
              className="cursor-pointer focus:outline-none"
            >
              <rect x={cx0 - slot / 2} y={pad.top} width={slot} height={innerH + 22} fill="transparent" />
              {hover === i && <rect x={cx0 - slot / 2 + 1} y={pad.top} width={slot - 2} height={innerH} className="fill-raised" />}
              {segments.map((seg, k) => (
                <rect
                  key={seg.s}
                  x={cx0 - barW / 2}
                  y={seg.y}
                  width={barW}
                  height={Math.max(1, seg.h - (k > 0 ? 2 : 0))}
                  rx={k === segments.length - 1 ? 3 : 0}
                  fill={SEVERITY_FILL[seg.s]}
                />
              ))}
              {point.issues === 0 && <line x1={cx0 - barW / 2} x2={cx0 + barW / 2} y1={y(0) - 1} y2={y(0) - 1} stroke={STATUS_FILL[point.status]} strokeWidth={2} />}
              <circle cx={cx0} cy={height - pad.bottom + 12} r={4.5} fill={STATUS_FILL[point.status] ?? "#9ca3af"} />
            </g>
          );
        })}
        <line x1={pad.left} x2={width - pad.right} y1={y(0)} y2={y(0)} className="stroke-faint" strokeWidth={1} />
        <text x={pad.left} y={height - 4} className="fill-faint text-[10px]">older</text>
        <text x={width - pad.right} y={height - 4} textAnchor="end" className="fill-faint text-[10px]">newer</text>
      </svg>
      {active && (
        <div
          className="pointer-events-none absolute top-0 z-10 w-56 rounded-md border border-line bg-surface p-2 text-xs shadow-pop"
          style={{ left: `clamp(0px, calc(${((pad.left + slot * (hover ?? 0) + slot / 2) / width) * 100}% - 7rem), calc(100% - 14rem))` }}
        >
          <div className="font-medium">{absoluteTime(active.at)}</div>
          <div className="mt-0.5 flex items-center gap-1.5 text-muted">
            <span className="h-2 w-2 rounded-full" style={{ background: STATUS_FILL[active.status] }} aria-hidden="true" />
            {STATUS_LABEL[active.status] ?? active.status} · {duration(active.duration_ms)} · {usd(active.ai_cost_usd)}
          </div>
          <div className="mt-1 font-medium">{active.issues} issues</div>
          {SEVERITIES.filter((s) => active.by_severity[s]).map((s) => (
            <div key={s} className="flex items-center justify-between">
              <span className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-sm" style={{ background: SEVERITY_FILL[s] }} aria-hidden="true" />{SEVERITY_LABEL[s]}</span>
              <span className="tabular-nums">{active.by_severity[s]}</span>
            </div>
          ))}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
        {SEVERITIES.map((s) => (
          <span key={s} className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: SEVERITY_FILL[s] }} aria-hidden="true" />{SEVERITY_LABEL[s]}</span>
        ))}
        <span className="ml-auto flex flex-wrap items-center gap-3">
          Run status:
          {(["passed", "failed", "incomplete", "interrupted", "cancelled"] as const).map((st) => (
            <span key={st} className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full" style={{ background: STATUS_FILL[st] }} aria-hidden="true" />{STATUS_LABEL[st]}</span>
          ))}
        </span>
      </div>
    </div>
  );
}

function BarList({ rows, color }: { rows: { label: string; value: number; badge?: Severity }[]; color?: (label: string) => string }) {
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.label} className="grid grid-cols-[9rem_1fr_2.5rem] items-center gap-2 text-sm">
          <span className="truncate" title={r.label}>{r.badge ? <SeverityBadge severity={r.badge} /> : <span dir="auto">{r.label}</span>}</span>
          <span className="h-2.5 overflow-hidden rounded-full bg-raised">
            <span className={cx("block h-full rounded-full", color ? color(r.label) : "bg-accent")} style={{ width: `${(r.value / max) * 100}%` }} />
          </span>
          <span className="text-right tabular-nums">{num(r.value)}</span>
        </li>
      ))}
    </ul>
  );
}

export default function AnalyticsPage() {
  useDocumentTitle("Analytics");
  const [project, setProject] = useState("");
  const projects = useAsync(() => api.projects(), []);
  const data = useAsync(() => api.analytics(project || undefined), [project]);
  useLiveEvents((e) => {
    if (e.type === "run.status" && ["passed", "failed", "incomplete", "interrupted", "cancelled"].includes(e.status)) void data.reload();
  });
  const a = data.data;

  const severityRows = useMemo(
    () => SEVERITIES.filter((s) => a?.open_issues.by_severity[s]).map((s) => ({ label: s, value: a?.open_issues.by_severity[s] || 0, badge: s })),
    [a],
  );
  const kindRows = useMemo(
    () => Object.entries(a?.open_issues.by_kind || {}).sort((x, y) => y[1] - x[1]).map(([k, v]) => ({ label: KIND_LABEL[k] ?? k, value: v })),
    [a],
  );

  return (
    <>
      <PageHeader
        title="Analytics"
        subtitle="How your apps are doing over time, and what AI has cost."
        actions={
          <div>
            <label htmlFor="a-project" className="sr-only">Project</label>
            <select id="a-project" className="input w-56" value={project} onChange={(e) => setProject(e.target.value)}>
              <option value="">All projects</option>
              {(projects.data || []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </div>
        }
      />
      <ErrorBox message={data.error} onRetry={data.reload} />
      {data.loading && !a && <Loading />}
      {a && a.runs.total === 0 && (
        <Empty icon={<BarChart3 className="h-10 w-10" aria-hidden="true" />} title="No runs to analyse yet">
          Charts appear after the first finished run.
        </Empty>
      )}
      {a && a.runs.total > 0 && (
        <div className="space-y-4" data-testid="analytics">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Pass rate" value={pct(a.runs.pass_rate)} hint={`${a.runs.passed} passed · ${a.runs.failed} failed of ${a.runs.total} runs`} />
            <Stat label="Open issues" value={num(a.open_issues.total)} hint="In the latest run of each project" />
            <Stat label="AI calls" value={num(a.ai.calls)} hint={`${num(a.ai.cached)} answered from cache`} />
            <Stat
              label="Total AI spend"
              value={usd(a.ai.total_cost_usd)}
              tone={a.ai.total_cost_usd === 0 ? "text-emerald-700 dark:text-emerald-400" : undefined}
              hint={a.ai.total_cost_usd === 0 ? "Everything so far ran without paid AI" : "Across all recorded runs"}
            />
          </div>

          <Section title="Issues per run">
            {a.trend.length === 0 ? <p className="text-sm text-faint">No runs yet.</p> : <TrendChart trend={a.trend} />}
          </Section>

          <div className="grid gap-4 lg:grid-cols-2">
            <Section title="Open issues by severity">
              {severityRows.length === 0 ? (
                <p className="text-sm text-faint">No open issues.</p>
              ) : (
                <BarList rows={severityRows} color={(l) => SEVERITY_BAR[l as Severity] ?? "bg-accent"} />
              )}
            </Section>
            <Section title="Open issues by kind">
              {kindRows.length === 0 ? <p className="text-sm text-faint">No open issues.</p> : <BarList rows={kindRows} />}
            </Section>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Section title="Pages with the most open issues">
              {a.open_issues.worst_pages.length === 0 ? (
                <p className="text-sm text-faint">No open issues.</p>
              ) : (
                <BarList rows={a.open_issues.worst_pages.map(([path, count]) => ({ label: path, value: count }))} />
              )}
            </Section>
            <Section title="Flaky scenarios">
              {a.flaky.length === 0 ? (
                <p className="text-sm text-faint">No scenario has both passed and failed. Results are consistent.</p>
              ) : (
                <table className="table-base">
                  <thead><tr><th scope="col">Scenario</th><th scope="col" className="text-right">Failed</th><th scope="col" className="text-right">Runs</th></tr></thead>
                  <tbody>
                    {a.flaky.map((f) => (
                      <tr key={f.name}>
                        <td dir="auto">{f.name}</td>
                        <td className="text-right tabular-nums text-red-700 dark:text-red-400">{f.failed}</td>
                        <td className="text-right tabular-nums">{f.runs}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Section>
          </div>

          <Section title="AI usage" actions={<span className="text-sm font-semibold tabular-nums">Total spend {usd(a.ai.total_cost_usd)}</span>}>
            {a.ai.by_model.length === 0 ? (
              <p className="text-sm text-muted">
                No AI model has been called. LeanQA tries local methods first and only asks a model when they are not confident.
              </p>
            ) : (
              <div className="-m-4 overflow-x-auto">
                <table className="table-base">
                  <thead>
                    <tr>
                      <th scope="col">Tier</th><th scope="col">Model</th>
                      <th scope="col" className="text-right">Calls</th><th scope="col" className="text-right">Cached</th>
                      <th scope="col" className="text-right">Tokens in</th><th scope="col" className="text-right">Tokens out</th>
                      <th scope="col" className="text-right">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {a.ai.by_model.map((m) => (
                      <tr key={`${m.tier}-${m.model}`}>
                        <td className="capitalize">{m.tier}</td>
                        <td className="font-mono text-xs">{m.model || "–"}</td>
                        <td className="text-right tabular-nums">{num(m.calls)}</td>
                        <td className="text-right tabular-nums">{num(m.cached)}</td>
                        <td className="text-right tabular-nums">{num(m.tokens_in)}</td>
                        <td className="text-right tabular-nums">{num(m.tokens_out)}</td>
                        <td className="text-right tabular-nums">{usd(m.cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
        </div>
      )}
    </>
  );
}
