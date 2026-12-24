/** Formatting only. No statistics are computed in the browser. */

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Event time is always shown in UTC with an explicit suffix. */
export function fmtTime(iso: string | null | undefined, withDate = true): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return withDate ? `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${hh}:${mm}` : `${hh}:${mm}`;
}

export function fmtTimeUTC(iso: string | null | undefined): string {
  return iso ? `${fmtTime(iso)} UTC` : "—";
}

export function fmtNum(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

export function fmtPct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${(v * 100).toFixed(digits)}%`;
}

export function fmtInt(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return Math.round(v).toLocaleString("en-US");
}

export function fmtCompact(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
  if (a >= 1e4) return `${(v / 1e3).toFixed(0)}k`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
  if (a >= 100) return v.toFixed(0);
  if (a >= 1) return v.toFixed(1);
  return v.toPrecision(2);
}

export function relWall(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  return `${Math.round(s / 3600)}h ago`;
}

export function humanize(s: string | null | undefined): string {
  if (!s) return "—";
  return s.replace(/_/g, " ");
}

/** A replay index for an event time (36 s spacing is the demo's documented interval). */
export function eventIndex(iso: string, start: string | null | undefined, intervalS = 36): number | null {
  if (!start) return null;
  return Math.floor((new Date(iso).getTime() - new Date(start).getTime()) / 1000 / intervalS) + 1;
}

export const REASONS: Record<string, string> = {
  immature_coverage: "outcomes immature",
  insufficient_positives: "too few positives",
  no_labels: "no outcomes yet",
  no_predicted_positives: "no predicted positives",
  no_actual_positives: "no positives",
  no_actual_negatives: "no negatives",
  insufficient_traffic: "too little traffic",
  empty_window: "no data",
  insufficient_samples: "too few samples",
  constant_input: "constant input",
  all_null: "all values missing",
};

export function reasonText(r: string | null | undefined): string {
  if (!r) return "";
  return REASONS[r] ?? humanize(r);
}
