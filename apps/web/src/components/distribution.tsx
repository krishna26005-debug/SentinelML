"use client";

import { useQuery } from "@tanstack/react-query";

import { api, qs, type Distribution } from "@/lib/api";
import { fmtCompact, fmtInt, fmtPct, fmtTime } from "@/lib/format";
import type { Tokens } from "@/lib/theme";

import { axisCommon, Chart, tooltipCommon } from "./chart";
import { Drawer } from "./drawer";
import { Badge, ErrorState, KeyValue, Skeleton, StateView } from "./ui";

export function DistributionChart({ d, height = 240 }: { d: Distribution; height?: number }) {
  const labels =
    d.kind === "categorical"
      ? (d.categories ?? [])
      : (d.edges ?? []).slice(0, -1).map((e, i) => `${fmtCompact(e)}–${fmtCompact((d.edges ?? [])[i + 1])}`);
  const build = (t: Tokens) => ({
    grid: { left: 44, right: 12, top: 28, bottom: 52 },
    legend: { top: 0, right: 0, textStyle: { color: t.text2, fontSize: 11 }, itemWidth: 14, itemHeight: 8 },
    tooltip: {
      ...tooltipCommon(t),
      trigger: "axis",
      formatter: (ps: { dataIndex: number }[]) => {
        const i = ps[0].dataIndex;
        return `<b>${labels[i]}</b>${d.unit ? ` ${d.unit}` : ""}<br/>Reference: ${fmtPct(d.ref[i], 1)} (${fmtInt(d.ref_counts[i])})<br/>Current: ${fmtPct(d.cur[i], 1)} (${fmtInt(d.cur_counts[i])})`;
      },
    },
    xAxis: { type: "category", data: labels, ...axisCommon(t), axisLabel: { ...axisCommon(t).axisLabel, rotate: d.kind === "categorical" ? 0 : 40, fontSize: 10 } },
    yAxis: { type: "value", ...axisCommon(t), axisLabel: { ...axisCommon(t).axisLabel, formatter: (v: number) => `${(v * 100).toFixed(0)}%` } },
    series: [
      { name: `Reference (n=${fmtInt(d.n_ref)})`, type: "bar", data: d.ref, itemStyle: { color: "transparent", borderColor: t.control, borderWidth: 1.5, borderType: "dashed" }, barGap: "-100%", barCategoryGap: "8%" },
      { name: `Current (n=${fmtInt(d.n_cur)})`, type: "bar", data: d.cur, itemStyle: { color: t.accent, opacity: 0.55 } },
    ],
  });
  return <Chart build={build} deps={[d]} height={height} ariaLabel={`Distribution of ${d.feature}: reference versus current, identical bins, normalised`} />;
}

export function DistributionDrawer({
  projectId,
  feature,
  asOf,
  segment,
  onClose,
}: {
  projectId: number;
  feature: string | null;
  asOf: string | null;
  segment?: string | null;
  onClose: () => void;
}) {
  const q = useQuery({
    queryKey: ["dist", projectId, feature, asOf, segment],
    queryFn: () => api<Distribution>(`/v1/projects/${projectId}/features/${encodeURIComponent(feature!)}/distribution${qs({ as_of: asOf, segment })}`),
    enabled: !!feature,
  });
  const d = q.data;
  return (
    <Drawer
      open={!!feature}
      onOpenChange={(o) => !o && onClose()}
      title={<span className="num">{feature}</span>}
      subtitle={d ? `Trailing window ${fmtTime(d.window[0])} – ${fmtTime(d.window[1])} UTC${segment ? ` · segment ${segment}` : ""}` : undefined}
    >
      {q.isLoading ? (
        <Skeleton className="h-60" />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} what="distribution" />
      ) : !d || d.reason ? (
        <StateView kind="insufficient" title="No distribution" detail={d?.reason ?? "No data"} />
      ) : d.n_cur === 0 ? (
        <StateView kind="empty" title="No observations in this window" />
      ) : (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap gap-1.5">
            <Badge tone={d.model_input ? "accent" : "neutral"}>{d.model_input ? "model input" : "not a model input"}</Badge>
            {d.unit && <Badge>unit: {d.unit}</Badge>}
            {d.log_scale && <Badge>log-spaced bins</Badge>}
            {d.unseen && d.unseen.length > 0 && <Badge tone="fail">unseen: {d.unseen.join(", ")}</Badge>}
          </div>
          <DistributionChart d={d} />
          <KeyValue
            items={[
              ["Bins", d.kind === "categorical" ? `${d.categories?.length} categories (union of reference and current)` : `${(d.edges?.length ?? 1) - 1} identical bins for both samples`],
              ["Reference", `${d.reference.name} · n=${fmtInt(d.n_ref)}`],
              ["Current", `n=${fmtInt(d.n_cur)} observed in window`],
              ["Missing", `reference ${typeof d.missing_ref === "number" ? (d.missing_ref <= 1 && d.kind === "categorical" ? fmtPct(d.missing_ref, 1) : fmtInt(d.missing_ref)) : "—"} · current ${typeof d.missing_cur === "number" ? (d.missing_cur <= 1 && d.kind === "categorical" ? fmtPct(d.missing_cur, 1) : fmtInt(d.missing_cur)) : "—"}`],
              ["Values", "proportions within each sample (bars sum to 100%)"],
            ]}
          />
          {d.note && <p className="text-2xs text-fg-3">{d.note}</p>}
          <details className="text-xs">
            <summary className="cursor-pointer text-fg-2">Data table</summary>
            <div className="scroll-thin mt-2 max-h-72 overflow-auto" tabIndex={0} role="region" aria-label="Distribution data table">
              <table className="num w-full text-left text-xs">
                <thead className="text-fg-3">
                  <tr>
                    <th className="py-1 pr-2 font-medium">Bin</th>
                    <th className="pr-2 font-medium">Ref count</th>
                    <th className="pr-2 font-medium">Ref %</th>
                    <th className="pr-2 font-medium">Cur count</th>
                    <th className="font-medium">Cur %</th>
                  </tr>
                </thead>
                <tbody>
                  {d.ref.map((_, i) => (
                    <tr key={i} className="border-t border-line">
                      <td className="py-1 pr-2">{d.kind === "categorical" ? d.categories?.[i] : `${fmtCompact(d.edges![i])} – ${fmtCompact(d.edges![i + 1])}`}</td>
                      <td className="pr-2">{fmtInt(d.ref_counts[i])}</td>
                      <td className="pr-2">{fmtPct(d.ref[i], 1)}</td>
                      <td className="pr-2">{fmtInt(d.cur_counts[i])}</td>
                      <td>{fmtPct(d.cur[i], 1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </div>
      )}
    </Drawer>
  );
}
