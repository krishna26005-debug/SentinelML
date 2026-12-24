"""Simulated outcome audit: an independent second labelling of a random sample of predictions.

A real audit is a slower, smaller labelling process than the primary outcome feed: manual review, chargeback
reconciliation, a second annotator. The simulator models it as part of the simulated world. For a random
``fraction`` of replay rows it emits the outcome as an independent reviewer would record it:

* after any change to the world itself (a concept or base-rate change moves the reviewer's label too);
* untouched by faults in the primary label feed (label noise, delays), because the reviewer does not use it;
* with its own error rate, so audit and primary labels disagree a little even on a clean stream.

Monitoring sees only the emitted labels, ingested with ``source="audit"`` through the same path as every
other outcome. Nothing here is read by the detectors or the investigator directly.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

AUDIT_SEED_KEY = 1009  # spawn key of the audit's own random stream; leaves the generator's streams untouched


class AuditConfig(BaseModel):
    fraction: float = Field(default=0.0, ge=0.0, le=1.0)  # share of predictions audited; 0 = no audit
    error_rate: float = Field(default=0.02, ge=0.0, le=0.5)  # the reviewer's own error rate
    lag_events: int = Field(default=750, ge=0)  # audit outcome arrives this many events after the prediction


def audit_outcomes(
    impaired: pd.DataFrame, cfg: AuditConfig, seed: int, event_interval_s: int
) -> pd.DataFrame:
    """Audit labels for a random sample of ``impaired`` rows: prediction_id, label, arrived_at."""
    cols = ["prediction_id", "label", "arrived_at"]
    if cfg.fraction <= 0 or not len(impaired):
        return pd.DataFrame(columns=cols)
    rng = np.random.default_rng(np.random.SeedSequence(seed, spawn_key=(AUDIT_SEED_KEY,)))
    n = len(impaired)
    picked = rng.random(n) < cfg.fraction
    wrong = rng.random(n) < cfg.error_rate
    outcome = impaired["true_label"].to_numpy().astype(int)  # the world's outcome, before label-feed faults
    label = np.where(wrong, 1 - outcome, outcome)
    arrived = impaired["event_time"] + pd.to_timedelta(cfg.lag_events * event_interval_s, unit="s")
    out = pd.DataFrame({"prediction_id": impaired["prediction_id"], "label": label, "arrived_at": arrived})
    return out[picked].reset_index(drop=True)
