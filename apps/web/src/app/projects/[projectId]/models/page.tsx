"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams } from "next/navigation";

import { Badge, ErrorState, KeyValue, Panel, Skeleton, StateView } from "@/components/ui";
import { api, type Deployment, type ModelVersion, type Pipeline } from "@/lib/api";
import { fmtInt, fmtNum, fmtTime, humanize } from "@/lib/format";
import { useContract } from "@/lib/project-hooks";

interface PredRow {
  prediction_id: string;
  event_time: string;
  segment: string | null;
  score: number;
  decision: number;
  threshold: number;
  model_version: string;
  pipeline_version: string;
}

export default function ModelsPage() {
  const { projectId: pid } = useParams<{ projectId: string }>();
  const projectId = Number(pid);
  const models = useQuery({ queryKey: ["models", projectId], queryFn: () => api<ModelVersion[]>(`/v1/projects/${projectId}/models`) });
  const pipes = useQuery({ queryKey: ["pipelines", projectId], queryFn: () => api<Pipeline[]>(`/v1/projects/${projectId}/pipelines`) });
  const dep = useQuery({ queryKey: ["deployment", projectId], queryFn: () => api<Deployment>(`/v1/projects/${projectId}/deployment`), retry: false });
  const preds = useQuery({ queryKey: ["preds", projectId], queryFn: () => api<{ items: PredRow[] }>(`/v1/projects/${projectId}/predictions?limit=25`) });
  const contract = useContract(projectId);

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Models</h1>
        <p className="mt-1 text-md text-fg-2">Registered model versions, serving pipelines built on them, and the feature contract. Artifacts are verified by SHA-256 before loading.</p>
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Model versions">
          {models.isError ? (
            <ErrorState error={models.error} onRetry={() => models.refetch()} what="models" />
          ) : !models.data ? (
            <Skeleton className="h-32" />
          ) : models.data.length === 0 ? (
            <StateView kind="empty" title="No models registered" />
          ) : (
            <div className="flex flex-col gap-3">
              {models.data.map((m) => {
                const vm = m.val_metrics as Record<string, { value?: number | null } | number | null>;
                const v = (k: string) => {
                  const x = vm[k];
                  return typeof x === "number" ? x : (x?.value ?? null);
                };
                return (
                  <div key={m.id} className="rounded-md border border-line p-3">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-fg">{m.label}</span>
                      <Badge>{humanize(m.family)}</Badge>
                      <Badge>{m.origin}</Badge>
                    </div>
                    <KeyValue
                      className="mt-2"
                      items={[
                        ["Threshold", fmtNum(m.threshold)],
                        ["Training rows", `${fmtInt(m.train_rows)} · cutoff ${fmtTime(m.training_cutoff)} UTC`],
                        ["Validation", `AP ${fmtNum(v("average_precision"))} · recall ${fmtNum(v("recall"))} · precision ${fmtNum(v("precision"))}`],
                        ["Features", m.features.join(", ")],
                        ["Artifact", m.artifact_sha256 ? <span key="a" className="num">{m.artifact_sha256.slice(0, 16)}…</span> : "external (scores sent by client)"],
                      ]}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </Panel>
        <Panel title="Pipelines" subtitle={dep.data ? `Serving ${dep.data.pipeline.label} at revision ${dep.data.revision}` : undefined}>
          {pipes.isError ? (
            <ErrorState error={pipes.error} what="pipelines" />
          ) : !pipes.data ? (
            <Skeleton className="h-32" />
          ) : (
            <ul className="flex flex-col gap-2">
              {pipes.data.map((p) => (
                <li key={p.id} className="rounded-md border border-line px-3 py-2">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-fg">{p.label}</span>
                    {p.serving && <Badge tone="accent">serving</Badge>}
                    <span className="num text-2xs text-fg-3">{p.spec_hash.slice(0, 12)}</span>
                  </div>
                  <div className="text-xs text-fg-2">{p.description}</div>
                  {p.created_from_evaluation_id && <div className="text-2xs text-fg-3">from evaluation {p.created_from_evaluation_id}</div>}
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
      <Panel title="Feature contract" subtitle={contract.data ? `${contract.data.contract.name} v${contract.data.version}` : undefined} bodyClassName="p-0">
        {!contract.data ? (
          <Skeleton className="m-4 h-24" />
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="text-xs text-fg-3">
                <tr className="border-b border-line">
                  {["Field", "Type", "Model input", "Unit", "Categories", "Description"].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {contract.data.contract.fields.map((f) => (
                  <tr key={f.name} className="border-b border-line last:border-0">
                    <td className="num px-3 py-1.5 text-fg">{f.name}</td>
                    <td className="px-3 text-fg-2">{f.type}</td>
                    <td className="px-3">{f.model_input ? <Badge tone="accent">yes</Badge> : <span className="text-fg-3">no</span>}</td>
                    <td className="px-3 text-fg-2">{f.unit ?? "—"}</td>
                    <td className="px-3 text-fg-2">{f.categories?.join(", ") ?? "—"}</td>
                    <td className="px-3 text-fg-3">{f.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <Panel title="Latest predictions" subtitle="Most recent 25 by observation time, with the pipeline that scored each" bodyClassName="p-0">
        {preds.isError ? (
          <div className="p-4"><ErrorState error={preds.error} what="predictions" /></div>
        ) : !preds.data ? (
          <Skeleton className="m-4 h-24" />
        ) : preds.data.items.length === 0 ? (
          <div className="px-4"><StateView kind="empty" title="No predictions yet" compact /></div>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="num w-full min-w-[640px] text-left text-xs">
              <thead className="text-fg-3">
                <tr className="border-b border-line">
                  {["Prediction", "Event time (UTC)", "Segment", "Score", "Decision", "Model", "Pipeline"].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {preds.data.items.map((p) => (
                  <tr key={p.prediction_id} className="border-b border-line last:border-0">
                    <td className="px-3 py-1">{p.prediction_id}</td>
                    <td className="px-3">{fmtTime(p.event_time)}</td>
                    <td className="px-3">{p.segment ?? "—"}</td>
                    <td className="px-3">{fmtNum(p.score)}</td>
                    <td className="px-3">{p.decision}</td>
                    <td className="px-3">{p.model_version}</td>
                    <td className="px-3">{p.pipeline_version}</td>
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
