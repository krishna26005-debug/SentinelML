import numpy as np
import pandas as pd
import pytest
from sentinel_core.model.train import MODEL_INPUTS
from sentinel_core.sim.faults import FaultSpec, inject
from sentinel_core.sim.generator import GENERATOR_ONLY_COLUMNS, StreamConfig, detector_view, generate

SMALL = StreamConfig(seed=7, n_train=2000, n_val=500, n_replay=3000)


@pytest.fixture(scope="module")
def data():
    return generate(SMALL)


def test_deterministic(data):
    again = generate(SMALL)
    pd.testing.assert_frame_equal(data.replay, again.replay)
    other = generate(SMALL.model_copy(update={"seed": 8}))
    assert not data.replay["amount"].equals(other.replay["amount"])


def test_prevalence_and_ids(data):
    assert 0.05 < data.replay["label"].mean() < 0.15
    assert data.replay["prediction_id"].is_unique
    assert data.replay["event_index"].iloc[0] == 1


def test_label_lag_respects_config(data):
    lag = data.replay["label_lag_events"]
    assert lag.min() >= SMALL.label_lag_events - SMALL.label_lag_jitter_events
    assert (data.replay["label_time"] > data.replay["event_time"]).all()


def test_unit_fault_keeps_truth_and_pairs(data):
    spec = FaultSpec(kind="unit_scale", onset_event=1001, duration_events=1000, segment="src_c")
    ctrl, imp, truth = inject(data, spec)
    assert (ctrl["prediction_id"] == imp["prediction_id"]).all()
    aff = imp["_affected"]
    assert aff.sum() == truth.n_affected > 0
    assert (imp.loc[aff, "source"] == "src_c").all()
    assert imp.loc[aff, "event_index"].between(1001, 2000).all()
    np.testing.assert_allclose(imp.loc[aff, "amount"], (ctrl.loc[aff, "amount"] * 100).round(2))
    assert (imp.loc[aff, "amount_unit"] == "minor").all()
    pd.testing.assert_series_equal(imp["label"], ctrl["label"])
    pd.testing.assert_series_equal(imp["true_amount"], ctrl["true_amount"])
    pd.testing.assert_frame_equal(
        imp.loc[~aff].drop(columns="_affected"), ctrl.loc[~aff].drop(columns="_affected")
    )


def test_harmless_shift_changes_only_unused_feature(data):
    ctrl, imp, _ = inject(data, FaultSpec(kind="harmless_shift", onset_event=1001, duration_events=1000))
    assert "ui_latency_ms" not in MODEL_INPUTS
    diff_cols = [c for c in ctrl.columns if c != "_affected" and not ctrl[c].equals(imp[c])]
    assert diff_cols == ["ui_latency_ms"]


def test_concept_change_preserves_x(data):
    ctrl, imp, truth = inject(
        data, FaultSpec(kind="concept_change", onset_event=1001, duration_events=1500, segment=None)
    )
    for c in [*MODEL_INPUTS, "source", "ui_latency_ms", "amount_unit"]:
        pd.testing.assert_series_equal(ctrl[c], imp[c])
    assert not ctrl["label"].equals(imp["label"])
    assert truth.feature is None and truth.cause == "concept_drift"


def test_fault_streams_isolated(data):
    # Two different faults leave the clean control identical (no shared RNG consumption).
    c1, _, _ = inject(data, FaultSpec(kind="label_noise"))
    c2, _, _ = inject(data, FaultSpec(kind="missing_values"))
    pd.testing.assert_frame_equal(c1, c2)


@pytest.mark.parametrize(
    "kind",
    ["missing_values", "prevalence_change", "label_noise", "delayed_outcomes", "schema_violation", "none"],
)
def test_all_generators_run(data, kind):
    ctrl, imp, truth = inject(data, FaultSpec(kind=kind, onset_event=1001, duration_events=1000))
    assert len(imp) == len(ctrl)
    assert (imp["prediction_id"] == ctrl["prediction_id"]).all()
    if kind == "none":
        assert truth.n_affected == 0 and truth.onset_event is None
    else:
        assert truth.n_affected > 0


def test_detector_view_strips_truth(data):
    _, imp, _ = inject(data, FaultSpec())
    v = detector_view(imp)
    assert not set(GENERATOR_ONLY_COLUMNS) & set(v.columns)


def test_simulated_audit_records_the_world_not_the_label_feed():
    from sentinel_core.sim.audit import AuditConfig, audit_outcomes

    cfg = StreamConfig(seed=42)
    d = generate(cfg)
    _, noisy, _ = inject(d, FaultSpec(kind="label_noise"))
    a = audit_outcomes(noisy, AuditConfig(fraction=0.1, error_rate=0.0), cfg.seed, cfg.event_interval_s)
    assert a.equals(
        audit_outcomes(noisy, AuditConfig(fraction=0.1, error_rate=0.0), cfg.seed, cfg.event_interval_s)
    )
    assert 0.08 < len(a) / len(noisy) < 0.12
    j = a.merge(noisy[["prediction_id", "label", "true_label", "event_time"]], on="prediction_id")
    assert (j["label_x"] == j["true_label"]).all()  # flipped primary labels do not reach the reviewer
    assert (j["label_x"] != j["label_y"]).any()
    assert (j["arrived_at"] - j["event_time"] == pd.Timedelta(seconds=750 * cfg.event_interval_s)).all()
    # with no audit configured nothing is emitted, and the generator's own streams are untouched
    assert audit_outcomes(noisy, AuditConfig(), cfg.seed, cfg.event_interval_s).empty
    assert generate(cfg).replay.equals(d.replay)


def test_audit_by_segment_spends_the_same_budget_equally_on_every_segment():
    from sentinel_core.sim.audit import AuditConfig, audit_outcomes

    cfg = StreamConfig(seed=42)
    d = generate(cfg)
    _, imp, _ = inject(d, FaultSpec(kind="label_noise", segment="src_e"))
    uni = audit_outcomes(imp, AuditConfig(fraction=0.1), cfg.seed, cfg.event_interval_s)
    seg = audit_outcomes(
        imp, AuditConfig(fraction=0.1, allocation="by_segment"), cfg.seed, cfg.event_interval_s
    )
    src = imp.set_index("prediction_id")["source"]
    per_uni = src.loc[uni["prediction_id"]].value_counts()
    per_seg = src.loc[seg["prediction_id"]].value_counts()
    assert 0.08 < len(seg) / len(imp) < 0.12  # same budget
    # uniform follows traffic (src_e is the smallest segment); by_segment gives each segment about 1/5
    assert per_uni["src_e"] < 0.6 * per_uni["src_a"]
    assert all(abs(c / len(seg) - 0.2) < 0.03 for c in per_seg)
    # the default is unchanged: uniform draws the same rows as before the option existed
    rng = np.random.default_rng(np.random.SeedSequence(cfg.seed, spawn_key=(1009,)))
    assert uni["prediction_id"].tolist() == imp["prediction_id"][rng.random(len(imp)) < 0.1].tolist()
