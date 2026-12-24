"""Feature contract for the synthetic transaction stream.

The contract is the minimal permitted feature set for a prediction record. It is
data (serialisable), so the API can store it as a versioned schema.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

FieldType = Literal["number", "integer", "category", "string"]


class FieldSpec(BaseModel):
    name: str
    type: FieldType
    required: bool = True
    nullable: bool = False
    model_input: bool = True
    categories: list[str] | None = None
    min: float | None = None
    max: float | None = None
    unit: str | None = None
    description: str = ""


class FeatureContract(BaseModel):
    """Versioned feature schema. ``positive_class`` is explicit: label 1 means fraud."""

    name: str
    version: int
    positive_class: int = 1
    positive_label: str = "fraud"
    segment_field: str = "source"
    fields: list[FieldSpec]
    source_contracts: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def model_inputs(self) -> list[str]:
        return [f.name for f in self.fields if f.model_input]

    def field(self, name: str) -> FieldSpec | None:
        return next((f for f in self.fields if f.name == name), None)

    def numeric_fields(self) -> list[str]:
        return [f.name for f in self.fields if f.type in ("number", "integer")]

    def categorical_fields(self) -> list[str]:
        return [f.name for f in self.fields if f.type == "category"]


SOURCES = ["src_a", "src_b", "src_c", "src_d", "src_e"]
CHANNELS = ["web", "app", "pos"]


def transaction_contract() -> FeatureContract:
    return FeatureContract(
        name="card_transactions",
        version=1,
        fields=[
            FieldSpec(
                name="amount",
                type="number",
                min=0.0,
                max=1_000_000.0,
                unit="USD (major units)",
                description="Reported transaction amount. Model input via log1p.",
            ),
            FieldSpec(
                name="amount_unit",
                type="category",
                model_input=False,
                categories=["major", "minor"],
                description="Upstream unit declaration from the source system (major=dollars, minor=cents).",
            ),
            FieldSpec(
                name="account_age_days", type="number", min=0.0, max=20_000.0, nullable=True, unit="days"
            ),
            FieldSpec(
                name="txn_velocity_24h", type="integer", min=0, max=500, nullable=True, unit="transactions"
            ),
            FieldSpec(name="merchant_risk", type="number", min=0.0, max=1.0, nullable=True, unit="score"),
            FieldSpec(name="device_trust", type="number", min=0.0, max=1.0, nullable=True, unit="score"),
            FieldSpec(name="channel", type="category", categories=CHANNELS),
            FieldSpec(
                name="session_noise",
                type="number",
                min=-50.0,
                max=50.0,
                nullable=True,
                unit="z",
                description="Model input with no relationship to the target (non-predictive by construction).",
            ),
            FieldSpec(
                name="ui_latency_ms",
                type="number",
                min=0.0,
                max=600_000.0,
                nullable=True,
                model_input=False,
                unit="ms",
                description="Logged for monitoring only; excluded from model input.",
            ),
            FieldSpec(
                name="source",
                type="category",
                model_input=False,
                categories=SOURCES,
                description="Upstream source system. Segment field; not a model input.",
            ),
        ],
        source_contracts={s: {"amount_unit": "major"} for s in SOURCES},
    )
