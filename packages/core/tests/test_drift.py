import numpy as np
import pandas as pd
import pytest
from scipy.spatial.distance import jensenshannon
from sentinel_core.drift.integrity import integrity_findings
from sentinel_core.drift.stats import (
    benjamini_hochberg,
    categorical_drift,
    frozen_bins,
    histogram_comparison,
    numeric_drift,
    psi,
    quantile_ratio_signature,
)
from sentinel_core.schema import transaction_contract


def test_identical_distributions_no_effect():
    x = np.random.default_rng(0).normal(size=2000)
    d = numeric_drift(x, x)
    assert d["ks"] == 0.0 and d["wasserstein"] == 0.0 and d["ks_pvalue"] == pytest.approx(1.0)


def test_shift_detected_in_units():
    rng = np.random.default_rng(1)
    a, b = rng.normal(0, 1, 3000), rng.normal(0.5, 1, 3000)
    d = numeric_drift(a, b)
    assert d["wasserstein"] == pytest.approx(0.5, abs=0.06)
    assert d["ks_pvalue"] < 1e-10
    assert d["wasserstein_norm"] == pytest.approx(d["wasserstein"] / d["ref_scale"])


def test_small_constant_and_all_null():
    assert numeric_drift([1.0] * 10, [2.0] * 10)["reason"] == "insufficient_samples"
    c = numeric_drift([3.0] * 100, [3.0] * 100)
    assert c["reason"] == "constant_input" and c["ks"] == 0.0
    n = numeric_drift([np.nan] * 100, [np.nan] * 50)
    assert n["reason"] == "all_null"
    assert numeric_drift([1.0] * 100, [])["reason"] == "empty_window"


def test_jsd_union_and_base():
    ref = ["a"] * 50 + ["b"] * 50
    cur = ["a"] * 50 + ["c"] * 50
    d = categorical_drift(ref, cur)
    assert d["categories"] == ["a", "b", "c"]
    assert d["unseen"] == ["c"]
    expected = jensenshannon([0.5, 0.5, 0], [0.5, 0, 0.5], base=2) ** 2
    assert d["jsd"] == pytest.approx(expected)
    assert 0 <= d["jsd"] <= 1
    same = categorical_drift(ref, ref)
    assert same["jsd"] == pytest.approx(0.0, abs=1e-12)


def test_categorical_missing_is_a_category():
    d = categorical_drift(["a"] * 40, ["a"] * 20 + [None] * 20)
    assert "__missing__" in d["categories"] and d["missing_cur"] == pytest.approx(0.5)


def test_psi_frozen_bins_and_smoothing():
    rng = np.random.default_rng(2)
    ref = rng.normal(size=5000)
    edges = frozen_bins(ref, 10)
    assert edges[0] == -np.inf and edges[-1] == np.inf
    assert psi(ref, ref, edges) == pytest.approx(0.0, abs=1e-9)
    far = psi(ref, rng.normal(10, 1, 5000), edges)  # all mass in last bin: smoothing keeps it finite
    assert far is not None and np.isfinite(far) and far > 1


def test_bh_adjustment():
    q = benjamini_hochberg([0.01, 0.04, None, 0.03])
    assert q[2] is None
    assert q[0] == pytest.approx(0.03)  # 0.01 * 3 / 1
    assert q[1] == pytest.approx(0.04) and q[3] == pytest.approx(0.04)


def test_histogram_identical_edges():
    h = histogram_comparison(np.arange(1, 1000.0), np.arange(1, 1000.0) * 100)
    assert len(h["ref"]) == len(h["cur"]) == len(h["edges"]) - 1
    assert sum(h["ref_counts"]) == 999 and sum(h["cur_counts"]) == 999
    assert h["log_scale"] is True


def test_scale_signature_detects_x100():
    rng = np.random.default_rng(3)
    ref = np.exp(rng.normal(3.6, 1, 3000))
    sig = quantile_ratio_signature(ref, np.exp(rng.normal(3.6, 1, 3000)) * 100)
    assert sig["implied_factor"] == pytest.approx(100, rel=0.15)
    assert sig["ratio_spread"] < 0.08


def test_integrity_unit_contract_and_unseen():
    c = transaction_contract()
    ref = pd.DataFrame(
        {
            "source": ["src_a"] * 50,
            "amount_unit": ["major"] * 50,
            "channel": ["web"] * 50,
            "amount": [10.0] * 50,
        }
    )
    cur = pd.DataFrame(
        {
            "source": ["src_c"] * 40 + ["src_a"] * 10,
            "amount_unit": ["minor"] * 40 + ["major"] * 10,
            "channel": ["kiosk"] * 5 + ["web"] * 45,
            "amount": [1000.0] * 50,
        }
    )
    f = integrity_findings(cur, ref, c)
    checks = {(x["check"], x["feature"], x.get("segment")) for x in f}
    assert ("source_contract", "amount_unit", "src_c") in checks
    assert ("unseen_category", "channel", None) in checks
    assert ("unseen_category", "amount_unit", None) not in checks  # "minor" is a valid category


def test_missingness_names_only_the_segment_that_lost_values():
    from sentinel_core.drift.integrity import missing_by_segment

    rng = np.random.default_rng(3)
    n = 1000
    ref = pd.DataFrame({"source": rng.choice(["a", "b", "c"], n), "x": rng.normal(size=n)})
    cur = pd.DataFrame({"source": rng.choice(["a", "b", "c"], n), "x": rng.normal(size=n)})
    cur.loc[cur["source"] == "c", "x"] = np.where(rng.random((cur["source"] == "c").sum()) < 0.6, np.nan, 1.0)
    # a little random loss everywhere else is not a segment finding
    cur.loc[(cur["source"] == "a") & (rng.random(n) < 0.03), "x"] = np.nan
    by, affected = missing_by_segment(cur["x"], cur, ref, "x", "source")
    assert affected == ["c"]
    assert by["c"]["count"] > 150 and by["c"]["ref_rate"] == 0.0
    assert set(by) == {"a", "b", "c"}
    # no segment field: nothing to break down
    assert missing_by_segment(cur["x"], cur.drop(columns="source"), ref, "x", "source") == ({}, [])


def test_unseen_category_names_only_the_segment_that_sends_it():
    from sentinel_core.drift.integrity import integrity_findings
    from sentinel_core.schema import FeatureContract

    rng = np.random.default_rng(5)
    n = 1000
    c = FeatureContract.model_validate(
        {
            "name": "t",
            "version": "1",
            "fields": [{"name": "channel", "type": "category", "categories": ["web", "app"]}],
        }
    )
    ref = pd.DataFrame({"source": rng.choice(["a", "b", "c"], n), "channel": rng.choice(["web", "app"], n)})
    cur = ref.sample(frac=1.0, random_state=1).reset_index(drop=True)
    is_c = cur["source"] == "c"
    cur.loc[is_c & (rng.random(n) < 0.5), "channel"] = "kiosk"
    cur.loc[(cur["source"] == "a") & (rng.random(n) < 0.01), "channel"] = "kiosk"  # stray values elsewhere
    (f,) = [x for x in integrity_findings(cur, ref, c) if x["check"] == "unseen_category"]
    assert f["affected_segments"] == ["c"]
    assert f["by_segment"]["c"]["count"] > 100 and f["by_segment"]["c"]["ref_rate"] == 0.0
    assert "segment" not in f  # alert keys stay per feature


def test_segment_match_is_scored_only_for_a_correct_diagnosis():
    from sentinel_core.evaluation.scoring import score_diagnosis
    from sentinel_core.sim.faults import FaultTruth

    truth = FaultTruth.model_validate(
        {
            "kind": "missing_values",
            "cause": "missing_data",
            "feature": "merchant_risk",
            "segment": "src_c",
            "onset_event": 3001,
            "end_event": 8000,
            "onset_time": None,
            "end_time": None,
            "severity": 0.6,
            "n_affected": 600,
        }
    )
    hyp = {"cause": "missing_data", "feature": "merchant_risk", "segment": "src_c"}
    ok = score_diagnosis({"top_cause": "missing_data", "abstained": False, "hypotheses": [hyp]}, truth)
    assert ok["segment_match"] is True and ok["feature_match"] is True
    other = {**hyp, "segment": None}
    miss = score_diagnosis({"top_cause": "missing_data", "abstained": False, "hypotheses": [other]}, truth)
    assert miss["segment_match"] is False
    wrong = score_diagnosis({"top_cause": "concept_drift", "abstained": False, "hypotheses": []}, truth)
    assert wrong["segment_match"] is None
