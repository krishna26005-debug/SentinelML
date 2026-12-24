"""Typed response models (exported to OpenAPI → generated TypeScript)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

OverviewState = Literal["healthy", "degraded", "investigating", "insufficient_evidence", "empty", "mitigated"]


class ServiceState(BaseModel):
    name: str
    status: Literal["ok", "degraded", "down", "unknown"]
    detail: str
    checked_at: datetime


class StatusOut(BaseModel):
    mode: str
    version: str
    services: list[ServiceState]
    migration_revision: str | None
    queue: dict[str, int]


class WorkspaceOut(BaseModel):
    id: int
    slug: str
    name: str
    kind: str
    role: str | None
    project_count: int


class ProjectOut(BaseModel):
    id: int
    workspace_id: int
    slug: str
    name: str
    description: str
    positive_label: str
    clock: str
    run_id: int | None
    created_at: datetime
    serving: str | None
    latest_as_of: datetime | None


class MetricValue(BaseModel):
    value: float | None
    reason: str | None = None
    raw_value: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    k: int | None = None
    n: int | None = None


class TimelinePoint(BaseModel):
    start: datetime
    end: datetime
    partial: bool
    revision_as_of: datetime
    n: int
    coverage: MetricValue
    positives: int
    mature: bool
    maturity_reason: str | None
    precision: MetricValue
    recall: MetricValue
    fpr: MetricValue
    average_precision: MetricValue
    mean_score: float | None
    predicted_positive_rate: float | None
    drift_max_model_input: float | None
    drift_max_feature: str | None
    drift_effects: dict[str, float | None]
    score_drift: float | None
    integrity_violations: int
    model_versions: list[str]
    pipeline_versions: list[str]
    segments: dict[str, Any]


class ReferenceValues(BaseModel):
    precision: float | None
    recall: float | None
    fpr: float | None
    average_precision: float | None
    threshold: float
    n: int
    period: list[str | None]
    drift_cutoff: float


class AlertOut(BaseModel):
    id: int
    key: str
    type: str
    severity: str
    title: str
    feature: str | None
    segment: str | None
    first_seen: datetime
    evidence: dict[str, Any]
    coverage_at_alert: dict[str, Any]
    incident_id: int | None


class IncidentOut(BaseModel):
    id: int
    project_id: int
    project_name: str
    ordinal: int
    title: str
    severity: str
    status: str
    first_seen: datetime
    last_seen: datetime
    active: bool = Field(
        description="an alert condition in this incident held at the latest checkpoint at or before as_of"
    )
    owner: str | None
    alert_count: int
    alert_types: list[str]
    evidence_status: str
    impact: str
    next_action: str
    model_version: str | None


class TimelineOut(BaseModel):
    project_id: int
    as_of: datetime
    latest: datetime
    is_latest: bool
    clock: str
    window_seconds: int
    checkpoint_seconds: int
    origin: datetime | None
    points: list[TimelinePoint]
    reference: ReferenceValues
    checkpoints: list[datetime]
    alerts: list[AlertOut]
    deployments: list[dict[str, Any]]
    outcome_coverage_trailing: MetricValue | None


class StripItem(BaseModel):
    key: str
    label: str
    value: float | None
    display: str
    unit: str
    denominator: str
    comparison: str
    status: Literal["ok", "warn", "fail", "unknown"]


class OverviewOut(BaseModel):
    project: ProjectOut
    as_of: datetime
    latest: datetime
    is_latest: bool
    model_label: str | None
    pipeline_label: str | None
    pipeline_description: str | None
    state: OverviewState
    sentence: str
    primary_action: dict[str, Any]
    strip: list[StripItem]
    focus_incident: IncidentOut | None
    top_features: list[dict[str, Any]]
    affected_segment: dict[str, Any] | None
    run: dict[str, Any] | None


class RunOut(BaseModel):
    id: int
    workspace_id: int
    project_id: int | None
    job_id: int | None
    scenario: str
    label: str
    seed: int
    config: dict[str, Any]
    config_hash: str
    status: str
    speed: float
    clock: datetime | None
    clock_end: datetime | None
    start_time: datetime | None
    progress: dict[str, Any]
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    job_status: str | None


class JobOut(BaseModel):
    id: int
    kind: str
    status: str
    attempts: int
    max_attempts: int
    progress: dict[str, Any]
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class ModelVersionOut(BaseModel):
    id: int
    version: int
    label: str
    name: str
    family: str
    origin: str
    artifact_sha256: str | None
    features: list[str]
    threshold: float | None
    train_rows: int | None
    train_checksum: str | None
    training_cutoff: datetime | None
    val_metrics: dict[str, Any]
    feature_importance: dict[str, Any]
    lineage: dict[str, Any]
    created_at: datetime


class PipelineOut(BaseModel):
    id: int
    version: int
    label: str
    model_version_id: int
    model_label: str
    description: str
    spec: dict[str, Any]
    spec_hash: str
    parent_id: int | None
    created_from_evaluation_id: int | None
    created_at: datetime
    serving: bool


class DeploymentOut(BaseModel):
    project_id: int
    environment: str
    pipeline: PipelineOut
    previous_pipeline: PipelineOut | None
    revision: int
    activated_at: datetime
    activated_at_clock: datetime | None
    activated_by: str


class EvaluationOut(BaseModel):
    id: int
    project_id: int
    incident_id: int | None
    status: str
    decision_time: datetime
    forward_end: datetime | None
    policy: dict[str, Any]
    policy_hash: str
    serving_pipeline_version_id: int
    serving_revision: int
    candidates: dict[str, Any]
    validation: dict[str, Any]
    selection: dict[str, Any]
    frozen_hash: str | None
    forward: dict[str, Any]
    created_at: datetime
    approval: dict[str, Any]
    decisions: list[dict[str, Any]]


class DecisionIn(BaseModel):
    candidate: str
    reason: str = Field(min_length=8, max_length=2000)
    expected_revision: int


class RollbackIn(BaseModel):
    reason: str = Field(min_length=8, max_length=2000)
    expected_revision: int


class AuditOut(BaseModel):
    id: int
    actor: str
    action: str
    target: str
    details: dict[str, Any]
    created_at: datetime
    request_id: str | None


class Page(BaseModel):
    next_cursor: int | None
