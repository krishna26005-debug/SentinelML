"""Benchmark runner: replays generated scenarios through sentinel_core and writes results/.

    python scripts/bench.py --profile smoke          # 4 scenarios x 1 seed
    python scripts/bench.py --profile standard -j 4  # 9 scenarios x 5 seeds

Writes results/bench-<UTC timestamp>-<profile>/ with
  manifest.json  command, code revision, hardware, package versions, config hash
  runs.jsonl     one row per (seed, scenario, strategy); failures are rows too
  summary.json   aggregated rows, latency table, notes

Strategies on identical streams:
  sentinel          monitoring policy + investigator + recovery protocol (sentinel_core)
  fixed_threshold   PSI > 0.2 / FPR + 0.05 rule-of-thumb monitor (detection only)
  periodic_retrain  scheduled retraining every 2,000 events (repair only), scored on the
                    same forward rows as the recovery protocol's forward test
Generator truth is used only through sentinel_core.evaluation, after outputs are fixed.
Verify a suite with: python scripts/recompute_bench.py results/<suite>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

PROFILES: dict[str, dict[str, Any]] = {
    "smoke": {"seeds": [42], "scenarios": ["none", "unit_scale", "harmless_shift", "concept_change"]},
    "standard": {
        "seeds": [42, 43, 44, 45, 46],
        "scenarios": [
            "none",
            "unit_scale",
            "missing_values",
            "harmless_shift",
            "concept_change",
            "prevalence_change",
            "label_noise",
            "delayed_outcomes",
            "schema_violation",
        ],
    },
}
STRATEGIES = ("sentinel", "fixed_threshold", "periodic_retrain")
SCORE_BATCH = 256


def _row(seed: int, scenario: str, strategy: str, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "seed": seed,
        "scenario": scenario,
        "strategy": strategy,
        "status": "ok",
        "detected": None,
        "delay_events": None,
        "false_alerts": None,
        "duplicates": None,
        "diagnosis_correct": None,
        "abstained": None,
        "feature_match": None,
        "segment_match": None,
        "winner": None,
        "forward_ap_delta": None,
        "forward_ci_low": None,
        "forward_ci_high": None,
        "recovery_pct": None,
        "n_forward": None,
        "error": None,
    }
    base.update(kw)
    return base


def run_one(
    seed: int,
    scenario: str,
    audit_fraction: float = 0.0,
    segment: str | None = None,
    audit_allocation: str = "uniform",
) -> list[dict[str, Any]]:
    """All strategies for one (seed, scenario). Never raises: failures become rows."""
    from sentinel_core.bench.baselines import (
        compare_on_forward,
        fixed_threshold_alerts,
        periodic_retrain_scores,
    )
    from sentinel_core.bench.offline import run_scenario
    from sentinel_core.evaluation.scoring import match_alarms, recovery_percent
    from sentinel_core.model.pipeline import score_with_pipeline
    from sentinel_core.repair.candidates import Candidate, _ap
    from sentinel_core.sim.audit import AuditConfig
    from sentinel_core.sim.faults import FaultSpec, FaultTruth
    from sentinel_core.sim.generator import StreamConfig, detector_view

    stream = StreamConfig(seed=seed)
    fault = FaultSpec(kind=scenario)  # type: ignore[arg-type]
    if segment is not None:
        fault = fault.model_copy(update={"segment": segment})
    try:
        audit = AuditConfig(fraction=audit_fraction, allocation=audit_allocation)  # type: ignore[arg-type]
        r = run_scenario(stream, fault, keep_frames=True, audit=audit)
    except Exception as e:  # a failed run is a valid result
        err = f"{type(e).__name__}: {e}"
        return [
            _row(seed, scenario, s, status="failed", error=err, trace=traceback.format_exc())
            for s in STRATEGIES
        ]

    fr = r.pop("_frames")
    rows: list[dict[str, Any]] = []
    det, diag, rec = r["detection"], r["diagnosis"], r.get("recovery")
    truth = FaultTruth.model_validate(r["truth"])
    # incident-level matching: one incident groups several alerts, and is what a person triages
    inc = match_alarms(
        [
            {"key": f"incident-{i}", "type": "incident", "first_seen": x["first_seen"]}
            for i, x in enumerate(r["incidents"])
        ],
        truth,
        stream.event_interval_s,
        stream.start_time,
    )

    # ---- sentinel
    sent = _row(
        seed,
        scenario,
        "sentinel",
        detected=det["detected"],
        delay_events=det["delay_events"],
        false_alerts=det["false_alerts"],
        duplicates=det["duplicates"],
        n_alarms=det["n_alarms"],
        n_incidents=inc["n_alarms"],
        false_incidents=inc["false_alerts"],
        duplicate_incidents=inc["duplicates"],
        diagnosis_correct=diag["top1_correct"] if diag["identifiable"] else None,
        abstained=diag["abstained"] if diag["identifiable"] else None,
        feature_match=diag.get("feature_match") if diag.get("top1_correct") else None,
        segment_match=diag.get("segment_match"),
        predicted_cause=diag.get("predicted"),
        true_cause=r["truth"]["cause"],
        decision_time=r["decision_time"],
    )
    if rec:
        winner = rec["selection"]["winner"]
        sent["winner"] = winner
        sent["n_forward"] = rec["n_forward"]
        fwd = rec["forward"].get(winner) or {}
        if winner == "no_change":
            sent["forward_ap_delta"] = 0.0
        elif fwd.get("ap_delta_vs_no_change"):
            d = fwd["ap_delta_vs_no_change"]
            sent.update(forward_ap_delta=d["delta"], forward_ci_low=d["ci_low"], forward_ci_high=d["ci_high"])
        retro = rec.get("retrospective") or {}
        sent["recovery_pct"] = retro.get("recovery_pct")
        sent["recovery_reason"] = retro.get("reason")
    ts = r["timings"]
    sent["timings"] = {
        "checkpoint_ms_median": statistics.median(ts["checkpoint_ms"]),
        "checkpoint_ms_p95": float(np.percentile(ts["checkpoint_ms"], 95)),
        "n_checkpoints": len(ts["checkpoint_ms"]),
        "alert_evaluation_ms": ts["alert_evaluation_ms"],
        "report_ms": r.get("report_ms"),
        "run_s": r["elapsed_s"],
    }
    # scoring latency of the serving pipeline on 256-row batches
    model, view, spec = fr["model"], fr["view"], fr["spec"]
    batch = view.iloc[:SCORE_BATCH]
    lat = []
    for _ in range(20):
        t0 = time.perf_counter()
        score_with_pipeline(batch, spec, model.estimator, model.features, model.threshold)
        lat.append(1000 * (time.perf_counter() - t0))
    sent["timings"]["score_batch_ms_median"] = statistics.median(lat)
    sent["timings"]["events_per_checkpoint"] = fr["mc"].checkpoint_seconds / stream.event_interval_s
    rows.append(sent)

    # ---- fixed-threshold monitor (detection only)
    try:
        fa = fixed_threshold_alerts(
            fr["view"], fr["labels"], fr["ref"], fr["times"], fr["mc"].window_seconds, model.features
        )
        fd = match_alarms(fa, truth, stream.event_interval_s, stream.start_time)
        rows.append(
            _row(
                seed,
                scenario,
                "fixed_threshold",
                detected=fd["detected"],
                delay_events=fd["delay_events"],
                false_alerts=fd["false_alerts"],
                duplicates=fd["duplicates"],
                n_alarms=fd["n_alarms"],
            )
        )
    except Exception as e:
        rows.append(
            _row(seed, scenario, "fixed_threshold", status="failed", error=f"{type(e).__name__}: {e}")
        )

    # ---- periodic retraining (repair only), same forward rows as the forward test
    try:
        dt = fr["decision_time"]
        if dt is None:
            rows.append(_row(seed, scenario, "periodic_retrain", status="no_decision_point"))
        else:
            policy = fr["policy"]
            joined = view.merge(fr["labels"], on="prediction_id", how="left")
            fwd = joined[joined["event_time"] > dt].sort_values("event_time").iloc[: policy.forward_events]
            if len(fwd) < policy.min_val_rows or fwd["label"].isna().any():
                rows.append(_row(seed, scenario, "periodic_retrain", status="insufficient_forward_rows"))
            else:
                serving = Candidate(
                    "no_change", spec, model.estimator, model.features, model.threshold, False, {}
                )
                y = fwd["label"].to_numpy(int)
                base = serving.score(fwd)[0]
                pr = periodic_retrain_scores(
                    joined, fwd, fr["origin"], stream.event_interval_s, serving, policy, seed
                )
                cmp = compare_on_forward(y, base, pr["scores"], policy, seed)
                control = fr["control"]
                ctrl = detector_view(
                    control.set_index("prediction_id").loc[fwd["prediction_id"]].reset_index()
                )
                y_clean = control.set_index("prediction_id").loc[fwd["prediction_id"], "label"].to_numpy(int)
                rp = recovery_percent(_ap(y_clean, model.score(ctrl)), _ap(y, base), _ap(y, pr["scores"]))
                rows.append(
                    _row(
                        seed,
                        scenario,
                        "periodic_retrain",
                        winner="periodic_retrain",
                        n_forward=len(fwd),
                        forward_ap_delta=cmp["delta"],
                        forward_ci_low=cmp["ci_low"],
                        forward_ci_high=cmp["ci_high"],
                        recovery_pct=rp["recovery_pct"],
                        recovery_reason=rp["reason"],
                        models=pr["models"],
                    )
                )
    except Exception as e:
        rows.append(
            _row(seed, scenario, "periodic_retrain", status="failed", error=f"{type(e).__name__}: {e}")
        )
    return rows


# ---------------------------------------------------------------- summary
def _mean(xs: list[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def _median(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def summarize(runs: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in runs:
        groups.setdefault((r["scenario"], r["strategy"]), []).append(r)
    rows = []
    for (scenario, strategy), rs in sorted(groups.items()):
        ok = [r for r in rs if r["status"] == "ok"]
        det = [r["detected"] for r in ok if r["detected"] is not None]
        delays = [r["delay_events"] for r in ok if r["delay_events"] is not None]
        fa = [r["false_alerts"] for r in ok if r["false_alerts"] is not None]
        dup = [r["duplicates"] for r in ok if r["duplicates"] is not None]
        finc = [r["false_incidents"] for r in ok if r.get("false_incidents") is not None]
        dinc = [r["duplicate_incidents"] for r in ok if r.get("duplicate_incidents") is not None]
        diag = [r["diagnosis_correct"] for r in ok if r["diagnosis_correct"] is not None]
        abst = [r["abstained"] for r in ok if r["abstained"] is not None]
        fmatch = [r["feature_match"] for r in ok if r.get("feature_match") is not None]
        smatch = [r["segment_match"] for r in ok if r.get("segment_match") is not None]
        fwd = [r["forward_ap_delta"] for r in ok if r["forward_ap_delta"] is not None]
        ci = [r["forward_ci_low"] for r in ok if r["forward_ci_low"] is not None]
        recp = [r["recovery_pct"] for r in ok if r["recovery_pct"] is not None]
        winners: dict[str, int] = {}
        for r in ok:
            if r["winner"]:
                winners[r["winner"]] = winners.get(r["winner"], 0) + 1
        rows.append(
            {
                "scenario": scenario,
                "strategy": strategy,
                "runs": len(rs),
                "failed": sum(r["status"] == "failed" for r in rs),
                "skipped": sum(r["status"] not in ("ok", "failed") for r in rs),
                "detection_rate": _mean([float(x) for x in det]),
                "median_delay_events": _median(delays),
                "false_alerts_per_run": _mean([float(x) for x in fa]),
                "duplicates_per_run": _mean([float(x) for x in dup]),
                "false_incidents_per_run": _mean([float(x) for x in finc]),
                "duplicate_incidents_per_run": _mean([float(x) for x in dinc]),
                "diagnosis_accuracy": _mean([float(x) for x in diag]),
                "abstention_rate": _mean([float(x) for x in abst]),
                "feature_match_rate": _mean([float(x) for x in fmatch]),
                "segment_match_rate": _mean([float(x) for x in smatch]),
                "winners": ", ".join(f"{k}×{v}" for k, v in sorted(winners.items())) or None,
                "mean_forward_ap_delta": _mean(fwd),
                "ci_low_above_zero": (sum(x > 0 for x in ci) / len(ci)) if ci else None,
                "median_recovery_pct": _median(recp),
            }
        )
    timed = [r["timings"] for r in runs if r["strategy"] == "sentinel" and r.get("timings")]
    latency = []
    if timed:
        cp = [t["checkpoint_ms_median"] for t in timed]
        epc = timed[0]["events_per_checkpoint"]
        sb = [t["score_batch_ms_median"] for t in timed]
        latency = [
            {"measure": "checkpoint compute (median of run medians)", "value": _median(cp), "unit": "ms"},
            {
                "measure": "checkpoint compute p95 (max over runs)",
                "value": max(t["checkpoint_ms_p95"] for t in timed),
                "unit": "ms",
            },
            {"measure": "monitoring cost per replayed event", "value": _median(cp) / epc, "unit": "ms"},  # type: ignore[operator]
            {
                "measure": f"serving pipeline score, {SCORE_BATCH}-row batch (median)",
                "value": _median(sb),
                "unit": "ms",
            },
            {"measure": "serving pipeline score per row", "value": _median(sb) / SCORE_BATCH, "unit": "ms"},  # type: ignore[operator]
            {
                "measure": "alert evaluation over full history (median)",
                "value": _median([t["alert_evaluation_ms"] for t in timed]),
                "unit": "ms",
            },
            {
                "measure": "investigation report (median)",
                "value": _median([t["report_ms"] for t in timed if t["report_ms"] is not None]),
                "unit": "ms",
            },
            {
                "measure": "full scenario run incl. recovery (median)",
                "value": _median([t["run_s"] for t in timed]),
                "unit": "s",
            },
        ]
    columns = [
        "scenario",
        "strategy",
        "runs",
        "failed",
        "skipped",
        "detection_rate",
        "median_delay_events",
        "false_alerts_per_run",
        "duplicates_per_run",
        "false_incidents_per_run",
        "duplicate_incidents_per_run",
        "diagnosis_accuracy",
        "abstention_rate",
        "feature_match_rate",
        "segment_match_rate",
        "winners",
        "mean_forward_ap_delta",
        "ci_low_above_zero",
        "median_recovery_pct",
    ]
    notes = [
        "Detection: an alarm matches when first_seen is in [onset, end + 1,500 events]; later matches are duplicates, others false alerts. "
        "The 'none' scenario has no episode, so detection rate is undefined and every alarm is false.",
        "False alerts and duplicates count individual alerts (SentinelML raises one alert per condition: performance, drift, contract, score). "
        "SentinelML groups concurrent alerts into incidents; incident columns apply the same matching rule to incident start times. "
        "fixed_threshold has no grouping, so its alert counts are what a person would triage.",
        "Diagnosis accuracy counts abstentions as wrong and is undefined for 'none'. fixed_threshold and periodic_retrain do not diagnose.",
        "Forward AP delta: average precision of the chosen action minus the unchanged serving model on the same future rows "
        "(the 2,000 rows after the decision time), with a paired moving-block bootstrap 95% interval. A 'no_change' winner counts as 0.",
        "Recovery %: 100 × (repaired − impaired) / (clean − impaired) on those rows, using the clean twin; undefined when the gap is < 0.02 AP.",
        "Latency was measured on this machine in one process; it is not a serving benchmark under concurrent load.",
    ]
    return {"columns": columns, "rows": rows, "latency": latency, "notes": notes}


# ---------------------------------------------------------------- manifest
def _git() -> tuple[str | None, bool | None]:
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        st = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        return rev.stdout.strip(), bool(st.stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        return None, None


def _versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for p in ("sentinel-core", "numpy", "pandas", "scipy", "scikit-learn", "river"):
        try:
            out[p] = metadata.version(p)
        except metadata.PackageNotFoundError:
            out[p] = None
    return out


def main() -> int:
    from sentinel_core.schema import SOURCES

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=sorted(PROFILES), default="smoke")
    ap.add_argument("--seeds", type=int, nargs="*", help="override the profile's seeds")
    ap.add_argument("--scenarios", nargs="*", help="override the profile's scenarios")
    ap.add_argument("-j", "--jobs", type=int, default=1, help="parallel worker processes")
    ap.add_argument("--out", type=Path, default=ROOT / "results")
    ap.add_argument(
        "--audit-fraction",
        type=float,
        default=0.0,
        help="share of predictions that also get an independent audit outcome (sentinel_core.sim.audit)",
    )
    ap.add_argument(
        "--audit-allocation",
        choices=["uniform", "by_segment"],
        default="uniform",
        help="how the audit sample is drawn: in proportion to traffic, or the same budget split equally by segment",
    )
    ap.add_argument(
        "--segment",
        choices=SOURCES,
        help="put every scenario's fault on this source segment instead of the default (src_c)",
    )
    a = ap.parse_args()

    from sentinel_core.monitoring.config import MonitoringConfig
    from sentinel_core.repair.candidates import RecoveryPolicy
    from sentinel_core.sim.audit import AuditConfig
    from sentinel_core.sim.generator import StreamConfig

    prof = dict(PROFILES[a.profile])
    if a.seeds:
        prof["seeds"] = a.seeds
    if a.scenarios:
        prof["scenarios"] = a.scenarios
    mc, pol = MonitoringConfig(), RecoveryPolicy()
    config = {
        "profile": prof,
        "strategies": STRATEGIES,
        "stream": StreamConfig().model_dump(mode="json", exclude={"seed"}),
        "monitoring_config_version": mc.version,
        # recorded only when used, so suites without an audit keep their configuration hash
        # the allocation is recorded only when it is not the default, so earlier audit suites keep their hash
        **(
            {
                "audit": AuditConfig(fraction=a.audit_fraction, allocation=a.audit_allocation).model_dump(
                    exclude=set() if a.audit_allocation != "uniform" else {"allocation", "segment_field"}
                )
            }
            if a.audit_fraction > 0
            else {}
        ),
        **({"fault_segment": a.segment} if a.segment else {}),
        "recovery_policy_hash": pol.policy_hash(),
        "baselines": {
            "psi_limit": 0.2,
            "fpr_margin": 0.05,
            "min_labelled": 50,
            "retrain_every_events": 2000,
            "retrain_events": 3000,
        },
    }
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True, default=str).encode()).hexdigest()[:16]
    started = datetime.now(UTC)
    tag = f"-audit{round(a.audit_fraction * 100)}" if a.audit_fraction > 0 else ""
    tag += "-byseg" if a.audit_fraction > 0 and a.audit_allocation != "uniform" else ""
    tag += f"-{a.segment}" if a.segment else ""
    out = a.out / f"bench-{started.strftime('%Y%m%dT%H%M%SZ')}-{a.profile}{tag}"
    out.mkdir(parents=True, exist_ok=False)
    rev, dirty = _git()
    manifest: dict[str, Any] = {
        "profile": a.profile,
        "started_at": started.isoformat(),
        "finished_at": None,
        "command": " ".join(["python", "scripts/bench.py", *sys.argv[1:]]),
        "code_revision": rev,
        "dirty": dirty,
        "hardware": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor() or None,
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
        "packages": _versions(),
        "config": config,
        "config_hash": config_hash,
        "jobs": a.jobs,
        "n_runs": 0,
        "n_failed": 0,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))

    tasks = [(s, sc) for sc in prof["scenarios"] for s in prof["seeds"]]
    runs: list[dict[str, Any]] = []
    print(f"{len(tasks)} scenario runs -> {out}", flush=True)
    raw = (out / "runs.jsonl").open("w", encoding="utf-8")

    def keep(rs: list[dict[str, Any]]) -> None:
        for r in rs:
            runs.append(r)
            raw.write(json.dumps(r, default=str) + "\n")
        raw.flush()
        s = rs[0]
        status = ", ".join(f"{r['strategy']}={r['status']}" for r in rs)
        print(f"  seed {s['seed']:>3} {s['scenario']:<18} {status}", flush=True)

    if a.jobs > 1:
        with ProcessPoolExecutor(max_workers=a.jobs) as ex:
            futs = [
                ex.submit(run_one, s, sc, a.audit_fraction, a.segment, a.audit_allocation) for s, sc in tasks
            ]
            for f in as_completed(futs):
                keep(f.result())
    else:
        for s, sc in tasks:
            keep(run_one(s, sc, a.audit_fraction, a.segment, a.audit_allocation))
    raw.close()

    runs.sort(key=lambda r: (r["scenario"], r["seed"], STRATEGIES.index(r["strategy"])))
    with (out / "runs.jsonl").open("w", encoding="utf-8") as f:
        for r in runs:
            f.write(json.dumps(r, default=str) + "\n")
    summary = summarize(runs)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    manifest.update(
        finished_at=datetime.now(UTC).isoformat(),
        n_runs=len(runs),
        n_failed=sum(r["status"] == "failed" for r in runs),
    )
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(
        f"done: {len(runs)} rows, {manifest['n_failed']} failed. Verify: python scripts/recompute_bench.py {out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
