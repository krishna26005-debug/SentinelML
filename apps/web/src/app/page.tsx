"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ChevronRight, FlaskConical, Plug, Play, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { Badge, Button, cx, ErrorState, Panel, Skeleton, StateView } from "@/components/ui";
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
      <div className="fade-in pt-4 pb-2">
        <p className="mb-3 inline-flex items-center gap-1.5 rounded-full border border-line bg-panel px-2.5 py-1 text-xs text-fg-2">
          <ShieldCheck className="size-3.5 text-control" aria-hidden />
          ML reliability, reproducible on a laptop
        </p>
        <h1 className="max-w-4xl text-[32px] leading-tight font-semibold tracking-tight text-fg md:text-[38px]">
          When a model goes wrong, <span className="text-gradient">what evidence makes a fix trustworthy?</span>
        </h1>
        <p className="mt-3 max-w-3xl text-md text-fg-2">
          SentinelML replays a prediction stream through what the system knew at each moment, separates the first signal from the later arrival of outcomes, and
          compares a repair against doing nothing on the same future examples.
        </p>
        <ol className="mt-5 flex flex-wrap items-center gap-x-2 gap-y-2 text-xs text-fg-2" aria-label="Workflow">
          {["Replay a stream", "Inject a fault", "Find who is affected", "Test a repair on unseen rows", "Change the serving model safely"].map((s, i, a) => (
            <li key={s} className="flex items-center gap-2">
              <span className="flex items-center gap-1.5 rounded-md border border-line bg-panel px-2 py-1">
                <span className="num text-accent">{i + 1}</span>
                {s}
              </span>
              {i < a.length - 1 && <ChevronRight className="size-3.5 text-fg-3" aria-hidden />}
            </li>
          ))}
        </ol>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Panel>
          <div className="flex h-full flex-col gap-3">
            <div className="flex items-center gap-2.5 text-md font-semibold text-fg">
              <span className="icon-tile text-accent">
                <FlaskConical className="size-4" aria-hidden />
              </span>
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
            <div className="flex items-center gap-2.5 text-md font-semibold text-fg">
              <span className="icon-tile text-control">
                <Plug className="size-4" aria-hidden />
              </span>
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
          <ul className="-mx-2 divide-y divide-line">
            {projects.data.map((p) => {
              const run = runs.data?.find((r) => r.project_id === p.id);
              return (
                <li key={p.id} className="group relative flex items-center justify-between gap-4 rounded-md px-2 py-2.5 transition-colors hover:bg-panel-2">
                  <div className="flex min-w-0 items-center gap-3">
                    <span
                      aria-hidden
                      className={cx(
                        "size-2 shrink-0 rounded-full",
                        // run status only, not model health: running pulses, failed/cancelled warn
                        run?.status === "running" ? "animate-pulse bg-accent" : run && run.status !== "finished" ? "bg-warn" : "bg-line-strong",
                      )}
                    />
                    <div className="min-w-0">
                      <Link href={`/projects/${p.id}`} className="font-medium text-fg after:absolute after:inset-0 group-hover:text-accent">
                        {p.name}
                      </Link>
                      <p className="truncate text-xs text-fg-3">{p.description}</p>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2 text-xs text-fg-3">
                    {run && <Badge tone={run.status === "running" ? "accent" : run.status === "finished" ? "neutral" : "warn"}>{run.status}</Badge>}
                    {p.serving && <Badge tone="control">serving {p.serving}</Badge>}
                    <span className="hidden sm:inline">as of {fmtTimeUTC(p.latest_as_of)}</span>
                    <span className="hidden md:inline">created {relWall(p.created_at)}</span>
                    <ChevronRight className="size-4 text-fg-3 transition-transform group-hover:translate-x-0.5 group-hover:text-accent" aria-hidden />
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
