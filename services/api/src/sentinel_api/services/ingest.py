"""Prediction and outcome ingestion — the single path for SDK, HTTP and demo data.

Rules (docs/api.md#ingestion):
* Batches are limited to ``max_batch_records``; each record is validated independently
  and errors are returned per record with stable codes; valid records are stored.
* Numeric values must be finite. Required contract fields must be present.
  Out-of-range values and unseen categories are *accepted* and surface as integrity
  findings (so monitoring can see them); type errors are rejected.
* Idempotency: a repeated prediction_id with an identical payload is a no-op
  (``duplicate``); a repeated id with a different payload is rejected (``conflicting_id``).
* Outcomes: label must be 0/1. A repeated (prediction_id, arrived_at) is a no-op. A later
  arrival for the same prediction is a correction; as-of reads use the latest arrival ≤ t.
  Outcomes for unknown predictions are rejected (``unknown_prediction``).
* Outcome ``source``: ``primary`` (default) or ``audit``. An audit outcome is an independent second labelling
  of a sample; it is stored alongside the primary outcome, compared with it, and never treated as a correction.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sentinel_core.schema import FeatureContract
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sentinel_api.models import OutcomeEvent, PredictionEvent, Project


class PredictionIn(BaseModel):
    prediction_id: str = Field(min_length=1, max_length=128)
    event_time: datetime
    features: dict[str, Any]
    score: float
    decision: int | None = None
    threshold: float | None = None
    model_version: str = Field(min_length=1, max_length=64)
    pipeline_version: str | None = None
    observed_at: datetime | None = None


class OutcomeIn(BaseModel):
    prediction_id: str = Field(min_length=1, max_length=128)
    label: int
    arrived_at: datetime | None = None
    source: Literal["primary", "audit"] = "primary"


class RecordError(BaseModel):
    index: int
    prediction_id: str | None
    code: str
    message: str
    field: str | None = None


class IngestResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: int
    errors: list[RecordError]
    warnings: list[RecordError] = Field(default_factory=list)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def validate_features(
    feats: dict[str, Any], contract: FeatureContract
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    errors, warnings = [], []
    for f in contract.fields:
        if f.name not in feats:
            if f.required:
                errors.append(("missing_field", f.name, f"required field '{f.name}' is missing"))
            continue
        v = feats[f.name]
        if v is None:
            if not f.nullable:
                errors.append(("null_not_allowed", f.name, f"'{f.name}' must not be null"))
            continue
        if f.type in ("number", "integer"):
            if not _finite(v):
                errors.append(
                    (
                        "non_finite" if isinstance(v, float) else "type_error",
                        f.name,
                        f"'{f.name}' must be a finite number",
                    )
                )
                continue
            if f.type == "integer" and float(v) != int(v):
                errors.append(("type_error", f.name, f"'{f.name}' must be an integer"))
                continue
            if (f.min is not None and v < f.min) or (f.max is not None and v > f.max):
                warnings.append(("out_of_range", f.name, f"'{f.name}'={v} outside [{f.min}, {f.max}]"))
        elif f.type in ("category", "string"):
            if not isinstance(v, str):
                errors.append(("type_error", f.name, f"'{f.name}' must be a string"))
                continue
            if f.categories and v not in f.categories:
                warnings.append(("unseen_category", f.name, f"'{f.name}'='{v[:40]}' not in contract"))
    unknown = set(feats) - {f.name for f in contract.fields}
    for u in sorted(unknown)[:5]:
        warnings.append(("unknown_field_dropped", u, f"field '{u}' is not in the contract and was dropped"))
    return errors, warnings


def payload_hash(r: PredictionIn) -> str:
    body = {
        "event_time": _aware(r.event_time).isoformat(),
        "features": r.features,
        "score": round(r.score, 12),
        "model_version": r.model_version,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:32]


def ingest_predictions(
    db: Session,
    project: Project,
    records: list[PredictionIn],
    now: datetime,
    default_threshold: float | None = None,
    max_records: int = 5000,
) -> IngestResult:
    from sentinel_api.errors import ApiError

    if len(records) > max_records:
        raise ApiError(413, "batch_too_large", f"batch of {len(records)} exceeds limit {max_records}")
    contract = FeatureContract.model_validate(project.contract)
    seg = contract.segment_field
    names = {f.name for f in contract.fields}
    errors: list[RecordError] = []
    warnings: list[RecordError] = []
    rows = []
    ids_seen: dict[str, str] = {}
    for i, r in enumerate(records):
        errs, warns = validate_features(r.features, contract)
        if not _finite(r.score) or not (0.0 <= r.score <= 1.0):
            errs.append(("invalid_score", "score", "score must be a finite probability in [0, 1]"))
        thr = r.threshold if r.threshold is not None else default_threshold
        if thr is None and r.decision is None:
            errs.append(
                ("missing_decision", "decision", "provide decision or threshold (frozen decision threshold)")
            )
        if r.decision is not None and r.decision not in (0, 1):
            errs.append(("invalid_decision", "decision", "decision must be 0 or 1"))
        if errs:
            errors += [
                RecordError(index=i, prediction_id=r.prediction_id, code=c, field=f, message=m)
                for c, f, m in errs
            ]
            continue
        warnings += [
            RecordError(index=i, prediction_id=r.prediction_id, code=c, field=f, message=m)
            for c, f, m in warns
        ]
        h = payload_hash(r)
        if r.prediction_id in ids_seen:
            if ids_seen[r.prediction_id] != h:
                errors.append(
                    RecordError(
                        index=i,
                        prediction_id=r.prediction_id,
                        code="conflicting_id",
                        message="prediction_id repeated in batch with a different payload",
                    )
                )
            continue
        ids_seen[r.prediction_id] = h
        decision = r.decision if r.decision is not None else int(r.score >= float(thr))  # type: ignore[arg-type]
        feats = {k: v for k, v in r.features.items() if k in names}
        rows.append(
            {
                "project_id": project.id,
                "prediction_id": r.prediction_id,
                "event_time": _aware(r.event_time),
                "observed_at": _aware(r.observed_at) if r.observed_at else now,
                "segment": str(feats.get(seg)) if feats.get(seg) is not None else None,
                "features": feats,
                "score": float(r.score),
                "decision": int(decision),
                "threshold": float(thr) if thr is not None else -1.0,
                "model_version": r.model_version,
                "pipeline_version": r.pipeline_version or "external",
                "schema_version": project.contract_version,
                "payload_hash": h,
                "ingested_at": datetime.now(UTC),
            }
        )
    accepted = dup = 0
    if rows:
        existing = dict(
            db.execute(
                select(PredictionEvent.prediction_id, PredictionEvent.payload_hash).where(
                    PredictionEvent.project_id == project.id,
                    PredictionEvent.prediction_id.in_([r["prediction_id"] for r in rows]),
                )
            ).all()
        )
        fresh = []
        for idx, row in enumerate(rows):
            old = existing.get(str(row["prediction_id"]))
            if old is None:
                fresh.append(row)
            elif old == row["payload_hash"]:
                dup += 1
            else:
                errors.append(
                    RecordError(
                        index=idx,
                        prediction_id=str(row["prediction_id"]),
                        code="conflicting_id",
                        message="prediction_id already stored with a different payload",
                    )
                )
        if fresh:
            res = db.execute(
                insert(PredictionEvent)
                .values(fresh)
                .on_conflict_do_nothing(index_elements=["project_id", "prediction_id"])
                .returning(PredictionEvent.prediction_id)
            )
            # count inserted rows via RETURNING: rowcount is -1 for multi-row INSERT .. ON CONFLICT
            accepted = len(res.fetchall())
            dup += len(fresh) - accepted  # concurrent duplicate inserts
    return IngestResult(
        accepted=accepted, duplicates=dup, rejected=len(errors), errors=errors[:500], warnings=warnings[:200]
    )


def ingest_outcomes(
    db: Session, project: Project, records: list[OutcomeIn], now: datetime, max_records: int = 5000
) -> IngestResult:
    from sentinel_api.errors import ApiError

    if len(records) > max_records:
        raise ApiError(413, "batch_too_large", f"batch of {len(records)} exceeds limit {max_records}")
    errors: list[RecordError] = []
    known = set(
        db.scalars(
            select(PredictionEvent.prediction_id).where(
                PredictionEvent.project_id == project.id,
                PredictionEvent.prediction_id.in_([r.prediction_id for r in records]),
            )
        )
    )
    rows = []
    for i, r in enumerate(records):
        if r.label not in (0, 1):
            errors.append(
                RecordError(
                    index=i,
                    prediction_id=r.prediction_id,
                    code="invalid_label",
                    message="label must be 0 or 1 (positive class = 1)",
                    field="label",
                )
            )
            continue
        if r.prediction_id not in known:
            errors.append(
                RecordError(
                    index=i,
                    prediction_id=r.prediction_id,
                    code="unknown_prediction",
                    message="no prediction with this id; send predictions first",
                )
            )
            continue
        rows.append(
            {
                "project_id": project.id,
                "prediction_id": r.prediction_id,
                "label": int(r.label),
                "arrived_at": _aware(r.arrived_at) if r.arrived_at else now,
                "source": r.source,
                "ingested_at": datetime.now(UTC),
            }
        )
    accepted = 0
    if rows:
        res = db.execute(
            insert(OutcomeEvent)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_outcome_arrival")
            .returning(OutcomeEvent.prediction_id)
        )
        accepted = len(res.fetchall())
    return IngestResult(
        accepted=accepted, duplicates=len(rows) - accepted, rejected=len(errors), errors=errors[:500]
    )
