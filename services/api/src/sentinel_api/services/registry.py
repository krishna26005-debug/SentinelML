"""Internal model registry and sandbox serving.

Only models trained by SentinelML itself (``origin='internal'``) are servable. Their
artifacts live under ``artifact_dir`` and are loaded only after the SHA-256 recorded at
registration matches. External models (registered via the SDK) are monitored only.

Activation is transactional and version-checked: the deployment row is locked
(``SELECT ... FOR UPDATE``), its ``revision`` must equal the caller's expected revision,
the target pipeline's artifact must load and produce a finite prediction on a probe
record, and only then is the row updated and committed. A concurrent second approval
sees a stale revision and fails with ``stale_revision``.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sentinel_core.model.pipeline import PipelineSpec
from sentinel_core.model.train import ArtifactIntegrityError, TrainedModel, load_artifact, save_artifact
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sentinel_api.errors import ApiError
from sentinel_api.models import Deployment, ModelVersion, PipelineVersion, Project
from sentinel_api.settings import get_settings

_cache: dict[tuple[int, str], dict[str, Any]] = {}
_lock = threading.Lock()


def spec_hash(spec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]


def register_internal_model(
    db: Session,
    project: Project,
    model: TrainedModel,
    name: str,
    importance: dict[str, float],
    lineage: dict[str, Any],
    training_cutoff: datetime | None = None,
) -> ModelVersion:
    settings = get_settings()
    path, digest = save_artifact(model, Path(settings.artifact_dir) / f"project-{project.id}")
    version = (
        db.scalar(select(func.max(ModelVersion.version)).where(ModelVersion.project_id == project.id)) or 0
    ) + 1
    mv = ModelVersion(
        project_id=project.id,
        version=version,
        name=name,
        family=model.family,
        origin="internal",
        artifact_path=str(path),
        artifact_sha256=digest,
        features=model.features,
        threshold=model.threshold,
        train_checksum=model.train_checksum,
        train_rows=model.train_rows,
        training_cutoff=training_cutoff,
        val_metrics=_jsonable(model.val_metrics),
        feature_importance=importance,
        lineage={**lineage, "params": model.params},
    )
    db.add(mv)
    db.flush()
    return mv


def register_external_model(
    db: Session,
    project: Project,
    name: str,
    features: list[str],
    threshold: float | None,
    lineage: dict[str, Any],
) -> ModelVersion:
    version = (
        db.scalar(select(func.max(ModelVersion.version)).where(ModelVersion.project_id == project.id)) or 0
    ) + 1
    mv = ModelVersion(
        project_id=project.id,
        version=version,
        name=name,
        family="external",
        origin="external",
        features=features,
        threshold=threshold,
        val_metrics={},
        feature_importance={},
        lineage=lineage,
    )
    db.add(mv)
    db.flush()
    return mv


def create_pipeline(
    db: Session,
    project: Project,
    mv: ModelVersion,
    spec: PipelineSpec,
    parent_id: int | None = None,
    evaluation_id: int | None = None,
) -> PipelineVersion:
    raw = spec.model_dump(mode="json")
    h = spec_hash({"spec": raw, "model": mv.id})
    existing = db.scalar(
        select(PipelineVersion).where(
            PipelineVersion.project_id == project.id, PipelineVersion.spec_hash == h
        )
    )
    if existing:
        return existing
    version = (
        db.scalar(select(func.max(PipelineVersion.version)).where(PipelineVersion.project_id == project.id))
        or 0
    ) + 1
    pv = PipelineVersion(
        project_id=project.id,
        version=version,
        model_version_id=mv.id,
        spec=raw,
        spec_hash=h,
        description=f"model v{mv.version} · {spec.describe()}",
        parent_id=parent_id,
        created_from_evaluation_id=evaluation_id,
    )
    db.add(pv)
    db.flush()
    return pv


def pipeline_label(pv: PipelineVersion) -> str:
    return f"p{pv.version}"


def model_label(mv: ModelVersion) -> str:
    return f"m{mv.version}"


def load_servable(db: Session, pv: PipelineVersion) -> dict[str, Any]:
    mv = db.get(ModelVersion, pv.model_version_id)
    if mv is None or mv.origin != "internal" or not mv.artifact_path or not mv.artifact_sha256:
        raise ApiError(
            409, "not_servable", "Only internally trained, registered models can be served in the sandbox"
        )
    key = (pv.id, mv.artifact_sha256)
    with _lock:
        if key in _cache:
            return _cache[key]
    try:
        obj = load_artifact(Path(mv.artifact_path), mv.artifact_sha256)
    except (ArtifactIntegrityError, FileNotFoundError, OSError) as e:
        raise ApiError(
            500, "artifact_load_failed", f"artifact for model v{mv.version} failed to load: {e}"
        ) from e
    servable = {
        "estimator": obj["estimator"],
        "features": obj["features"],
        "threshold": mv.threshold,
        "spec": PipelineSpec.model_validate(pv.spec),
        "model_label": model_label(mv),
        "pipeline_label": pipeline_label(pv),
        "pipeline_id": pv.id,
    }
    with _lock:
        _cache[key] = servable
    return servable


def serve(servable: dict[str, Any], df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    spec: PipelineSpec = servable["spec"]
    x, counts = spec.apply(df)
    scores = servable["estimator"].predict_proba(x[servable["features"]])[:, 1]
    return scores, (scores >= servable["threshold"]).astype(int), counts


def get_deployment(db: Session, project_id: int, lock: bool = False) -> Deployment:
    q = select(Deployment).where(Deployment.project_id == project_id, Deployment.environment == "sandbox")
    if lock:
        q = q.with_for_update()
    dep = db.scalar(q)
    if dep is None:
        raise ApiError(
            404, "no_deployment", "This project has no sandbox deployment (external models are monitor-only)"
        )
    return dep


def ensure_deployment(
    db: Session, project: Project, pv: PipelineVersion, clock: datetime | None
) -> Deployment:
    dep = db.scalar(select(Deployment).where(Deployment.project_id == project.id))
    if dep is None:
        dep = Deployment(
            project_id=project.id,
            environment="sandbox",
            pipeline_version_id=pv.id,
            revision=1,
            activated_at_clock=clock,
            activated_by="system",
        )
        db.add(dep)
        db.flush()
    return dep


def probe_prediction(db: Session, pv: PipelineVersion, probe: dict[str, Any]) -> dict[str, Any]:
    servable = load_servable(db, pv)
    s, d, counts = serve(servable, pd.DataFrame([probe]))
    if not np.isfinite(s).all():
        raise ApiError(500, "verification_failed", "probe prediction was not finite")
    return {
        "pipeline": servable["pipeline_label"],
        "model": servable["model_label"],
        "score": float(s[0]),
        "decision": int(d[0]),
        "normalized": counts,
        "probe": probe,
    }


def activate(
    db: Session,
    project: Project,
    target: PipelineVersion,
    expected_revision: int,
    actor: str,
    clock: datetime | None,
    probe: dict[str, Any],
) -> tuple[Deployment, int, dict[str, Any]]:
    """Version-checked activation inside the caller's transaction. Caller commits."""
    dep = get_deployment(db, project.id, lock=True)
    if dep.revision != expected_revision:
        raise ApiError(
            409,
            "stale_revision",
            f"deployment is at revision {dep.revision}, not {expected_revision}",
            {"current_revision": dep.revision},
        )
    if target.project_id != project.id:
        raise ApiError(404, "not_found", "pipeline not found")
    verification = probe_prediction(db, target, probe)  # raises before any change if the artifact cannot load
    before = dep.revision
    dep.previous_pipeline_version_id = dep.pipeline_version_id
    dep.pipeline_version_id = target.id
    dep.revision = before + 1
    dep.activated_at = datetime.now(UTC)
    dep.activated_at_clock = clock
    dep.activated_by = actor
    db.flush()
    return dep, before, verification


def _jsonable(d: Any) -> Any:
    return json.loads(json.dumps(d, default=float))
