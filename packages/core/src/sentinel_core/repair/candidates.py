"""Candidate repairs, evaluated under one protocol (docs/recovery.md).

At decision time ``T_d`` only outcomes that have *arrived* by ``T_d`` are used.
Labelled rows are split chronologically by event time:

    [ train block ][ validation block ] T_d [ forward test block (future) ]

* Candidates that need fitting (retraining, challenger) are fitted on the train block,
  their threshold chosen on the last 25% of the train block (never on validation).
* All candidates are compared on the *same* validation rows. The winner is chosen on
  validation, subject to guardrails fixed in ``RecoveryPolicy`` before evaluation.
  "No change" can win, and wins by default unless a candidate's paired block-bootstrap
  lower bound on the AP improvement is above ``min_improvement``.
* The choice is frozen (hash recorded) before the forward test. The forward test is
  scored once on future rows; a failed forward test never selects another winner.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel

from sentinel_core.metrics.classification import classification_report
from sentinel_core.model.pipeline import PipelineSpec, UnitNormalization
from sentinel_core.model.train import MODEL_INPUTS, build_estimator, choose_threshold

CandidateKind = Literal["no_change", "data_correction", "retrain_recent", "challenger"]
SIMPLICITY = {"no_change": 0, "data_correction": 1, "retrain_recent": 2, "challenger": 3}


class RecoveryPolicy(BaseModel):
    version: str = "recovery-v1"
    val_events: int = 1000
    train_events: int = 3000
    min_val_rows: int = 500
    min_val_positives: int = 30
    min_train_positives: int = 60
    min_improvement: float = 0.0  # lower 95% bound of paired AP delta must exceed this
    max_segment_regression: float = 0.05  # absolute drop in segment AP or F1 vs no_change
    min_segment_positives: int = 10
    max_latency_ratio: float = 3.0  # batch latency (best of interleaved runs) vs the incumbent pipeline
    max_latency_ms: float = 250.0  # absolute ceiling per 256-row batch
    bootstrap_reps: int = 400
    block_size: int = 100
    forward_events: int = 2000
    target_recall: float = 0.75

    def policy_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:16]


@dataclass
class Candidate:
    kind: CandidateKind
    spec: PipelineSpec
    estimator: Any
    features: list[str]
    threshold: float
    fitted: bool
    lineage: dict[str, Any] = field(default_factory=dict)
    abstained: str | None = None

    def score(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        x, _ = self.spec.apply(df)
        s = self.estimator.predict_proba(x[self.features])[:, 1]
        return s, (s >= self.threshold).astype(int)


def block_bootstrap_delta(
    y: np.ndarray, s_a: np.ndarray, s_b: np.ndarray, metric: Any, block: int, reps: int, seed: int
) -> dict[str, Any]:
    """Paired moving-block bootstrap of metric(b) - metric(a) on time-ordered rows.

    Pairing is preserved (the same resampled rows score both candidates) and temporal
    dependence within ``block`` consecutive rows is kept.
    """
    n = len(y)
    point = metric(y, s_b) - metric(y, s_a)
    if n < 2 * block:
        return {
            "delta": point,
            "ci_low": None,
            "ci_high": None,
            "reps": 0,
            "reason": "too_few_rows_for_blocks",
            "method": f"moving_block_bootstrap(block={block})",
        }
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    deltas = []
    for _ in range(reps):
        starts = rng.integers(0, n - block + 1, size=n_blocks)
        idx = (starts[:, None] + np.arange(block)[None, :]).ravel()[:n]
        yy = y[idx]
        if yy.sum() == 0 or yy.sum() == len(yy):
            continue
        deltas.append(metric(yy, s_b[idx]) - metric(yy, s_a[idx]))
    if len(deltas) < reps * 0.9:
        return {
            "delta": point,
            "ci_low": None,
            "ci_high": None,
            "reps": len(deltas),
            "reason": "degenerate_resamples",
            "method": f"moving_block_bootstrap(block={block})",
        }
    lo, hi = np.percentile(deltas, [2.5, 97.5])
    return {
        "delta": float(point),
        "ci_low": float(lo),
        "ci_high": float(hi),
        "reps": len(deltas),
        "reason": None,
        "method": f"moving_block_bootstrap(block={block})",
    }


def _ap(y: np.ndarray, s: np.ndarray) -> float:
    from sklearn.metrics import average_precision_score

    return float(average_precision_score(y, s))


def split_blocks(
    labelled: pd.DataFrame,
    decision_time: pd.Timestamp,
    policy: RecoveryPolicy,
    change_estimate: pd.Timestamp | None = None,
) -> dict[str, pd.DataFrame]:
    """Chronological blocks from outcomes visible at ``decision_time``.

    ``change_estimate`` (from monitoring, never from truth) restricts the retraining block
    to rows after the estimated change when at least ``min_train_positives`` remain."""
    vis = labelled[(labelled["arrived_at"] <= decision_time) & labelled["label"].notna()]
    vis = vis[vis["event_time"] <= decision_time].sort_values("event_time")
    val = vis.iloc[-policy.val_events :] if len(vis) else vis
    train = vis.iloc[
        max(0, len(vis) - policy.val_events - policy.train_events) : max(0, len(vis) - policy.val_events)
    ]
    restricted = False
    if change_estimate is not None and len(train):
        recent = train[train["event_time"] >= change_estimate]
        if int(recent["label"].sum()) >= policy.min_train_positives:
            train, restricted = recent, True
    return {"train": train, "val": val, "restricted_to_change": restricted}  # type: ignore[dict-item]


def build_candidates(
    blocks: dict[str, pd.DataFrame],
    serving_spec: PipelineSpec,
    serving_estimator: Any,
    serving_features: list[str],
    serving_threshold: float,
    proposed_repair: UnitNormalization | None,
    policy: RecoveryPolicy,
    seed: int,
) -> list[Candidate]:
    cands = [
        Candidate(
            "no_change",
            serving_spec,
            serving_estimator,
            serving_features,
            serving_threshold,
            False,
            {"description": "current serving pipeline, unchanged"},
        )
    ]
    if proposed_repair is not None:
        identified = (
            int((blocks["val"][proposed_repair.unit_field] == proposed_repair.from_unit).sum())
            if len(blocks["val"])
            else 0
        )
        spec = PipelineSpec(steps=[*serving_spec.steps, proposed_repair])
        c = Candidate(
            "data_correction",
            spec,
            serving_estimator,
            serving_features,
            serving_threshold,
            False,
            {"description": spec.describe(), "identified_records_in_validation": identified},
        )
        if identified == 0:
            c.abstained = "no records independently identified by the unit field; conversion would be a guess"
        cands.append(c)
    train = blocks["train"]
    n_pos = int(train["label"].sum()) if len(train) else 0
    fits: tuple[tuple[CandidateKind, str], ...] = (("retrain_recent", "logistic"), ("challenger", "hist_gbt"))
    for kind, family in fits:
        if n_pos < policy.min_train_positives or len(train) < 400:
            cands.append(
                Candidate(
                    kind,
                    serving_spec,
                    None,
                    MODEL_INPUTS,
                    0.5,
                    True,
                    {"family": family},
                    abstained=f"insufficient training positives ({n_pos})",
                )
            )
            continue
        x, _ = serving_spec.apply(train)
        cut = int(len(x) * 0.75)
        fit, thr_rows = x.iloc[:cut], x.iloc[cut:]
        est = build_estimator(family, seed)  # type: ignore[arg-type]
        y_fit = fit["label"].to_numpy(int)
        if family == "hist_gbt":
            from sklearn.utils.class_weight import compute_sample_weight

            est.fit(fit[MODEL_INPUTS], y_fit, clf__sample_weight=compute_sample_weight("balanced", y_fit))
        else:
            est.fit(fit[MODEL_INPUTS], y_fit)
        thr = choose_threshold(
            thr_rows["label"].to_numpy(int),
            est.predict_proba(thr_rows[MODEL_INPUTS])[:, 1],
            policy.target_recall,
        )
        cands.append(
            Candidate(
                kind,
                serving_spec,
                est,
                MODEL_INPUTS,
                thr,
                True,
                {
                    "family": family,
                    "train_rows": len(fit),
                    "threshold_rows": len(thr_rows),
                    "train_positives": int(y_fit.sum()),
                    "train_start": str(train["event_time"].min()),
                    "train_end": str(train["event_time"].max()),
                },
            )
        )
    return cands


def _segment_scores(
    df: pd.DataFrame, y: np.ndarray, s: np.ndarray, d: np.ndarray, seg_field: str, min_pos: int
) -> dict[str, Any]:
    from sentinel_core.metrics.classification import threshold_metrics

    out = {}
    for seg in sorted(df[seg_field].unique()):
        m = (df[seg_field] == seg).to_numpy()
        pos = int(y[m].sum())
        tm = threshold_metrics(y[m], d[m])
        out[str(seg)] = {
            "n": int(m.sum()),
            "positives": pos,
            "ap": _ap(y[m], s[m]) if 0 < pos < m.sum() else None,
            "f1": tm["f1"]["value"],
            "precision": tm["precision"]["value"],
            "recall": tm["recall"]["value"],
            "fpr": tm["fpr"]["value"],
            "supported": pos >= min_pos,
        }
    return out


def _latencies_ms(cands: list[Candidate], df: pd.DataFrame, rounds: int = 15) -> dict[str, float]:
    """Wall time to score one 256-row batch, per candidate: best of ``rounds`` interleaved runs.

    Candidates are timed in alternating rounds, so background load hits all of them alike, and the
    fastest round is kept: it reflects the cost of the code, while medians mostly reflect contention.
    (Timing each candidate separately made the guardrail depend on machine load.)"""
    batch = df.iloc[:256]
    live = [c for c in cands if not c.abstained and c.estimator is not None]
    out: dict[str, float] = {c.kind: 0.0 for c in cands if not c.abstained}
    if len(batch) == 0 or not live:
        return out
    for c in live:  # warm-up
        c.score(batch)
    best: dict[str, float] = {c.kind: float("inf") for c in live}
    for _ in range(rounds):
        for c in live:
            t0 = time.perf_counter()
            c.score(batch)
            best[c.kind] = min(best[c.kind], (time.perf_counter() - t0) * 1000)
    out.update(best)
    return out


def evaluate_on(
    rows: pd.DataFrame, cands: list[Candidate], policy: RecoveryPolicy, seed: int, seg_field: str = "source"
) -> dict[str, Any]:
    rows = rows.sort_values("event_time")
    y = rows["label"].to_numpy(int)
    base = next(c for c in cands if c.kind == "no_change")
    s0, d0 = base.score(rows)
    seg0 = _segment_scores(rows, y, s0, d0, seg_field, policy.min_segment_positives)
    results: dict[str, Any] = {}
    latency = _latencies_ms(cands, rows)
    for c in cands:
        if c.abstained:
            results[c.kind] = {"abstained": c.abstained}
            continue
        s, d = c.score(rows)
        rep = classification_report(y, s, c.threshold)
        segs = _segment_scores(rows, y, s, d, seg_field, policy.min_segment_positives)
        delta = (
            block_bootstrap_delta(y, s0, s, _ap, policy.block_size, policy.bootstrap_reps, seed)
            if c is not base
            else None
        )
        regressions = []
        for seg, v in segs.items():
            b = seg0.get(seg, {})
            if not v["supported"]:
                continue
            for k in ("ap", "f1"):
                if v[k] is not None and b.get(k) is not None and b[k] - v[k] > policy.max_segment_regression:
                    regressions.append({"segment": seg, "metric": k, "baseline": b[k], "candidate": v[k]})
        results[c.kind] = {
            "report": rep,
            "segments": segs,
            "ap_delta_vs_no_change": delta,
            "segment_regressions": regressions,
            "latency_ms": latency[c.kind],
            "n": len(rows),
            "positives": int(y.sum()),
            "threshold": c.threshold,
        }
    return results


def select(results: dict[str, Any], policy: RecoveryPolicy, n_val: int, n_pos: int) -> dict[str, Any]:
    guard_global = []
    if n_val < policy.min_val_rows:
        guard_global.append(f"validation rows {n_val} < {policy.min_val_rows}")
    if n_pos < policy.min_val_positives:
        guard_global.append(f"validation positives {n_pos} < {policy.min_val_positives}")
    verdicts: dict[str, Any] = {}
    base_lat = (results.get("no_change") or {}).get("latency_ms") or 0.0
    for kind, r in results.items():
        if "abstained" in r:
            verdicts[kind] = {"eligible": False, "reasons": [f"abstained: {r['abstained']}"]}
            continue
        reasons = list(guard_global)
        if kind != "no_change":
            d = r["ap_delta_vs_no_change"]
            if d["ci_low"] is None:
                reasons.append(f"uncertainty unavailable ({d['reason']})")
            elif d["ci_low"] <= policy.min_improvement:
                reasons.append(
                    f"AP improvement not demonstrated (95% CI lower {d['ci_low']:+.3f} ≤ {policy.min_improvement})"
                )
            if r["segment_regressions"]:
                regs = r["segment_regressions"]
                g = regs[0]
                more = f" (+{len(regs) - 1} more)" if len(regs) > 1 else ""
                reasons.append(
                    f"segment regression: {g['segment']} {g['metric']} "
                    f"{g['baseline']:.3f} → {g['candidate']:.3f}{more}"
                )
            cap = min(policy.max_latency_ms, max(policy.max_latency_ratio * base_lat, 5.0))
            if r["latency_ms"] > cap:
                reasons.append(f"batch latency {r['latency_ms']:.1f} ms > cap {cap:.1f} ms")
        verdicts[kind] = {"eligible": not reasons, "reasons": reasons}
    eligible = [k for k, v in verdicts.items() if v["eligible"] and k != "no_change"]
    if guard_global:
        winner, why = "no_change", "insufficient evidence: " + "; ".join(guard_global)
    elif not eligible:
        winner, why = "no_change", "no candidate demonstrated an improvement that passes every guardrail"
    else:
        best = max(eligible, key=lambda k: (results[k]["ap_delta_vs_no_change"]["ci_low"], -SIMPLICITY[k]))  # type: ignore[arg-type]
        winner, why = best, "highest validated AP improvement lower bound among eligible candidates"
    return {"winner": winner, "rationale": why, "verdicts": verdicts}


def freeze_hash(selection: dict[str, Any], lineage: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps({"s": selection, "l": lineage}, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
