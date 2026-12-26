import json
from datetime import UTC, timedelta

import numpy as np
import pandas as pd
import pytest
from sentinel_core.investigate.investigator import (
    Evidence,
    InvestigationContext,
    build_report,
    collect_evidence,
    propose_repair,
    rank_hypotheses,
)
from sentinel_core.model.train import train_model
from sentinel_core.monitoring.config import MonitoringConfig
from sentinel_core.monitoring.engine import compute_checkpoint, reference_from_validation, visible
from sentinel_core.monitoring.policy import evaluate_alerts
from sentinel_core.schema import transaction_contract
from sentinel_core.sim.faults import FaultSpec, inject
from sentinel_core.sim.generator import StreamConfig, detector_view, generate

CFG = StreamConfig(seed=5, n_train=3000, n_val=1500, n_replay=4000)
MC = MonitoringConfig()


@pytest.fixture(scope="module")
def world():
    d = generate(CFG)
    m = train_model(d.train, d.val)
    _, imp, truth = inject(d, FaultSpec(kind="unit_scale", onset_event=1501, duration_events=2000))
    v = detector_view(imp).copy()
    v["score"] = m.score(v)
    v["decision"] = (v["score"] >= m.threshold).astype(int)
    v["observed_at"] = v["event_time"]
    v["model_version"], v["pipeline_version"] = "m1", "p1"
    labels = pd.DataFrame(
        {"prediction_id": imp["prediction_id"], "label": imp["label"], "arrived_at": imp["label_time"]}
    )
    ref = reference_from_validation(d.val, m.score(d.val), m.threshold)
    return d, m, v, labels, ref, truth


def _cp(v, labels, ref, t):
    return compute_checkpoint(v, labels, t, ref, transaction_contract(), MC, CFG.start_time)


def test_visibility_excludes_future(world):
    _, _, v, labels, _, _ = world
    t = CFG.start_time + timedelta(hours=10)
    j = visible(v, labels, t)
    assert (j["observed_at"] <= t).all()
    assert j.loc[j["label"].notna(), "arrived_at"].le(t).all()


def test_future_labels_cannot_change_current_outputs(world):
    _, _, v, labels, ref, _ = world
    t = CFG.start_time + timedelta(seconds=36 * 2200)
    base = _cp(v, labels, ref, t)
    tampered = labels.copy()
    future = tampered["arrived_at"] > t
    tampered.loc[future, "label"] = 1 - tampered.loc[future, "label"]  # rewrite every future outcome
    again = _cp(v, tampered, ref, t)
    assert json.dumps(base, sort_keys=True, default=str) == json.dumps(again, sort_keys=True, default=str)


def test_simulator_annotations_cannot_change_detector_output(world):
    _, _, v, labels, ref, _ = world
    t = CFG.start_time + timedelta(seconds=36 * 2200)
    base = _cp(v, labels, ref, t)
    annotated = v.assign(_affected=np.random.default_rng(0).random(len(v)) < 0.5, true_cause="unit_mismatch")
    again = _cp(annotated, labels, ref, t)
    assert json.dumps(base, sort_keys=True, default=str) == json.dumps(again, sort_keys=True, default=str)


def test_corrected_label_latest_arrival_wins(world):
    _, _, v, labels, _, _ = world
    pid = labels["prediction_id"].iloc[0]
    t0 = labels["arrived_at"].iloc[0]
    corr = pd.concat(
        [
            labels,
            pd.DataFrame(
                {
                    "prediction_id": [pid],
                    "label": [1 - labels["label"].iloc[0]],
                    "arrived_at": [t0 + timedelta(hours=1)],
                }
            ),
        ]
    )
    before = visible(v, corr, t0 + timedelta(minutes=30))
    after = visible(v, corr, t0 + timedelta(hours=2))
    assert before.loc[before.prediction_id == pid, "label"].iloc[0] == labels["label"].iloc[0]
    assert after.loc[after.prediction_id == pid, "label"].iloc[0] == 1 - labels["label"].iloc[0]


def test_empty_window_reason(world):
    _, _, v, labels, ref, _ = world
    cp = _cp(v, labels, ref, CFG.start_time - timedelta(hours=1))
    assert cp["trailing"]["reason"] == "empty_window"
    assert cp["windows"] == []


def test_unit_alert_fires_with_coverage_and_no_early_perf_claim(world):
    _, m, v, labels, ref, _ = world
    hist, windows = [], {}
    t = CFG.start_time + timedelta(seconds=MC.checkpoint_seconds)
    while t <= CFG.start_time + timedelta(seconds=36 * 4200):
        cp = _cp(v, labels, ref, t)
        for w in cp["windows"]:
            windows[w["start"]] = w
        hist.append({"checkpoint": cp, "windows": [windows[k] for k in sorted(windows)]})
        t += timedelta(seconds=MC.checkpoint_seconds)
    alerts = evaluate_alerts(hist, ref.metrics, MC, set(m.features))
    first = alerts[0]
    assert first["type"] == "contract" and first["segment"] == "src_c"
    onset_t = CFG.start_time + timedelta(seconds=36 * 1500)
    assert pd.Timestamp(first["first_seen"]) >= onset_t
    assert first["coverage_at_alert"]["trailing"] < 0.7
    perf = [a for a in alerts if a["type"] == "performance"]
    assert perf, "a mature performance alert should follow once labels arrive"
    # no performance claim before the affected cohort's labels could have arrived
    lag = timedelta(seconds=36 * (CFG.label_lag_events - CFG.label_lag_jitter_events))
    assert all(pd.Timestamp(a["first_seen"]) >= onset_t + lag for a in perf)
    keys = [a["key"] for a in alerts]
    assert len(keys) == len(set(keys))
    # deterministic: same history -> same alerts
    assert evaluate_alerts(hist, ref.metrics, MC, set(m.features)) == alerts


def test_persistence_and_cooldown():
    def cp(i, flagged):
        drift = {
            "x": {
                "flagged": flagged,
                "type": "numeric",
                "effect": 0.5,
                "qvalue": 1e-6,
                "n_ref": 100,
                "n_cur": 100,
                "effect_cutoff": 0.25,
                "segments": {},
            }
        }
        return {
            "checkpoint": {
                "as_of": f"t{i:03d}",
                "trailing": {
                    "start": "a",
                    "end": "b",
                    "drift": drift,
                    "integrity": [],
                    "adwin": [],
                    "outcomes": {},
                },
            },
            "windows": [],
        }

    mc = MonitoringConfig(drift_persistence=2, cooldown_checkpoints=3)
    seq = [True, False, True, True, True, False, True, False, False, False, True, True]
    alerts = evaluate_alerts([cp(i, f) for i, f in enumerate(seq)], {}, mc, {"x"})
    assert [a["first_seen"] for a in alerts] == ["t003", "t011"]
    assert [a["key"] for a in alerts] == ["input_drift:x", "input_drift:x#2"]


def _ctx(trailing, alerts=(), inputs=("amount",)):
    return InvestigationContext(
        as_of="t",
        model_inputs=list(inputs),
        trailing=trailing,
        windows=[],
        alerts=list(alerts),
        reference_metrics={},
    )


def test_investigator_rejects_unknown_evidence():
    from sentinel_core.investigate.investigator import Hypothesis, validate_references

    ctx = _ctx({"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}})
    ev = collect_evidence(ctx)
    assert all(isinstance(e, Evidence) for e in ev)
    good = Hypothesis(
        id="h1",
        cause="x",
        title="t",
        score=1,
        status="weak",
        supporting=["ev:coverage"],
        contradicting=[],
        limitation="l",
        next_check="n",
    )
    validate_references([good], ev)
    bad = good.model_copy(update={"supporting": ["ev:invented"]})
    with pytest.raises(ValueError, match="unknown evidence"):
        validate_references([bad], ev)


def test_scale_without_unit_field_abstains_repair():
    sig = {"implied_factor": 100.0, "ratio_spread": 0.01, "n_cur": 300, "median_log10_ratio": 2.0}
    trailing = {
        "start": "a",
        "end": "b",
        "integrity": [],
        "drift": {},
        "outcomes": {},
        "scale_signatures": {"amount|src_c": sig},
    }
    ctx = _ctx(trailing)
    ev = collect_evidence(ctx)
    hyps = rank_hypotheses(ev, ctx)
    assert hyps[0].cause == "unit_mismatch"
    rep = propose_repair(hyps, ev)
    # without an independent unit-field contract finding, the hypothesis is only plausible → no automatic repair
    assert rep is None or rep.identifiable is False


def test_missing_values_are_named_even_when_the_present_values_look_stable():
    # 14% of merchant_risk went missing; the values that remain have the reference distribution
    drift = {
        "merchant_risk": {
            "effect": 0.05,
            "flagged": False,
            "type": "numeric",
            "model_input": True,
            "missing_cur": 0.144,
            "missing_ref": 0.0,
            "segments": {"src_a": {"wasserstein_norm": 0.09}, "src_b": {"wasserstein_norm": 0.02}},
        },
        "amount": {
            "effect": 0.09,
            "flagged": False,
            "type": "numeric",
            "missing_cur": 0.0,
            "missing_ref": 0.0,
        },
    }
    trailing = {"start": "a", "end": "b", "integrity": [], "drift": drift, "outcomes": {}}
    ctx = _ctx(trailing, inputs=("amount", "merchant_risk"))
    rep = build_report(ctx)
    assert not rep.abstained
    assert rep.top_cause == "missing_data"
    top = rep.hypotheses[0]
    assert top.feature == "merchant_risk"
    assert top.segment is None  # not the distribution's top segment, which says nothing about missingness
    assert rep.recommended_action == "fix_upstream"

    # the contract finding's per-segment test locates it
    trailing["integrity"] = [
        {
            "check": "missingness",
            "feature": "merchant_risk",
            "count": 144,
            "n": 1000,
            "rate": 0.144,
            "ref_rate": 0.0,
            "affected_segments": ["src_c"],
        }
    ]
    rep = build_report(_ctx(trailing, inputs=("amount", "merchant_risk")))
    assert rep.hypotheses[0].segment == "src_c"
    assert any("concentrated in src_c" in e.statement for e in rep.evidence)
    trailing["integrity"] = []

    # a small rise (≤ 5 points) is not enough
    drift["merchant_risk"]["missing_cur"] = 0.04
    assert all(h.cause != "missing_data" for h in build_report(ctx).hypotheses)


def test_harmless_shift_recommends_no_change():
    drift = {
        "ui_latency_ms": {
            "effect": 1.2,
            "flagged": True,
            "type": "numeric",
            "qvalue": 1e-9,
            "n_cur": 900,
            "n_ref": 1500,
            "model_input": False,
            "segments": {"src_c": {"wasserstein_norm": 3.0}, "src_a": {"wasserstein_norm": 0.01}},
        }
    }
    rep = build_report(_ctx({"start": "a", "end": "b", "integrity": [], "drift": drift, "outcomes": {}}))
    assert rep.top_cause == "harmless_input_shift"
    assert rep.recommended_action == "no_model_change"
    assert rep.hypotheses[0].segment == "src_c"


def test_report_inconclusive_without_evidence():
    rep = build_report(_ctx({"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}}))
    assert rep.abstained and rep.top_cause is None and rep.recommended_action == "monitor"


def test_evidence_time_reads_peak_input_side_evidence():
    from datetime import datetime

    from sentinel_core.investigate.investigator import evidence_time

    t = lambda h: datetime(2026, 1, 6, h, tzinfo=UTC)  # noqa: E731
    cps = [t(h) for h in range(0, 24)]
    as_of = t(23)
    # unit fault: contract 2..14, amount drift 5..12; the lagging performance alert holds 8..20.
    # Peak concurrency of input-side signals is 5..12; the latest peak checkpoint is 12.
    alerts = [("contract", t(2), t(14)), ("input_drift", t(5), t(12)), ("performance", t(8), t(20))]
    assert evidence_time(as_of, alerts, cps) == t(12)
    # live episode: both signals still holding at the cursor -> the cursor itself
    assert evidence_time(t(10), alerts, cps) == t(10)
    # no input-side signal (concept change): the latest condition sets the time
    concept = [("error_rate_change", t(4), t(12)), ("performance", t(8), t(20))]
    assert evidence_time(as_of, concept, cps) == t(20)
    # never after the cursor; no alerts -> cursor
    assert evidence_time(t(1), [("contract", t(2), t(9))], cps) <= t(1)
    assert evidence_time(as_of, [], cps) == as_of


def _label_cp(i, cov_k, seg_k, window=None):
    """Synthetic checkpoint: trailing coverage overall and for segment 'b'; optional window counts."""
    return {
        "checkpoint": {
            "as_of": f"t{i:03d}",
            "trailing": {
                "start": "a",
                "end": "b",
                "drift": {},
                "integrity": [],
                "adwin": [],
                "outcomes": {
                    "coverage_trailing": {"k": cov_k, "n": 1000},
                    "coverage_trailing_segments": {
                        "a": {"k": cov_k - seg_k, "n": 800},
                        "b": {"k": seg_k, "n": 200},
                    },
                },
                "reference_prevalence": {
                    "*": {"k": 100, "n": 1000},
                    "a": {"k": 80, "n": 800},
                    "b": {"k": 20, "n": 200},
                },
            },
        },
        "windows": [window] if window else [],
    }


def _window(pos_a, pos_b, lab_a=600, lab_b=150):
    seg = lambda k, n, tot: {"positives": k, "coverage": {"value": n / tot, "k": n, "n": tot}}  # noqa: E731
    return {
        "start": "w0",
        "end": "w1",
        "positives": pos_a + pos_b,
        "n_labelled": lab_a + lab_b,
        "coverage": {"value": (lab_a + lab_b) / 1000, "k": lab_a + lab_b, "n": 1000},
        "segments": {"a": seg(pos_a, lab_a, 800), "b": seg(pos_b, lab_b, 200)},
    }


def test_label_delay_fires_on_a_coverage_drop_against_its_own_baseline():
    mc = MonitoringConfig()
    steady = [_label_cp(i, 500, 100) for i in range(20)]
    late = [_label_cp(20 + i, 400, 0) for i in range(4)]  # segment b's outcomes stop arriving
    alerts = evaluate_alerts(steady + late, {}, mc, set())
    assert [a["key"] for a in alerts] == ["label_delay:b"]
    assert alerts[0]["first_seen"] == "t021"  # persistence 2
    assert alerts[0]["evidence"]["baseline"] == pytest.approx(0.5)
    # steady coverage, and a stream that has always been slow, never alert
    assert evaluate_alerts(steady, {}, mc, set()) == []
    assert evaluate_alerts([_label_cp(i, 400, 0) for i in range(30)], {}, mc, set()) == []
    # checkpoints stored before monitor-v2 carry no per-segment coverage: the rule is skipped
    old = [_label_cp(i, 500, 100) for i in range(20)] + [_label_cp(20 + i, 100, 0) for i in range(4)]
    for h in old:
        del h["checkpoint"]["trailing"]["outcomes"]["coverage_trailing_segments"]
    assert evaluate_alerts(old, {}, mc, set()) == []


def test_label_shift_needs_disjoint_intervals_and_a_material_ratio():
    mc = MonitoringConfig()
    same = [_label_cp(i, 500, 100, _window(60, 15)) for i in range(3)]
    assert evaluate_alerts(same, {}, mc, set()) == []
    rose = [_label_cp(i, 500, 100, _window(60, 60)) for i in range(3)]  # b: 0.40 vs 0.10
    alerts = evaluate_alerts(rose, {}, mc, set())
    assert [a["key"] for a in alerts] == ["label_shift:b"] and alerts[0]["first_seen"] == "t001"
    assert alerts[0]["title"] == "Positive rate rose for b"
    # a falling base rate is caught although the segment has too few positives to be "mature"
    fell = [_label_cp(i, 500, 100, _window(10, 15, lab_a=600)) for i in range(3)]  # a: 0.017 vs 0.10
    assert [a["key"] for a in evaluate_alerts(fell, {}, mc, set())] == ["label_shift:*", "label_shift:a"]
    # small labelled support never alerts
    tiny = [_label_cp(i, 500, 100, _window(60, 30, lab_b=50)) for i in range(3)]
    assert all(a["segment"] != "b" for a in evaluate_alerts(tiny, {}, mc, set()))


def test_investigator_names_label_delay_and_recommends_waiting():
    mc = MonitoringConfig()
    hist = [_label_cp(i, 500, 100) for i in range(20)] + [_label_cp(20 + i, 400, 0) for i in range(4)]
    alerts = evaluate_alerts(hist, {}, mc, set())
    tr = {
        **hist[-1]["checkpoint"]["trailing"],
        "outcomes": {"coverage_trailing": {"value": 0.4, "k": 400, "n": 1000}},
    }
    report = build_report(_ctx(tr, alerts))
    assert report.top_cause == "label_delay" and not report.abstained
    assert report.recommended_action == "wait_for_labels"


def _shift_alert(mean_pos):
    return {
        "key": "label_shift:b",
        "type": "label_shift",
        "severity": "medium",
        "segment": "b",
        "title": "Positive rate rose for b",
        "first_seen": "t",
        "evidence": {
            "calculation": "wilson.prevalence vs reference (disjoint intervals)",
            "window": ["w0", "w1"],
            "value": 0.3,
            "ci_low": 0.22,
            "ci_high": 0.39,
            "k": 60,
            "n": 200,
            "reference": 0.1,
            "reference_k": 40,
            "reference_n": 400,
            "mean_score_pos": mean_pos,
            "reference_mean_score_pos": 0.70,
            "reference_sd_score_pos": 0.15,
        },
    }


def test_base_rate_change_is_named_only_when_positives_still_look_like_positives():
    tr = {"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}}
    same = build_report(_ctx(tr, [_shift_alert(0.69)]))  # z ≈ -0.3
    assert same.top_cause == "prevalence_shift" and not same.abstained
    assert same.recommended_action == "monitor" and "threshold" in same.action_rationale
    perf = {
        "key": "performance:precision:b",
        "type": "performance",
        "severity": "high",
        "segment": "b",
        "title": "Precision fell for b",
        "first_seen": "t",
        "evidence": {
            "calculation": "wilson95.precision",
            "window": ["w0", "w1"],
            "value": 0.4,
            "ci_low": 0.3,
            "ci_high": 0.5,
            "k": 20,
            "n": 50,
            "reference": 0.7,
        },
    }
    moved = build_report(
        _ctx(tr, [_shift_alert(0.45), perf])
    )  # z ≈ -9: labelled positives look like negatives
    hyps = {h.cause: h for h in moved.hypotheses}
    assert hyps["prevalence_shift"].status == "contradicted"
    assert hyps["label_quality"].score == hyps["concept_drift"].score
    assert moved.abstained  # label corruption and concept change are not separable here


def test_concept_drift_names_the_segment_only_when_one_segment_degraded():
    tr = {"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}}

    def perf(seg: str | None) -> dict:
        return {
            "key": f"performance:recall:{seg or '*'}",
            "type": "performance",
            "severity": "high",
            "segment": seg,
            "title": f"Recall fell for {seg or 'all'}",
            "first_seen": "t",
            "evidence": {
                "calculation": "wilson95.recall",
                "window": ["w0", "w1"],
                "value": 0.4,
                "ci_low": 0.3,
                "ci_high": 0.5,
                "k": 20,
                "n": 50,
                "reference": 0.7,
            },
        }

    one = {h.cause: h for h in build_report(_ctx(tr, [perf("src_c"), perf(None)])).hypotheses}
    assert one["concept_drift"].segment == "src_c"  # the overall alert does not add a segment
    two = {h.cause: h for h in build_report(_ctx(tr, [perf("src_c"), perf("src_a")])).hypotheses}
    assert two["concept_drift"].segment is None


# ---------- outcome audit (monitor-v3) ----------


def _with_audit(world, flip_share: float = 0.0, fraction: float = 0.2):
    """Primary labels plus an audit of ``fraction`` of predictions that disagrees on ``flip_share`` of them."""
    _, _, _, labels, _, _ = world
    rng = np.random.default_rng(11)
    pick = rng.random(len(labels)) < fraction
    aud = labels[pick].copy()
    flip = rng.random(len(aud)) < flip_share
    aud.loc[flip, "label"] = 1 - aud.loc[flip, "label"]
    aud["arrived_at"] = aud["arrived_at"] + timedelta(hours=2)
    return pd.concat([labels.assign(source="primary"), aud.assign(source="audit")], ignore_index=True)


def test_audit_outcomes_are_never_corrections(world):
    _, _, v, labels, ref, _ = world
    t = CFG.start_time + timedelta(seconds=36 * 2200)
    both = _with_audit(world, flip_share=1.0)  # every audited label contradicts the primary one
    j, j0 = visible(v, both, t), visible(v, labels, t)
    assert j["label"].equals(j0["label"])
    base, again = _cp(v, labels, ref, t), _cp(v, both, ref, t)
    assert again["trailing"].pop("audit")["overall"]["n"] > 0
    assert json.dumps(base, sort_keys=True, default=str) == json.dumps(again, sort_keys=True, default=str)


def test_audit_agreement_reads_only_what_has_arrived(world):
    _, _, v, _, ref, _ = world
    t = CFG.start_time + timedelta(seconds=36 * 2200)
    both = _with_audit(world, flip_share=0.5)
    a = _cp(v, both, ref, t)["trailing"]["audit"]
    tampered = both.copy()
    future = (tampered["arrived_at"] > t) & (tampered["source"] == "audit")
    tampered.loc[future, "label"] = 1 - tampered.loc[future, "label"]  # rewrite every future audit outcome
    assert _cp(v, tampered, ref, t)["trailing"]["audit"] == a
    assert a["overall"]["n"] == sum(s["n"] for s in a["segments"].values())
    assert 0.35 < a["overall"]["k"] / a["overall"]["n"] < 0.65
    # a policy stored before the audit rule ignores audit outcomes entirely
    old = compute_checkpoint(
        v,
        both,
        t,
        ref,
        transaction_contract(),
        MC.model_copy(update={"version": "monitor-v2"}),
        CFG.start_time,
    )
    assert "audit" not in old["trailing"]


def test_label_disagreement_alert_needs_support_and_a_clear_excess():
    from sentinel_core.monitoring.policy import _label_disagreement

    def cp(k: int, n: int) -> dict:
        audit = {
            "start": "a",
            "end": "b",
            "overall": {"k": k, "n": n},
            "segments": {"src_c": {"k": k, "n": n}},
        }
        return {"trailing": {"audit": audit}}

    assert set(_label_disagreement(cp(20, 60), MC)) == {"label_disagreement:*", "label_disagreement:src_c"}
    assert _label_disagreement(cp(10, 29), MC) == {}  # below audit_min_n
    assert _label_disagreement(cp(4, 100), MC) == {}  # 4% is within the 5% tolerance
    assert _label_disagreement({"trailing": {}}, MC) == {}


def _audit_tr(seg_k: int, seg_n: int) -> dict:
    tr = {"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}}
    tr["audit"] = {
        "start": "a",
        "end": "b",
        "overall": {"k": seg_k + 4, "n": seg_n + 200},
        "segments": {"b": {"k": seg_k, "n": seg_n}, "a": {"k": 4, "n": 200}},
        "tolerance": 0.05,
        "min_n": 30,
        "z": 3.29,
    }
    return tr


def _perf_b() -> dict:
    return {
        "key": "performance:precision:b",
        "type": "performance",
        "severity": "high",
        "segment": "b",
        "title": "Precision fell for b",
        "first_seen": "t",
        "evidence": {
            "calculation": "wilson95.precision",
            "window": ["w0", "w1"],
            "value": 0.4,
            "ci_low": 0.3,
            "ci_high": 0.5,
            "k": 20,
            "n": 50,
            "reference": 0.7,
        },
    }


def test_audit_names_label_noise_when_audited_outcomes_disagree():
    shifted = {**_shift_alert(0.45), "segment": "b", "key": "label_shift:b"}
    rep = build_report(_ctx(_audit_tr(15, 50), [shifted, _perf_b()]))
    hyps = {h.cause: h for h in rep.hypotheses}
    assert not rep.abstained and rep.top_cause == "label_quality"
    assert hyps["label_quality"].status == "supported" and hyps["label_quality"].segment == "b"
    assert "ev:audit:b" in hyps["label_quality"].supporting
    assert rep.recommended_action == "fix_upstream" and "labelling source" in rep.action_rationale


def test_audit_that_agrees_rules_label_noise_out():
    shifted = {**_shift_alert(0.45), "segment": "b", "key": "label_shift:b"}
    # moving b's positive rate from 0.10 to 0.30 needs >= 20% of labels flipped; 1 of 80 disagree
    rep = build_report(_ctx(_audit_tr(1, 80), [shifted, _perf_b()]))
    hyps = {h.cause: h for h in rep.hypotheses}
    assert (
        hyps["label_quality"].status == "contradicted" and "ev:audit:b" in hyps["label_quality"].contradicting
    )
    assert rep.top_cause == "concept_drift" and not rep.abstained


def test_without_an_audit_label_noise_and_concept_change_stay_tied():
    shifted = {**_shift_alert(0.45), "segment": "b", "key": "label_shift:b"}
    tr = {"start": "a", "end": "b", "integrity": [], "drift": {}, "outcomes": {}}
    rep = build_report(_ctx(tr, [shifted, _perf_b()]))
    assert rep.abstained


# ---------- audit coverage advice ----------


def test_audit_shortfall_names_segments_below_min_n_and_the_audit_they_need():
    from scipy.stats import poisson
    from sentinel_core.monitoring.audit_coverage import audit_shortfall, poisson_mean_for

    m = poisson_mean_for(30, 0.9)
    assert poisson.sf(29, m) >= 0.9 - 1e-9 and poisson.sf(29, m - 0.01) < 0.9
    audit = {
        "start": "a",
        "end": "b",
        "overall": {"k": 10, "n": 200},
        "segments": {"src_a": {"k": 3, "n": 80}, "src_e": {"k": 2, "n": 24}, "src_d": {"k": 1, "n": 29}},
        "tolerance": 0.05,
        "min_n": 30,
        "z": 3.29,
    }
    short = audit_shortfall(audit)
    assert [e["segment"] for e in short] == ["src_e", "src_d"]  # smallest first; src_a has enough
    assert short[0]["factor"] == pytest.approx(m / 24)
    assert short[0]["factor"] > 1.5  # 24 pairs now; reaching 30 reliably needs about 37
    assert audit_shortfall(None) == [] and audit_shortfall({**audit, "segments": {}}) == []
