"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Play, Square, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { ReplayControls } from "@/components/replay-controls";
import { Badge, Button, cx, ErrorState, Field, inputCls, KeyValue, Panel, Skeleton, StateView } from "@/components/ui";
import { api, ApiError, type Run } from "@/lib/api";
import { fmtInt, fmtNum, fmtPct, fmtTime, humanize, relWall } from "@/lib/format";
import { useMe, useRunStream } from "@/lib/hooks";
import { useUrlState } from "@/lib/url-state";

interface Scenario {
  id: string;
  label: string;
  kind: string;
  segment: string | null;
  onset_event: number;
  duration_events: number;
  summary: string;
  default_severity: number;
}
interface Preview {
  resolved: Record<string, unknown>;
  config_hash: string;
  timeline: { events: number; onset_event: number; end_event: number; label_lag_events: number; event_interval_s: number; estimated_wall_seconds: number | null };
  excluded: string[];
}
const SOURCES = ["src_a", "src_b", "src_c", "src_d", "src_e"];

export default function LabPage() {
  const url = useUrlState();
  const runParam = url.get("run");
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const scen = useQuery({ queryKey: ["scenarios"], queryFn: () => api<Scenario[]>("/v1/scenarios"), staleTime: Infinity });
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api<Run[]>("/v1/runs"), refetchInterval: 4000 });
  const [form, setForm] = useState({ scenario: "unit_fault", seed: 42, onset_event: "", duration_events: "", severity: "", segment: "__preset__", label_lag_events: 500, n_replay: 12000, speed: 250, audit_pct: 0, audit_allocation: "uniform" });
  const body = {
    scenario: form.scenario,
    seed: Number(form.seed),
    onset_event: form.onset_event ? Number(form.onset_event) : null,
    duration_events: form.duration_events ? Number(form.duration_events) : null,
    severity: form.severity ? Number(form.severity) : null,
    segment: form.segment === "__all__" ? null : form.segment,
    label_lag_events: Number(form.label_lag_events),
    n_replay: Number(form.n_replay),
    speed: Number(form.speed),
    audit_fraction: Number(form.audit_pct) / 100,
    audit_allocation: form.audit_allocation,
  };
  const preview = useQuery({
    queryKey: ["preview", JSON.stringify(body)],
    queryFn: () => api<Preview>("/v1/runs/preview", { method: "POST", json: body }),
    retry: false,
  });
  const start = useMutation({
    mutationFn: () => api<Run>("/v1/runs", { method: "POST", json: body }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["runs"] });
      url.set({ run: String(r.id) }, "push");
    },
  });
  const reset = useMutation({
    mutationFn: () => api<{ deleted_runs: number }>("/v1/workspaces/demo/reset", { method: "POST" }),
    onSuccess: () => {
      void qc.invalidateQueries();
      url.set({ run: null });
    },
  });
  const selected = scen.data?.find((s) => s.id === form.scenario);
  const ro = me.data?.read_only;
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm((f) => ({ ...f, [k]: e.target.value }));

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Simulation lab</h1>
        <p className="mt-1 max-w-4xl text-md text-fg-2">
          Seeded, wholly synthetic transaction streams. Each run gets its own isolated project; the fault’s ground truth is sealed and only revealed in the run review
          after the replay finishes. Demo data passes through the same ingestion, scoring and monitoring code as user data.
        </p>
      </div>
      {runParam && <RunDetail runId={Number(runParam)} onOpen={(pid) => router.push(`/projects/${pid}`)} />}
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Panel title="Configure a replay">
          {scen.isError ? (
            <ErrorState error={scen.error} onRetry={() => scen.refetch()} what="scenarios" />
          ) : !scen.data ? (
            <Skeleton className="h-64" />
          ) : (
            <form
              className="flex flex-col gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                start.mutate();
              }}
            >
              <fieldset>
                <legend className="mb-2 text-xs font-medium text-fg-2">Scenario</legend>
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {scen.data.map((s) => (
                    <label key={s.id} className={cx("flex cursor-pointer flex-col gap-0.5 rounded-md border px-3 py-2", form.scenario === s.id ? "border-accent bg-accent-weak" : "border-line hover:border-line-strong")}>
                      <span className="flex items-center gap-2 text-sm font-medium text-fg">
                        <input type="radio" name="scenario" value={s.id} checked={form.scenario === s.id} onChange={set("scenario")} className="accent-[var(--color-accent)]" />
                        {s.label}
                      </span>
                      <span className="text-xs text-fg-3">{s.summary}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label="Seed" htmlFor="seed"><input id="seed" type="number" min={0} className={inputCls} value={form.seed} onChange={set("seed")} /></Field>
                <Field label="Onset event" htmlFor="onset" hint={selected ? `preset ${selected.onset_event}` : undefined}><input id="onset" type="number" min={1} className={inputCls} value={form.onset_event} onChange={set("onset_event")} placeholder="preset" /></Field>
                <Field label="Duration (events)" htmlFor="dur" hint={selected ? `preset ${selected.duration_events}` : undefined}><input id="dur" type="number" min={0} className={inputCls} value={form.duration_events} onChange={set("duration_events")} placeholder="preset" /></Field>
                <Field label="Severity" htmlFor="sev" hint={selected ? `preset ${selected.default_severity}` : undefined}><input id="sev" type="number" step="any" min={0} className={inputCls} value={form.severity} onChange={set("severity")} placeholder="preset" /></Field>
                <Field label="Affected source" htmlFor="seg" hint={selected ? `preset ${selected.segment ?? "all"}` : undefined}>
                  <select id="seg" className={inputCls} value={form.segment} onChange={set("segment")}>
                    <option value="__preset__">preset</option>
                    <option value="__all__">all sources</option>
                    {SOURCES.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                </Field>
                <Field label="Outcome lag (events)" htmlFor="lag"><input id="lag" type="number" min={0} max={5000} className={inputCls} value={form.label_lag_events} onChange={set("label_lag_events")} /></Field>
                <Field label="Audited outcomes (%)" htmlFor="audit" hint="independent second labelling; 0 = none">
                  <input id="audit" type="number" min={0} max={100} step={1} className={inputCls} value={form.audit_pct} onChange={set("audit_pct")} />
                </Field>
                <Field label="Audit sampling" htmlFor="audit-alloc" hint="same budget; equal per source helps small sources">
                  <select id="audit-alloc" className={inputCls} value={form.audit_allocation} onChange={set("audit_allocation")} disabled={Number(form.audit_pct) <= 0}>
                    <option value="uniform">in proportion to traffic</option>
                    <option value="by_segment">equal per source</option>
                  </select>
                </Field>
                <Field label="Replay length (events)" htmlFor="n"><input id="n" type="number" min={2000} max={50000} step={1000} className={inputCls} value={form.n_replay} onChange={set("n_replay")} /></Field>
                <Field label="Speed (events/s, 0 = max)" htmlFor="speed"><input id="speed" type="number" min={0} className={inputCls} value={form.speed} onChange={set("speed")} /></Field>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button type="submit" variant="primary" icon={<Play className="size-3.5" aria-hidden />} disabled={ro || start.isPending || preview.isError}>
                  {start.isPending ? "Starting…" : "Start replay"}
                </Button>
                {ro && <span className="text-xs text-warn">Read-only showcase: runs cannot be started.</span>}
              </div>
              {start.isError && <ErrorState error={start.error} what="run" />}
            </form>
          )}
        </Panel>
        <Panel title="Preview" subtitle="Resolved configuration before anything runs">
          {preview.isError ? (
            <StateView kind="error" title="Invalid configuration" detail={preview.error instanceof ApiError ? `${preview.error.message}` : String(preview.error)} compact />
          ) : !preview.data ? (
            <Skeleton className="h-40" />
          ) : (
            <div className="flex flex-col gap-3">
              <PreviewBar p={preview.data} />
              <KeyValue
                items={[
                  ["Scenario", String(preview.data.resolved.label)],
                  ["Fault window", `events ${fmtInt(preview.data.timeline.onset_event)} – ${fmtInt(preview.data.timeline.end_event)} of ${fmtInt(preview.data.timeline.events)}`],
                  ["Affected source", String(preview.data.resolved.segment ?? "all sources")],
                  ["Outcome lag", `${fmtInt(preview.data.timeline.label_lag_events)} events ≈ ${((preview.data.timeline.label_lag_events * preview.data.timeline.event_interval_s) / 3600).toFixed(1)} h event time`],
                  ["Wall time", preview.data.timeline.estimated_wall_seconds != null ? `≈ ${Math.round(preview.data.timeline.estimated_wall_seconds)} s plus compute` : "as fast as the worker can compute"],
                  ["Config hash", <span key="h" className="num">{preview.data.config_hash}</span>],
                ]}
              />
            </div>
          )}
        </Panel>
      </div>
      <Panel
        title="Runs"
        subtitle="Demo workspace only"
        actions={
          <Button size="sm" variant="danger" icon={<Trash2 className="size-3.5" aria-hidden />} disabled={ro || reset.isPending} onClick={() => window.confirm("Delete all demo runs and their projects? This cannot be undone and affects the demo workspace only.") && reset.mutate()}>
            Reset demo workspace
          </Button>
        }
        bodyClassName="p-0"
      >
        {runs.isError ? (
          <div className="p-4"><ErrorState error={runs.error} onRetry={() => runs.refetch()} what="runs" /></div>
        ) : !runs.data ? (
          <Skeleton className="m-4 h-24" />
        ) : runs.data.length === 0 ? (
          <div className="px-4"><StateView kind="empty" title="No runs yet" detail="Start a replay above." compact /></div>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="text-xs text-fg-3">
                <tr className="border-b border-line">
                  {["Run", "Scenario", "Seed", "Status", "Progress", "Started", ""].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {runs.data.map((r) => {
                  const done = Number(r.progress?.events_done ?? 0);
                  const tot = Number(r.progress?.events_total ?? r.config.n_replay ?? 1);
                  return (
                    <tr key={r.id} className={cx("border-b border-line last:border-0", String(r.id) === runParam && "bg-accent-weak")}>
                      <td className="num px-3 py-2">
                        <button type="button" className="text-accent underline underline-offset-2 hover:decoration-2" onClick={() => url.set({ run: String(r.id) }, "push")}>#{r.id}</button>
                      </td>
                      <td className="px-3">{r.label}</td>
                      <td className="num px-3">{r.seed}</td>
                      <td className="px-3"><RunStatus status={r.status} /></td>
                      <td className="num px-3">{fmtPct(done / tot)}</td>
                      <td className="px-3 text-fg-2">{relWall(r.created_at)}</td>
                      <td className="px-3 text-right">
                        {r.project_id && <Link className="text-xs text-accent underline underline-offset-2 hover:decoration-2" href={`/projects/${r.project_id}`}>Open project →</Link>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}

function RunStatus({ status }: { status: string }) {
  return <Badge tone={status === "finished" ? "ok" : status === "failed" ? "fail" : status === "cancelled" ? "neutral" : status === "paused" ? "warn" : "accent"}>{status}</Badge>;
}

function PreviewBar({ p }: { p: Preview }) {
  const n = p.timeline.events;
  const a = ((p.timeline.onset_event - 1) / n) * 100;
  const b = (Math.min(p.timeline.end_event, n) / n) * 100;
  const lag = (p.timeline.label_lag_events / n) * 100;
  return (
    <div aria-hidden className="flex flex-col gap-1">
      <div className="relative h-4 rounded-sm bg-panel-2">
        <div className="absolute inset-y-0 rounded-sm bg-fail/50" style={{ left: `${a}%`, width: `${Math.max(0.5, b - a)}%` }} />
        <div className="absolute inset-y-0 border-l border-dashed border-control" style={{ left: `${Math.min(100, a + lag)}%` }} />
      </div>
      <div className="flex justify-between text-2xs text-fg-3">
        <span>event 1</span>
        <span>red: fault · dashed: first outcomes for faulted rows</span>
        <span>{fmtInt(n)}</span>
      </div>
    </div>
  );
}

interface Review {
  truth: Record<string, unknown>;
  review: {
    detection: { detected: boolean; delay_events: number | null; false_alerts: number; first_alarm: string | null; n_alarms: number };
    diagnosis: { truth: string; predicted: string | null; top1_correct: boolean; abstained: boolean; recommended_action: string };
  };
}

function RunDetail({ runId, onOpen }: { runId: number; onOpen: (pid: number) => void }) {
  const { data: run, isError, error } = useRunStream(runId);
  const qc = useQueryClient();
  const me = useMe();
  const finished = run?.status === "finished";
  const review = useQuery({ queryKey: ["review", runId], queryFn: () => api<Review>(`/v1/runs/${runId}/review`), enabled: finished, retry: false });
  const cancel = useMutation({
    mutationFn: () => api<Run>(`/v1/runs/${runId}/control`, { method: "POST", json: { action: "cancel" } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });
  // Once the project exists and the first checkpoint is in, offer (not force) navigation.
  const auto = !!run?.project_id && Number(run?.progress?.events_done ?? 0) >= 250;
  if (isError) return <ErrorState error={error} what="run" />;
  if (!run) return <Skeleton className="h-28" />;
  const done = Number(run.progress?.events_done ?? 0);
  const tot = Number(run.progress?.events_total ?? run.config.n_replay ?? 1);
  const active = ["queued", "running", "paused"].includes(run.status);
  return (
    <Panel
      title={`Run #${run.id} · ${run.label}`}
      subtitle={`seed ${run.seed} · config ${run.config_hash} · phase ${humanize(String(run.progress?.phase ?? run.status))}`}
      actions={
        <>
          {active && (
            <Button size="sm" variant="danger" icon={<Square className="size-3" aria-hidden />} onClick={() => cancel.mutate()} disabled={me.data?.read_only || cancel.isPending}>
              Cancel
            </Button>
          )}
          {run.project_id && (
            <Button size="sm" variant="primary" icon={<ArrowRight className="size-3.5" aria-hidden />} onClick={() => onOpen(run.project_id!)} disabled={!auto && !finished}>
              Open live overview
            </Button>
          )}
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <div className="h-2 overflow-hidden rounded-sm bg-panel-2" role="progressbar" aria-valuemin={0} aria-valuemax={tot} aria-valuenow={done} aria-label="Replay progress">
          <div className={cx("h-2", run.status === "failed" ? "bg-fail" : "bg-accent")} style={{ width: `${(done / tot) * 100}%` }} />
        </div>
        <ReplayControls runId={runId} />
        {run.status === "queued" && <StateView kind="loading" title="Waiting for a worker" detail="Training the model and building the stream takes a few seconds once the worker claims the job." compact />}
        {run.status === "failed" && <StateView kind="failed" title="Run failed" detail={run.error ?? "See logs/worker log."} compact />}
        {run.status === "cancelled" && <StateView kind="cancelled" title="Run cancelled" detail={`Stopped after ${fmtInt(done)} events. Data up to that point remains inspectable.`} compact />}
        {finished && (
          review.isError ? (
            <ErrorState error={review.error} what="review" />
          ) : review.data ? (
            <div className="grid gap-3 md:grid-cols-2">
              <div className="rounded-md border border-line p-3">
                <div className="text-xs font-semibold tracking-wide text-fg-3 uppercase">Detection (scored against sealed truth)</div>
                <KeyValue
                  className="mt-1"
                  items={[
                    ["Detected", review.data.review.detection.detected ? "yes" : "no"],
                    ["Delay", review.data.review.detection.delay_events != null ? `${fmtInt(review.data.review.detection.delay_events)} events after onset` : "—"],
                    ["False alerts", String(review.data.review.detection.false_alerts)],
                    ["First alarm", review.data.review.detection.first_alarm ?? "—"],
                  ]}
                />
              </div>
              <div className="rounded-md border border-line p-3">
                <div className="text-xs font-semibold tracking-wide text-fg-3 uppercase">Diagnosis</div>
                <KeyValue
                  className="mt-1"
                  items={[
                    ["Truth", humanize(review.data.review.diagnosis.truth)],
                    ["Investigator", review.data.review.diagnosis.abstained ? "abstained" : humanize(review.data.review.diagnosis.predicted)],
                    ["Correct", review.data.review.diagnosis.top1_correct ? "yes" : "no"],
                    ["Action", humanize(review.data.review.diagnosis.recommended_action)],
                  ]}
                />
                <p className="mt-1 text-2xs text-fg-3">Truth: {String(review.data.truth.notes ?? "")}</p>
              </div>
            </div>
          ) : (
            <Skeleton className="h-24" />
          )
        )}
        <p className="num text-2xs text-fg-3">
          event time {fmtTime(run.clock)} UTC · {fmtInt(done)}/{fmtInt(tot)} events · speed {run.speed ? `${fmtNum(run.speed, 0)} events/s` : "max"}
        </p>
      </div>
    </Panel>
  );
}
