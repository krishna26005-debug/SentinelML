"""Alert policy: a pure, deterministic function of the checkpoint history.

Because alerts are recomputed from stored checkpoints, a restarted worker produces
the same alert keys and inserts are idempotent. Rules (docs/detection.md):

* contract  — source-contract / range / unseen-category / missing-field findings in the
  trailing window with count >= contract_min_count and rate >= contract_min_rate. Immediate.
* input_drift — feature flagged (BH q <= alpha AND effect >= cutoff) for
  ``drift_persistence`` consecutive checkpoints. A p-value alone never alerts.
* score_drift — model score distribution effect >= numeric cutoff with KS p < alpha.
* performance — in the most recent *mature* tumbling window, a Wilson interval (z = perf_alert_z) lies
  entirely beyond reference ± perf_margin (precision/recall below, FPR above), overall
  or for a segment with enough support.
* error_rate_change — ADWIN alarm on labelled errors.
* label_shift — in the latest window with enough outcome coverage, the positive rate among labelled
  rows (overall or per segment) has a Wilson interval disjoint from the reference's, and the point
  estimates differ by at least ``prevalence_ratio``. Uses coverage only, not the positive-count
  maturity rule, so a falling base rate is not hidden by "insufficient positives".
* label_delay — trailing outcome coverage (overall or per segment) has a Wilson upper bound below
  ``(1 - label_delay_drop)`` x its own baseline: the median over earlier checkpoints, lagged so the
  baseline does not contain the change. An observability alert, not a model alert.
* label_disagreement (monitor-v3) — among predictions with both an audit outcome and a primary outcome
  (overall or per segment, at least ``audit_min_n``), the Wilson lower bound (z = perf_alert_z) of the
  disagreement rate exceeds ``audit_max_disagreement``. Immediate. Fires only when audit outcomes exist.

Cooldown: after a key stops firing it must stay quiet for ``cooldown_checkpoints``
before it can open a new episode (suffix ``#n``).
"""

from __future__ import annotations

from typing import Any

from sentinel_core.metrics.classification import wilson_interval
from sentinel_core.monitoring.config import MonitoringConfig

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def _coverage(cp: dict[str, Any]) -> dict[str, Any]:
    o = cp["trailing"].get("outcomes", {})
    return {
        "trailing": (o.get("coverage_trailing") or {}).get("value"),
        "trailing_n": (o.get("coverage_trailing") or {}).get("n"),
        "all": (o.get("coverage_all") or {}).get("value"),
        "n_labelled": o.get("n_labelled"),
    }


def _conditions(
    cp: dict[str, Any],
    windows: list[dict[str, Any]],
    ref_metrics: dict[str, Any],
    cfg: MonitoringConfig,
    model_inputs: set[str],
    coverage_baseline: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return {key: alert-candidate} for conditions true at this checkpoint."""
    out: dict[str, dict[str, Any]] = {}
    tr = cp["trailing"]
    as_of = cp["as_of"]
    for f in tr.get("integrity", []):
        if f["count"] >= cfg.contract_min_count and f["rate"] >= cfg.contract_min_rate:
            seg = f.get("segment")
            key = f"contract:{f['check']}:{f['feature']}:{seg or '*'}"
            sev = "high" if f["feature"] in model_inputs or f["check"] == "source_contract" else "medium"
            out[key] = {
                "type": "contract",
                "severity": sev,
                "feature": f["feature"],
                "segment": seg,
                "title": f"Contract violation: {f['check'].replace('_', ' ')} on {f['feature']}"
                + (f" ({seg})" if seg else ""),
                "evidence": {
                    "calculation": f"integrity.{f['check']}",
                    "window": [tr["start"], tr["end"]],
                    "count": f["count"],
                    "n": f["n"],
                    "rate": f["rate"],
                    **{
                        k: f[k]
                        for k in ("expected", "observed", "values", "bounds", "affected_segments")
                        if k in f
                    },
                },
            }
    for name, d in (tr.get("drift") or {}).items():
        if d.get("flagged"):
            top_seg = None
            segs = d.get("segments") or {}
            ranked = sorted(
                ((s, v.get("wasserstein_norm") or 0.0) for s, v in segs.items()), key=lambda x: -x[1]
            )
            if ranked and ranked[0][1] > 0:
                top_seg = ranked[0][0]
            used = name in model_inputs
            out[f"input_drift:{name}"] = {
                "type": "input_drift",
                "severity": "medium" if used else "low",
                "feature": name,
                "segment": top_seg,
                "title": f"Input shift in {name}" + ("" if used else " (not a model input)"),
                "evidence": {
                    "calculation": "wasserstein_norm+ks/bh" if d["type"] == "numeric" else "jsd+chi2/bh",
                    "window": [tr["start"], tr["end"]],
                    "effect": d["effect"],
                    "qvalue": d["qvalue"],
                    "n_ref": d["n_ref"],
                    "n_cur": d["n_cur"],
                    "effect_cutoff": d["effect_cutoff"],
                    "model_input": used,
                    "top_segment": top_seg,
                },
                "_persist": True,
            }
    sd = tr.get("score_drift")
    if (
        sd
        and sd.get("wasserstein_norm") is not None
        and sd.get("ks_pvalue") is not None
        and sd["wasserstein_norm"] >= cfg.drift_effect_numeric
        and sd["ks_pvalue"] <= cfg.drift_q_alpha
    ):
        out["score_drift"] = {
            "type": "score_drift",
            "severity": "medium",
            "feature": "__score__",
            "segment": None,
            "title": "Model score distribution shifted",
            "evidence": {
                "calculation": "wasserstein_norm+ks",
                "window": [tr["start"], tr["end"]],
                "effect": sd["wasserstein_norm"],
                "pvalue": sd["ks_pvalue"],
                "n_ref": sd["n_ref"],
                "n_cur": sd["n_cur"],
            },
            "_persist": True,
        }
    # performance: most recent mature window
    mature = [w for w in windows if (w.get("maturity") or {}).get("mature")]
    if mature:
        w = mature[-1]
        for seg, scope in [(None, w)] + [(s, v) for s, v in (w.get("segments") or {}).items()]:
            for metric, direction in (("precision", -1), ("recall", -1), ("fpr", +1)):
                m = scope.get(metric) or {}
                ref = (ref_metrics.get(metric) or {}).get("value")
                if m.get("value") is None or ref is None or not m.get("n"):
                    continue
                lo, hi = wilson_interval(int(m["k"]), int(m["n"]), cfg.perf_alert_z)
                assert lo is not None and hi is not None
                bad = (hi < ref - cfg.perf_margin) if direction < 0 else (lo > ref + cfg.perf_margin)
                if bad:
                    key = f"performance:{metric}:{seg or '*'}"
                    out[key] = {
                        "type": "performance",
                        "severity": "high",
                        "feature": None,
                        "segment": seg,
                        "title": f"{metric.upper() if metric == 'fpr' else metric.capitalize()} "
                        f"{'rose' if direction > 0 else 'fell'}" + (f" for {seg}" if seg else ""),
                        "evidence": {
                            "calculation": f"wilson95.{metric}",
                            "window": [w["start"], w["end"]],
                            "value": m["value"],
                            "ci_low": lo,
                            "ci_high": hi,
                            "ci_z": cfg.perf_alert_z,
                            "k": m.get("k"),
                            "n": m.get("n"),
                            "reference": ref,
                            "margin": cfg.perf_margin,
                            "coverage": (scope.get("coverage") or {}).get("value"),
                            "model_versions": w.get("model_versions"),
                            "pipeline_versions": w.get("pipeline_versions"),
                        },
                    }
    out.update(_label_shift(cp, windows, cfg))
    out.update(_label_delay(cp, coverage_baseline or {}, cfg))
    out.update(_label_disagreement(cp, cfg))
    for i, a in enumerate(tr.get("adwin") or []):
        out[f"error_rate_change:{a['event_time']}"] = {
            "type": "error_rate_change",
            "severity": "medium",
            "feature": None,
            "segment": None,
            "title": "Labelled squared error changed (ADWIN)",
            "evidence": {
                "calculation": f"adwin(delta={cfg.adwin_delta})",
                "label_arrival": a["arrived_at"],
                "event_time": a["event_time"],
                "brier_before": a["brier_before"],
                "brier_recent": a["brier_recent"],
                "n": a["n_labels"],
                "ordinal": i,
            },
        }
    for v in out.values():
        v["as_of"] = as_of
    return out


def _label_shift(cp: dict[str, Any], windows: list[dict[str, Any]], cfg: MonitoringConfig) -> dict[str, Any]:
    ref = cp["trailing"].get("reference_prevalence")
    if not ref:
        return {}
    covered = [
        w
        for w in windows
        if ((w.get("coverage") or {}).get("value") or 0) >= cfg.min_label_coverage
        and (w.get("n_labelled") or 0) >= cfg.prevalence_min_labelled
    ]
    if not covered:
        return {}
    w = covered[-1]
    scopes: list[tuple[str | None, int, int, dict[str, Any]]] = [
        (None, int(w.get("positives") or 0), int(w["n_labelled"]), w)
    ]
    for seg, v in (w.get("segments") or {}).items():
        c = v.get("coverage") or {}
        if (c.get("value") or 0) >= cfg.min_label_coverage:
            scopes.append((str(seg), int(v.get("positives") or 0), int(c.get("k") or 0), v))
    out: dict[str, Any] = {}
    for seg, k, n, scope in scopes:
        r = ref.get(seg or "*")
        if n < cfg.prevalence_min_labelled or not r or not r.get("n"):
            continue
        p, p_ref = k / n, r["k"] / r["n"]
        lo, hi = wilson_interval(k, n, cfg.perf_alert_z)
        rlo, rhi = wilson_interval(int(r["k"]), int(r["n"]), cfg.perf_alert_z)
        assert lo is not None and hi is not None and rlo is not None and rhi is not None
        rose = lo > rhi and p >= p_ref * cfg.prevalence_ratio
        fell = hi < rlo and p <= p_ref / cfg.prevalence_ratio
        if not (rose or fell):
            continue
        out[f"label_shift:{seg or '*'}"] = {
            "type": "label_shift",
            "severity": "medium",
            "feature": None,
            "segment": seg,
            "title": f"Positive rate {'rose' if rose else 'fell'}" + (f" for {seg}" if seg else ""),
            "evidence": {
                "calculation": "wilson.prevalence vs reference (disjoint intervals)",
                "window": [w["start"], w["end"]],
                "value": p,
                "ci_low": lo,
                "ci_high": hi,
                "ci_z": cfg.perf_alert_z,
                "k": k,
                "n": n,
                "reference": p_ref,
                "reference_ci": [rlo, rhi],
                "reference_k": r["k"],
                "reference_n": r["n"],
                # under a genuine base-rate change (P(X|Y) fixed) the score of labelled positives keeps its
                # reference distribution; label corruption or a concept change moves it
                "mean_score_pos": scope.get("mean_score_pos"),
                "reference_mean_score_pos": r.get("mean_score_pos"),
                "reference_sd_score_pos": r.get("sd_score_pos"),
            },
            "_persist": True,
        }
    return out


def _label_disagreement(cp: dict[str, Any], cfg: MonitoringConfig) -> dict[str, Any]:
    a = cp["trailing"].get("audit")
    if not a:
        return {}
    scopes = [(None, a["overall"])] + [(str(s), v) for s, v in sorted(a["segments"].items())]
    out: dict[str, Any] = {}
    for seg, v in scopes:
        k, n = int(v["k"]), int(v["n"])
        if n < cfg.audit_min_n:
            continue
        lo, hi = wilson_interval(k, n, cfg.perf_alert_z)
        if lo is None or lo <= cfg.audit_max_disagreement:
            continue
        out[f"label_disagreement:{seg or '*'}"] = {
            "type": "label_disagreement",
            "severity": "high",
            "feature": None,
            "segment": seg,
            "title": "Audited outcomes disagree with recorded labels" + (f" for {seg}" if seg else ""),
            "evidence": {
                "calculation": "wilson.audit_disagreement vs tolerance",
                "window": [a["start"], a["end"]],
                "value": k / n,
                "ci_low": lo,
                "ci_high": hi,
                "ci_z": cfg.perf_alert_z,
                "k": k,
                "n": n,
                "reference": cfg.audit_max_disagreement,
            },
        }
    return out


def _coverage_scopes(cp: dict[str, Any]) -> dict[str, tuple[int, int]]:
    o = cp["trailing"].get("outcomes") or {}
    segs = o.get("coverage_trailing_segments")
    if segs is None:  # checkpoint computed before monitor-v2
        return {}
    c = o.get("coverage_trailing") or {}
    out = {"*": (int(c.get("k") or 0), int(c.get("n") or 0))}
    out.update({str(s): (int(v["k"]), int(v["n"])) for s, v in segs.items()})
    return out


def _label_delay(cp: dict[str, Any], baseline: dict[str, float], cfg: MonitoringConfig) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for scope, (k, n) in _coverage_scopes(cp).items():
        base = baseline.get(scope)
        if base is None or base < cfg.label_delay_min_baseline or n < cfg.label_delay_min_n:
            continue
        lo, hi = wilson_interval(k, n, cfg.perf_alert_z)
        assert hi is not None
        if hi >= base * (1 - cfg.label_delay_drop):
            continue
        seg = None if scope == "*" else scope
        out[f"label_delay:{scope}"] = {
            "type": "label_delay",
            "severity": "medium",
            "feature": None,
            "segment": seg,
            "title": "Outcomes arriving late" + (f" for {seg}" if seg else ""),
            "evidence": {
                "calculation": "wilson.coverage_trailing vs lagged median",
                "window": [cp["trailing"]["start"], cp["trailing"]["end"]],
                "value": k / n,
                "ci_low": lo,
                "ci_high": hi,
                "ci_z": cfg.perf_alert_z,
                "k": k,
                "n": n,
                "baseline": base,
                "drop": cfg.label_delay_drop,
            },
            "_persist": True,
        }
    return out


def _baselines(hist: dict[str, list[float]], cfg: MonitoringConfig) -> dict[str, float]:
    out = {}
    lag, size = cfg.label_delay_lag_checkpoints, cfg.label_delay_baseline_checkpoints
    for scope, vals in hist.items():
        past = vals[: len(vals) - lag] if lag else vals
        past = past[-size:]
        if len(past) >= cfg.label_delay_min_baseline_points:
            out[scope] = float(sorted(past)[len(past) // 2])
    return out


def evaluate_alerts(
    history: list[dict[str, Any]],
    ref_metrics: dict[str, Any],
    cfg: MonitoringConfig,
    model_inputs: set[str],
) -> list[dict[str, Any]]:
    """``history`` items: {"checkpoint": <compute_checkpoint output>, "windows": [latest window revisions]}."""
    alerts: list[dict[str, Any]] = []
    streak: dict[str, int] = {}
    active: dict[str, bool] = {}
    quiet: dict[str, int] = {}
    episodes: dict[str, int] = {}
    seen_adwin: set[str] = set()
    current: dict[str, dict[str, Any]] = {}
    cov_hist: dict[str, list[float]] = {}
    for item in history:
        cp = item["checkpoint"]
        cond = _conditions(cp, item["windows"], ref_metrics, cfg, model_inputs, _baselines(cov_hist, cfg))
        for scope, (k, n) in _coverage_scopes(cp).items():
            if n >= cfg.label_delay_min_n:
                cov_hist.setdefault(scope, []).append(k / n)
        for key in set(streak) | set(cond):
            if key in cond:
                streak[key] = streak.get(key, 0) + 1
                quiet[key] = 0
            else:
                streak[key] = 0
                quiet[key] = quiet.get(key, 0) + 1
                if active.get(key) and quiet[key] >= cfg.cooldown_checkpoints:
                    active[key] = False
                    current.pop(key, None)
        for key, c in cond.items():
            need = cfg.drift_persistence if c.get("_persist") else 1
            if key.startswith("error_rate_change:"):
                if key in seen_adwin:
                    continue
                seen_adwin.add(key)
            if not active.get(key) and streak[key] >= need:
                active[key] = True
                episodes[key] = episodes.get(key, 0) + 1
                a = {k: v for k, v in c.items() if not k.startswith("_")}
                a["key"] = key if episodes[key] == 1 else f"{key}#{episodes[key]}"
                a["first_seen"] = cp["as_of"]
                a["coverage_at_alert"] = _coverage(cp)
                a["persistence"] = need
                a["last_active"] = cp["as_of"]
                alerts.append(a)
                current[key] = a
            elif active.get(key) and key in current:
                current[key]["last_active"] = cp["as_of"]  # condition still holds in this episode
    return alerts


def group_incidents(
    alerts: list[dict[str, Any]], checkpoints: list[str], cfg: MonitoringConfig
) -> list[dict[str, Any]]:
    """Group alerts into incidents. An incident stays open while any member alert's condition
    still holds (``last_active``) and for ``incident_quiet_checkpoints`` afterwards; an alert
    first seen within that span joins the incident, otherwise it opens a new one."""
    order = {t: i for i, t in enumerate(checkpoints)}
    incidents: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for a in sorted(alerts, key=lambda a: (order.get(a["first_seen"], 0), -SEVERITY_ORDER[a["severity"]])):
        i = order.get(a["first_seen"], 0)
        last = order.get(a.get("last_active", a["first_seen"]), i)
        if cur is None or i - cur["_last"] > cfg.incident_quiet_checkpoints:
            cur = {"alerts": [], "first_seen": a["first_seen"], "_last": last}
            incidents.append(cur)
        cur["alerts"].append(a["key"])
        cur["_last"] = max(cur["_last"], last)
        cur["last_active"] = checkpoints[cur["_last"]] if cur["_last"] < len(checkpoints) else a["first_seen"]
    for n, inc in enumerate(incidents, start=1):
        inc.pop("_last")
        inc["ordinal"] = n
    return incidents
