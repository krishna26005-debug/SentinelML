"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams } from "next/navigation";
import { useState } from "react";

import { DistributionDrawer } from "@/components/distribution";
import { TimeCursor } from "@/components/replay-controls";
import { Badge, cx, ErrorState, Panel, Skeleton, StateView, Tip } from "@/components/ui";
import { api, qs, type DriftOut, type DriftRow } from "@/lib/api";
import { fmtInt, fmtNum, fmtPct, fmtTime, humanize, reasonText } from "@/lib/format";
import { useTimeline } from "@/lib/project-hooks";
import { useUrlState } from "@/lib/url-state";

export default function DriftExplorer() {
  const { projectId: pid } = useParams<{ projectId: string }>();
  const projectId = Number(pid);
  const url = useUrlState();
  const asOf = url.get("as_of");
  const feature = url.get("feature");
  const segment = url.get("segment");
  const [onlyInputs, setOnlyInputs] = useState(false);
  const tl = useTimeline(projectId, asOf, false);
  const q = useQuery({
    queryKey: ["drift", projectId, asOf],
    queryFn: () => api<DriftOut>(`/v1/projects/${projectId}/drift${qs({ as_of: asOf })}`),
    placeholderData: (p) => p,
  });
  const d = q.data;
  const rows = (d?.features ?? []).filter((r) => !onlyInputs || r.model_input);
  const max = Math.max(0.3, ...rows.map((r) => r.effect ?? 0));

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Drift explorer</h1>
        <p className="mt-1 max-w-4xl text-md text-fg-2">
          Every field compared with the reference snapshot over the trailing window. Ranking is by effect size, not p-value: with thousands of rows tiny shifts become
          “significant”. Fields the model does not use are shown, but are labelled and never imply impact.
        </p>
      </div>
      {tl.data && tl.data.checkpoints.length > 0 && <TimeCursor checkpoints={tl.data.checkpoints} asOf={tl.data.as_of} latest={tl.data.latest} onChange={(iso) => url.set({ as_of: iso })} />}
      {q.isError ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} what="drift" />
      ) : !d ? (
        <Skeleton className="h-96" />
      ) : d.reason && d.features.length === 0 ? (
        <Panel>
          <StateView kind="insufficient" title="No drift estimates at this cursor" detail={reasonText(d.reason)} />
        </Panel>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(300px,1fr)]">
          <Panel
            title="Fields ranked by effect"
            subtitle={d.window ? `Trailing window ${fmtTime(d.window[0])} – ${fmtTime(d.window[1])} UTC · BH-corrected q ≤ ${d.q_alpha} and effect ≥ cutoff to flag` : undefined}
            actions={
              <label className="flex items-center gap-1.5 text-xs text-fg-2">
                <input type="checkbox" checked={onlyInputs} onChange={(e) => setOnlyInputs(e.target.checked)} /> model inputs only
              </label>
            }
            bodyClassName="p-0"
          >
            <div className="scroll-thin overflow-x-auto">
              <table className="w-full min-w-[860px] text-left text-sm">
                <caption className="sr-only">Drift per field. Select a row to see reference and current distributions on identical bins.</caption>
                <thead className="text-xs text-fg-3">
                  <tr className="border-b border-line">
                    {["Field", "Effect", "q-value", "Median ref → cur", "Missing ref / cur", "n cur", "Most affected segment", ""].map((h) => (
                      <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <DriftTableRow key={r.feature} r={r} max={max} selected={feature === r.feature} onSelect={() => url.set({ feature: r.feature, segment: null })} onSegment={(s) => url.set({ feature: r.feature, segment: s })} />
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
          <div className="flex flex-col gap-4">
            <Panel title="Integrity checks" subtitle="Contract violations in the trailing window">
              {d.integrity.length === 0 ? (
                <p className="text-sm text-fg-2">No violations.</p>
              ) : (
                <ul className="flex flex-col gap-1.5 text-sm">
                  {d.integrity.map((f, i) => (
                    <li key={i} className="rounded-md border border-line px-3 py-1.5">
                      <div className="text-fg">
                        {humanize(f.check)} · <span className="num">{f.feature}</span>
                        {f.segment ? ` · ${f.segment}` : ""}
                      </div>
                      <div className="num text-xs text-fg-2">
                        {fmtInt(f.count)} of {fmtInt(f.n)} ({fmtPct(f.rate, 1)})
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
            {Object.keys(d.scale_signatures ?? {}).length > 0 && (
              <Panel title="Scale signatures" subtitle="Ratio of current to reference quantiles">
                <ul className="flex flex-col gap-1.5 text-sm">
                  {Object.entries(d.scale_signatures).map(([k, s]) => (
                    <li key={k}>
                      <span className="num text-fg">{k}</span>
                      <span className="num ml-2 text-fg-2">
                        implied ×{fmtNum(s.implied_factor, 1)} · spread {fmtNum(s.ratio_spread, 2)} (log10) · n={fmtInt(s.n_cur)}
                      </span>
                    </li>
                  ))}
                </ul>
                <p className="mt-2 text-2xs text-fg-3">A constant ratio across quantiles suggests a multiplicative change such as a unit mismatch; it does not prove one.</p>
              </Panel>
            )}
            <Panel title="Assumptions">
              <dl className="flex flex-col gap-1.5 text-xs">
                {Object.entries(d.assumptions ?? {}).map(([k, v]) => (
                  <div key={k}>
                    <dt className="font-medium text-fg-2">{humanize(k)}</dt>
                    <dd className="text-fg-3">{v}</dd>
                  </div>
                ))}
              </dl>
            </Panel>
          </div>
        </div>
      )}
      <DistributionDrawer projectId={projectId} feature={feature} asOf={asOf} segment={segment} onClose={() => url.set({ feature: null, segment: null })} />
    </div>
  );
}

function DriftTableRow({ r, max, selected, onSelect, onSegment }: { r: DriftRow; max: number; selected: boolean; onSelect: () => void; onSegment: (s: string) => void }) {
  const w = r.effect != null ? Math.min(100, (r.effect / max) * 100) : 0;
  const cut = r.effect_cutoff != null ? Math.min(100, (r.effect_cutoff / max) * 100) : null;
  return (
    <tr
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect())}
      className={cx("cursor-pointer border-b border-line last:border-0 hover:bg-panel-2", selected && "bg-accent-weak")}
    >
      <td className="px-3 py-2">
        <div className="num text-fg">{r.feature}</div>
        <div className="text-2xs text-fg-3">
          {r.type}
          {r.unit ? ` · ${r.unit}` : ""} · {r.model_input ? "model input" : "not used by model"}
        </div>
      </td>
      <td className="px-3">
        {r.effect == null ? (
          <span className="text-xs text-fg-3">{reasonText(r.reason)}</span>
        ) : (
          <div className="flex items-center gap-2">
            <div className="relative h-2 w-24 rounded-sm bg-panel-2" aria-hidden>
              <div className={cx("h-2 rounded-sm", r.flagged ? (r.model_input ? "bg-fail" : "bg-warn") : "bg-fg-3")} style={{ width: `${w}%` }} />
              {cut != null && <div className="absolute top-[-2px] h-3 w-px bg-fg" style={{ left: `${cut}%` }} />}
            </div>
            <span className="num">{fmtNum(r.effect, 3)}</span>
            {r.flagged && <Badge tone={r.model_input ? "fail" : "warn"}>flagged</Badge>}
          </div>
        )}
        <div className="text-2xs text-fg-3">{r.type === "numeric" ? "Wasserstein ÷ ref IQR" : "JSD (base 2)"}{r.effect_cutoff != null ? ` · cutoff ${r.effect_cutoff}` : ""}</div>
      </td>
      <td className="num px-3">{r.qvalue != null ? r.qvalue.toExponential(1) : "—"}</td>
      <td className="num px-3">{r.median_ref != null ? `${fmtNum(r.median_ref, 2)} → ${fmtNum(r.median_cur, 2)}` : r.unseen?.length ? <span className="text-fail">unseen: {r.unseen.join(", ")}</span> : "—"}</td>
      <td className="num px-3">
        {typeof r.missing_ref === "number" ? fmtPct(r.missing_ref, 1) : "—"} / {typeof r.missing_cur === "number" ? fmtPct(r.missing_cur, 1) : "—"}
      </td>
      <td className="num px-3">{fmtInt(r.n_cur)}</td>
      <td className="px-3">
        {r.top_segment && r.segments ? (
          <Tip content="Per-segment effect (Wasserstein ÷ reference IQR). Click to view this segment's distribution.">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onSegment(r.top_segment!);
              }}
              className="num text-accent underline underline-offset-2 hover:decoration-2"
            >
              {r.top_segment} · {fmtNum(r.segments[r.top_segment]?.wasserstein_norm, 2)}
            </button>
          </Tip>
        ) : (
          <span className="text-fg-3">—</span>
        )}
      </td>
      <td className="px-3 text-xs text-fg-3">{r.tie_fraction_cur != null && r.tie_fraction_cur > 0.5 ? "heavy ties" : ""}</td>
    </tr>
  );
}
