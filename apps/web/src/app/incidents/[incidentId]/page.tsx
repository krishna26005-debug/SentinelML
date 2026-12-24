"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, FlaskConical, Scale } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { DistributionDrawer } from "@/components/distribution";
import { alertEvidenceLine, type IncidentDetail } from "@/components/incident-drawer";
import { ReplayControls, TimeCursor } from "@/components/replay-controls";
import { TimelineChart } from "@/components/timeline-chart";
import { Badge, Button, cx, ErrorState, KeyValue, Panel, SeverityBadge, Skeleton, StateView, Tip } from "@/components/ui";
import { api, ApiError, qs, type Evaluation, type Evidence, type Hypothesis, type InvestigationReport } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime, humanize } from "@/lib/format";
import { useMe } from "@/lib/hooks";
import { isActiveRun, modelInputs, useContract, useIncidents, useOverview, useTimeline } from "@/lib/project-hooks";
import { useUrlState } from "@/lib/url-state";

const STATUS_TONE: Record<Hypothesis["status"], "ok" | "warn" | "neutral" | "fail"> = {
  supported: "ok",
  plausible: "warn",
  weak: "neutral",
  contradicted: "fail",
};

const ACTION_TEXT: Record<string, string> = {
  wait_for_labels: "Wait for outcomes before changing the model",
  evaluate_data_correction: "Evaluate a scoped data correction against doing nothing",
  evaluate_retraining: "Evaluate retraining on post-change data against doing nothing",
  no_model_change: "Leave the model unchanged",
  fix_upstream: "Fix the upstream producer; no model change",
  monitor: "Keep monitoring; evidence is not yet decisive",
};

interface ReviewOut {
  run: { status: string };
  review: { clean_twin: { start: string; average_precision: number | null }[]; detection: Record<string, unknown>; diagnosis: Record<string, unknown> };
  truth: Record<string, unknown>;
}

export default function IncidentReplay() {
  const { incidentId: iid } = useParams<{ incidentId: string }>();
  const incidentId = Number(iid);
  const url = useUrlState();
  const asOf = url.get("as_of");
  const feature = url.get("feature");
  const [highlight, setHighlight] = useState<string | null>(null);
  const [showTwin, setShowTwin] = useState(false);
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();

  const detail = useQuery({
    queryKey: ["incident", incidentId, asOf],
    queryFn: () => api<IncidentDetail & { project: { id: number; name: string; run_id: number | null } }>(`/v1/incidents/${incidentId}${qs({ as_of: asOf })}`),
    placeholderData: (p) => p,
  });
  const projectId = detail.data?.project.id ?? 0;
  const contract = useContract(projectId);
  const ov = useOverview(projectId, asOf, false);
  const live = isActiveRun(ov.data?.run) && !asOf;
  const tl = useTimeline(projectId, asOf, live);
  const incs = useIncidents(projectId, asOf, live);
  const visible = detail.data?.visible;
  const inv = useQuery({
    queryKey: ["investigation", incidentId, asOf],
    queryFn: () => api<InvestigationReport>(`/v1/incidents/${incidentId}/investigation${qs({ as_of: asOf })}`),
    enabled: !!visible,
    refetchInterval: live ? 5000 : false,
    placeholderData: (p) => p,
  });
  const runId = detail.data?.project.run_id ?? null;
  const review = useQuery({
    queryKey: ["review", runId],
    queryFn: () => api<ReviewOut>(`/v1/runs/${runId}/review`),
    enabled: !!runId && showTwin,
    retry: false,
  });
  const evaluate = useMutation({
    mutationFn: () => api<Evaluation>(`/v1/incidents/${incidentId}/evaluations`, { method: "POST" }),
    onSuccess: (e) => {
      void qc.invalidateQueries({ queryKey: ["incident", incidentId] });
      router.push(`/projects/${e.project_id}/recovery?evaluation=${e.id}`);
    },
  });
  const inputs = useMemo(() => modelInputs(contract.data), [contract.data]);

  if (detail.isError) return <div className="p-6"><ErrorState error={detail.error} onRetry={() => detail.refetch()} what="incident" /></div>;
  if (!detail.data) return <div className="p-6"><Skeleton className="h-96" /></div>;
  const d = detail.data;
  const inc = d.incident;
  const alerts = d.alerts ?? [];
  const firstSignal = alerts.length ? alerts.reduce((a, b) => (a.first_seen < b.first_seen ? a : b)) : null;
  const firstPerf = alerts.filter((a) => a.type === "performance").sort((a, b) => a.first_seen.localeCompare(b.first_seen))[0] ?? null;
  const ro = me.data?.read_only;
  const atLatest = !asOf;
  const pickTime = (ms: number) => {
    const cps = tl.data?.checkpoints ?? [];
    let best = cps[0];
    for (const c of cps) if (new Date(c).getTime() <= ms) best = c;
    if (best) url.set({ as_of: best === cps[cps.length - 1] ? null : best });
  };
  const evMap = new Map((inv.data?.evidence ?? []).map((e) => [e.id, e]));

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <Link href={`/projects/${projectId}${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`} className="inline-flex items-center gap-1 text-xs text-fg-3 hover:text-fg">
            <ArrowLeft className="size-3" aria-hidden /> {d.project.name}
          </Link>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <h1 className="text-title font-semibold tracking-tight text-fg">{inc ? `#${inc.ordinal} ${inc.title}` : `Incident ${incidentId}`}</h1>
            {inc && <SeverityBadge severity={inc.severity} />}
            {inc && <Badge tone={inc.evidence_status === "measured impact" ? "fail" : "warn"}>{inc.evidence_status}</Badge>}
            {!atLatest && <Badge tone="accent">historical · read-only</Badge>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <a href={`/api/v1/incidents/${incidentId}/report${qs({ as_of: asOf, format: "markdown" })}`} download>
            <Button icon={<Download className="size-3.5" aria-hidden />}>Report (.md)</Button>
          </a>
          <a href={`/api/v1/incidents/${incidentId}/report${qs({ as_of: asOf, format: "json" })}`} target="_blank" rel="noreferrer">
            <Button variant="ghost">JSON</Button>
          </a>
          <Tip content={atLatest ? "Freezes the current state as decision time and evaluates candidate repairs against doing nothing on held-out rows." : "Return to the latest state to start an evaluation: decision time is always the latest checkpoint."}>
            <span>
              <Button variant="primary" icon={<FlaskConical className="size-3.5" aria-hidden />} disabled={!visible || ro || !atLatest || evaluate.isPending} onClick={() => evaluate.mutate()}>
                {evaluate.isPending ? "Queuing…" : "Evaluate repairs"}
              </Button>
            </span>
          </Tip>
        </div>
      </div>
      {evaluate.isError && <ErrorState error={evaluate.error} what="evaluation" />}
      {runId && <ReplayControls runId={runId} />}
      {tl.data && ov.data && (
        <TimeCursor checkpoints={tl.data.checkpoints} asOf={tl.data.as_of} latest={tl.data.latest} onChange={(iso) => url.set({ as_of: iso })} start={(ov.data.run?.start_time as string | undefined) ?? null} />
      )}

      {!visible ? (
        <Panel>
          <StateView kind="insufficient" title="This incident had not opened at the selected time" detail={`Its first signal is at ${fmtTime(d.first_seen)} UTC. Move the cursor later, or return to latest.`} action={<Button onClick={() => url.set({ as_of: null })}>Return to latest</Button>} />
        </Panel>
      ) : (
        <>
          {/* signal vs outcome arrival */}
          <div className="grid gap-px overflow-hidden rounded-lg border border-line bg-line md:grid-cols-3">
            <Fact label="First signal" value={firstSignal ? `${fmtTime(firstSignal.first_seen)} UTC` : "—"} detail={firstSignal ? `${firstSignal.title}; outcome coverage then ${fmtPct((firstSignal.coverage_at_alert as { trailing?: number }).trailing ?? null)}` : ""} />
            <Fact
              label="Performance confirmed by outcomes"
              value={firstPerf ? `${fmtTime(firstPerf.first_seen)} UTC` : "not yet"}
              detail={firstPerf ? alertEvidenceLine(firstPerf) : "No outcome-mature window shows a performance drop at this cursor. That is not evidence of no impact."}
              tone={firstPerf ? "fail" : "warn"}
            />
            <Fact label="Gap between signal and outcomes" value={firstSignal && firstPerf ? `${((new Date(firstPerf.first_seen).getTime() - new Date(firstSignal.first_seen).getTime()) / 3600000).toFixed(1)} h` : "—"} detail="event time; outcomes arrive about 500 events (~5 h) after predictions in the demo" />
          </div>

          <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(340px,1fr)]">
            <Panel
              title="Replay timeline"
              subtitle="What the system knew at each checkpoint"
              actions={
                runId ? (
                  <Tip content="The clean twin is the same stream without the fault, from the generator. It is sealed until the run finishes and is never used by detectors or recovery.">
                    <label className="flex items-center gap-1.5 text-xs text-fg-2">
                      <input type="checkbox" checked={showTwin} onChange={(e) => setShowTwin(e.target.checked)} />
                      clean twin
                    </label>
                  </Tip>
                ) : null
              }
              bodyClassName="p-2"
            >
              {!tl.data ? (
                <Skeleton className="h-[400px]" />
              ) : (
                <TimelineChart
                  tl={tl.data}
                  incidents={incs.data ?? []}
                  focusIncidentId={incidentId}
                  modelInputs={inputs}
                  height={400}
                  onPickTime={pickTime}
                  controlSeries={showTwin && review.data ? review.data.review.clean_twin : undefined}
                />
              )}
              {showTwin && review.isError && (
                <p className="px-2 text-xs text-warn">{review.error instanceof ApiError && review.error.status === 409 ? "Clean twin is available once the run has finished." : "Clean twin unavailable."}</p>
              )}
            </Panel>
            <Panel title="Alerts in this incident" subtitle={`${alerts.length} at cursor`} scrollable bodyClassName="scroll-thin flex max-h-[460px] flex-col gap-2 overflow-auto">
              {alerts.map((a) => (
                <button
                  key={a.id}
                  type="button"
                  onClick={() => a.feature && url.set({ feature: a.feature })}
                  disabled={!a.feature}
                  className="rounded-md border border-line bg-panel-2 px-3 py-2 text-left enabled:hover:border-line-strong"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium text-fg">{a.title}</span>
                    <SeverityBadge severity={a.severity} />
                  </div>
                  <div className="num mt-0.5 text-xs text-fg-2">{alertEvidenceLine(a)}</div>
                  <div className="num text-2xs text-fg-3">
                    {fmtTime(a.first_seen)} UTC · {humanize(a.type)}
                    {a.segment ? ` · ${a.segment}` : ""}
                  </div>
                </button>
              ))}
            </Panel>
          </div>

          {inv.isError ? (
            <Panel title="Investigation">
              <ErrorState error={inv.error} onRetry={() => inv.refetch()} what="investigation" />
            </Panel>
          ) : !inv.data ? (
            <Skeleton className="h-64" />
          ) : (
            <Investigation report={inv.data} evMap={evMap} highlight={highlight} setHighlight={setHighlight} onFeature={(f) => url.set({ feature: f })} />
          )}

          {d.evaluations && d.evaluations.length > 0 && (
            <Panel title="Recovery evaluations">
              <ul className="flex flex-col gap-1 text-sm">
                {d.evaluations.map((e) => (
                  <li key={e.id}>
                    <Link className="text-accent underline underline-offset-2 hover:decoration-2" href={`/projects/${projectId}/recovery?evaluation=${e.id}`}>
                      Evaluation {e.id}
                    </Link>
                    <span className="text-fg-2">
                      {" "}
                      · {humanize(e.status)} · selected {e.winner ? humanize(e.winner) : "—"} · decision time {fmtTime(e.decision_time)} UTC
                    </span>
                  </li>
                ))}
              </ul>
            </Panel>
          )}
        </>
      )}
      <DistributionDrawer projectId={projectId} feature={feature} asOf={asOf} onClose={() => url.set({ feature: null })} />
    </div>
  );
}

function Fact({ label, value, detail, tone }: { label: string; value: string; detail: string; tone?: "fail" | "warn" }) {
  return (
    <div className="bg-panel px-4 py-3">
      <div className="text-xs text-fg-3">{label}</div>
      <div className={cx("num text-lg font-semibold", tone === "fail" ? "text-fail" : tone === "warn" ? "text-warn" : "text-fg")}>{value}</div>
      <div className="text-2xs text-fg-3">{detail}</div>
    </div>
  );
}

function Investigation({
  report,
  evMap,
  highlight,
  setHighlight,
  onFeature,
}: {
  report: InvestigationReport;
  evMap: Map<string, Evidence>;
  highlight: string | null;
  setHighlight: (h: string | null) => void;
  onFeature: (f: string) => void;
}) {
  const hl = highlight ? report.hypotheses.find((h) => h.id === highlight) : null;
  const related = new Set(hl ? [...hl.supporting, ...hl.contradicting] : []);
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
      <Panel
        title="Competing explanations"
        subtitle={`Deterministic investigator · evidence as of ${fmtTime(report.as_of)} UTC · model ${report.model_version ?? "—"}`}
        bodyClassName="flex flex-col gap-3"
      >
        <div className={cx("rounded-md border px-3 py-2", report.abstained ? "border-warn/40 bg-warn-weak" : "border-accent/40 bg-accent-weak")}>
          <div className="text-xs text-fg-3">{report.abstained ? "Investigator abstained" : "Leading diagnosis"}</div>
          <div className="text-sm font-medium text-fg">{report.diagnosis}</div>
          <div className="mt-1 flex items-center gap-1.5 text-sm text-fg">
            <Scale className="size-3.5 text-accent" aria-hidden />
            {ACTION_TEXT[report.recommended_action] ?? humanize(report.recommended_action)}
          </div>
          <div className="mt-0.5 text-xs text-fg-2">{report.action_rationale}</div>
        </div>
        <ol className="flex flex-col gap-2">
          {report.hypotheses.map((h, i) => (
            <li key={h.id}>
              <button
                type="button"
                aria-pressed={highlight === h.id}
                onClick={() => setHighlight(highlight === h.id ? null : h.id)}
                className={cx("w-full rounded-md border px-3 py-2 text-left", highlight === h.id ? "border-accent bg-panel-2" : "border-line hover:border-line-strong")}
              >
                <div className="flex items-start justify-between gap-2">
                  <span className="text-sm font-medium text-fg">
                    <span className="num text-fg-3">{i + 1}.</span> {h.title}
                  </span>
                  <Badge tone={STATUS_TONE[h.status]}>{h.status}</Badge>
                </div>
                <div className="num mt-1 text-2xs text-fg-3">
                  score {fmtNum(h.score, 1)} · {h.supporting.length} supporting · {h.contradicting.length} contradicting
                </div>
                <div className="mt-1 text-xs text-fg-2">
                  <span className="text-fg-3">Limitation:</span> {h.limitation}
                </div>
                <div className="text-xs text-fg-2">
                  <span className="text-fg-3">Next check:</span> {h.next_check}
                </div>
              </button>
              {h.feature && (
                <button type="button" onClick={() => onFeature(h.feature!)} className="mt-0.5 ml-3 text-2xs text-accent underline underline-offset-2 hover:decoration-2">
                  View {h.feature} distribution{h.segment ? ` (${h.segment})` : ""}
                </button>
              )}
            </li>
          ))}
        </ol>
        {report.repair && (
          <div className="rounded-md border border-line px-3 py-2">
            <div className="text-xs font-semibold tracking-wide text-fg-3 uppercase">Proposed repair (not applied)</div>
            <KeyValue
              className="mt-1"
              items={[
                ["Kind", humanize(report.repair.kind)],
                ["Step", <span key="s" className="num text-xs">{JSON.stringify(report.repair.step)}</span>],
                ["Identifiable", report.repair.identifiable ? `yes · ${report.repair.identified_records} records by unit field` : "no — repair abstains"],
              ]}
            />
            <p className="mt-1 text-xs text-fg-2">{report.repair.rationale}</p>
          </div>
        )}
        {report.llm_summary && (
          <div className="rounded-md border border-line px-3 py-2 text-xs text-fg-2">
            <div className="mb-1 font-semibold text-fg-3">Local model summary (validated against evidence IDs; advisory only)</div>
            {report.llm_summary}
          </div>
        )}
      </Panel>
      <Panel title="Evidence" subtitle={hl ? `Showing evidence cited by: ${hl.title}` : `${report.evidence.length} items · select an explanation to filter`} scrollable bodyClassName="scroll-thin flex max-h-[720px] flex-col gap-1.5 overflow-auto">
        {(hl ? report.evidence.filter((e) => related.has(e.id)) : report.evidence).map((e) => {
          const contra = hl?.contradicting.includes(e.id);
          return (
            <div key={e.id} className={cx("rounded-md border px-3 py-2", contra ? "border-fail/40" : "border-line")}>
              <div className="flex items-start justify-between gap-2">
                <span className="text-sm text-fg">{e.statement}</span>
                {hl && <Badge tone={contra ? "fail" : "ok"}>{contra ? "contradicts" : "supports"}</Badge>}
              </div>
              <div className="num mt-0.5 text-2xs text-fg-3">
                {e.id} · {e.calculation}
                {e.n != null ? ` · n=${e.n}` : ""}
                {e.window ? ` · ${fmtTime(e.window[0])}–${fmtTime(e.window[1])}` : ""}
              </div>
            </div>
          );
        })}
        {hl && [...related].filter((id) => !evMap.has(id)).length > 0 && <p className="text-2xs text-warn">Some cited evidence IDs are not in this report.</p>}
        {report.checks.length > 0 && (
          <div className="mt-2">
            <div className="text-xs font-semibold tracking-wide text-fg-3 uppercase">Checks to run</div>
            <ul className="mt-1 list-disc pl-5 text-xs text-fg-2">
              {report.checks.map((c, i) => (
                <li key={i}>{c.description}</li>
              ))}
            </ul>
          </div>
        )}
      </Panel>
    </div>
  );
}
