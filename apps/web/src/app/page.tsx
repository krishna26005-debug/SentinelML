"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, FlaskConical, Plug, Play } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { Badge, Button, ErrorState, Panel, Skeleton, StateView } from "@/components/ui";
import { api, type Run } from "@/lib/api";
import { fmtTimeUTC, relWall } from "@/lib/format";
import { useMe, useProjects } from "@/lib/hooks";

export default function Home() {
  const router = useRouter();
  const qc = useQueryClient();
  const me = useMe();
  const projects = useProjects();
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api<Run[]>("/v1/runs"), refetchInterval: 4000 });
  const start = useMutation({
    mutationFn: () => api<Run>("/v1/runs", { method: "POST", json: { scenario: "unit_fault", seed: 42, speed: 250 } }),
    onSuccess: async (r) => {
      await qc.invalidateQueries({ queryKey: ["runs"] });
      router.push(`/lab?run=${r.id}`);
    },
  });
  const readOnly = me.data?.read_only;

  return (
    <div className="mx-auto flex max-w-[1240px] flex-col gap-5 px-6 py-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">When a model goes wrong, what evidence makes a fix trustworthy?</h1>
        <p className="mt-1 max-w-3xl text-md text-fg-2">
          SentinelML replays a prediction stream through what the system knew at each moment, separates the first signal from the later arrival of outcomes, and
          compares a repair against doing nothing on the same future examples.
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Panel>
          <div className="flex h-full flex-col gap-3">
            <div className="flex items-center gap-2 text-md font-semibold text-fg">
              <FlaskConical className="size-4 text-accent" aria-hidden />
              Try a replay
            </div>
            <p className="text-sm text-fg-2">
              Trains a logistic-regression fraud classifier on a seeded, <strong className="text-fg">wholly synthetic</strong> transaction stream, then replays 12,000
              events in an isolated demo workspace. From event 3,001 one source reports amounts in cents instead of dollars. Outcomes arrive ~500 events late.
            </p>
            <ul className="text-xs text-fg-3">
              <li>Seed 42 · deterministic · ~1 minute at 250 events/s · no API key, cloud or GPU</li>
            </ul>
            <div className="mt-auto flex flex-wrap gap-2">
              <Button variant="primary" icon={<Play className="size-3.5" aria-hidden />} onClick={() => start.mutate()} disabled={start.isPending || readOnly}>
                {start.isPending ? "Starting…" : "Start unit-fault replay"}
              </Button>
              <Link href="/lab">
                <Button>Choose another scenario</Button>
              </Link>
            </div>
            {readOnly && <p className="text-xs text-warn">Read-only showcase: starting runs is disabled. Open an existing replay below.</p>}
            {start.isError && <ErrorState error={start.error} what="replay" />}
          </div>
        </Panel>
        <Panel>
          <div className="flex h-full flex-col gap-3">
            <div className="flex items-center gap-2 text-md font-semibold text-fg">
              <Plug className="size-4 text-control" aria-hidden />
              Connect a model
            </div>
            <p className="text-sm text-fg-2">
              Log predictions and delayed outcomes from any framework with the dependency-free Python SDK or plain HTTP. External models are monitored; SentinelML
              recommends actions but only serves models it trained itself.
            </p>
            <pre className="num overflow-x-auto rounded-md border border-line bg-inset p-3 text-xs text-fg-2">
{`pip install ./dist/sentinelml_sdk-0.1.0-py3-none-any.whl
client = SentinelClient("http://127.0.0.1:8000", api_key)
client.log_prediction(prediction_id, features, score, ...)
client.log_outcome(prediction_id, label)`}
            </pre>
            <div className="mt-auto">
              <Link href="/settings#quickstart">
                <Button icon={<ArrowRight className="size-3.5" aria-hidden />}>Open the quickstart</Button>
              </Link>
            </div>
          </div>
        </Panel>
      </div>

      <Panel title="Projects" subtitle="Each replay creates its own project in the demo workspace">
        {projects.isLoading ? (
          <Skeleton className="h-16" />
        ) : projects.isError ? (
          <ErrorState error={projects.error} onRetry={() => projects.refetch()} what="projects" />
        ) : !projects.data?.length ? (
          <StateView kind="empty" title="This workspace is empty" detail="Nothing has been created yet. Start a replay or connect a model above." compact />
        ) : (
          <ul className="divide-y divide-line">
            {projects.data.map((p) => {
              const run = runs.data?.find((r) => r.project_id === p.id);
              return (
                <li key={p.id} className="flex items-center justify-between gap-4 py-2.5">
                  <div className="min-w-0">
                    <Link href={`/projects/${p.id}`} className="font-medium text-fg hover:text-accent">
                      {p.name}
                    </Link>
                    <p className="truncate text-xs text-fg-3">{p.description}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-xs text-fg-3">
                    {run && <Badge tone={run.status === "running" ? "accent" : run.status === "finished" ? "neutral" : "warn"}>{run.status}</Badge>}
                    {p.serving && <Badge tone="control">serving {p.serving}</Badge>}
                    <span className="hidden sm:inline">as of {fmtTimeUTC(p.latest_as_of)}</span>
                    <span className="hidden md:inline">created {relWall(p.created_at)}</span>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Panel>
    </div>
  );
}
