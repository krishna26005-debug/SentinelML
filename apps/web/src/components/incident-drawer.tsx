"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import Link from "next/link";

import { api, qs, type Alert, type Incident } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime, humanize } from "@/lib/format";

import { Drawer } from "./drawer";
import { Badge, Button, ErrorState, KeyValue, SeverityBadge, Skeleton, StateView } from "./ui";

export interface IncidentDetail {
  visible: boolean;
  reason?: string;
  first_seen?: string;
  as_of: string;
  latest: string;
  incident?: Incident;
  alerts?: Alert[];
  evaluations?: { id: number; status: string; decision_time: string; winner: string | null }[];
}

export function alertEvidenceLine(a: Alert): string {
  const e = a.evidence as Record<string, number | string | boolean | null | undefined>;
  switch (a.type) {
    case "performance":
      return `${fmtNum(e.value as number)} vs reference ${fmtNum(e.reference as number)}; Wilson interval [${fmtNum(e.ci_low as number)}, ${fmtNum(e.ci_high as number)}] at z=${e.ci_z} on k=${e.k}/n=${e.n}`;
    case "input_drift":
      return `effect ${fmtNum(e.effect as number, 2)} (cutoff ${fmtNum(e.effect_cutoff as number, 2)}), q=${e.qvalue != null ? Number(e.qvalue).toExponential(1) : "—"}${e.model_input === false ? " · not a model input" : ""}`;
    case "contract":
      return `${e.count ?? "?"} of ${e.n ?? "?"} records (${fmtPct(e.rate as number, 1)}) ${humanize(String(e.calculation ?? "").replace("integrity.", ""))}`;
    case "error_rate_change":
      return `Brier ${fmtNum(e.brier_before as number)} → ${fmtNum(e.brier_recent as number)} over ${e.n} labels (${e.calculation})`;
    case "label_shift":
      return `positive rate ${fmtPct(e.value as number, 1)} (${e.k}/${e.n}) vs reference ${fmtPct(e.reference as number, 1)}`;
    case "label_disagreement":
      return `${e.k} of ${e.n} audited outcomes disagree with the recorded label (${fmtPct(e.value as number, 1)}; interval [${fmtPct(e.ci_low as number, 1)}, ${fmtPct(e.ci_high as number, 1)}]) vs tolerated ${fmtPct(e.reference as number, 0)}`;
    case "label_delay":
      return `outcome coverage ${fmtPct(e.value as number, 1)} (${e.k}/${e.n}) vs usual ${fmtPct(e.baseline as number, 1)}`;
    case "score_drift":
      return `score distribution effect ${fmtNum(e.effect as number, 2)}`;
    default:
      return "";
  }
}

export function IncidentDrawer({ incidentId, asOf, onClose }: { incidentId: number | null; asOf: string | null; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["incident", incidentId, asOf],
    queryFn: () => api<IncidentDetail>(`/v1/incidents/${incidentId}${qs({ as_of: asOf })}`),
    enabled: !!incidentId,
  });
  const d = q.data;
  const inc = d?.incident;
  return (
    <Drawer
      open={!!incidentId}
      onOpenChange={(o) => !o && onClose()}
      title={inc ? `#${inc.ordinal} ${inc.title}` : "Incident"}
      subtitle={d ? `As of ${fmtTime(d.as_of)} UTC` : undefined}
      footer={
        incidentId ? (
          <Link href={`/incidents/${incidentId}${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`}>
            <Button variant="primary" icon={<ArrowRight className="size-3.5" aria-hidden />}>
              Open incident replay
            </Button>
          </Link>
        ) : null
      }
    >
      {q.isLoading ? (
        <Skeleton className="h-40" />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} what="incident" />
      ) : d && !d.visible ? (
        <StateView kind="insufficient" title="Not yet opened at this cursor" detail={`First signal at ${fmtTime(d.first_seen)} UTC — after the selected time.`} />
      ) : inc ? (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={inc.severity} />
            <Badge tone={inc.evidence_status === "measured impact" ? "fail" : "warn"}>{inc.evidence_status}</Badge>
            <Badge>{inc.status}</Badge>
          </div>
          <KeyValue
            items={[
              ["First signal", `${fmtTime(inc.first_seen)} UTC`],
              ["Last active", `${fmtTime(inc.last_seen)} UTC${inc.active ? " (still active at cursor)" : " (conditions cleared)"}`],
              ["Impact", inc.impact],
              ["Next action", inc.next_action],
              ["Model", inc.model_version ?? "—"],
            ]}
          />
          <div>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-fg-3 uppercase">Alerts ({d.alerts?.length ?? 0})</h3>
            <ol className="flex flex-col gap-2">
              {d.alerts?.map((a) => (
                <li key={a.id} className="rounded-md border border-line bg-panel-2 px-3 py-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium text-fg">{a.title}</span>
                    <SeverityBadge severity={a.severity} />
                  </div>
                  <div className="num mt-0.5 text-xs text-fg-2">{alertEvidenceLine(a)}</div>
                  <div className="num mt-0.5 text-2xs text-fg-3">
                    {fmtTime(a.first_seen)} UTC · {humanize(a.type)}
                    {a.segment ? ` · segment ${a.segment}` : ""}
                    {typeof (a.coverage_at_alert as { trailing?: number }).trailing === "number" &&
                      ` · outcome coverage at alert ${fmtPct((a.coverage_at_alert as { trailing: number }).trailing)}`}
                  </div>
                </li>
              ))}
            </ol>
          </div>
          {d.evaluations && d.evaluations.length > 0 && (
            <div>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-fg-3 uppercase">Recovery evaluations</h3>
              <ul className="flex flex-col gap-1 text-sm">
                {d.evaluations.map((e) => (
                  <li key={e.id}>
                    <Link className="text-accent underline underline-offset-2 hover:decoration-2" href={`/projects/${inc.project_id}/recovery?evaluation=${e.id}`}>
                      Evaluation {e.id}
                    </Link>{" "}
                    <span className="text-fg-2">
                      · {humanize(e.status)} · winner {e.winner ? humanize(e.winner) : "—"} · decided at {fmtTime(e.decision_time)} UTC
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      ) : null}
    </Drawer>
  );
}
