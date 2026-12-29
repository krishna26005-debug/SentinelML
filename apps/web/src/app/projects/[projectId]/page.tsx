"use client";

import { ArrowRight, Table2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, useState } from "react";

import { DistributionDrawer } from "@/components/distribution";
import { IncidentDrawer } from "@/components/incident-drawer";
import { IncidentTable } from "@/components/incident-table";
import { ReplayControls, TimeCursor } from "@/components/replay-controls";
import { TimelineChart } from "@/components/timeline-chart";
import { Badge, Button, cx, ErrorState, Panel, Skeleton, StateView, Tip } from "@/components/ui";
import type { Overview, StripItem, Timeline } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime, reasonText } from "@/lib/format";
import { isActiveRun, modelInputs, useContract, useIncidents, useOverview, useTimeline } from "@/lib/project-hooks";
import { useUrlState } from "@/lib/url-state";

const STATE_TONE: Record<Overview["state"], "ok" | "warn" | "fail" | "accent" | "neutral"> = {
  healthy: "ok",
  degraded: "fail",
  investigating: "warn",
  insufficient_evidence: "neutral",
  empty: "neutral",
  mitigated: "accent",
};
const STATE_LABEL: Record<Overview["state"], string> = {
  healthy: "Healthy",
  degraded: "Degraded",
  investigating: "Investigating",
  insufficient_evidence: "Insufficient evidence",
  empty: "No data",
  mitigated: "Mitigated",
};

export default function ProjectOverview() {
  const { projectId: pid } = useParams<{ projectId: string }>();
  const projectId = Number(pid);
  const url = useUrlState();
  const asOf = url.get("as_of");
  const incidentParam = url.get("incident");
  const feature = url.get("feature");
  const [showTable, setShowTable] = useState(false);

  const contract = useContract(projectId);
  // poll only while live; the overview tells us whether a replay is active
  const [live, setLive] = useState(true);
  const ov = useOverview(projectId, asOf, live);
  const tl = useTimeline(projectId, asOf, live);
  const inc = useIncidents(projectId, asOf, live);
  const runActive = isActiveRun(ov.data?.run);
  if (ov.data && live !== runActive) setLive(runActive);

  const inputs = useMemo(() => modelInputs(contract.data), [contract.data]);
  const focusId = incidentParam ? Number(incidentParam) : (ov.data?.focus_incident?.id ?? null);
  const minCov = Number(contract.data?.monitoring_config?.min_label_coverage ?? 0.6);

  if (ov.isError) return <div className="p-6"><ErrorState error={ov.error} onRetry={() => ov.refetch()} what="project" /></div>;
  if (!ov.data) return <OverviewSkeleton />;
  const o = ov.data;
  const runId = (o.run?.id as number | undefined) ?? null;
  const pickTime = (ms: number) => {
    const cps = tl.data?.checkpoints ?? [];
    if (!cps.length) return;
    // snap to the nearest stored checkpoint at or before the click (as-of reads are checkpoint-aligned)
    let best = cps[0];
    for (const c of cps) if (new Date(c).getTime() <= ms) best = c;
    url.set({ as_of: best === cps[cps.length - 1] ? null : best });
  };

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      {/* model heading */}
      <section aria-labelledby="model-heading" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 id="model-heading" className="text-title font-semibold tracking-tight text-fg">
                {o.project.name}
              </h1>
              <Badge tone={STATE_TONE[o.state]}>{STATE_LABEL[o.state]}</Badge>
              {o.model_label && (
                <Tip content={o.pipeline_description ?? ""}>
                  <span>
                    <Badge>
                      serving {o.model_label}/{o.pipeline_label}
                    </Badge>
                  </span>
                </Tip>
              )}
              {!o.is_latest && <Badge tone="accent">historical · read-only</Badge>}
            </div>
            <p className="mt-1 max-w-4xl text-md text-fg-2">{o.sentence}</p>
          </div>
          <PrimaryAction o={o} projectId={projectId} asOf={asOf} />
        </div>
        {runId && <ReplayControls runId={runId} />}
      </section>

      {tl.data && tl.data.checkpoints.length > 0 && (
        <TimeCursor checkpoints={tl.data.checkpoints} asOf={o.as_of} latest={o.latest} onChange={(iso) => url.set({ as_of: iso })} start={(o.run?.start_time as string | undefined) ?? null} />
      )}

      <KpiStrip items={o.strip} />

      {o.state === "empty" ? (
        <Panel>
          <StateView
            kind="empty"
            title="No predictions yet"
            detail={
              o.run
                ? "The replay is starting. The first checkpoint appears after 250 events."
                : "Send predictions with the Python SDK or the REST API, then outcomes as they arrive."
            }
            action={
              !o.run && (
                <Link href="/settings#quickstart">
                  <Button variant="primary">Connect a model</Button>
                </Link>
              )
            }
          />
        </Panel>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(320px,1fr)]">
          <Panel
            title="Timeline"
            subtitle={tl.data ? `${tl.data.window_seconds / 3600} h tumbling windows · checkpoints every ${tl.data.checkpoint_seconds / 60} min · event time UTC` : undefined}
            actions={
              <Button size="sm" variant="ghost" onClick={() => setShowTable((s) => !s)} icon={<Table2 className="size-3.5" aria-hidden />} aria-pressed={showTable}>
                {showTable ? "Chart" : "Data table"}
              </Button>
            }
            bodyClassName="p-2"
          >
            {tl.isError ? (
              <ErrorState error={tl.error} onRetry={() => tl.refetch()} what="timeline" />
            ) : !tl.data ? (
              <Skeleton className="h-[420px]" />
            ) : tl.data.points.length === 0 ? (
              <StateView kind="insufficient" title="No completed window yet" detail="A window appears once its first checkpoint is computed." />
            ) : showTable ? (
              <TimelineTable tl={tl.data} />
            ) : (
              <>
                <TimelineChart tl={tl.data} incidents={inc.data ?? []} focusIncidentId={focusId} modelInputs={inputs} height={430} onPickTime={pickTime} minCoverage={minCov} />
                <Legend />
              </>
            )}
          </Panel>
          <EvidencePanel o={o} onFeature={(f) => url.set({ feature: f })} projectId={projectId} asOf={asOf} />
        </div>
      )}

      <Panel title="Incidents" subtitle={`Visible as of ${fmtTime(o.as_of)} UTC`} bodyClassName="p-0">
        {inc.isError ? (
          <div className="p-4">
            <ErrorState error={inc.error} onRetry={() => inc.refetch()} what="incidents" />
          </div>
        ) : !inc.data ? (
          <Skeleton className="m-4 h-24" />
        ) : inc.data.length === 0 ? (
          <div className="px-4">
            <StateView kind="empty" title="No incidents at this cursor" detail="Alerts open incidents only when evidence persists beyond the configured policy." compact />
          </div>
        ) : (
          <IncidentTable incidents={inc.data} selectedId={incidentParam ? Number(incidentParam) : null} onSelect={(i) => url.set({ incident: String(i.id) }, "push")} />
        )}
      </Panel>

      <IncidentDrawer incidentId={incidentParam ? Number(incidentParam) : null} asOf={asOf} onClose={() => url.set({ incident: null })} />
      <DistributionDrawer projectId={projectId} feature={feature} asOf={asOf} onClose={() => url.set({ feature: null })} />
    </div>
  );
}

function PrimaryAction({ o, projectId, asOf }: { o: Overview; projectId: number; asOf: string | null }) {
  const a = o.primary_action as { kind: string; label: string; incident_id?: number };
  const q = asOf ? `?as_of=${encodeURIComponent(asOf)}` : "";
  const href =
    a.kind === "incident" && a.incident_id
      ? `/incidents/${a.incident_id}${q}`
      : a.kind === "quickstart"
        ? "/settings#quickstart"
        : `/projects/${projectId}/drift${q}`;
  return (
    <Link href={href}>
      <Button variant="primary" icon={<ArrowRight className="size-3.5" aria-hidden />}>
        {a.label}
      </Button>
    </Link>
  );
}

function KpiStrip({ items }: { items: StripItem[] }) {
  return (
    <dl
      className={cx(
        "grid grid-cols-2 gap-3",
        items.length > 4 ? "md:grid-cols-5" : "md:grid-cols-4",
      )}
    >
      {items.map((s, i) => (
        <div
          key={s.key}
          className={cx(
            "surface relative flex flex-col gap-0.5 overflow-hidden rounded-lg border border-line px-4 py-3",
            // an odd last item fills its row on the two-column (narrow) layout
            items.length % 2 === 1 && i === items.length - 1 && "col-span-2 md:col-span-1",
          )}
        >
          <span
            aria-hidden
            className={cx(
              "absolute inset-x-0 top-0 h-0.5",
              s.status === "ok" ? "bg-ok/70" : s.status === "warn" ? "bg-warn/80" : s.status === "fail" ? "bg-fail/80" : "bg-line-strong",
            )}
          />
          <dt className="flex items-center gap-1.5 text-xs text-fg-3">
            <span
              aria-hidden
              className={cx("size-1.5 rounded-full", s.status === "ok" ? "bg-ok" : s.status === "warn" ? "bg-warn" : s.status === "fail" ? "bg-fail" : "bg-fg-3")}
            />
            {s.label}
            <span className="sr-only">status {s.status}</span>
          </dt>
          <dd className={cx("num text-2xl font-semibold tracking-tight", s.status === "fail" ? "text-fail" : "text-fg")}>{s.display}</dd>
          <dd className="truncate text-2xs text-fg-3" title={`${s.denominator} · ${s.comparison}`}>
            {s.denominator} · {s.comparison}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Legend() {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 px-2 pt-1 pb-1 text-2xs text-fg-3" aria-label="Chart legend">
      <li className="flex items-center gap-1.5">
        <span className="h-0.5 w-4 bg-accent" aria-hidden /> observed (mature windows)
      </li>
      <li className="flex items-center gap-1.5">
        <span className="w-4 border-t-2 border-dashed border-control" aria-hidden /> reference / control
      </li>
      <li className="flex items-center gap-1.5">
        <span className="h-2.5 w-4 bg-fg-3/20" aria-hidden /> immature outcomes (no metric shown)
      </li>
      <li className="flex items-center gap-1.5">
        <span className="h-2.5 w-4 border border-accent bg-accent-weak" aria-hidden /> focused incident
      </li>
      <li>Click the chart to move the cursor to that checkpoint.</li>
    </ul>
  );
}

function TimelineTable({ tl }: { tl: Timeline }) {
  return (
    <div className="scroll-thin max-h-[440px] overflow-auto" tabIndex={0} role="region" aria-label="Per-window metrics table">
      <table className="num w-full text-left text-xs">
        <caption className="sr-only">Per-window metrics as of the cursor</caption>
        <thead className="sticky top-0 bg-panel text-fg-3">
          <tr>
            {["Window start", "n", "Coverage", "Positives", "AP", "Recall", "FPR", "Max input shift", "Integrity", "Pipeline"].map((h) => (
              <th key={h} scope="col" className="px-2 py-1.5 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {tl.points.map((p) => (
            <tr key={p.start} className="border-t border-line">
              <td className="px-2 py-1">{fmtTime(p.start)}{p.partial && <span className="text-fg-3"> (partial)</span>}</td>
              <td className="px-2">{p.n}</td>
              <td className="px-2">{fmtPct(p.coverage.value)}</td>
              <td className="px-2">{p.positives}</td>
              <td className="px-2">{p.mature ? fmtNum(p.average_precision.value) : <span className="text-fg-3">{reasonText(p.maturity_reason)}</span>}</td>
              <td className="px-2">{p.mature ? fmtNum(p.recall.value) : "—"}</td>
              <td className="px-2">{p.mature ? fmtNum(p.fpr.value) : "—"}</td>
              <td className="px-2">{fmtNum(p.drift_max_model_input, 2)}</td>
              <td className="px-2">{p.integrity_violations}</td>
              <td className="px-2">{p.pipeline_versions.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface TopFeature {
  feature: string;
  effect: number | null;
  qvalue: number | null;
  flagged: boolean;
  model_input: boolean;
  n_cur: number | null;
  type: string;
  unit: string | null;
  top_segment: string | null;
}

function EvidencePanel({ o, onFeature, projectId, asOf }: { o: Overview; onFeature: (f: string) => void; projectId: number; asOf: string | null }) {
  const tops = o.top_features as unknown as TopFeature[];
  const seg = o.affected_segment as null | {
    segment: string;
    current: { n?: number; coverage?: { value: number | null } } | null;
    mature: { average_precision?: { value: number | null; reason?: string | null; n?: number }; n?: number } | null;
    mature_window: string | null;
  };
  const f = o.focus_incident;
  return (
    <Panel title="Evidence at cursor" subtitle={`Trailing window ending ${fmtTime(o.as_of)} UTC`} bodyClassName="flex flex-col gap-4">
      {f ? (
        <div className="rounded-md border border-line bg-panel-2 p-3">
          <div className="text-xs text-fg-3">Focused incident #{f.ordinal}</div>
          <div className="text-sm font-medium text-fg">{f.title}</div>
          <div className="mt-1 text-xs text-fg-2">
            {f.evidence_status} · {f.impact}
          </div>
          <div className="num mt-1 text-2xs text-fg-3">
            first signal {fmtTime(f.first_seen)} UTC · next: {f.next_action}
          </div>
        </div>
      ) : (
        <p className="text-sm text-fg-2">No incident in focus.</p>
      )}
      <div>
        <h3 className="mb-1.5 text-xs font-semibold tracking-wide text-fg-3 uppercase">Largest input shifts</h3>
        {tops.length === 0 ? (
          <StateView kind="insufficient" title="No shift estimates" detail="Too few observations in the trailing window." compact />
        ) : (
          <ul className="flex flex-col">
            {tops.map((t) => (
              <li key={t.feature}>
                <button
                  type="button"
                  onClick={() => onFeature(t.feature)}
                  className="grid w-full grid-cols-[1fr_auto] items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-panel-2"
                >
                  <span className="min-w-0">
                    <span className="num truncate text-sm text-fg">{t.feature}</span>
                    <span className="ml-1.5 text-2xs text-fg-3">{t.model_input ? "model input" : "not used by model"}</span>
                    {t.top_segment && t.flagged && <span className="ml-1.5 text-2xs text-fg-3">· most in {t.top_segment}</span>}
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="num text-sm text-fg">{fmtNum(t.effect, 2)}</span>
                    {t.flagged ? <Badge tone={t.model_input ? "fail" : "warn"}>flagged</Badge> : <Badge>below cutoff</Badge>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-1 px-2 text-2xs text-fg-3">Effect: Wasserstein ÷ reference IQR (numeric) or JSD (categorical). Flag requires q ≤ α after BH correction and effect ≥ cutoff.</p>
      </div>
      {seg && (
        <div>
          <h3 className="mb-1.5 text-xs font-semibold tracking-wide text-fg-3 uppercase">Affected population</h3>
          <div className="rounded-md border border-line px-3 py-2 text-sm">
            <div className="text-fg">
              Segment <span className="num font-medium">{seg.segment}</span>
            </div>
            <div className="num mt-0.5 text-xs text-fg-2">
              current window n={seg.current?.n ?? "—"}
              {seg.mature?.average_precision && (
                <>
                  {" "}
                  · latest mature AP{" "}
                  {seg.mature.average_precision.value != null ? fmtNum(seg.mature.average_precision.value) : reasonText(seg.mature.average_precision.reason)}
                </>
              )}
            </div>
          </div>
        </div>
      )}
      <Link className="text-xs text-accent underline underline-offset-2 hover:decoration-2" href={`/projects/${projectId}/drift${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`}>
        Open drift explorer →
      </Link>
    </Panel>
  );
}

function OverviewSkeleton() {
  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-6 py-4" aria-busy="true" aria-label="Loading overview">
      <Skeleton className="h-8 w-80" />
      <Skeleton className="h-5 w-[600px] max-w-full" />
      <Skeleton className="h-20" />
      <div className="grid gap-4 xl:grid-cols-[2fr_1fr]">
        <Skeleton className="h-[460px]" />
        <Skeleton className="h-[460px]" />
      </div>
    </div>
  );
}
