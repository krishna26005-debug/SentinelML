"use client";

import {
  createColumnHelper,
  createSortedRowModel,
  rowSortingFeature,
  sortFn_alphanumeric,
  sortFn_basic,
  type SortingState,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { useState } from "react";

import type { Incident } from "@/lib/api";
import { fmtTime, humanize } from "@/lib/format";

import { Badge, cx, SeverityBadge } from "./ui";

const SEV_RANK: Record<string, number> = { critical: 4, high: 3, medium: 2, low: 1 };

const features = tableFeatures({
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns: { alphanumeric: sortFn_alphanumeric, basic: sortFn_basic },
});
const h = createColumnHelper<typeof features, Incident>();

const columns = h.columns([
  h.accessor((r) => r.ordinal, { id: "id", header: "#", cell: (c) => <span className="num text-fg-3">#{c.getValue()}</span>, sortFn: "basic" }),
  h.accessor((r) => SEV_RANK[r.severity] ?? 0, { id: "severity", header: "Severity", cell: (c) => <SeverityBadge severity={c.row.original.severity} />, sortFn: "basic" }),
  h.accessor((r) => r.title, {
    id: "title",
    header: "Incident",
    cell: (c) => <span className="font-medium text-fg">{c.getValue()}</span>,
    sortFn: "alphanumeric",
  }),
  h.accessor((r) => new Date(r.first_seen).getTime(), { id: "first_seen", header: "First signal", cell: (c) => <span className="num">{fmtTime(c.row.original.first_seen)}</span>, sortFn: "basic" }),
  h.accessor((r) => r.evidence_status, {
    id: "evidence",
    header: "Evidence",
    cell: (c) => {
      const v = c.getValue();
      return <Badge tone={v === "measured impact" ? "fail" : v === "awaiting outcomes" ? "warn" : "neutral"}>{v}</Badge>;
    },
    sortFn: "alphanumeric",
  }),
  h.accessor((r) => r.alert_count, {
    id: "alerts",
    header: "Alerts",
    cell: (c) => (
      <span className="num" title={c.row.original.alert_types.join(", ")}>
        {c.getValue()} <span className="text-fg-3">· {c.row.original.alert_types.map(humanize).join(", ")}</span>
      </span>
    ),
    sortFn: "basic",
  }),
  h.accessor((r) => r.next_action, { id: "next", header: "Next action", cell: (c) => <span className="text-fg-2">{c.getValue()}</span>, sortFn: "alphanumeric" }),
  h.accessor((r) => `${r.status}${r.active ? "" : " · cleared"}`, {
    id: "status",
    header: "Status",
    cell: (c) => (
      <span className="flex items-center gap-1.5 text-fg-2">
        {c.row.original.status}
        {c.row.original.active ? <Badge tone="fail">active</Badge> : <Badge title="No alert condition held at the latest checkpoint before the cursor">conditions cleared</Badge>}
      </span>
    ),
    sortFn: "alphanumeric",
  }),
]);

export function IncidentTable({
  incidents,
  selectedId,
  onSelect,
  compact,
}: {
  incidents: Incident[];
  selectedId?: number | null;
  onSelect: (i: Incident) => void;
  compact?: boolean;
}) {
  const [sorting, setSorting] = useState<SortingState>([{ id: "first_seen", desc: true }]);
  const table = useTable({ features, columns, data: incidents, state: { sorting }, onSortingChange: setSorting });
  return (
    <>
    {/* phones: one card per incident, same order as the table */}
    <ul className="flex flex-col divide-y divide-line md:hidden" aria-label="Incidents">
      {table.getRowModel().rows.map((row) => {
        const i = row.original;
        return (
          <li key={row.id}>
            <button type="button" onClick={() => onSelect(i)} className={cx("flex w-full flex-col gap-1 px-4 py-3 text-left hover:bg-panel-2", i.id === selectedId && "bg-accent-weak")}>
              <span className="flex items-center gap-2">
                <span className="num text-fg-3">#{i.ordinal}</span>
                <SeverityBadge severity={i.severity} />
                {i.active ? <Badge tone="fail">active</Badge> : <Badge>conditions cleared</Badge>}
              </span>
              <span className="text-sm font-medium text-fg">{i.title}</span>
              <span className="num text-xs text-fg-3">
                {fmtTime(i.first_seen)} UTC · {i.evidence_status} · next: {i.next_action}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
    <div className="scroll-thin hidden overflow-x-auto md:block">
      <table className="w-full min-w-[760px] text-left text-sm">
        <caption className="sr-only">Incidents visible at the current cursor. Select a row to open its summary; column headers sort.</caption>
        <thead>
          {table.getHeaderGroups().map((g) => (
            <tr key={g.id} className="border-b border-line text-xs text-fg-3">
              {g.headers.map((hd) => {
                const s = hd.column.getIsSorted();
                return (
                  <th key={hd.id} scope="col" aria-sort={s === "asc" ? "ascending" : s === "desc" ? "descending" : "none"} className="px-3 py-2 font-medium whitespace-nowrap">
                    <button type="button" onClick={hd.column.getToggleSortingHandler()} className="inline-flex items-center gap-1 hover:text-fg">
                      <table.FlexRender header={hd} />
                      {s === "asc" ? <ArrowUp className="size-3" aria-hidden /> : s === "desc" ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUpDown className="size-3 opacity-40" aria-hidden />}
                    </button>
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr
              key={row.id}
              tabIndex={0}
              aria-selected={row.original.id === selectedId}
              onClick={() => onSelect(row.original)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect(row.original);
                }
              }}
              className={cx(
                "cursor-pointer border-b border-line last:border-0 hover:bg-panel-2 focus-visible:bg-panel-2",
                row.original.id === selectedId && "bg-accent-weak",
              )}
            >
              {row.getAllCells().map((cell) => (
                <td key={cell.id} className={cx("px-3", compact ? "py-1.5" : "py-2.5")}>
                  <table.FlexRender cell={cell} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}
