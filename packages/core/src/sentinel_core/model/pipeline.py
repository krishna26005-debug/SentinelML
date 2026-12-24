"""Serving pipeline = declarative input normalisation steps + a registered model.

Normalisation steps are data (JSON), executed by this trusted code. They are never
code supplied by a user. A pipeline version pins both the steps and the model
version, so rollback restores preprocessing and model together.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field


class UnitNormalization(BaseModel):
    """Convert records *independently identified* by their upstream unit field.

    Idempotent: converted records get ``unit_field = to_unit``, so a second
    application is a no-op. Records already in ``to_unit`` or with any other or
    missing unit value are never touched.
    """

    type: Literal["unit_normalization"] = "unit_normalization"
    version: int = 1
    field: str = "amount"
    unit_field: str = "amount_unit"
    from_unit: str = "minor"
    to_unit: str = "major"
    factor: float = 0.01
    scope_field: str | None = "source"
    scope_values: list[str] | None = None

    def apply(self, df: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray]:
        out = df.copy()
        if self.unit_field not in out.columns or self.field not in out.columns:
            return out, np.zeros(len(out), bool)
        mask = (out[self.unit_field] == self.from_unit).to_numpy()
        if self.scope_field and self.scope_values is not None:
            mask &= out[self.scope_field].isin(self.scope_values).to_numpy()
        if mask.any():
            out.loc[mask, self.field] = (out.loc[mask, self.field].astype(float) * self.factor).round(6)
            out.loc[mask, self.unit_field] = self.to_unit
        return out, mask


Step = UnitNormalization


class PipelineSpec(BaseModel):
    steps: list[Step] = Field(default_factory=list)

    def apply(self, df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
        out = df
        counts: dict[str, Any] = {}
        for i, step in enumerate(self.steps):
            out, mask = step.apply(out)
            counts[f"{i}:{step.type}@{step.version}"] = int(mask.sum())
        return out, counts

    def describe(self) -> str:
        if not self.steps:
            return "identity"
        return " → ".join(
            f"{s.type}@v{s.version}({s.field}: {s.from_unit}→{s.to_unit} ×{s.factor}"
            + (f", {s.scope_field}∈{s.scope_values}" if s.scope_values else "")
            + ")"
            for s in self.steps
        )


def score_with_pipeline(
    df: pd.DataFrame, spec: PipelineSpec, estimator: Any, features: list[str], threshold: float
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    transformed, counts = spec.apply(df)
    scores = estimator.predict_proba(transformed[features])[:, 1]
    return scores, (scores >= threshold).astype(int), counts
