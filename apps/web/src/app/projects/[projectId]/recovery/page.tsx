"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Clock, RotateCcw, ShieldCheck, XCircle } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { Badge, Button, cx, ErrorState, Field, inputCls, KeyValue, Panel, Skeleton, StateView, Tip } from "@/components/ui";
import { api, type Deployment, type Evaluation } from "@/lib/api";
import { fmtInt, fmtNum, fmtTime, humanize } from "@/lib/format";
import { useMe } from "@/lib/hooks";
import { useUrlState } from "@/lib/url-state";

interface Delta { reps: number; delta: number; ci_low: number; ci_high: number; method?: string }
interface CandResult {
  n: number;
  ap: number | null;
  fpr: number | null;
  recall: number | null;
  precision: number | null;
  brier: number | null;
  positives: number;
  threshold: number;
  latency_ms: number;
  segment_regressions: { metric: string; segment: string; baseline: number; candidate: number }[];
  ap_delta_vs_no_change: Delta | null;
}
interface Decision {
  id: number;
  action: string;
  candidate: string | null;
  reason: string;
  actor: string;
  revision_before: number;
  revision_after: number;
  verification?: { pipeline: string; score: number; decision: number } | null;
  clock: string | null;
  created_at: string;
  from?: string;
  to?: string;
  evaluation_id?: number | null;
}

const ORDER = ["no_change", "data_correction", "retrain_recent", "challenger"];
const CAND_TEXT: Record<string, string> = {
  no_change: "Do nothing (control)",
  data_correction: "Scoped data correction",
  retrain_recent: "Retrain on recent data",
  challenger: "Gradient-boosted challenger",
};

export default function RecoveryPage() {
  const { projectId: pid } = useParams<{ projectId: string }>();
  const projectId = Number(pid);
  const url = useUrlState();
  const evalParam = url.get("evaluation");
  const evals = useQuery({
    queryKey: ["evaluations", projectId],
    queryFn: () => api<Evaluation[]>(`/v1/projects/${projectId}/evaluations`),
    refetchInterval: (q) => (q.state.data?.some((e) => ["queued", "running", "forward_pending"].includes(e.status)) ? 3000 : false),
  });
  const dep = useQuery({ queryKey: ["deployment", projectId], queryFn: () => api<Deployment>(`/v1/projects/${projectId}/deployment`) });
  const decisions = useQuery({ queryKey: ["decisions", projectId], queryFn: () => api<Decision[]>(`/v1/projects/${projectId}/decisions`) });

  const list = evals.data ?? [];
  const selected = list.find((e) => String(e.id) === evalParam) ?? list[0];

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Recovery</h1>
        <p className="mt-1 max-w-4xl text-md text-fg-2">
          Every candidate is compared with doing nothing on the same held-out rows. The winner is frozen at decision time, then confirmed on future rows it never saw.
          Activation needs a human approval with a reason and is verified with a probe prediction.
        </p>
      </div>
      <DeploymentPanel projectId={projectId} dep={dep} decisions={decisions.data ?? []} />
      {evals.isError ? (
        <ErrorState error={evals.error} onRetry={() => evals.refetch()} what="evaluations" />
      ) : !evals.data ? (
        <Skeleton className="h-64" />
      ) : list.length === 0 ? (
        <Panel>
          <StateView kind="empty" title="No evaluations yet" detail="Open an incident and choose “Evaluate repairs” to freeze a decision time and compare candidates." action={<Link href={`/projects/${projectId}/incidents`}><Button>View incidents</Button></Link>} />
        </Panel>
      ) : (
        <>
          {list.length > 1 && (
            <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Evaluations">
              {list.map((e) => (
                <button
                  key={e.id}
                  role="tab"
                  aria-selected={e.id === selected?.id}
                  onClick={() => url.set({ evaluation: String(e.id) })}
                  className={cx("rounded-md border px-2.5 py-1 text-xs", e.id === selected?.id ? "border-accent bg-accent-weak text-fg" : "border-line text-fg-2 hover:border-line-strong")}
                >
                  Evaluation {e.id} · {humanize(e.status)}
                </button>
              ))}
            </div>
          )}
          {selected && <EvaluationView ev={selected} dep={dep.data} />}
        </>
      )}
      <Panel title="Decision history" subtitle="Append-only; every activation and rollback is verified by a probe" bodyClassName="p-0">
        {!decisions.data ? (
          <Skeleton className="m-4 h-16" />
        ) : decisions.data.length === 0 ? (
          <div className="px-4">
            <StateView kind="empty" title="No decisions recorded" compact />
          </div>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="text-xs text-fg-3">
                <tr className="border-b border-line">
                  {["Action", "Candidate", "Actor", "Revision", "Probe", "Event time", "Reason"].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {decisions.data.map((d) => (
                  <tr key={d.id} className="border-b border-line last:border-0">
                    <td className="px-3 py-2"><Badge tone={d.action === "approve" ? "ok" : d.action === "rollback" ? "warn" : "neutral"}>{d.action}</Badge></td>
                    <td className="px-3">{d.candidate ? humanize(d.candidate) : d.from ? `${d.from} → ${d.to}` : "—"}</td>
                    <td className="px-3 text-fg-2">{d.actor}</td>
                    <td className="num px-3">{d.revision_before} → {d.revision_after}</td>
                    <td className="num px-3 text-fg-2">{d.verification ? `${d.verification.pipeline} · score ${fmtNum(d.verification.score)}` : "—"}</td>
                    <td className="num px-3 text-fg-2">{fmtTime(d.clock)}</td>
                    <td className="max-w-[360px] truncate px-3 text-fg-2" title={d.reason}>{d.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}

function DeploymentPanel({ projectId, dep, decisions }: { projectId: number; dep: ReturnType<typeof useQuery<Deployment>>; decisions: Decision[] }) {
  const me = useMe();
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const [open, setOpen] = useState(false);
  const rollback = useMutation({
    mutationFn: () => api<Decision>(`/v1/projects/${projectId}/rollback`, { method: "POST", json: { reason, expected_revision: dep.data!.revision } }),
    onSuccess: () => {
      setOpen(false);
      setReason("");
      void qc.invalidateQueries();
    },
  });
  if (dep.isError) return <ErrorState error={dep.error} onRetry={() => dep.refetch()} what="deployment" />;
  if (!dep.data) return <Skeleton className="h-24" />;
  const d = dep.data;
  const lastApprove = decisions.filter((x) => x.action === "approve").at(-1);
  return (
    <Panel
      title="Serving now"
      subtitle={`${d.environment} · revision ${d.revision}`}
      actions={
        d.previous_pipeline ? (
          <Button size="sm" variant="danger" icon={<RotateCcw className="size-3.5" aria-hidden />} onClick={() => setOpen((o) => !o)} disabled={me.data?.read_only}>
            Roll back to {d.previous_pipeline.label}
          </Button>
        ) : null
      }
    >
      <KeyValue
        items={[
          ["Pipeline", `${d.pipeline.label} · ${d.pipeline.description}`],
          ["Model", d.pipeline.model_label],
          ["Spec hash", <span key="h" className="num">{d.pipeline.spec_hash.slice(0, 16)}</span>],
          ["Activated", `${fmtTime(d.activated_at_clock)} UTC event time by ${d.activated_by}`],
          ["Previous", d.previous_pipeline ? `${d.previous_pipeline.label} · ${d.previous_pipeline.description}` : "—"],
        ]}
      />
      {lastApprove && d.pipeline.created_from_evaluation_id && <p className="mt-2 text-xs text-fg-3">Created from evaluation {d.pipeline.created_from_evaluation_id}.</p>}
      {open && (
        <form
          className="mt-3 flex flex-col gap-2 rounded-md border border-fail/30 p-3"
          onSubmit={(e) => {
            e.preventDefault();
            rollback.mutate();
          }}
        >
          <Field label="Reason for rollback (recorded in the audit log)" htmlFor="rb-reason">
            <textarea id="rb-reason" className={cx(inputCls, "h-16 py-1.5")} value={reason} onChange={(e) => setReason(e.target.value)} minLength={8} required />
          </Field>
          <div className="flex gap-2">
            <Button type="submit" variant="danger" disabled={reason.trim().length < 8 || rollback.isPending}>
              Confirm rollback (expects revision {d.revision})
            </Button>
            <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
          </div>
          {rollback.isError && <ErrorState error={rollback.error} what="rollback" />}
        </form>
      )}
    </Panel>
  );
}

function DeltaCell({ d }: { d: Delta | null | undefined }) {
  if (!d) return <span className="text-fg-3">control</span>;
  const pos = d.ci_low > 0;
  const neg = d.ci_high < 0;
  return (
    <Tip content={`Paired moving-block bootstrap, ${d.reps} reps. Positive = better than doing nothing on the same rows.`}>
      <span className={cx("num whitespace-nowrap", pos ? "text-ok" : neg ? "text-fail" : "text-fg-2")}>
        {d.delta >= 0 ? "+" : ""}
        {fmtNum(d.delta)} <span className="text-fg-3">[{fmtNum(d.ci_low)}, {fmtNum(d.ci_high)}]</span>
      </span>
    </Tip>
  );
}

function EvaluationView({ ev, dep }: { ev: Evaluation; dep: Deployment | undefined }) {
  const v = ev.validation as { blocks?: { val_rows: number; val_positives: number; train_rows: number; val_span: string[]; train_span: string[]; restricted_to_change: boolean }; results?: Record<string, CandResult>; investigation?: { diagnosis: string } };
  const sel = ev.selection as { winner?: string; verdicts?: Record<string, { eligible: boolean; reasons: string[] }>; rationale?: string };
  const fwd = ev.forward as { status?: string; n?: number; span?: string[]; coverage?: number; positives?: number; results?: Record<string, CandResult>; frozen_hash_checked?: string };
  const approval = ev.approval as Record<string, { eligible: boolean; reasons: string[]; deployment_revision: number }>;
  const cands = ORDER.filter((c) => v.results?.[c] || (ev.candidates as Record<string, unknown>)[c]);
  const winner = sel.winner;
  const running = ev.status === "queued" || ev.status === "running";

  return (
    <div className="flex flex-col gap-4">
      <Panel
        title={`Evaluation ${ev.id}`}
        subtitle={`Decision time ${fmtTime(ev.decision_time)} UTC · policy ${(ev.policy as { version?: string }).version} (${ev.policy_hash})`}
        actions={<StatusBadge status={ev.status} />}
      >
        {ev.incident_id && (
          <p className="mb-2 text-sm text-fg-2">
            For{" "}
            <Link className="text-accent underline underline-offset-2 hover:decoration-2" href={`/incidents/${ev.incident_id}`}>
              incident {ev.incident_id}
            </Link>
            {v.investigation ? ` · ${v.investigation.diagnosis}` : ""}
          </p>
        )}
        {running ? (
          <StateView kind="loading" title={ev.status === "queued" ? "Queued for the worker" : "Fitting and scoring candidates"} detail="Validation uses only outcomes visible at decision time." compact />
        ) : ev.status === "failed" ? (
          <StateView kind="failed" title="Evaluation failed" detail="See the worker log; the job can be retried safely." compact />
        ) : (
          v.blocks && (
            <KeyValue
              items={[
                ["Training block", `${fmtInt(v.blocks.train_rows)} rows · ${fmtTime(v.blocks.train_span[0])} – ${fmtTime(v.blocks.train_span[1])}${v.blocks.restricted_to_change ? " · after the estimated change only" : ""}`],
                ["Validation block", `${fmtInt(v.blocks.val_rows)} rows · ${v.blocks.val_positives} positives · ${fmtTime(v.blocks.val_span[0])} – ${fmtTime(v.blocks.val_span[1])}`],
                ["Frozen winner", winner ? <span key="w"><strong>{CAND_TEXT[winner] ?? winner}</strong> <span className="num text-fg-3">hash {ev.frozen_hash}</span></span> : "—"],
                ["Selection rule", sel.rationale ?? "—"],
              ]}
            />
          )
        )}
      </Panel>

      {v.results && (
        <Panel title="Candidates on the validation block" subtitle="Outcomes visible at decision time only · AP delta vs doing nothing on identical rows" bodyClassName="p-0">
          <CandidateTable cands={cands} results={v.results} verdicts={sel.verdicts} winner={winner} />
        </Panel>
      )}

      {v.results && (
        <Panel
          title="Forward test on unseen rows"
          subtitle={fwd.span ? `${fmtInt(fwd.n)} future rows · ${fmtTime(fwd.span[0])} – ${fmtTime(fwd.span[1])} · outcome coverage ${fmtNum(fwd.coverage, 3)}` : `Ends at ${fmtTime(ev.forward_end)} UTC event time`}
          actions={fwd.frozen_hash_checked ? <Badge tone={fwd.frozen_hash_checked === ev.frozen_hash ? "ok" : "fail"}>frozen hash {fwd.frozen_hash_checked === ev.frozen_hash ? "verified" : "MISMATCH"}</Badge> : null}
          bodyClassName="p-0"
        >
          {fwd.results ? (
            <CandidateTable cands={cands} results={fwd.results} winner={winner} forward />
          ) : (
            <div className="px-4">
              <StateView kind="stale" title={fwd.status === "waiting_for_outcomes" ? "Waiting for outcomes on future rows" : "Forward window has not elapsed"} detail={`The frozen choice is scored once the forward window (${(ev.policy as { forward_events?: number }).forward_events ?? "?"} events) ends and its outcomes arrive. Approval is blocked until then.`} />
            </div>
          )}
        </Panel>
      )}

      {winner && approval && <ApprovalPanel ev={ev} winner={winner} approval={approval} dep={dep} />}
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  const tone = status === "complete" ? "ok" : status === "failed" ? "fail" : status === "forward_pending" ? "warn" : "accent";
  return <Badge tone={tone}>{humanize(status)}</Badge>;
}

function CandidateTable({ cands, results, verdicts, winner, forward }: { cands: string[]; results: Record<string, CandResult>; verdicts?: Record<string, { eligible: boolean; reasons: string[] }>; winner?: string; forward?: boolean }) {
  return (
    <div className="scroll-thin overflow-x-auto">
      <table className="w-full min-w-[880px] text-left text-sm">
        <caption className="sr-only">{forward ? "Forward test results" : "Validation results"} per candidate</caption>
        <thead className="text-xs text-fg-3">
          <tr className="border-b border-line">
            {["Candidate", "AP", "Δ AP vs nothing [95% CI]", "Recall", "FPR", "Precision", "Brier", "Median latency", forward ? "Segment regressions" : "Verdict"].map((h) => (
              <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {cands.map((c) => {
            const r = results[c];
            const vd = verdicts?.[c];
            if (!r) return (
              <tr key={c} className="border-b border-line"><td className="px-3 py-2">{CAND_TEXT[c] ?? c}</td><td colSpan={8} className="px-3 text-fg-3">abstained: not enough data to fit</td></tr>
            );
            return (
              <tr key={c} className={cx("border-b border-line last:border-0", c === winner && "bg-accent-weak")}>
                <td className="px-3 py-2">
                  <span className={cx("font-medium", c === "no_change" ? "text-control" : "text-fg")}>{CAND_TEXT[c] ?? c}</span>
                  {c === winner && <Badge tone="accent" className="ml-1.5">frozen winner</Badge>}
                </td>
                <td className="num px-3">{fmtNum(r.ap)}</td>
                <td className="px-3"><DeltaCell d={r.ap_delta_vs_no_change} /></td>
                <td className="num px-3">{fmtNum(r.recall)}</td>
                <td className="num px-3">{fmtNum(r.fpr)}</td>
                <td className="num px-3">{fmtNum(r.precision)}</td>
                <td className="num px-3">{fmtNum(r.brier)}</td>
                <td className="num px-3">{fmtNum(r.latency_ms, 1)} ms</td>
                <td className="px-3 py-2 text-xs">
                  {forward ? (
                    r.segment_regressions.length ? r.segment_regressions.map((s) => `${s.segment} ${s.metric} ${fmtNum(s.baseline)}→${fmtNum(s.candidate)}`).join("; ") : <span className="text-fg-3">none</span>
                  ) : vd ? (
                    vd.eligible ? (
                      <span className="inline-flex items-center gap-1 text-ok"><CheckCircle2 className="size-3.5" aria-hidden /> eligible</span>
                    ) : (
                      <span className="text-fail">
                        <span className="inline-flex items-center gap-1"><XCircle className="size-3.5" aria-hidden /> ineligible</span>
                        <ul className="mt-0.5 list-disc pl-4 text-fg-2">{vd.reasons.map((x, i) => <li key={i}>{x}</li>)}</ul>
                      </span>
                    )
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ApprovalPanel({ ev, winner, approval, dep }: { ev: Evaluation; winner: string; approval: Record<string, { eligible: boolean; reasons: string[]; deployment_revision: number }>; dep: Deployment | undefined }) {
  const me = useMe();
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const a = approval[winner];
  const rev = dep?.revision ?? a?.deployment_revision;
  const decided = ev.decisions.length > 0;
  const act = useMutation({
    mutationFn: (kind: "approve" | "reject") => api(`/v1/evaluations/${ev.id}/${kind}`, { method: "POST", json: { candidate: winner, reason, expected_revision: rev } }),
    onSuccess: () => {
      setReason("");
      void qc.invalidateQueries();
    },
  });
  const isApprover = me.data && (me.data.mode === "local" || Object.values(me.data.roles).includes("approver"));
  const doNothingWins = winner === "no_change";
  return (
    <Panel title="Decision" subtitle={doNothingWins ? "The protocol selected doing nothing" : `Activate ${CAND_TEXT[winner] ?? winner}?`}>
      {doNothingWins ? (
        <p className="text-sm text-fg-2">No candidate demonstrated an improvement over the serving pipeline on held-out rows. Leaving the model unchanged is the supported decision. Record a rejection to close the evaluation.</p>
      ) : a?.eligible ? (
        <p className="flex items-center gap-1.5 text-sm text-ok"><ShieldCheck className="size-4" aria-hidden /> All gates pass: frozen winner, eligible on validation, confirmed on the forward test, deployment unchanged.</p>
      ) : (
        <div className="text-sm">
          <p className="flex items-center gap-1.5 text-warn"><Clock className="size-4" aria-hidden /> Approval blocked</p>
          <ul className="mt-1 list-disc pl-5 text-fg-2">{(a?.reasons ?? []).map((r, i) => <li key={i}>{r}</li>)}</ul>
        </div>
      )}
      {decided ? (
        <p className="mt-2 text-sm text-fg-2">A decision was recorded for this evaluation; see the decision history.</p>
      ) : (
        <form className="mt-3 flex flex-col gap-2" onSubmit={(e) => e.preventDefault()}>
          <Field label="Reason (required, recorded with your identity)" htmlFor="dec-reason">
            <textarea id="dec-reason" className={cx(inputCls, "h-16 py-1.5")} value={reason} onChange={(e) => setReason(e.target.value)} minLength={8} />
          </Field>
          <div className="flex flex-wrap gap-2">
            {!doNothingWins && (
              <Button variant="primary" disabled={!a?.eligible || reason.trim().length < 8 || act.isPending || !isApprover || me.data?.read_only} onClick={() => act.mutate("approve")}>
                Approve and activate (expects revision {rev})
              </Button>
            )}
            <Button disabled={reason.trim().length < 8 || act.isPending || !isApprover || me.data?.read_only} onClick={() => act.mutate("reject")}>
              {doNothingWins ? "Record: keep serving model" : "Reject"}
            </Button>
          </div>
          {!isApprover && me.data && <p className="text-xs text-warn">Your role cannot approve or reject. An approver must decide.</p>}
          {act.isError && <ErrorState error={act.error} what="decision" />}
          {act.isSuccess && <p className="text-xs text-ok">Decision recorded.</p>}
        </form>
      )}
    </Panel>
  );
}
