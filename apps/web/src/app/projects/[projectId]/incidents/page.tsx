"use client";

import { useParams, useRouter } from "next/navigation";

import { IncidentTable } from "@/components/incident-table";
import { TimeCursor } from "@/components/replay-controls";
import { ErrorState, Panel, Skeleton, StateView } from "@/components/ui";
import { fmtTime } from "@/lib/format";
import { useIncidents, useTimeline } from "@/lib/project-hooks";
import { useUrlState } from "@/lib/url-state";

export default function IncidentsPage() {
  const { projectId: pid } = useParams<{ projectId: string }>();
  const projectId = Number(pid);
  const url = useUrlState();
  const asOf = url.get("as_of");
  const router = useRouter();
  const tl = useTimeline(projectId, asOf, false);
  const inc = useIncidents(projectId, asOf, !asOf);
  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 py-4 md:px-6">
      <div>
        <h1 className="text-title font-semibold tracking-tight text-fg">Incidents</h1>
        <p className="mt-1 text-md text-fg-2">Alerts are grouped into incidents while their conditions stay active. Each incident has a permanent URL.</p>
      </div>
      {tl.data && tl.data.checkpoints.length > 0 && <TimeCursor checkpoints={tl.data.checkpoints} asOf={tl.data.as_of} latest={tl.data.latest} onChange={(iso) => url.set({ as_of: iso })} />}
      <Panel title="All incidents" subtitle={tl.data ? `As of ${fmtTime(tl.data.as_of)} UTC` : undefined} bodyClassName="p-0">
        {inc.isError ? (
          <div className="p-4">
            <ErrorState error={inc.error} onRetry={() => inc.refetch()} what="incidents" />
          </div>
        ) : !inc.data ? (
          <Skeleton className="m-4 h-32" />
        ) : inc.data.length === 0 ? (
          <div className="px-4">
            <StateView kind="empty" title="No incidents" detail="Nothing has crossed the alert policy at this cursor." />
          </div>
        ) : (
          <IncidentTable incidents={inc.data} onSelect={(i) => router.push(`/incidents/${i.id}${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`)} />
        )}
      </Panel>
    </div>
  );
}
