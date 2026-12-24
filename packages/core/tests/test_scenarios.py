"""End-to-end offline experiments with the reference configuration (seed 42).

These are the claims the demo makes; they run the same code the worker runs.
"""

import pytest
from sentinel_core.bench.offline import run_scenario
from sentinel_core.sim.faults import FaultSpec
from sentinel_core.sim.generator import StreamConfig


@pytest.fixture(scope="module")
def unit():
    return run_scenario(StreamConfig(seed=42), FaultSpec(kind="unit_scale", segment="src_c"))


@pytest.fixture(scope="module")
def harmless():
    return run_scenario(StreamConfig(seed=42), FaultSpec(kind="harmless_shift", segment="src_c"))


def test_unit_fault_detected_diagnosed_and_repaired(unit):
    assert unit["detection"]["detected"] and unit["detection"]["false_alerts"] == 0
    assert unit["diagnosis"]["top1_correct"] and unit["diagnosis"]["feature_match"]
    rec = unit["recovery"]
    assert rec["selection"]["winner"] == "data_correction"
    fwd = rec["forward"]["data_correction"]["ap_delta_vs_no_change"]
    assert fwd["ci_low"] > 0
    assert rec["retrospective"]["recovery_pct"] > 50


def test_harmless_shift_withholds_model_change(harmless):
    assert harmless["detection"]["detected"]
    assert {a["type"] for a in harmless["alerts"]} == {"input_drift"}
    assert harmless["report"]["recommended_action"] == "no_model_change"
    assert harmless["recovery"]["selection"]["winner"] == "no_change"


def test_null_stream_has_no_alerts():
    r = run_scenario(StreamConfig(seed=42), FaultSpec(kind="none"), with_recovery=False)
    assert r["alerts"] == []
