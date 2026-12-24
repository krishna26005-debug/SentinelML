import type { components } from "./generated/api";

type S = components["schemas"];
export type Overview = S["OverviewOut"];
export type Timeline = S["TimelineOut"];
export type TimelinePoint = S["TimelinePoint"];
export type MetricValue = S["MetricValue"];
export type Incident = S["IncidentOut"];
export type Alert = S["AlertOut"];
export type Project = S["ProjectOut"];
export type Workspace = S["WorkspaceOut"];
export type Run = S["RunOut"];
export type Status = S["StatusOut"];
export type ModelVersion = S["ModelVersionOut"];
export type Pipeline = S["PipelineOut"];
export type Deployment = S["DeploymentOut"];
export type Evaluation = S["EvaluationOut"];
export type StripItem = S["StripItem"];
export type AuditEvent = S["AuditOut"];
export type RunConfig = S["RunConfig"];

/** Stable error envelope from the API (docs/api.md). */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
    public requestId?: string | null,
  ) {
    super(message);
  }
}

const BASE = "/api";

export async function api<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {};
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      ...rest,
      headers: { ...(json !== undefined ? { "content-type": "application/json" } : {}), ...(rest.headers ?? {}) },
      body: json !== undefined ? JSON.stringify(json) : rest.body,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "disconnected", "Cannot reach the SentinelML API");
  }
  const rid = res.headers.get("x-request-id");
  if (!res.ok) {
    let code = "http_error";
    let message = `${res.status} ${res.statusText}`;
    let details: unknown;
    try {
      const body = await res.json();
      code = body?.error?.code ?? code;
      message = body?.error?.message ?? message;
      details = body?.error?.details;
    } catch {
      /* non-JSON error (proxy down) */
      if (res.status >= 500) code = "disconnected";
    }
    throw new ApiError(res.status, code, message, details, rid);
  }
  const ct = res.headers.get("content-type") ?? "";
  return (ct.includes("json") ? res.json() : res.text()) as Promise<T>;
}

export function qs(params: Record<string, string | number | null | undefined>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
}

// ---- loosely typed nested payloads produced by sentinel_core (documented in docs/data-model.md)
export interface Hypothesis {
  id: string;
  cause: string;
  title: string;
  score: number;
  status: "supported" | "plausible" | "weak" | "contradicted";
  supporting: string[];
  contradicting: string[];
  limitation: string;
  next_check: string;
  feature: string | null;
  segment: string | null;
}
export interface Evidence {
  id: string;
  kind: string;
  statement: string;
  value: number | null;
  n: number | null;
  window: string[] | null;
  calculation: string;
  model_version: string | null;
  details: Record<string, unknown>;
}
export interface InvestigationReport {
  as_of: string;
  model_version: string | null;
  mode: string;
  diagnosis: string;
  top_cause: string | null;
  abstained: boolean;
  recommended_action: string;
  action_rationale: string;
  evidence: Evidence[];
  hypotheses: Hypothesis[];
  checks: { hypothesis_id: string; description: string }[];
  repair: null | {
    kind: string;
    step: Record<string, unknown>;
    identifiable: boolean;
    identified_records: number;
    rationale: string;
    evidence: string[];
  };
  summary: string;
  llm_summary: string | null;
}
export interface Distribution {
  feature: string;
  kind?: "numeric" | "categorical";
  type: string;
  unit: string | null;
  model_input: boolean;
  window: string[];
  segment: string | null;
  edges?: number[];
  categories?: string[];
  ref: number[];
  cur: number[];
  ref_counts: number[];
  cur_counts: number[];
  n_ref: number;
  n_cur: number;
  missing_ref: number | null;
  missing_cur: number | null;
  log_scale?: boolean;
  reason?: string;
  jsd?: number | null;
  unseen?: string[];
  reference: { name: string; n: number; period: (string | null)[] };
  note?: string;
}
export interface DriftRow {
  feature: string;
  type: string;
  effect: number | null;
  effect_cutoff: number | null;
  pvalue: number | null;
  qvalue: number | null;
  flagged: boolean;
  model_input: boolean;
  unit: string | null;
  n_ref: number | null;
  n_cur: number | null;
  missing_ref: number | null;
  missing_cur: number | null;
  ks: number | null;
  wasserstein: number | null;
  jsd: number | null;
  median_ref: number | null;
  median_cur: number | null;
  unseen: string[] | null;
  reason: string | null;
  tie_fraction_cur: number | null;
  segments: Record<string, { n_cur: number; wasserstein_norm: number | null; ks_pvalue: number | null; median_cur: number | null; median_ref: number | null; reason: string | null }> | null;
  top_segment: string | null;
}
export interface DriftOut {
  as_of: string;
  latest: string;
  window: (string | null)[] | null;
  features: DriftRow[];
  integrity: { check: string; feature: string; count: number; n: number; rate: number; segment?: string }[];
  scale_signatures: Record<string, { implied_factor: number; ratio_spread: number; n_cur: number; n_ref: number; log10_ratios: number[]; quantiles: number[] }>;
  reason: string | null;
  q_alpha: number;
  assumptions: Record<string, string>;
}
