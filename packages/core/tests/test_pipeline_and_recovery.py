import numpy as np
import pandas as pd
import pytest
from sentinel_core.model.pipeline import PipelineSpec, UnitNormalization
from sentinel_core.model.train import ArtifactIntegrityError, load_artifact, save_artifact, train_model
from sentinel_core.repair.candidates import (
    RecoveryPolicy,
    block_bootstrap_delta,
    build_candidates,
    evaluate_on,
    select,
)
from sentinel_core.sim.faults import FaultSpec, inject
from sentinel_core.sim.generator import StreamConfig, generate

STEP = UnitNormalization(scope_values=["src_c"])


def frame():
    return pd.DataFrame(
        {
            "source": ["src_c", "src_c", "src_a", "src_c", "src_c"],
            "amount": [1234.0, 12.34, 50.0, 7.0, 900.0],
            "amount_unit": ["minor", "major", "minor", None, "unknown"],
        }
    )


def test_unit_normalization_converts_only_identified_records():
    out, mask = STEP.apply(frame())
    assert mask.tolist() == [True, False, False, False, False]
    assert out.loc[0, "amount"] == pytest.approx(12.34)
    assert out.loc[0, "amount_unit"] == "major"
    # correct (major) inputs unchanged; out-of-scope source unchanged even if 'minor'; unknown/missing untouched
    pd.testing.assert_frame_equal(out.iloc[1:], frame().iloc[1:])


def test_unit_normalization_is_idempotent():
    once, _ = STEP.apply(frame())
    twice, mask2 = STEP.apply(once)
    assert not mask2.any()
    pd.testing.assert_frame_equal(once, twice)


def test_pipeline_spec_describe_and_counts():
    spec = PipelineSpec(steps=[STEP])
    _out, counts = spec.apply(frame())
    assert counts == {"0:unit_normalization@1": 1}
    assert "minor→major" in spec.describe()
    assert PipelineSpec().describe() == "identity"


def test_artifact_hash_verified(tmp_path):
    d = generate(StreamConfig(seed=3, n_train=1500, n_val=500, n_replay=100))
    m = train_model(d.train, d.val)
    path, digest = save_artifact(m, tmp_path)
    obj = load_artifact(path, digest)
    assert obj["features"] == m.features
    path.write_bytes(path.read_bytes() + b"tamper")
    with pytest.raises(ArtifactIntegrityError):
        load_artifact(path, digest)


def test_threshold_chosen_on_validation_only():
    d = generate(StreamConfig(seed=3, n_train=1500, n_val=500, n_replay=100))
    m = train_model(d.train, d.val, target_recall=0.75)
    s = m.score(d.val)
    rec = ((s >= m.threshold) & (d.val["label"] == 1)).sum() / d.val["label"].sum()
    assert rec >= 0.75


def test_block_bootstrap_pairs_identical_scores():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 1000)
    s = rng.random(1000)
    from sentinel_core.repair.candidates import _ap

    r = block_bootstrap_delta(y, s, s, _ap, 100, 100, 1)
    assert r["delta"] == 0.0 and r["ci_low"] == 0.0 and r["ci_high"] == 0.0
    short = block_bootstrap_delta(y[:150], s[:150], s[:150], _ap, 100, 50, 1)
    assert short["ci_low"] is None and short["reason"] == "too_few_rows_for_blocks"


@pytest.fixture(scope="module")
def unit_setup():
    cfg = StreamConfig(seed=11, n_train=4000, n_val=1000, n_replay=6000)
    d = generate(cfg)
    m = train_model(d.train, d.val)
    _, imp, _ = inject(d, FaultSpec(kind="unit_scale", onset_event=501, duration_events=5500))
    imp = imp.drop(columns=["true_amount", "true_p"])
    return d, m, imp


def test_no_change_wins_without_evidence(unit_setup):
    d, m, _ = unit_setup
    rows = d.val.assign(event_time=pd.date_range("2026-01-01", periods=len(d.val), freq="36s", tz="UTC"))
    pol = RecoveryPolicy(bootstrap_reps=100)
    blocks = {"train": rows.iloc[:0], "val": rows}
    cands = build_candidates(blocks, PipelineSpec(), m.estimator, m.features, m.threshold, STEP, pol, 0)
    dc = next(c for c in cands if c.kind == "data_correction")
    assert dc.abstained is not None  # nothing identified by the unit field: abstain, never guess
    res = evaluate_on(rows, cands, pol, 0)
    sel = select(res, pol, len(rows), int(rows["label"].sum()))
    assert sel["winner"] == "no_change"


def test_data_correction_beats_no_change_and_insufficient_evidence_blocks(unit_setup):
    _, m, imp = unit_setup
    pol = RecoveryPolicy(bootstrap_reps=150)
    rows = imp.iloc[1000:3000]
    blocks = {"train": imp.iloc[:0], "val": rows}
    cands = build_candidates(blocks, PipelineSpec(), m.estimator, m.features, m.threshold, STEP, pol, 0)
    res = evaluate_on(rows, cands, pol, 0)
    sel = select(res, pol, len(rows), int(rows["label"].sum()))
    assert sel["winner"] == "data_correction"
    assert res["data_correction"]["ap_delta_vs_no_change"]["ci_low"] > 0
    tiny = rows.iloc[:300]
    res2 = evaluate_on(tiny, cands, pol, 0)
    sel2 = select(res2, pol, len(tiny), int(tiny["label"].sum()))
    assert sel2["winner"] == "no_change" and "insufficient evidence" in sel2["rationale"]
