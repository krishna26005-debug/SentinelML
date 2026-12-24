"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";

import { Badge, Button, cx, ErrorState, Field, inputCls, KeyValue, Panel, Skeleton, StateView } from "@/components/ui";
import { api, type AuditEvent } from "@/lib/api";
import { fmtTime, relWall } from "@/lib/format";
import { useMe, useWorkspaces } from "@/lib/hooks";

interface KeyRow { id: number; name: string; prefix: string; scopes: string[]; project_id: number | null; created_by: string; created_at: string; revoked_at: string | null; last_used_at: string | null }

const QUICKSTART = `pip install ./packages/sdk          # stdlib-only client

from sentinelml_sdk import SentinelClient

client = SentinelClient("http://127.0.0.1:8000", api_key=None, project_id=PROJECT_ID)
client.log_prediction(
    prediction_id="txn-0001", event_time="2026-01-05T00:00:00Z",
    features={"amount": 42.0, "amount_unit": "major", "channel": "web", "source": "src_a", ...},
    score=0.12, decision=0, model_version="m1",
)
client.log_outcome(prediction_id="txn-0001", label=0, arrived_at="2026-01-05T05:00:00Z")
client.close()   # flushes the buffer; reports dropped counts`;

export default function SettingsPage() {
  const me = useMe();
  const ws = useWorkspaces();
  const [wsId, setWsId] = useState<number | null>(null);
  const workspaceId = wsId ?? ws.data?.[0]?.id ?? null;
  const cfg = useQuery({ queryKey: ["config"], queryFn: () => api<{ monitoring: Record<string, unknown>; monitoring_hash: string; recovery: Record<string, unknown>; recovery_hash: string; source: string }>("/v1/config/monitoring") });
  const audit = useQuery({ queryKey: ["audit", workspaceId], queryFn: () => api<AuditEvent[]>(`/v1/audit?workspace_id=${workspaceId}&limit=100`), enabled: !!workspaceId });

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Integrations & settings</h1>
        <p className="mt-1 text-md text-fg-2">
          Mode <Badge tone="accent">{me.data?.mode ?? "…"}</Badge> · signed in as <span className="num">{me.data?.actor ?? "…"}</span> via {me.data?.via ?? "…"}
        </p>
      </div>
      {ws.data && ws.data.length > 1 && (
        <Field label="Workspace" htmlFor="ws">
          <select id="ws" className={cx(inputCls, "max-w-xs")} value={workspaceId ?? ""} onChange={(e) => setWsId(Number(e.target.value))}>
            {ws.data.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </Field>
      )}
      <Panel title="Quickstart: connect a model" id="quickstart" subtitle="Send predictions now and outcomes when they arrive; SentinelML never needs your model artifact">
        <pre className="scroll-thin num overflow-x-auto rounded-md bg-inset p-3 text-xs text-fg">{QUICKSTART}</pre>
        <p className="mt-2 text-xs text-fg-3">
          Create the project and its feature contract with <code className="num">POST /v1/projects</code>, register the model with <code className="num">POST /v1/projects/&#123;id&#125;/models</code>, and upload a reference
          sample with <code className="num">POST /v1/projects/&#123;id&#125;/reference</code>. <code className="num">python examples/sdk_quickstart.py</code> does all of this end to end with synthetic data. Projects live in your own workspace, never the demo one. Uploaded pickles and training code are never accepted.
        </p>
      </Panel>
      {workspaceId && <ApiKeys workspaceId={workspaceId} />}
      <Panel title="Monitoring and recovery policy" subtitle={cfg.data ? `${cfg.data.source}` : undefined}>
        {cfg.isError ? (
          <ErrorState error={cfg.error} what="configuration" />
        ) : !cfg.data ? (
          <Skeleton className="h-40" />
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <h3 className="mb-1 text-xs font-semibold text-fg-3 uppercase">Monitoring · {cfg.data.monitoring_hash}</h3>
              <KeyValue items={Object.entries(cfg.data.monitoring).map(([k, v]) => [<span key={k} className="num text-xs">{k}</span>, <span key="v" className="num text-xs">{JSON.stringify(v)}</span>])} />
            </div>
            <div>
              <h3 className="mb-1 text-xs font-semibold text-fg-3 uppercase">Recovery · {cfg.data.recovery_hash}</h3>
              <KeyValue items={Object.entries(cfg.data.recovery).map(([k, v]) => [<span key={k} className="num text-xs">{k}</span>, <span key="v" className="num text-xs">{JSON.stringify(v)}</span>])} />
            </div>
            <p className="text-xs text-fg-3 md:col-span-2">Thresholds are versioned in Git. Changing them creates a new policy hash; existing evaluations keep the policy they were run under.</p>
          </div>
        )}
      </Panel>
      <Panel title="Audit log" subtitle="Append-only record of every mutation" bodyClassName="p-0">
        {audit.isError ? (
          <div className="p-4"><ErrorState error={audit.error} what="audit log" /></div>
        ) : !audit.data ? (
          <Skeleton className="m-4 h-24" />
        ) : audit.data.length === 0 ? (
          <div className="px-4"><StateView kind="empty" title="No audit events" compact /></div>
        ) : (
          <div className="scroll-thin max-h-[480px] overflow-auto" tabIndex={0} role="region" aria-label="Audit events">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="sticky top-0 bg-panel text-fg-3">
                <tr className="border-b border-line">
                  {["When", "Actor", "Action", "Target", "Details", "Request"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {audit.data.map((a) => (
                  <tr key={a.id} className="border-b border-line last:border-0">
                    <td className="px-3 py-1.5 text-fg-2" title={a.created_at}>{relWall(a.created_at)}</td>
                    <td className="px-3">{a.actor}</td>
                    <td className="num px-3">{a.action}</td>
                    <td className="num px-3">{a.target}</td>
                    <td className="num max-w-[360px] truncate px-3 text-fg-3" title={JSON.stringify(a.details)}>{JSON.stringify(a.details)}</td>
                    <td className="num px-3 text-fg-3">{a.request_id?.slice(0, 8) ?? "—"}</td>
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

function ApiKeys({ workspaceId }: { workspaceId: number }) {
  const me = useMe();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["ingest"]);
  const [created, setCreated] = useState<{ key: string; prefix: string } | null>(null);
  const keys = useQuery({ queryKey: ["keys", workspaceId], queryFn: () => api<KeyRow[]>(`/v1/api-keys?workspace_id=${workspaceId}`), retry: false });
  const create = useMutation({
    mutationFn: () => api<{ key: string; prefix: string }>("/v1/api-keys", { method: "POST", json: { workspace_id: workspaceId, name, scopes } }),
    onSuccess: (r) => {
      setCreated(r);
      setName("");
      void qc.invalidateQueries({ queryKey: ["keys", workspaceId] });
    },
  });
  const revoke = useMutation({
    mutationFn: (id: number) => api(`/v1/api-keys/${id}/revoke`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["keys", workspaceId] }),
  });
  return (
    <Panel title="API keys" subtitle="Stored as hashes; the full key is shown once">
      {me.data?.mode === "local" && <p className="mb-3 text-xs text-fg-3">Local mode binds to loopback and does not require keys. Keys are enforced in private mode.</p>}
      {keys.isError ? (
        <ErrorState error={keys.error} what="API keys" />
      ) : (
        <>
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              create.mutate();
            }}
          >
            <Field label="Name" htmlFor="kname"><input id="kname" className={inputCls} value={name} onChange={(e) => setName(e.target.value)} minLength={2} required /></Field>
            <fieldset className="flex gap-3 pb-1.5 text-sm text-fg-2">
              <legend className="sr-only">Scopes</legend>
              {["ingest", "read"].map((s) => (
                <label key={s} className="flex items-center gap-1.5">
                  <input type="checkbox" checked={scopes.includes(s)} onChange={(e) => setScopes((x) => (e.target.checked ? [...x, s] : x.filter((y) => y !== s)))} /> {s}
                </label>
              ))}
            </fieldset>
            <Button type="submit" icon={<KeyRound className="size-3.5" aria-hidden />} disabled={me.data?.read_only || create.isPending || scopes.length === 0}>Create key</Button>
          </form>
          {create.isError && <ErrorState error={create.error} what="key" />}
          {created && (
            <div role="status" className="mt-3 rounded-md border border-warn/40 bg-warn-weak p-3 text-sm">
              <div className="font-medium text-fg">Copy this key now. It will not be shown again.</div>
              <code className="num mt-1 block break-all text-xs text-fg">{created.key}</code>
              <Button size="sm" className="mt-2" onClick={() => void navigator.clipboard?.writeText(created.key)}>Copy</Button>
            </div>
          )}
          <ul className="mt-3 flex flex-col gap-1.5">
            {(keys.data ?? []).map((k) => (
              <li key={k.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line px-3 py-1.5 text-sm">
                <span>
                  <span className="text-fg">{k.name}</span> <span className="num text-fg-3">{k.prefix}…</span> <span className="text-xs text-fg-3">· {k.scopes.join(", ")} · by {k.created_by} · {fmtTime(k.created_at)}</span>
                </span>
                {k.revoked_at ? <Badge>revoked</Badge> : <Button size="sm" variant="danger" onClick={() => revoke.mutate(k.id)} disabled={me.data?.read_only}>Revoke</Button>}
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  );
}
