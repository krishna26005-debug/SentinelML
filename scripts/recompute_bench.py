"""Recompute a benchmark suite's summary from its raw runs and fail on any mismatch.

    python scripts/recompute_bench.py results/bench-<...>      # exit 0 = summary matches
    python scripts/recompute_bench.py --latest                 # newest suite in results/

The aggregation is written again here, independently of scripts/bench.py (plain Python,
no shared helpers), so a bug or a hand edit in either summary.json or runs.jsonl shows up.
It also checks the manifest's run counts and that every run row has the expected fields.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "seed",
    "scenario",
    "strategy",
    "status",
    "detected",
    "delay_events",
    "false_alerts",
    "duplicates",
    "diagnosis_correct",
    "abstained",
    "winner",
    "forward_ap_delta",
    "forward_ci_low",
    "forward_ci_high",
    "recovery_pct",
    "error",
)
TOL = 1e-9


def mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def present(rows: list[dict[str, Any]], key: str) -> list[Any]:
    return [r.get(key) for r in rows if r.get(key) is not None]


def expected_rows(runs: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    keys = sorted({(r["scenario"], r["strategy"]) for r in runs})
    for scen, strat in keys:
        rs = [r for r in runs if r["scenario"] == scen and r["strategy"] == strat]
        ok = [r for r in rs if r["status"] == "ok"]
        winners: dict[str, int] = {}
        for r in ok:
            if r.get("winner"):
                winners[r["winner"]] = winners.get(r["winner"], 0) + 1
        ci = present(ok, "forward_ci_low")
        out[(scen, strat)] = {
            "runs": len(rs),
            "failed": len([r for r in rs if r["status"] == "failed"]),
            "skipped": len([r for r in rs if r["status"] not in ("ok", "failed")]),
            "detection_rate": mean([1.0 if x else 0.0 for x in present(ok, "detected")]),
            "median_delay_events": median(present(ok, "delay_events")),
            "false_alerts_per_run": mean([float(x) for x in present(ok, "false_alerts")]),
            "duplicates_per_run": mean([float(x) for x in present(ok, "duplicates")]),
            "false_incidents_per_run": mean([float(x) for x in present(ok, "false_incidents")]),
            "duplicate_incidents_per_run": mean([float(x) for x in present(ok, "duplicate_incidents")]),
            "diagnosis_accuracy": mean([1.0 if x else 0.0 for x in present(ok, "diagnosis_correct")]),
            "abstention_rate": mean([1.0 if x else 0.0 for x in present(ok, "abstained")]),
            "feature_match_rate": mean([1.0 if x else 0.0 for x in present(ok, "feature_match")]),
            "segment_match_rate": mean([1.0 if x else 0.0 for x in present(ok, "segment_match")]),
            "winners": ", ".join(f"{k}×{v}" for k, v in sorted(winners.items())) or None,
            "mean_forward_ap_delta": mean(present(ok, "forward_ap_delta")),
            "ci_low_above_zero": (len([x for x in ci if x > 0]) / len(ci)) if ci else None,
            "median_recovery_pct": median(present(ok, "recovery_pct")),
        }
    return out


def same(a: Any, b: Any) -> bool:
    if (
        isinstance(a, bool)
        or isinstance(b, bool)
        or a is None
        or b is None
        or isinstance(a, str)
        or isinstance(b, str)
    ):
        return a == b
    return math.isclose(float(a), float(b), rel_tol=TOL, abs_tol=TOL)


def check(suite: Path) -> list[str]:
    problems: list[str] = []
    manifest = json.loads((suite / "manifest.json").read_text())
    summary = json.loads((suite / "summary.json").read_text())
    runs = [
        json.loads(line)
        for line in (suite / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if manifest.get("finished_at") is None:
        problems.append("manifest: suite did not finish (finished_at is null)")
    if manifest.get("n_runs") != len(runs):
        problems.append(f"manifest: n_runs {manifest.get('n_runs')} != {len(runs)} rows in runs.jsonl")
    n_failed = len([r for r in runs if r["status"] == "failed"])
    if manifest.get("n_failed") != n_failed:
        problems.append(f"manifest: n_failed {manifest.get('n_failed')} != {n_failed}")
    prof = manifest.get("config", {}).get("profile", {})
    n_expected = (
        len(prof.get("seeds", []))
        * len(prof.get("scenarios", []))
        * len(manifest.get("config", {}).get("strategies", []))
    )
    if n_expected and n_expected != len(runs):
        problems.append(f"runs: expected {n_expected} rows from the profile, found {len(runs)}")
    for i, r in enumerate(runs):
        missing = [k for k in REQUIRED if k not in r]
        if missing:
            problems.append(f"runs.jsonl line {i + 1}: missing {missing}")
    exp = expected_rows(runs)
    got = {(r["scenario"], r["strategy"]): r for r in summary.get("rows", [])}
    for key in sorted(set(exp) | set(got)):
        if key not in got:
            problems.append(f"summary: missing row {key}")
            continue
        if key not in exp:
            problems.append(f"summary: row {key} has no runs")
            continue
        for col, v in exp[key].items():
            if not same(v, got[key].get(col)):
                problems.append(f"summary {key} {col}: file {got[key].get(col)!r} != recomputed {v!r}")
    # latency table
    timed = [r["timings"] for r in runs if r["strategy"] == "sentinel" and r.get("timings")]
    lat = {x["measure"]: x["value"] for x in summary.get("latency", [])}
    if timed:
        cp = median([t["checkpoint_ms_median"] for t in timed])
        checks = {
            "checkpoint compute (median of run medians)": cp,
            "checkpoint compute p95 (max over runs)": max(t["checkpoint_ms_p95"] for t in timed),
            "monitoring cost per replayed event": cp / timed[0]["events_per_checkpoint"],  # type: ignore[operator]
            "alert evaluation over full history (median)": median([t["alert_evaluation_ms"] for t in timed]),
            "full scenario run incl. recovery (median)": median([t["run_s"] for t in timed]),
        }
        for m, v in checks.items():
            if m not in lat:
                problems.append(f"latency: missing {m!r}")
            elif not same(v, lat[m]):
                problems.append(f"latency {m!r}: file {lat[m]!r} != recomputed {v!r}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("suite", nargs="?", type=Path)
    ap.add_argument("--latest", action="store_true")
    a = ap.parse_args()
    if a.latest:
        suites = sorted((ROOT / "results").glob("bench-*"))
        if not suites:
            print("no suites in results/", file=sys.stderr)
            return 2
        suite = suites[-1]
    elif a.suite:
        suite = a.suite
    else:
        ap.error("give a suite directory or --latest")
    problems = check(suite)
    if problems:
        print(f"MISMATCH in {suite}:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"OK: {suite.name} summary and latency table match the raw runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
