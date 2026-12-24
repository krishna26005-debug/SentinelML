"""Persistence schema. Times are timezone-aware UTC.

Event-time columns (event_time, observed_at, arrived_at, as_of, first_seen) are in
the project's clock: wall clock for live projects, the replay clock for simulated
runs. ``created_at`` columns are always wall-clock. docs/data-model.md explains each
table and the as-of rules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sentinel_api.db import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


def ts(nullable: bool = False, **kw: Any) -> Any:
    return mapped_column(DateTime(timezone=True), nullable=nullable, **kw)


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))  # demo | private
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = ts(default=utcnow)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "workspace_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))  # viewer | operator | approver


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    key_hash: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[list[str]] = mapped_column(JSONType)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(320))
    created_at: Mapped[datetime] = ts(default=utcnow)
    revoked_at: Mapped[datetime | None] = ts(nullable=True)
    last_used_at: Mapped[datetime | None] = ts(nullable=True)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    task: Mapped[str] = mapped_column(String(32), default="binary_classification")
    positive_class: Mapped[int] = mapped_column(Integer, default=1)
    positive_label: Mapped[str] = mapped_column(String(64), default="positive")
    contract: Mapped[dict[str, Any]] = mapped_column(JSONType)
    contract_version: Mapped[int] = mapped_column(Integer, default=1)
    clock: Mapped[str] = mapped_column(String(16), default="wall")  # wall | replay
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    monitoring_config: Mapped[dict[str, Any]] = mapped_column(JSONType)
    window_origin: Mapped[datetime | None] = ts(nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class ModelVersion(Base):
    __tablename__ = "model_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(120))
    family: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16))  # internal (trusted, servable) | external (monitor only)
    artifact_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    artifact_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    features: Mapped[list[str]] = mapped_column(JSONType)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    train_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    train_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    training_cutoff: Mapped[datetime | None] = ts(nullable=True)
    val_metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    feature_importance: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    lineage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = ts(default=utcnow)


class PipelineVersion(Base):
    __tablename__ = "pipeline_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    model_version_id: Mapped[int] = mapped_column(ForeignKey("model_versions.id"))
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType)
    spec_hash: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_versions.id"), nullable=True)
    created_from_evaluation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class Deployment(Base):
    """Internal sandbox serving slot. ``revision`` is the optimistic-concurrency token."""

    __tablename__ = "deployments"
    __table_args__ = (UniqueConstraint("project_id", "environment"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    environment: Mapped[str] = mapped_column(String(32), default="sandbox")
    pipeline_version_id: Mapped[int] = mapped_column(ForeignKey("pipeline_versions.id"))
    previous_pipeline_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("pipeline_versions.id"), nullable=True
    )
    revision: Mapped[int] = mapped_column(Integer, default=1)
    activated_at: Mapped[datetime] = ts(default=utcnow)
    activated_at_clock: Mapped[datetime | None] = ts(nullable=True)
    activated_by: Mapped[str] = mapped_column(String(320), default="system")


class ReferenceSnapshot(Base):
    __tablename__ = "reference_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    model_version_id: Mapped[int | None] = mapped_column(ForeignKey("model_versions.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSONType)
    n_rows: Mapped[int] = mapped_column(Integer)
    period_start: Mapped[datetime | None] = ts(nullable=True)
    period_end: Mapped[datetime | None] = ts(nullable=True)
    checksum: Mapped[str] = mapped_column(String(64))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class PredictionEvent(Base):
    __tablename__ = "prediction_events"
    __table_args__ = (
        UniqueConstraint("project_id", "prediction_id"),
        Index("ix_pred_project_event_time", "project_id", "event_time"),
        Index("ix_pred_project_observed", "project_id", "observed_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    prediction_id: Mapped[str] = mapped_column(String(128))
    event_time: Mapped[datetime] = ts()
    observed_at: Mapped[datetime] = ts()
    segment: Mapped[str | None] = mapped_column(String(128), nullable=True)
    features: Mapped[dict[str, Any]] = mapped_column(JSONType)
    score: Mapped[float] = mapped_column(Float)
    decision: Mapped[int] = mapped_column(Integer)
    threshold: Mapped[float] = mapped_column(Float)
    model_version: Mapped[str] = mapped_column(String(64))
    pipeline_version: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[int] = mapped_column(Integer)
    payload_hash: Mapped[str] = mapped_column(String(32))
    ingested_at: Mapped[datetime] = ts(default=utcnow)


class OutcomeEvent(Base):
    __tablename__ = "outcome_events"
    __table_args__ = (
        UniqueConstraint("project_id", "prediction_id", "arrived_at", "source", name="uq_outcome_arrival"),
        CheckConstraint("source IN ('primary', 'audit')", name="ck_outcome_source"),
        Index("ix_outcome_project_arrived", "project_id", "arrived_at"),
        Index("ix_outcome_project_pred", "project_id", "prediction_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    prediction_id: Mapped[str] = mapped_column(String(128))
    label: Mapped[int] = mapped_column(Integer)
    arrived_at: Mapped[datetime] = ts()
    # "primary": the outcome feed monitoring and recovery use; "audit": an independent second labelling of a
    # sample, compared with the primary outcomes and never used as a correction
    source: Mapped[str] = mapped_column(String(16), default="primary", server_default="primary")
    ingested_at: Mapped[datetime] = ts(default=utcnow)


class Checkpoint(Base):
    """Trailing-window monitoring state at one as-of time (append-only)."""

    __tablename__ = "checkpoints"
    __table_args__ = (UniqueConstraint("project_id", "as_of"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[datetime] = ts()
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    config_version: Mapped[str] = mapped_column(String(32))
    serving_pipeline_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class MetricWindow(Base):
    """One revision of a tumbling window's metrics. Revisions are never overwritten,
    so the state 'as known at t' stays queryable after labels revise the window."""

    __tablename__ = "metric_windows"
    __table_args__ = (
        UniqueConstraint("project_id", "window_start", "as_of"),
        Index("ix_mw_project_asof", "project_id", "as_of"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    window_start: Mapped[datetime] = ts()
    window_end: Mapped[datetime] = ts()
    as_of: Mapped[datetime] = ts()
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONType)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (UniqueConstraint("project_id", "ordinal"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(
        String(24), default="open"
    )  # open|investigating|mitigated|resolved|dismissed
    first_seen: Mapped[datetime] = ts()
    last_seen: Mapped[datetime] = ts()
    owner: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        UniqueConstraint("project_id", "key"),
        Index("ix_alert_project_first", "project_id", "first_seen"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    key: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(300))
    feature: Mapped[str | None] = mapped_column(String(128), nullable=True)
    segment: Mapped[str | None] = mapped_column(String(128), nullable=True)
    first_seen: Mapped[datetime] = ts()
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONType)
    coverage_at_alert: Mapped[dict[str, Any]] = mapped_column(JSONType)
    config_version: Mapped[str] = mapped_column(String(32))


class Investigation(Base):
    __tablename__ = "investigations"
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    as_of: Mapped[datetime] = ts()
    mode: Mapped[str] = mapped_column(String(48))
    report: Mapped[dict[str, Any]] = mapped_column(JSONType)
    created_at: Mapped[datetime] = ts(default=utcnow)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_claim", "status", "run_after"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(48))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(
        String(16), default="queued"
    )  # queued|running|succeeded|failed|cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = ts(default=utcnow)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = ts(nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)
    started_at: Mapped[datetime | None] = ts(nullable=True)
    finished_at: Mapped[datetime | None] = ts(nullable=True)
    updated_at: Mapped[datetime] = ts(default=utcnow)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    seen_at: Mapped[datetime] = ts(default=utcnow)
    info: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)


class ExperimentRun(Base):
    __tablename__ = "experiment_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scenario: Mapped[str] = mapped_column(String(48))
    label: Mapped[str] = mapped_column(String(200))
    seed: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType)
    config_hash: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(
        String(16), default="queued"
    )  # queued|running|paused|finished|failed|cancelled
    speed: Mapped[float] = mapped_column(
        Float, default=200.0
    )  # events per wall-clock second; 0 = as fast as possible
    clock: Mapped[datetime | None] = ts(nullable=True)  # replay watermark (event time)
    clock_end: Mapped[datetime | None] = ts(nullable=True)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    # sealed generator truth + clean-twin summaries: read only by the experiment review endpoint
    truth: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    review: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)
    finished_at: Mapped[datetime | None] = ts(nullable=True)


class CandidateEvaluation(Base):
    __tablename__ = "candidate_evaluations"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), default="queued"
    )  # queued|validated|forward_pending|complete|failed
    decision_time: Mapped[datetime] = ts()
    forward_end: Mapped[datetime | None] = ts(nullable=True)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONType)
    policy_hash: Mapped[str] = mapped_column(String(32))
    serving_pipeline_version_id: Mapped[int] = mapped_column(ForeignKey("pipeline_versions.id"))
    serving_revision: Mapped[int] = mapped_column(Integer)
    candidates: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict
    )  # kind -> lineage + pipeline id
    validation: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    selection: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    frozen_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    forward: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = ts(default=utcnow)


class ApprovalDecision(Base):
    __tablename__ = "approval_decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    evaluation_id: Mapped[int | None] = mapped_column(ForeignKey("candidate_evaluations.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(16))  # approve | reject | rollback
    candidate: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(320))
    from_pipeline_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_pipeline_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verification: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    clock: Mapped[datetime | None] = ts(nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_ws_created", "workspace_id", "created_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    actor: Mapped[str] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(200))
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = ts(default=utcnow)
