"use client";

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";

import { Badge, Button, cx, ErrorState, KeyValue, Panel, Skeleton, StateView } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtTime, humanize } from "@/lib/format";
import { useUrlState } from "@/lib/url-state";

interface SuiteMeta {
  id: string;
  profile: string;
  started_at: string;
  finished_at: string | null;
  n_runs: number;
  n_failed: number;
  code_revision: string | null;
  dirty: boolean | null;
  hardware: Record<string, unknown> | null;
  command: string;
  config_hash: string;
}
interface Suite {
  id: string;
  manifest: Record<string, unknown> | null;
  summary: { rows?: Record<string, unknown>[]; notes?: string[]; columns?: string[]; latency?: Record<string, unknown>[] } | null;
  runs: Record<string, unknown>[];
}

function cell(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : v.toFixed(3);
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (Array.isArray(v)) return v.map(cell).join(", ");
  return String(v);
}

const LABELS: Record<string, string> = {
  detection_rate: "detected",
  median_delay_events: "median delay (events)",
  false_alerts_per_run: "false alerts / run",
  duplicates_per_run: "dup. alerts / run",
  false_incidents_per_run: "false incidents / run",
  diagnosis_accuracy: "diagnosis correct",
  abstention_rate: "abstained",
  feature_match_rate: "right feature",
  segment_match_rate: "right segment",
  mean_forward_ap_delta: "forward ΔAP (mean)",
  ci_low_above_zero: "CI above 0",
  median_recovery_pct: "recovery % (median)",
};

function GenericTable({ rows, columns, caption }: { rows: Record<string, unknown>[]; columns?: string[]; caption: string }) {
  const cols = columns ?? Array.from(new Set(rows.flatMap((r) => Object.keys(r))));
  return (
    <div className="scroll-thin overflow-x-auto focus-visible:outline-2 focus-visible:outline-accent" tabIndex={0} role="region" aria-label={caption}>
      <table className="num w-full text-left text-xs">
        <caption className="sr-only">{caption}</caption>
        <thead className="text-fg-3">
          <tr className="border-b border-line">
            {cols.map((c) => <th key={c} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{LABELS[c] ?? humanize(c)}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-line last:border-0">
              {cols.map((c) => <td key={c} className="px-3 py-1.5 whitespace-nowrap">{cell(r[c])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Split the wide summary into the two questions it answers. Rows appear in a table only if a strategy
// reports something there (fixed_threshold never diagnoses; periodic_retrain never detects).
const DETECTION = ["scenario", "strategy", "runs", "failed", "detection_rate", "median_delay_events", "false_alerts_per_run", "duplicates_per_run", "false_incidents_per_run"];
const REPAIR = ["scenario", "strategy", "runs", "skipped", "diagnosis_accuracy", "abstention_rate", "winners", "mean_forward_ap_delta", "ci_low_above_zero", "median_recovery_pct"];

// Added later: shown when the suite has them, so older suites keep the split view.
const REPAIR_OPTIONAL = ["feature_match_rate", "segment_match_rate"];

function reports(r: Record<string, unknown>, cols: string[]): boolean {
  return cols.slice(4).some((c) => r[c] !== null && r[c] !== undefined);
}

function SummaryTables({ rows, columns }: { rows: Record<string, unknown>[]; columns?: string[] }) {
  const known = columns ? DETECTION.concat(REPAIR).every((c) => columns.includes(c)) : false;
  if (!known) return <GenericTable rows={rows} columns={columns} caption="Benchmark summary" />;
  const det = rows.filter((r) => reports(r, DETECTION));
  const repCols = REPAIR.slice(0, 6).concat(REPAIR_OPTIONAL.filter((c) => columns?.includes(c)), REPAIR.slice(6));
  const rep = rows.filter((r) => reports(r, repCols));
  return (
    <div className="flex flex-col">
      <h3 className="px-4 pt-3 text-sm font-medium text-fg">Detection</h3>
      <GenericTable rows={det} columns={DETECTION} caption="Detection by scenario and strategy" />
      <h3 className="border-t border-line px-4 pt-3 text-sm font-medium text-fg">Diagnosis and repair</h3>
      <GenericTable rows={rep} columns={repCols} caption="Diagnosis and repair by scenario and strategy" />
    </div>
  );
}

export default function BenchmarksPage() {
  const url = useUrlState();
  const list = useQuery({ queryKey: ["benchmarks"], queryFn: () => api<{ suites: SuiteMeta[]; results_dir: string }>("/v1/benchmarks") });
  const sel = url.get("suite") ?? list.data?.suites[0]?.id ?? null;
  const suite = useQuery({ queryKey: ["benchmark", sel], queryFn: () => api<Suite>(`/v1/benchmarks/${sel}`), enabled: !!sel });
  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Benchmarks</h1>
        <p className="mt-1 max-w-4xl text-md text-fg-2">
          Results are read from files produced by <code className="num">scripts/bench.py</code> on this machine. Nothing here is typed in by hand; each suite has a
          manifest with the exact command, code revision and hardware, and a recompute script verifies the summary from the raw runs.
        </p>
      </div>
      {list.isError ? (
        <ErrorState error={list.error} onRetry={() => list.refetch()} what="benchmarks" />
      ) : !list.data ? (
        <Skeleton className="h-40" />
      ) : list.data.suites.length === 0 ? (
        <Panel>
          <StateView
            kind="empty"
            title="No benchmark results on this machine"
            detail={
              <span>
                Run <code className="num">python scripts/bench.py --profile smoke</code> to generate a suite in <code className="num">{list.data.results_dir}</code>. Results are not
                committed to Git.
              </span>
            }
          />
        </Panel>
      ) : (
        <>
          <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Benchmark suites">
            {list.data.suites.map((s) => (
              <button key={s.id} role="tab" aria-selected={s.id === sel} onClick={() => url.set({ suite: s.id })} className={cx("rounded-md border px-2.5 py-1 text-xs", s.id === sel ? "border-accent bg-accent-weak text-fg" : "border-line text-fg-2 hover:border-line-strong")}>
                {s.profile} · {fmtTime(s.started_at)} {s.n_failed > 0 && <span className="text-fail">· {s.n_failed} failed</span>}
              </button>
            ))}
          </div>
          {suite.isError ? (
            <ErrorState error={suite.error} what="suite" />
          ) : !suite.data ? (
            <Skeleton className="h-64" />
          ) : (
            <>
              <Panel
                title={`Suite ${suite.data.id}`}
                actions={
                  <>
                    <a href={`/api/v1/benchmarks/${suite.data.id}/download?format=csv`} download><Button size="sm" icon={<Download className="size-3.5" aria-hidden />}>CSV</Button></a>
                    <a href={`/api/v1/benchmarks/${suite.data.id}/download?format=json`} target="_blank" rel="noreferrer"><Button size="sm" variant="ghost">JSON</Button></a>
                  </>
                }
              >
                {suite.data.manifest && (
                  <KeyValue
                    items={[
                      ["Profile", cell(suite.data.manifest.profile)],
                      ["Command", <span key="c" className="num text-xs">{cell(suite.data.manifest.command)}</span>],
                      ["Code revision", `${cell(suite.data.manifest.code_revision)}${suite.data.manifest.dirty ? " (uncommitted changes)" : ""}`],
                      ["Runs", `${cell(suite.data.manifest.n_runs)} · failed ${cell(suite.data.manifest.n_failed)}`],
                      ["Hardware", cell(Object.values((suite.data.manifest.hardware as Record<string, unknown>) ?? {}))],
                      ["Config hash", cell(suite.data.manifest.config_hash)],
                      ["Started / finished", `${cell(suite.data.manifest.started_at)} / ${cell(suite.data.manifest.finished_at)}`],
                    ]}
                  />
                )}
                {suite.data.manifest?.dirty === true && <Badge tone="warn" className="mt-2">generated from a working tree with uncommitted changes</Badge>}
              </Panel>
              {suite.data.summary?.rows && (
                <Panel title="Summary" subtitle="Aggregated by scenario and strategy" bodyClassName="p-0">
                  <SummaryTables rows={suite.data.summary.rows} columns={suite.data.summary.columns} />
                  {suite.data.summary.notes && (
                    <ul className="list-disc px-8 py-3 text-xs text-fg-3">
                      {suite.data.summary.notes.map((n, i) => <li key={i}>{n}</li>)}
                    </ul>
                  )}
                </Panel>
              )}
              {suite.data.summary?.latency && (
                <Panel title="Latency and overhead" bodyClassName="p-0">
                  <GenericTable rows={suite.data.summary.latency} caption="Latency measurements" />
                </Panel>
              )}
              <Panel title="Raw runs" subtitle={`${suite.data.runs.length} rows from runs.jsonl`} bodyClassName="p-0">
                <details>
                  <summary className="cursor-pointer px-4 py-2 text-xs text-fg-2">Show raw runs</summary>
                  <GenericTable
                    rows={suite.data.runs}
                    columns={["seed", "scenario", "strategy", "status", "detected", "delay_events", "false_alerts", "diagnosis_correct", "winner", "forward_ap_delta", "forward_ci_low", "recovery_pct", "error"]}
                    caption="Raw benchmark runs"
                  />
                </details>
              </Panel>
            </>
          )}
        </>
      )}
    </div>
  );
}
