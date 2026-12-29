"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { History, Pause, Play, RotateCcw, SkipForward } from "lucide-react";
import { useRouter } from "next/navigation";

import { api, type Run } from "@/lib/api";
import { fmtInt, fmtTime } from "@/lib/format";
import { useMe, useRunStream } from "@/lib/hooks";

import { Badge, Button, cx, Tip } from "./ui";

const SPEEDS = [50, 100, 250, 500, 1000, 0];
const EVENT_INTERVAL_S = 36;

/** Playback controls. Event time (simulated) and wall time are always shown separately. */
export function ReplayControls({ runId }: { runId: number }) {
  const { data: run, transport } = useRunStream(runId);
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const ctl = useMutation({
    mutationFn: (body: { action: string; speed?: number }) => api<Run>(`/v1/runs/${runId}/control`, { method: "POST", json: body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });
  const again = useMutation({
    mutationFn: () => {
      const c = run!.config as Record<string, unknown>;
      return api<Run>("/v1/runs", {
        method: "POST",
        json: { scenario: run!.scenario, seed: run!.seed, onset_event: c.onset_event, duration_events: c.duration_events, severity: c.severity, segment: c.segment ?? null, label_lag_events: c.label_lag_events, n_replay: c.n_replay, audit_fraction: c.audit_fraction ?? 0, audit_allocation: c.audit_allocation ?? "uniform", speed: run!.speed },
      });
    },
    onSuccess: (r) => router.push(`/lab?run=${r.id}`),
  });
  if (!run) return null;
  const active = run.status === "running" || run.status === "paused" || run.status === "queued";
  const done = (run.progress?.events_done as number | undefined) ?? 0;
  const total = (run.progress?.events_total as number | undefined) ?? (run.config.n_replay as number);
  const accel = run.speed > 0 ? run.speed * EVENT_INTERVAL_S : null;
  const ro = me.data?.read_only;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" aria-label="Replay controls">
      <Badge tone={run.status === "running" ? "accent" : run.status === "finished" ? "neutral" : run.status === "failed" ? "fail" : "warn"}>
        replay {run.status}
      </Badge>
      {active && (
        <>
          {run.status === "paused" ? (
            <Button size="sm" onClick={() => ctl.mutate({ action: "resume" })} icon={<Play className="size-3.5" aria-hidden />} disabled={ro}>
              Resume
            </Button>
          ) : (
            <Button size="sm" onClick={() => ctl.mutate({ action: "pause" })} icon={<Pause className="size-3.5" aria-hidden />} disabled={ro || run.status === "queued"}>
              Pause
            </Button>
          )}
          <label className="sr-only" htmlFor="speed">
            Playback speed
          </label>
          <select
            id="speed"
            value={run.speed}
            disabled={ro}
            onChange={(e) => ctl.mutate({ action: "speed", speed: Number(e.target.value) })}
            className="h-7 rounded-md border border-line bg-panel-2 px-1.5 text-xs text-fg"
          >
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s === 0 ? "max speed" : `${s} events/s`}
              </option>
            ))}
          </select>
        </>
      )}
      <Tip content="Start a new isolated run with the same seed and configuration">
        <Button size="sm" variant="ghost" onClick={() => again.mutate()} icon={<RotateCcw className="size-3.5" aria-hidden />} disabled={ro || again.isPending}>
          Replay same seed
        </Button>
      </Tip>
      <span className="num text-fg-3">
        event {fmtInt(Math.min(done, total))}/{fmtInt(total)} · event time {fmtTime(run.clock)} UTC
      </span>
      <Tip content={accel ? `1 wall-clock second = ${run.speed} events = ${fmtInt(accel)} s of event time. Updates via ${transport === "sse" ? "server-sent events" : "polling (event stream unavailable)"}.` : "As fast as the worker can compute."}>
        <span className="num text-fg-3">{accel ? `wall ×${fmtInt(accel)}` : "wall: max"} · {transport}</span>
      </Tip>
      {run.error && run.status === "failed" && <Badge tone="fail">failed: see run</Badge>}
    </div>
  );
}

/** Read-only historical cursor over stored checkpoints, with an explicit return to the latest state. */
export function TimeCursor({
  checkpoints,
  asOf,
  latest,
  onChange,
  start,
}: {
  checkpoints: string[];
  asOf: string;
  latest: string;
  onChange: (iso: string | null) => void;
  start?: string | null;
}) {
  if (!checkpoints.length) return null;
  const ms = checkpoints.map((c) => new Date(c).getTime());
  const cur = new Date(asOf).getTime();
  let idx = ms.findIndex((m) => m >= cur);
  if (idx < 0) idx = ms.length - 1;
  const isLatest = new Date(asOf).getTime() >= new Date(latest).getTime();
  const ev = start ? Math.floor((cur - new Date(start).getTime()) / 1000 / EVENT_INTERVAL_S) : null;
  return (
    <div className={cx("flex flex-wrap items-center gap-3 rounded-md border px-3 py-2", isLatest ? "border-line bg-panel" : "border-accent/50 bg-accent-weak")}>
      <History className={cx("size-4", isLatest ? "text-fg-3" : "text-accent")} aria-hidden />
      <label htmlFor="cursor" className="text-xs font-medium text-fg-2">
        {isLatest ? "Live · latest state" : "Historical view · read-only"}
      </label>
      <input
        id="cursor"
        type="range"
        min={0}
        max={checkpoints.length - 1}
        step={1}
        value={idx}
        aria-valuetext={`As of ${fmtTime(checkpoints[idx])} UTC${ev !== null ? `, event ${ev}` : ""}`}
        onChange={(e) => {
          const i = Number(e.target.value);
          onChange(i >= checkpoints.length - 1 ? null : checkpoints[i]);
        }}
        className="min-w-[160px] flex-1"
      />
      <span className="num text-xs text-fg">
        as of {fmtTime(asOf)} UTC{ev !== null && <span className="text-fg-3"> · event {fmtInt(ev)}</span>}
      </span>
      {!isLatest && (
        <Button size="sm" variant="primary" onClick={() => onChange(null)} icon={<SkipForward className="size-3.5" aria-hidden />}>
          Return to latest
        </Button>
      )}
    </div>
  );
}
