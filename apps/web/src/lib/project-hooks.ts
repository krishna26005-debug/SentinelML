"use client";

import { useQuery } from "@tanstack/react-query";

import { api, qs, type Incident, type Overview, type Timeline } from "./api";

export interface ContractField {
  name: string;
  type: string;
  model_input: boolean;
  unit: string | null;
  categories: string[] | null;
  description: string;
}
export interface ContractOut {
  version: number;
  contract: { name: string; version: number; fields: ContractField[]; segment_field?: string | null };
  monitoring_config: Record<string, number | string>;
}

/** Live views poll while a replay is active and the cursor is at the latest state; historical views never poll. */
function liveInterval(live: boolean) {
  return live ? 2_500 : false;
}

export function useContract(projectId: number) {
  return useQuery({
    queryKey: ["contract", projectId],
    queryFn: () => api<ContractOut>(`/v1/projects/${projectId}/contract`),
    staleTime: 60_000,
  });
}

export function useOverview(projectId: number, asOf: string | null, live: boolean) {
  return useQuery({
    queryKey: ["overview", projectId, asOf],
    queryFn: () => api<Overview>(`/v1/projects/${projectId}/overview${qs({ as_of: asOf })}`),
    refetchInterval: asOf ? false : liveInterval(live),
    placeholderData: (prev) => prev,
  });
}

export function useTimeline(projectId: number, asOf: string | null, live: boolean) {
  return useQuery({
    queryKey: ["timeline", projectId, asOf],
    queryFn: () => api<Timeline>(`/v1/projects/${projectId}/timeline${qs({ as_of: asOf })}`),
    refetchInterval: asOf ? false : liveInterval(live),
    placeholderData: (prev) => prev,
  });
}

export function useIncidents(projectId: number, asOf: string | null, live: boolean) {
  return useQuery({
    queryKey: ["incidents", projectId, asOf],
    queryFn: () => api<Incident[]>(`/v1/projects/${projectId}/incidents${qs({ as_of: asOf })}`),
    refetchInterval: asOf ? false : liveInterval(live),
    placeholderData: (prev) => prev,
  });
}

export function modelInputs(c: ContractOut | undefined): string[] {
  return c ? c.contract.fields.filter((f) => f.model_input).map((f) => f.name) : [];
}

export function isActiveRun(run: Record<string, unknown> | null | undefined): boolean {
  const s = run?.status as string | undefined;
  return s === "running" || s === "queued" || s === "paused";
}
