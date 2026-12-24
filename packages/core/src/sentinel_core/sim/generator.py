"""Seeded synthetic card-transaction stream.

WHOLLY SYNTHETIC. Nothing here is real customer data. The generative process is
documented in docs/simulation.md. Random streams are isolated with
``numpy.random.SeedSequence.spawn`` so that changing one component (for example
label noise) never changes the draws of another (for example features).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from sentinel_core.schema import CHANNELS, SOURCES

# Target model coefficients (generator truth; never visible to detectors).
TRUE_INTERCEPT = -3.05
TRUE_COEF = {
    "log_amount": 0.95,
    "merchant_risk": 2.4,
    "log_age": -0.55,
    "velocity": 0.32,
    "device_trust": -1.9,
}
CHANNEL_EFFECT = {"web": 0.45, "app": 0.0, "pos": -0.45}
SOURCE_WEIGHTS = [0.28, 0.24, 0.22, 0.15, 0.11]


class StreamConfig(BaseModel):
    seed: int = 42
    n_train: int = 10_000
    n_val: int = 2_000
    n_replay: int = 12_000
    event_interval_s: int = 36
    start_time: datetime = Field(default_factory=lambda: datetime(2026, 1, 5, tzinfo=UTC))
    label_lag_events: int = 500
    label_lag_jitter_events: int = 50

    def config_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()[
            :16
        ]


@dataclass
class Streams:
    """Isolated generators derived from one seed."""

    features: np.random.Generator
    labels: np.random.Generator
    lag: np.random.Generator
    fault: np.random.Generator
    pool: np.random.Generator

    @classmethod
    def from_seed(cls, seed: int) -> Streams:
        children = np.random.SeedSequence(seed).spawn(5)
        return cls(*(np.random.default_rng(c) for c in children))


def _features(rng: np.random.Generator, n: int) -> pd.DataFrame:
    source = rng.choice(SOURCES, size=n, p=SOURCE_WEIGHTS)
    src_idx = np.searchsorted(np.array(SOURCES), source)
    # Small per-source differences in spend level (realistic heterogeneity).
    src_mu = np.array([3.55, 3.70, 3.60, 3.45, 3.80])[src_idx]
    amount = np.round(np.exp(rng.normal(src_mu, 1.0)), 2).clip(0.5, None)
    account_age = rng.gamma(shape=2.0, scale=260.0, size=n).round(1)
    velocity = rng.poisson(2.0, size=n) + rng.binomial(1, 0.08, size=n) * rng.poisson(6.0, size=n)
    merchant_risk = rng.beta(2.0, 5.0, size=n).round(4)
    device_trust = rng.beta(5.0, 2.0, size=n).round(4)
    channel = rng.choice(CHANNELS, size=n, p=[0.45, 0.35, 0.20])
    session_noise = rng.normal(0.0, 1.0, size=n).round(4)
    ui_latency = np.exp(rng.normal(5.3, 0.35, size=n)).round(1)
    return pd.DataFrame(
        {
            "source": source,
            "amount": amount,
            "amount_unit": "major",
            "account_age_days": account_age,
            "txn_velocity_24h": velocity.astype(int),
            "merchant_risk": merchant_risk,
            "device_trust": device_trust,
            "channel": channel,
            "session_noise": session_noise,
            "ui_latency_ms": ui_latency,
        }
    )


def true_logit(
    df: pd.DataFrame, coef: dict[str, float] | None = None, intercept: float | None = None
) -> np.ndarray:
    """Generator truth P(Y=1|X) on the logit scale. Uses the *true* amount in major units."""
    c = coef or TRUE_COEF
    b0 = TRUE_INTERCEPT if intercept is None else intercept
    amt = df["true_amount"] if "true_amount" in df else df["amount"]
    z = (
        b0
        + c["log_amount"] * (np.log1p(amt.to_numpy(float)) - 3.6)
        + c["merchant_risk"] * (df["merchant_risk"].to_numpy(float) - 0.286)
        + c["log_age"] * (np.log1p(df["account_age_days"].to_numpy(float)) - 6.0)
        + c["velocity"] * (df["txn_velocity_24h"].to_numpy(float) - 2.5)
        + c["device_trust"] * (df["device_trust"].to_numpy(float) - 0.714)
        + df["channel"].map(CHANNEL_EFFECT).to_numpy(float)
    )
    return np.asarray(z)


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-z))


def generate_block(rng_x: np.random.Generator, rng_y: np.random.Generator, n: int) -> pd.DataFrame:
    df = _features(rng_x, n)
    df["true_amount"] = df["amount"]
    p = _sigmoid(true_logit(df))
    u = rng_y.random(n)
    df["label"] = (u < p).astype(int)
    df["true_p"] = p
    # The uniform draw is kept so a concept-change fork can re-threshold the same
    # randomness against a new P(Y|X): a coupled, minimal change.
    df["label_u"] = u
    return df


@dataclass
class GeneratedData:
    """Clean data from one seed. ``replay`` still contains generator-only columns
    (``true_amount``, ``true_p``); they are stripped before ingestion."""

    config: StreamConfig
    train: pd.DataFrame
    val: pd.DataFrame
    replay: pd.DataFrame


def generate(config: StreamConfig) -> GeneratedData:
    s = Streams.from_seed(config.seed)
    hist = generate_block(s.features, s.labels, config.n_train + config.n_val)
    replay = generate_block(s.features, s.labels, config.n_replay)

    interval = timedelta(seconds=config.event_interval_s)
    # Historical period immediately precedes the replay.
    t_hist0 = config.start_time - interval * len(hist)
    hist["event_time"] = [t_hist0 + interval * i for i in range(len(hist))]
    hist["event_index"] = np.arange(-len(hist), 0)
    replay["event_index"] = np.arange(1, config.n_replay + 1)  # 1-based: "replay event 3,001"
    replay["event_time"] = [config.start_time + interval * (i - 1) for i in replay["event_index"]]
    replay["prediction_id"] = [f"txn-{config.seed}-{i:06d}" for i in replay["event_index"]]
    hist["prediction_id"] = [f"hist-{config.seed}-{i:06d}" for i in range(len(hist))]

    lag = config.label_lag_events + s.lag.integers(
        -config.label_lag_jitter_events, config.label_lag_jitter_events + 1, size=len(replay)
    )
    replay["label_lag_events"] = lag
    replay["label_time"] = replay["event_time"] + pd.to_timedelta(lag * config.event_interval_s, unit="s")

    train = hist.iloc[: config.n_train].reset_index(drop=True)
    val = hist.iloc[config.n_train :].reset_index(drop=True)
    return GeneratedData(config=config, train=train, val=val, replay=replay.reset_index(drop=True))


GENERATOR_ONLY_COLUMNS = [
    "true_amount",
    "true_p",
    "label",
    "label_time",
    "label_lag_events",
    "label_u",
    "true_label",
    "_affected",
]


def detector_view(df: pd.DataFrame) -> pd.DataFrame:
    """Columns a monitored system may legitimately see at prediction time."""
    return df.drop(columns=[c for c in GENERATOR_ONLY_COLUMNS if c in df.columns])


def dataset_checksum(df: pd.DataFrame) -> str:
    h = hashlib.sha256(
        pd.util.hash_pandas_object(df.reset_index(drop=True), index=False).to_numpy().tobytes()
    )
    return h.hexdigest()[:16]
