"use client";

import { useMemo } from "react";

import type { Incident, Timeline } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime, reasonText } from "@/lib/format";
import type { Tokens } from "@/lib/theme";

import { axisCommon, Chart, tooltipCommon } from "./chart";

const t2ms = (s: string) => new Date(s).getTime();

/**
 * Three aligned small multiples on one event-time axis:
 *   1. Average precision per mature window (observed, solid) vs reference (control, dashed)
 *   2. Input shift effect (max over model inputs, solid; max over non-model fields, dotted) vs alert cutoff
 *   3. Outcome coverage per window vs the maturity threshold
 * Immature windows are shaded and left empty in panel 1 — no claim before outcomes arrive.
 */
export function TimelineChart({
  tl,
  incidents,
  focusIncidentId,
  modelInputs,
  height = 400,
  onPickTime,
  minCoverage = 0.6,
  controlSeries,
}: {
  tl: Timeline;
  incidents: Incident[];
  focusIncidentId: number | null;
  modelInputs: string[];
  height?: number;
  onPickTime?: (ms: number) => void;
  minCoverage?: number;
  controlSeries?: { start: string; average_precision: number | null }[];
}) {
  const data = useMemo(() => {
    const W = tl.window_seconds * 1000;
    const mid = (s: string) => t2ms(s) + W / 2;
    const inputs = new Set(modelInputs);
    const ap = tl.points.map((p) => [mid(p.start), p.mature ? p.average_precision.value : null, p] as const);
    const immature = tl.points.filter((p) => !p.mature).map((p) => [{ xAxis: t2ms(p.start) }, { xAxis: t2ms(p.end) }]);
    const drIn = tl.points.map((p) => {
      const vals = Object.entries(p.drift_effects).filter(([k, v]) => inputs.has(k) && v !== null).map(([, v]) => v as number);
      return [mid(p.start), vals.length ? Math.max(0.01, ...vals) : null];
    });
    const drOut = tl.points.map((p) => {
      const vals = Object.entries(p.drift_effects).filter(([k, v]) => !inputs.has(k) && v !== null).map(([, v]) => v as number);
      return [mid(p.start), vals.length ? Math.max(0.01, ...vals) : null];
    });
    const cov = tl.points.map((p) => [mid(p.start), p.coverage.value]);
    const x0 = tl.origin ? t2ms(tl.origin) : tl.points.length ? t2ms(tl.points[0].start) : t2ms(tl.latest);
    const lastEnd = tl.points.length ? t2ms(tl.points[tl.points.length - 1].end) : x0 + W;
    const x1 = Math.max(t2ms(tl.latest), lastEnd);
    return { ap, immature, drIn, drOut, cov, x0, x1, W };
  }, [tl, modelInputs]);

  const build = (t: Tokens) => {
    const ax = axisCommon(t);
    const grids = [
      { left: 56, right: 18, top: 26, height: "38%" },
      { left: 56, right: 18, top: "53%", height: "21%" },
      { left: 56, right: 18, top: "81%", height: "11%" },
    ];
    const cursor = t2ms(tl.as_of);
    const focus = incidents.find((i) => i.id === focusIncidentId) ?? null;
    const bands = incidents
      .filter((i) => t2ms(i.first_seen) <= cursor)
      .map((i) => [
        {
          xAxis: t2ms(i.first_seen),
          name: `#${i.ordinal}`,
          itemStyle: { color: i.id === focus?.id ? t.accentWeak : "rgba(127,127,160,0.08)", borderColor: i.id === focus?.id ? t.accent : "transparent", borderWidth: i.id === focus?.id ? 1 : 0 },
        },
        { xAxis: Math.min(t2ms(i.last_seen) + tl.checkpoint_seconds * 1000, cursor) },
      ]);
    const cursorLine = {
      silent: true,
      symbol: "none",
      lineStyle: { color: t.accent, width: 1.5, type: "solid" as const },
      label: { show: false },
      data: [{ xAxis: cursor }],
    };
    const sevColor = (s: string) => (s === "high" || s === "critical" ? t.fail : s === "medium" ? t.warn : t.text2);
    const alertPts = tl.alerts.map((a) => ({
      value: [t2ms(a.first_seen), 1],
      itemStyle: { color: sevColor(a.severity) },
      symbol: a.type === "performance" ? "diamond" : a.type === "contract" ? "rect" : "triangle",
      alert: a,
    }));
    const deployLines = tl.deployments
      .filter((d) => d.at)
      .map((d) => ({
        xAxis: t2ms(d.at as string),
        label: { formatter: `${d.action === "rollback" ? "rollback → " : ""}${d.to}`, color: t.control, fontSize: 10, position: "insideEndTop" as const },
        lineStyle: { color: t.control, type: "dashed" as const, width: 1 },
      }));
    const ref = tl.reference.average_precision;
    return {
      grid: grids,
      axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: t.borderStrong } },
      tooltip: {
        ...tooltipCommon(t),
        trigger: "axis",
        axisPointer: { type: "line" },
        formatter: (ps: { axisValue: number; seriesName: string; data: unknown }[]) => {
          const x = ps[0]?.axisValue;
          const p = tl.points.find((q) => x >= t2ms(q.start) && x < t2ms(q.end));
          if (!p) return `<b>${fmtTime(new Date(x).toISOString())} UTC</b>`;
          const m = (lbl: string, v: { value: number | null; ci_low?: number | null; ci_high?: number | null; k?: number | null; n?: number | null; reason?: string | null; raw_value?: number | null }) =>
            v.value === null
              ? `${lbl}: <span style="color:${t.text3}">— ${reasonText(v.reason)}</span>`
              : `${lbl}: <b>${fmtNum(v.value)}</b>${v.ci_low !== null && v.ci_low !== undefined ? ` [${fmtNum(v.ci_low)}, ${fmtNum(v.ci_high)}]` : ""}${v.n ? ` <span style="color:${t.text3}">(${v.k}/${v.n})</span>` : ""}`;
          return [
            `<b>Window ${fmtTime(p.start)}–${fmtTime(p.end, false)} UTC</b>${p.partial ? ` <span style="color:${t.warn}">partial</span>` : ""}`,
            `<span style="color:${t.text3}">revision as of ${fmtTime(p.revision_as_of)} · model ${p.model_versions.join(",")} · pipeline ${p.pipeline_versions.join(",")}</span>`,
            `Predictions: <b>${p.n}</b> · outcomes ${p.coverage.k ?? 0}/${p.coverage.n ?? 0} (${fmtPct(p.coverage.value)}) · positives ${p.positives}`,
            m("Average precision", p.average_precision),
            m("Precision", p.precision),
            m("Recall", p.recall),
            m("FPR", p.fpr),
            `Input shift (max model input): <b>${fmtNum(p.drift_max_model_input, 2)}</b>${p.drift_max_feature ? ` (${p.drift_max_feature})` : ""}`,
            p.integrity_violations ? `<span style="color:${t.fail}">Integrity violations: ${p.integrity_violations}</span>` : "",
          ]
            .filter(Boolean)
            .join("<br/>");
        },
      },
      xAxis: grids.map((_, i) => ({
        type: "time",
        gridIndex: i,
        min: data.x0,
        max: data.x1,
        ...ax,
        axisLabel: { ...ax.axisLabel, show: i === 2, formatter: (v: number) => fmtTime(new Date(v).toISOString()).replace(" ", "\n") },
        splitLine: { show: false },
      })),
      yAxis: [
        { type: "value", gridIndex: 0, min: 0, max: 1, interval: 0.25, ...ax, name: "Average precision", nameTextStyle: { color: t.text2, fontSize: 11, align: "left" }, nameGap: 8 },
        { type: "log", gridIndex: 1, min: 0.01, logBase: 10, ...ax, name: "Input shift (W/IQR, log)", nameTextStyle: { color: t.text2, fontSize: 11, align: "left" }, nameGap: 8, axisLabel: { ...ax.axisLabel, formatter: (v: number) => (v >= 1 ? v.toFixed(0) : String(v)) } },
        { type: "value", gridIndex: 2, min: 0, max: 1, interval: 0.5, ...ax, name: "Outcome coverage", nameTextStyle: { color: t.text2, fontSize: 11, align: "left" }, nameGap: 6, axisLabel: { ...ax.axisLabel, formatter: (v: number) => `${v * 100}%` } },
      ],
      series: [
        {
          name: "Average precision (observed)",
          type: "line",
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: data.ap.map(([x, y]) => [x, y]),
          connectNulls: false,
          showSymbol: true,
          symbol: "circle",
          symbolSize: 6,
          lineStyle: { color: t.observed, width: 2 },
          itemStyle: { color: t.observed },
          markArea: {
            silent: true,
            itemStyle: { color: "rgba(140,150,170,0.10)" },
            label: { show: true, position: "insideTop", color: t.text3, fontSize: 10, formatter: "outcomes\nimmature" },
            data: data.immature,
          },
          markLine: { ...cursorLine, data: [...cursorLine.data, ...deployLines] },
        },
        ...(ref !== null
          ? [
              {
                name: "Reference AP (validation)",
                type: "line",
                xAxisIndex: 0,
                yAxisIndex: 0,
                data: [
                  [data.x0, ref],
                  [data.x1, ref],
                ],
                symbol: "none",
                lineStyle: { color: t.control, type: "dashed", width: 1.5 },
                tooltip: { show: false },
              },
            ]
          : []),
        ...(controlSeries
          ? [
              {
                name: "Clean twin AP (experiment review)",
                type: "line",
                xAxisIndex: 0,
                yAxisIndex: 0,
                data: controlSeries.map((c) => [t2ms(c.start) + data.W / 2, c.average_precision]),
                symbol: "emptyCircle",
                symbolSize: 5,
                lineStyle: { color: t.control, type: "dashed", width: 1.5 },
                itemStyle: { color: t.control },
              },
            ]
          : []),
        {
          name: "Incident span",
          type: "line",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: [],
          markArea: { silent: true, label: { show: true, color: t.text2, fontSize: 10, position: "insideTopLeft" }, data: bands },
          markLine: cursorLine,
        },
        {
          name: "Input shift · model inputs (max)",
          type: "line",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: data.drIn,
          connectNulls: false,
          symbolSize: 5,
          lineStyle: { color: t.observed, width: 2 },
          itemStyle: { color: t.observed },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: t.warn, type: "dashed", width: 1 },
            label: { formatter: `alert cutoff ${tl.reference.drift_cutoff}`, color: t.warn, fontSize: 10, position: "insideEndTop" },
            data: [{ yAxis: tl.reference.drift_cutoff }],
          },
        },
        {
          name: "Input shift · non-model fields (max)",
          type: "line",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: data.drOut,
          connectNulls: false,
          symbol: "triangle",
          symbolSize: 5,
          lineStyle: { color: t.text2, width: 1.5, type: "dotted" },
          itemStyle: { color: t.text2 },
        },
        {
          name: "Alerts",
          type: "scatter",
          xAxisIndex: 1,
          yAxisIndex: 1,
          symbolSize: 9,
          data: alertPts.map((a) => ({ ...a, value: [a.value[0], 60] })),
          tooltip: { trigger: "item", formatter: (p: { data: { alert: Timeline["alerts"][number] } }) => `<b>${p.data.alert.title}</b><br/>${p.data.alert.severity} · ${fmtTime(p.data.alert.first_seen)} UTC<br/>coverage at alert ${fmtPct(p.data.alert.coverage_at_alert?.trailing as number | null)}` },
          z: 5,
        },
        {
          name: "Outcome coverage",
          type: "bar",
          xAxisIndex: 2,
          yAxisIndex: 2,
          data: data.cov,
          barMaxWidth: 18,
          itemStyle: { color: t.borderStrong, borderRadius: [2, 2, 0, 0] },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: t.control, type: "dashed", width: 1 },
            label: { formatter: `maturity ${minCoverage * 100}%`, color: t.control, fontSize: 10, position: "insideEndTop" },
            data: [{ yAxis: minCoverage }, ...[cursorLine.data[0]].map((d) => ({ ...d, lineStyle: cursorLine.lineStyle, label: { show: false } }))],
          },
        },
      ],
    };
  };

  return (
    <Chart
      build={build}
      deps={[tl, incidents, focusIncidentId, data, controlSeries]}
      height={height}
      ariaLabel="Synchronized timeline: average precision, input shift and outcome coverage per window. An equivalent data table is available below."
      onClick={(p) => {
        if (!onPickTime) return;
        if (p.componentType === "grid" && typeof p.value === "number") onPickTime(p.value);
        else if (Array.isArray(p.value) && typeof p.value[0] === "number") onPickTime(p.value[0]);
      }}
    />
  );
}
