"""Versioned monitoring policy. The canonical copy lives in configs/monitoring/*.json.

Values were calibrated on development seeds 1-5 with null (no-fault) streams; see
docs/detection.md. Changing any value requires a new ``version``. monitor-v3 adds only the audit rule; with no
audit outcomes it behaves exactly as monitor-v2.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel


class MonitoringConfig(BaseModel):
    version: str = "monitor-v3"
    window_seconds: int = 36_000  # 1,000 events at the demo's 36 s spacing
    checkpoint_seconds: int = 9_000  # 250 events
    min_window_n: int = 200
    # outcome maturity
    min_label_coverage: float = 0.6
    min_positives: int = 20
    min_segment_positives: int = 10
    # input drift
    drift_effect_numeric: float = 0.25  # wasserstein / reference IQR
    drift_effect_categorical: float = 0.02  # JSD, log base 2
    drift_q_alpha: float = 0.001  # BH-adjusted across features at each look
    drift_persistence: int = 2  # consecutive checkpoints
    # integrity
    contract_min_rate: float = 0.02
    contract_min_count: int = 10
    # performance
    perf_margin: float = 0.05  # absolute, vs reference
    perf_alert_z: float = 3.29  # two-sided 99.9% Wilson bound: correction for ~50 metric x segment looks
    # stream detector on labelled errors (ordered by label arrival)
    adwin_delta: float = 0.002  # ADWIN on per-prediction Brier contributions (score - y)^2
    adwin_min_labels: int = 500
    # label shift: positive rate in the latest window with enough outcome coverage vs the reference
    prevalence_ratio: float = 1.25  # point estimates must differ by at least this factor
    prevalence_min_labelled: int = 100  # labelled rows in the scope (overall or segment)
    # label delay: trailing outcome coverage vs its own lagged baseline (checkpoint counts)
    label_delay_drop: float = 0.3  # alert when the upper bound < baseline x (1 - drop)
    label_delay_min_n: int = 100
    label_delay_min_baseline: float = 0.2  # ignore scopes whose usual coverage is tiny
    label_delay_lag_checkpoints: int = 4  # skip the most recent checkpoints (they include the change)
    label_delay_baseline_checkpoints: int = 24
    label_delay_min_baseline_points: int = 8
    # outcome audit (monitor-v3): an independent second labelling of a sample of predictions
    audit_window_seconds: int = 108_000  # predictions from the last 3,000 events at the demo's spacing
    audit_min_n: int = 30  # audited records with a primary label, per scope
    audit_max_disagreement: float = 0.05  # tolerated audit/primary disagreement (reviewer error included)
    # alert lifecycle
    cooldown_checkpoints: int = 8
    incident_quiet_checkpoints: int = 12

    def config_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:16]

    @classmethod
    def load(cls, path: Path) -> MonitoringConfig:
        return cls.model_validate_json(Path(path).read_text())
