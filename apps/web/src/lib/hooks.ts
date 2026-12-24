"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams, usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { useStored } from "./stored";
import { api, type Project, type Run, type Workspace } from "./api";

export interface Me {
  actor: string;
  via: string;
  mode: "local" | "private" | "showcase";
  roles: Record<string, string>;
  read_only: boolean;
}

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/v1/auth/me"), staleTime: 60_000 });
}

export function useWorkspaces() {
  return useQuery({ queryKey: ["workspaces"], queryFn: () => api<Workspace[]>("/v1/workspaces"), staleTime: 10_000 });
}

export function useProjects() {
  return useQuery({ queryKey: ["projects"], queryFn: () => api<Project[]>("/v1/projects"), staleTime: 5_000 });
}

const KEY = "sentinel.project";

/** The project in scope: from the URL, else the last one visited (persisted locally). */
export function useCurrentProjectId(): number | null {
  const params = useParams<{ projectId?: string }>();
  const pathname = usePathname();
  const fromUrl = params?.projectId ? Number(params.projectId) : null;
  const [stored, setStored] = useStored(KEY);
  useEffect(() => {
    if (fromUrl && String(fromUrl) !== stored) setStored(String(fromUrl)); // writes localStorage (external system)
  }, [fromUrl, pathname, stored, setStored]);
  return fromUrl ?? (stored ? Number(stored) : null);
}

/** Replay run state with SSE (reconnects with Last-Event-ID) and a polling fallback. */
export function useRunStream(runId: number | null | undefined, enabled = true) {
  const [sseOk, setSseOk] = useState(false);
  const q = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api<Run>(`/v1/runs/${runId}`),
    enabled: !!runId && enabled,
    refetchInterval: (query) => {
      const s = query.state.data?.status;
      if (s && ["finished", "failed", "cancelled"].includes(s)) return false;
      return sseOk ? 10_000 : 2_000; // polling fallback when the event stream is unavailable
    },
  });
  const { refetch } = q;
  useEffect(() => {
    if (!runId || !enabled || typeof EventSource === "undefined") return;
    const es = new EventSource(`/api/v1/runs/${runId}/events`);
    es.addEventListener("run", () => {
      setSseOk(true);
      void refetch();
    });
    es.onerror = () => setSseOk(false); // EventSource retries automatically (retry: 2000)
    return () => es.close();
  }, [runId, enabled, refetch]);
  return { ...q, transport: sseOk ? ("sse" as const) : ("polling" as const) };
}
