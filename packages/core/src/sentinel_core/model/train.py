"""Binary classifier training with fitted preprocessing.

Transformations are fitted on the training block only; the decision threshold is
chosen on the validation block only. Class imbalance is handled explicitly with
``class_weight='balanced'`` (logistic baseline) and sample weights (tree challenger).
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.utils.class_weight import compute_sample_weight

from sentinel_core.metrics.classification import classification_report

ModelFamily = Literal["logistic", "hist_gbt"]

NUMERIC = ["account_age_days", "txn_velocity_24h", "merchant_risk", "device_trust", "session_noise"]
LOG_NUMERIC = ["amount"]
CATEGORICAL = ["channel"]
MODEL_INPUTS = LOG_NUMERIC + NUMERIC + CATEGORICAL


def _preprocessor() -> ColumnTransformer:
    return ColumnTransformer(
        [
            (
                "log",
                Pipeline(
                    [
                        ("impute", SimpleImputer(strategy="median", add_indicator=True)),
                        ("log1p", FunctionTransformer(np.log1p, feature_names_out="one-to-one")),
                        ("scale", StandardScaler()),
                    ]
                ),
                LOG_NUMERIC,
            ),
            (
                "num",
                Pipeline(
                    [
                        ("impute", SimpleImputer(strategy="median", add_indicator=True)),
                        ("scale", StandardScaler()),
                    ]
                ),
                NUMERIC,
            ),
            ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL),
        ],
        # Fit the missing-indicator columns even if no nulls in training, so the
        # output shape is stable when nulls appear later.
        verbose_feature_names_out=False,
    )


def build_estimator(family: ModelFamily, seed: int) -> Pipeline:
    if family == "logistic":
        clf: Any = LogisticRegression(class_weight="balanced", max_iter=2000)  # C = 1.0, the default
    elif family == "hist_gbt":
        clf = HistGradientBoostingClassifier(
            max_iter=200, learning_rate=0.06, max_leaf_nodes=15, l2_regularization=1.0, random_state=seed
        )
    else:  # pragma: no cover
        raise ValueError(family)
    return Pipeline([("prep", _preprocessor()), ("clf", clf)])


def choose_threshold(y: np.ndarray, scores: np.ndarray, target_recall: float = 0.75) -> float:
    """Highest threshold whose validation recall is >= target_recall.

    Deterministic; uses validation data only. Documented in docs/metrics.md.
    """
    y = np.asarray(y)
    scores = np.asarray(scores, float)
    pos = np.sort(scores[y == 1])[::-1]
    if len(pos) == 0:
        return 0.5
    k = int(np.ceil(target_recall * len(pos)))
    return float(pos[max(k - 1, 0)])


@dataclass
class TrainedModel:
    family: ModelFamily
    estimator: Pipeline
    threshold: float
    features: list[str]
    train_rows: int
    val_rows: int
    train_checksum: str
    val_metrics: dict[str, Any]
    params: dict[str, Any] = field(default_factory=dict)

    def score(self, X: pd.DataFrame) -> np.ndarray:
        return self.estimator.predict_proba(X[self.features])[:, 1]


def train_model(
    train: pd.DataFrame,
    val: pd.DataFrame,
    family: ModelFamily = "logistic",
    seed: int = 0,
    target_recall: float = 0.75,
    label_col: str = "label",
) -> TrainedModel:
    from sentinel_core.sim.generator import dataset_checksum

    est = build_estimator(family, seed)
    X, y = train[MODEL_INPUTS], train[label_col].to_numpy(int)
    if family == "hist_gbt":
        est.fit(X, y, clf__sample_weight=compute_sample_weight("balanced", y))
    else:
        est.fit(X, y)
    val_scores = est.predict_proba(val[MODEL_INPUTS])[:, 1]
    thr = choose_threshold(val[label_col].to_numpy(int), val_scores, target_recall)
    rep = classification_report(val[label_col].to_numpy(int), val_scores, thr)
    return TrainedModel(
        family=family,
        estimator=est,
        threshold=thr,
        features=list(MODEL_INPUTS),
        train_rows=len(train),
        val_rows=len(val),
        train_checksum=dataset_checksum(train[[*MODEL_INPUTS, label_col]]),
        val_metrics=rep,
        params={"target_recall": target_recall, "seed": seed},
    )


def save_artifact(model: TrainedModel, directory: Path) -> tuple[Path, str]:
    """Serialise a *locally trained* model; returns (path, sha256).

    Artifacts are only ever loaded from the registry directory after the sha256
    recorded at registration time is verified (see ``load_artifact``). Uploaded
    pickles are never accepted by the API.
    """
    directory.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    joblib.dump({"estimator": model.estimator, "features": model.features}, buf)
    data = buf.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    path = directory / f"{digest[:16]}.joblib"
    path.write_bytes(data)
    return path, digest


class ArtifactIntegrityError(RuntimeError):
    pass


def load_artifact(path: Path, expected_sha256: str) -> dict[str, Any]:
    data = Path(path).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ArtifactIntegrityError(
            f"artifact hash mismatch for {path.name}: {digest[:12]} != {expected_sha256[:12]}"
        )
    obj: dict[str, Any] = joblib.load(io.BytesIO(data))
    return obj
