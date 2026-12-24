"""As-of monitoring computation.

Visibility rule (enforced here, not by callers): at as-of time ``t`` a prediction is
visible iff ``observed_at <= t`` and an outcome is visible iff ``arrived_at <= t``.
Nothing else (generator truth, the clean twin, future rows) is accepted as input.

Windows are tumbling event-time windows ``[k*W, (k+1)*W)`` anchored at
``window_origin``. Detection uses a trailing window ``(t-W, t]`` re-evaluated at
each checkpoint. Definitions: docs/detection.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from sentinel_core.drift.integrity import integrity_findings
from sentinel_core.drift.stats import (
    benjamini_hochberg,
    categorical_drift,
    numeric_drift,
    quantile_ratio_signature,
)
from sentinel_core.metrics.classification import (
    apply_maturity_policy,
    observed_cohort_metrics,
    ratio_metric,
    threshold_metrics,
)
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.schema import FeatureContract


@dataclass
class Reference:
    """Frozen reference snapshot (validation period of the serving model)."""

    features: pd.DataFrame
    scores: np.ndarray
    labels: np.ndarray
    threshold: float
    metrics: dict[str, Any]

    def segment_features(self, field: str, value: str) -> pd.DataFrame:
        return self.features[self.features[field] == value]


def visible(preds: pd.DataFrame, labels: pd.DataFrame, as_of: datetime) -> pd.DataFrame:
    """Join predictions and outcomes visible at ``as_of``. ``label`` is NaN when not yet arrived.

    Only primary outcomes count: audit outcomes (``source == "audit"``) are a separate measurement and never
    act as corrections; see ``audit_agreement``."""
    p = preds[preds["observed_at"] <= as_of]
    lab = labels[labels["arrived_at"] <= as_of]
    if "source" in lab.columns:
        lab = lab[lab["source"] != "audit"]
    if len(lab):
        # corrected labels: the latest arrival at or before as_of wins
        lab = lab.sort_values("arrived_at").drop_duplicates("prediction_id", keep="last")
    joined = p.merge(lab[["prediction_id", "label", "arrived_at"]], on="prediction_id", how="left")
    joined["label"] = joined["label"].astype(float)
    return joined


# Policies stored before the audit rule existed keep their behaviour even when audit outcomes arrive.
PRE_AUDIT_POLICIES = frozenset({"monitor-v1", "monitor-v2"})


def audit_agreement(
    preds: pd.DataFrame, labels: pd.DataFrame, as_of: datetime, cfg: MonitoringConfig, seg_field: str
) -> dict[str, Any] | None:
    """Disagreement between audit outcomes and primary outcomes, both visible at ``as_of``, for predictions
    whose event time lies in the last ``audit_window_seconds``. ``None`` when no audit outcome is visible.
    For each prediction the latest visible label of each source is used."""
    if "source" not in labels.columns or cfg.version in PRE_AUDIT_POLICIES:
        return None
    vis = labels[labels["arrived_at"] <= as_of]
    is_audit = vis["source"] == "audit"
    if not is_audit.any():
        return None
    aud = vis[is_audit].sort_values("arrived_at").drop_duplicates("prediction_id", keep="last")
    prim = vis[~is_audit].sort_values("arrived_at").drop_duplicates("prediction_id", keep="last")
    lo = as_of - timedelta(seconds=cfg.audit_window_seconds)
    p = preds[(preds["observed_at"] <= as_of) & (preds["event_time"] > lo) & (preds["event_time"] <= as_of)]
    cols = ["prediction_id"] + ([seg_field] if seg_field in p.columns else [])
    j = (
        p[cols]
        .merge(aud[["prediction_id", "label"]].rename(columns={"label": "audit_label"}), on="prediction_id")
        .merge(prim[["prediction_id", "label"]], on="prediction_id")
    )
    dis = j["audit_label"].astype(int).to_numpy() != j["label"].astype(int).to_numpy()
    segments: dict[str, dict[str, int]] = {}
    if seg_field in j.columns:
        for seg, sub in j.assign(_dis=dis).groupby(seg_field, sort=True):
            segments[str(seg)] = {"k": int(sub["_dis"].sum()), "n": len(sub)}
    return {
        "start": lo.isoformat(),
        "end": as_of.isoformat(),
        "overall": {"k": int(dis.sum()), "n": len(j)},
        "segments": segments,
        "tolerance": cfg.audit_max_disagreement,
        "min_n": cfg.audit_min_n,
        "z": cfg.perf_alert_z,
    }


def window_bounds(t: datetime, origin: datetime, w: int) -> tuple[datetime, datetime]:
    k = int((t - origin).total_seconds() // w)
    start = origin + timedelta(seconds=k * w)
    return start, start + timedelta(seconds=w)


def class_scores(label: np.ndarray, score: np.ndarray) -> dict[str, Any]:
    """Mean and SD of the model score among labelled positives. Under a pure base-rate change
    (P(X|Y) fixed) this does not move; label corruption pulls it towards the negatives."""
    lab = np.asarray(label, dtype=float)
    sc = np.asarray(score, dtype=float)
    pos = sc[lab == 1]
    return {
        "mean_score_pos": float(pos.mean()) if len(pos) else None,
        "sd_score_pos": float(pos.std(ddof=1)) if len(pos) > 1 else None,
    }


def segment_metrics(df: pd.DataFrame, field: str, cfg: MonitoringConfig) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for seg, sub in df.groupby(field, sort=True):
        raw = observed_cohort_metrics(
            sub["label"].to_numpy(), sub["decision"].to_numpy(), sub["score"].to_numpy()
        )
        masked = apply_maturity_policy(raw, cfg.min_label_coverage, cfg.min_segment_positives)
        out[str(seg)] = {
            "n": len(sub),
            "coverage": masked["coverage"],
            "positives": masked["positives"],
            "precision": masked["precision"],
            "recall": masked["recall"],
            "fpr": masked["fpr"],
            "predicted_positive_rate": masked["predicted_positive_rate"],
            "mean_score": float(sub["score"].mean()) if len(sub) else None,
            **class_scores(sub["label"].to_numpy(), sub["score"].to_numpy()),
            "maturity": masked["maturity"],
        }
    return out


def window_metrics(win: pd.DataFrame, cfg: MonitoringConfig, segment_field: str) -> dict[str, Any]:
    raw = observed_cohort_metrics(
        win["label"].to_numpy(), win["decision"].to_numpy(), win["score"].to_numpy()
    )
    masked = apply_maturity_policy(raw, cfg.min_label_coverage, cfg.min_positives)
    masked["mean_score"] = float(win["score"].mean()) if len(win) else None
    masked.update(class_scores(win["label"].to_numpy(), win["score"].to_numpy()))
    masked["segments"] = segment_metrics(win, segment_field, cfg) if len(win) else {}
    masked["model_versions"] = sorted(map(str, win["model_version"].unique())) if len(win) else []
    masked["pipeline_versions"] = sorted(map(str, win["pipeline_version"].unique())) if len(win) else []
    if len(win) < cfg.min_window_n:
        masked["window_reason"] = "insufficient_traffic" if len(win) else "empty_window"
    return masked


def feature_drift(
    cur: pd.DataFrame,
    ref: Reference,
    contract: FeatureContract,
    cfg: MonitoringConfig,
    by_segment: bool = True,
) -> dict[str, Any]:
    feats: dict[str, Any] = {}
    seg_field = contract.segment_field
    for f in contract.fields:
        if f.name == seg_field or f.name not in cur.columns:
            continue
        if f.type in ("number", "integer"):
            d = numeric_drift(ref.features[f.name], cur[f.name])
            d["effect"] = d["wasserstein_norm"]
            d["pvalue"] = d["ks_pvalue"]
            d["effect_cutoff"] = cfg.drift_effect_numeric
        else:
            d = categorical_drift(ref.features[f.name], cur[f.name])
            d["effect"] = d["jsd"]
            d["pvalue"] = d["chi2_pvalue"]
            d["effect_cutoff"] = cfg.drift_effect_categorical
        d["model_input"] = f.model_input
        d["unit"] = f.unit
        if by_segment and f.type in ("number", "integer") and seg_field in cur.columns:
            segs = {}
            for seg, sub in cur.groupby(seg_field, sort=True):
                rs = ref.segment_features(seg_field, str(seg))[f.name]
                sd = numeric_drift(rs, sub[f.name])
                segs[str(seg)] = {
                    k: sd.get(k)
                    for k in (
                        "n_ref",
                        "n_cur",
                        "wasserstein_norm",
                        "ks",
                        "ks_pvalue",
                        "missing_cur",
                        "median_ref",
                        "median_cur",
                        "reason",
                    )
                }
            d["segments"] = segs
        feats[f.name] = d
    names = list(feats)
    qs = benjamini_hochberg([feats[n]["pvalue"] for n in names])
    for n, q in zip(names, qs, strict=True):
        feats[n]["qvalue"] = q
        eff = feats[n]["effect"]
        feats[n]["flagged"] = bool(
            q is not None and eff is not None and q <= cfg.drift_q_alpha and eff >= feats[n]["effect_cutoff"]
        )
    return feats


def score_drift(cur: pd.DataFrame, ref: Reference) -> dict[str, Any]:
    return numeric_drift(ref.scores, cur["score"])


def adwin_alarms(labelled: pd.DataFrame, delta: float, min_labels: int) -> list[dict[str, Any]]:
    """ADWIN on the stream of per-prediction Brier contributions (score - label)^2 in [0, 1]
    of labelled predictions, ordered by label arrival time, ties broken by event time.
    The 0/1 error at the frozen threshold was rejected as the stream: it is dominated by
    false positives and is insensitive to lost recall (docs/detection.md).

    Re-run from the start at each call so the result depends only on visible data.
    """
    from river import drift

    if len(labelled) < min_labels:
        return []
    s = labelled.sort_values(["arrived_at", "event_time"])
    err = (s["score"].to_numpy(float) - s["label"].to_numpy(float)) ** 2
    det = drift.ADWIN(delta=delta)
    alarms = []
    arrived = s["arrived_at"].to_numpy()
    ev = s["event_time"].to_numpy()
    for i, e in enumerate(err):
        det.update(float(e))
        if det.drift_detected and i >= min_labels:
            lo = max(0, i - 500)
            alarms.append(
                {
                    "index": i,
                    "arrived_at": pd.Timestamp(arrived[i]).isoformat(),
                    "event_time": pd.Timestamp(ev[i]).isoformat(),
                    "brier_before": float(err[lo : max(lo + 1, i - 250)].mean()),
                    "brier_recent": float(err[max(0, i - 250) : i + 1].mean()),
                    "n_labels": i + 1,
                }
            )
    return alarms


def reference_prevalence(ref: Reference, seg_field: str | None) -> dict[str, dict[str, Any]]:
    """Positive counts and mean score in the reference, overall (``*``) and per segment:
    {scope: {k, n, mean_score}}."""
    y = np.asarray(ref.labels, dtype=int)
    sc = np.asarray(ref.scores, dtype=float)
    ok = len(sc) == len(y)
    out: dict[str, dict[str, Any]] = {
        "*": {
            "k": int(y.sum()),
            "n": len(y),
            "mean_score": float(sc.mean()) if ok and len(y) else None,
            **(class_scores(y, sc) if ok else {}),
        }
    }
    if seg_field and seg_field in ref.features.columns and len(ref.features) == len(y):
        segs = ref.features[seg_field].astype(str).to_numpy()
        for seg in np.unique(segs):
            m = segs == seg
            out[str(seg)] = {
                "k": int(y[m].sum()),
                "n": int(m.sum()),
                "mean_score": float(sc[m].mean()) if ok else None,
                **(class_scores(y[m], sc[m]) if ok else {}),
            }
    return out


def compute_checkpoint(
    preds: pd.DataFrame,
    labels: pd.DataFrame,
    as_of: datetime,
    ref: Reference,
    contract: FeatureContract,
    cfg: MonitoringConfig,
    window_origin: datetime,
    windows_to_compute: list[datetime] | None = None,
) -> dict[str, Any]:
    """One monitoring checkpoint at ``as_of``.

    Returns trailing-window detection inputs plus tumbling-window metrics for the
    requested window starts (default: every window with visible data).
    """
    data = visible(preds, labels, as_of)
    seg_field = contract.segment_field
    w = timedelta(seconds=cfg.window_seconds)
    trailing = data[(data["event_time"] > as_of - w) & (data["event_time"] <= as_of)]

    # tumbling windows
    if windows_to_compute is None:
        if len(data):
            ks = (
                ((data["event_time"] - window_origin).dt.total_seconds() // cfg.window_seconds)
                .astype(int)
                .unique()
            )
            windows_to_compute = [
                window_origin + timedelta(seconds=int(k) * cfg.window_seconds) for k in sorted(ks)
            ]
        else:
            windows_to_compute = []
    windows = []
    for start in windows_to_compute:
        end = start + w
        win = data[(data["event_time"] >= start) & (data["event_time"] < end)]
        m = window_metrics(win, cfg, seg_field)
        m["start"] = start.isoformat()
        m["end"] = end.isoformat()
        m["partial"] = bool(as_of < end)
        if len(win):
            m["drift"] = feature_drift(win, ref, contract, cfg, by_segment=False)
            m["score_drift"] = score_drift(win, ref)
        else:
            m["drift"], m["score_drift"] = {}, None
        m["integrity"] = integrity_findings(win, ref.features, contract, seg_field)
        windows.append(m)

    # trailing detection inputs
    trail: dict[str, Any] = {"start": (as_of - w).isoformat(), "end": as_of.isoformat(), "n": len(trailing)}
    if len(trailing) >= cfg.min_window_n:
        trail["drift"] = feature_drift(trailing, ref, contract, cfg)
        trail["score_drift"] = score_drift(trailing, ref)
        trail["integrity"] = integrity_findings(trailing, ref.features, contract, seg_field)
        trail["scale_signatures"] = {}
        for f in contract.numeric_fields():
            if f not in trailing.columns:
                continue
            for seg, sub in trailing.groupby(seg_field):
                sig = quantile_ratio_signature(ref.segment_features(seg_field, str(seg))[f], sub[f])
                if sig and abs(sig["median_log10_ratio"]) >= 0.5:
                    trail["scale_signatures"][f"{f}|{seg}"] = sig
    else:
        trail["reason"] = "insufficient_traffic" if len(trailing) else "empty_window"
        trail["drift"], trail["score_drift"], trail["integrity"], trail["scale_signatures"] = {}, None, [], {}

    labelled = data[data["label"].notna()]
    trail["outcomes"] = {
        "n_visible_predictions": len(data),
        "n_labelled": len(labelled),
        "coverage_trailing": ratio_metric(
            int(trailing["label"].notna().sum()), len(trailing), "no_predictions"
        ),
        "coverage_all": ratio_metric(len(labelled), len(data), "no_predictions"),
        "latest_label_arrival": labelled["arrived_at"].max().isoformat() if len(labelled) else None,
        "coverage_trailing_segments": {
            str(seg): {"k": int(sub["label"].notna().sum()), "n": len(sub)}
            for seg, sub in (
                trailing.groupby(seg_field) if seg_field in trailing.columns and len(trailing) else []
            )
        },
    }
    trail["reference_prevalence"] = reference_prevalence(ref, seg_field)
    trail["adwin"] = adwin_alarms(labelled, cfg.adwin_delta, cfg.adwin_min_labels)
    audit = audit_agreement(preds, labels, as_of, cfg, seg_field)
    if audit is not None:  # absent, not null, without audit outcomes: monitor-v2 checkpoints stay unchanged
        trail["audit"] = audit
    return {"as_of": as_of.isoformat(), "trailing": trail, "windows": windows, "config_version": cfg.version}


def reference_from_validation(
    val: pd.DataFrame, scores: np.ndarray, threshold: float, label_col: str = "label"
) -> Reference:
    from sentinel_core.metrics.classification import ranking_metrics

    y = val[label_col].to_numpy(int)
    tm = threshold_metrics(y, (np.asarray(scores) >= threshold).astype(int))
    metrics = {k: v for k, v in tm.items() if k != "confusion"}
    metrics["average_precision"] = ranking_metrics(y, np.asarray(scores, float))["average_precision"]
    return Reference(
        features=val.reset_index(drop=True),
        scores=np.asarray(scores, float),
        labels=y,
        threshold=threshold,
        metrics=metrics,
    )
