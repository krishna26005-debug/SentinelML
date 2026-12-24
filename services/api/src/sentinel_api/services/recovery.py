"""Recovery evaluation, approval and rollback.

Protocol (docs/recovery.md): validation-based selection at decision time T_d using only
outcomes visible at T_d; the choice is frozen (hash) and then confirmed on a forward block
of future rows once their outcomes arrive. Approval requires: candidate eligible on
validation, forward test complete and confirming (paired AP delta lower bound > 0), and
the serving deployment unchanged since the evaluation (no stale candidates).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pandas as pd
from sentinel_core.investigate.investigator import RepairProposal
from sentinel_core.model.train import TrainedModel
from sentinel_core.repair.candidates import (
    CandidateKind,
    RecoveryPolicy,
    build_candidates,
    evaluate_on,
    freeze_hash,
    split_blocks,
)
from sentinel_core.repair.candidates import select as select_winner
from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel_api.errors import ApiError
from sentinel_api.models import (
    Alert,
    ApprovalDecision,
    CandidateEvaluation,
    Incident,
    ModelVersion,
    PipelineVersion,
    PredictionEvent,
    Project,
)
from sentinel_api.services import audit, registry
from sentinel_api.services import monitoring as mon
from sentinel_api.services.investigation import build_incident_report

PROBE_DEFAULT = {
    "amount": 42.0,
    "amount_unit": "major",
    "account_age_days": 400.0,
    "txn_velocity_24h": 2,
    "merchant_risk": 0.3,
    "device_trust": 0.7,
    "channel": "web",
    "session_noise": 0.0,
    "ui_latency_ms": 200.0,
    "source": "src_a",
}


def _strip(res: dict[str, Any]) -> dict[str, Any]:
    from sentinel_core.bench.offline import _strip as core_strip

    return mon._clean(core_strip(res))


def primary_labels(labels: pd.DataFrame) -> pd.DataFrame:
    """Latest primary outcome per prediction. Audit outcomes never enter recovery: they measure the labels,
    they do not replace them."""
    lab = labels[labels["source"] != "audit"] if "source" in labels.columns else labels
    lab = lab.sort_values("arrived_at").drop_duplicates("prediction_id", keep="last")
    return lab.drop(columns=["source"], errors="ignore")


def run_evaluation(db: Session, ev: CandidateEvaluation) -> None:
    """Validation phase (worker job). Trains candidates, selects on validation, freezes."""
    project = db.get(Project, ev.project_id)
    assert project is not None
    policy = RecoveryPolicy.model_validate(ev.policy)
    t_d = ev.decision_time
    preds, labels = mon.load_frames(db, project, until=t_d)
    lab = primary_labels(labels)
    joined = preds.merge(lab, on="prediction_id", how="left")
    change_est = None
    if ev.incident_id:
        first = db.scalar(
            select(Alert.first_seen).where(Alert.incident_id == ev.incident_id).order_by(Alert.first_seen)
        )
        if first is not None:
            cfg_w = project.monitoring_config.get("window_seconds", 36000)
            change_est = pd.Timestamp(first) - pd.Timedelta(seconds=cfg_w)
    blocks = split_blocks(joined, pd.Timestamp(t_d), policy, change_est)
    serving_pv = db.get(PipelineVersion, ev.serving_pipeline_version_id)
    assert serving_pv is not None
    servable = registry.load_servable(db, serving_pv)
    repair = None
    report = None
    if ev.incident_id:
        inc = db.get(Incident, ev.incident_id)
        assert inc is not None
        report = build_incident_report(db, project, inc, t_d)
        if report.repair is not None:
            repair = RepairProposal.model_validate(report.repair.model_dump()).step
    cands = build_candidates(
        blocks,
        servable["spec"],
        servable["estimator"],
        servable["features"],
        float(servable["threshold"]),
        repair,
        policy,
        seed=ev.id,
    )
    val = evaluate_on(blocks["val"], cands, policy, seed=ev.id) if len(blocks["val"]) else {}
    n_pos = int(blocks["val"]["label"].sum()) if len(blocks["val"]) else 0
    sel = (
        select_winner(val, policy, len(blocks["val"]), n_pos)
        if val
        else {
            "winner": "no_change",
            "rationale": "insufficient evidence: no labelled validation rows",
            "verdicts": {},
        }
    )
    serving_mv = db.get(ModelVersion, serving_pv.model_version_id)
    assert serving_mv is not None
    cand_info: dict[str, Any] = {}
    for c in cands:
        info: dict[str, Any] = {
            "lineage": mon._clean(c.lineage),
            "abstained": c.abstained,
            "threshold": c.threshold,
        }
        if c.kind == "no_change":
            info["pipeline_version_id"] = serving_pv.id
        elif not c.abstained and c.kind == "data_correction":
            pv = registry.create_pipeline(
                db, project, serving_mv, c.spec, parent_id=serving_pv.id, evaluation_id=ev.id
            )
            info["pipeline_version_id"] = pv.id
        elif not c.abstained:
            tm = TrainedModel(
                family=c.lineage["family"],
                estimator=c.estimator,
                threshold=c.threshold,
                features=c.features,
                train_rows=c.lineage.get("train_rows", 0),
                val_rows=0,
                train_checksum="",
                val_metrics={},
                params={"evaluation_id": ev.id},
            )
            mv = registry.register_internal_model(
                db,
                project,
                tm,
                name=f"{c.kind} (evaluation {ev.id})",
                importance={},
                lineage={
                    "parent_model_version": serving_mv.version,
                    "evaluation_id": ev.id,
                    "kind": c.kind,
                    "training_cutoff": t_d.isoformat(),
                    **mon._clean(c.lineage),
                },
                training_cutoff=t_d,
            )
            pv = registry.create_pipeline(
                db, project, mv, c.spec, parent_id=serving_pv.id, evaluation_id=ev.id
            )
            info["pipeline_version_id"] = pv.id
        cand_info[c.kind] = info
    interval = _event_interval(db, project)
    ev.candidates = cand_info
    ev.validation = {
        "blocks": {
            "train_rows": len(blocks["train"]),
            "val_rows": len(blocks["val"]),
            "val_positives": n_pos,
            "restricted_to_change": blocks["restricted_to_change"],
            "val_span": _span(blocks["val"]),
            "train_span": _span(blocks["train"]),
        },
        "results": _strip(val),
        "investigation": report.model_dump(mode="json") if report else None,
    }
    ev.selection = mon._clean(sel)
    ev.frozen_hash = freeze_hash(sel, {k: v["lineage"] for k, v in cand_info.items()})
    ev.forward_end = t_d + timedelta(seconds=interval * policy.forward_events)
    ev.status = "forward_pending"


def _span(df: pd.DataFrame) -> list[str] | None:
    if not len(df):
        return None
    return [str(df["event_time"].min()), str(df["event_time"].max())]


def _event_interval(db: Session, project: Project) -> float:
    rows = db.execute(
        select(PredictionEvent.event_time)
        .where(PredictionEvent.project_id == project.id)
        .order_by(PredictionEvent.event_time)
        .limit(2)
    ).all()
    if len(rows) == 2:
        return max((rows[1][0] - rows[0][0]).total_seconds(), 1.0)
    return 36.0


def try_forward(db: Session, ev: CandidateEvaluation, now: datetime, min_coverage: float = 0.95) -> bool:
    """Score the frozen candidates once on the forward block when its outcomes have arrived."""
    if ev.status != "forward_pending" or ev.forward_end is None or now < ev.forward_end:
        return False
    project = db.get(Project, ev.project_id)
    assert project is not None
    policy = RecoveryPolicy.model_validate(ev.policy)
    preds, labels = mon.load_frames(db, project, until=now)
    fwd = preds[(preds["event_time"] > ev.decision_time) & (preds["event_time"] <= ev.forward_end)]
    lab = primary_labels(labels)
    fwd = fwd.merge(lab, on="prediction_id", how="left")
    if not len(fwd):
        return False
    cov = float(fwd["label"].notna().mean())
    if cov < min_coverage:
        ev.forward = {
            "status": "waiting_for_outcomes",
            "coverage": cov,
            "n": len(fwd),
            "as_of": now.isoformat(),
        }
        return False
    fwd = fwd[fwd["label"].notna()]
    cands = _rebuild_candidates(db, ev)
    res = evaluate_on(fwd, cands, policy, seed=ev.id + 1)
    ev.forward = {
        "status": "complete",
        "coverage": cov,
        "n": len(fwd),
        "positives": int(fwd["label"].sum()),
        "span": _span(fwd),
        "results": _strip(res),
        "scored_at": now.isoformat(),
        "frozen_hash_checked": ev.frozen_hash,
    }
    ev.status = "complete"
    return True


def _rebuild_candidates(db: Session, ev: CandidateEvaluation) -> list[Any]:
    from sentinel_core.repair.candidates import Candidate

    out = []
    for kind, info in ev.candidates.items():
        if info.get("abstained") or not info.get("pipeline_version_id"):
            continue
        pv = db.get(PipelineVersion, info["pipeline_version_id"])
        assert pv is not None
        s = registry.load_servable(db, pv)
        out.append(
            Candidate(
                cast(CandidateKind, kind),
                s["spec"],
                s["estimator"],
                s["features"],
                float(s["threshold"]),
                False,
                info["lineage"],
            )
        )
    return out


def approval_status(db: Session, ev: CandidateEvaluation, candidate: str) -> dict[str, Any]:
    reasons = []
    verdict = (ev.selection.get("verdicts") or {}).get(candidate)
    if candidate == "no_change":
        reasons.append("no_change keeps the serving pipeline; record a rejection instead of an activation")
    if verdict is None:
        reasons.append("unknown candidate")
    elif not verdict.get("eligible"):
        reasons += [f"validation: {r}" for r in verdict.get("reasons", [])]
    if candidate != ev.selection.get("winner"):
        reasons.append(
            f"not the frozen winner ({ev.selection.get('winner')}); the forward test only confirms the frozen choice"
        )
    if ev.status != "complete":
        reasons.append("forward test not complete: waiting for outcomes on future rows")
    else:
        fr = (ev.forward.get("results") or {}).get(candidate) or {}
        d = fr.get("ap_delta_vs_no_change") or {}
        if d.get("ci_low") is None or d["ci_low"] <= 0:
            reasons.append("forward test did not confirm an improvement (paired AP delta lower bound ≤ 0)")
    dep = registry.get_deployment(db, ev.project_id)
    if dep.revision != ev.serving_revision or dep.pipeline_version_id != ev.serving_pipeline_version_id:
        reasons.append("stale: the serving deployment changed after this evaluation")
    return {"eligible": not reasons, "reasons": reasons, "deployment_revision": dep.revision}


def approve(
    db: Session,
    ev: CandidateEvaluation,
    candidate: str,
    reason: str,
    actor: str,
    expected_revision: int,
    clock: datetime | None,
    request_id: str | None,
) -> ApprovalDecision:
    st = approval_status(db, ev, candidate)
    if not st["eligible"]:
        raise ApiError(409, "candidate_not_eligible", "Candidate cannot be approved", st["reasons"])
    project = db.get(Project, ev.project_id)
    assert project is not None
    target = db.get(PipelineVersion, ev.candidates[candidate]["pipeline_version_id"])
    assert target is not None
    dep, before, verification = registry.activate(
        db, project, target, expected_revision, actor, clock, PROBE_DEFAULT
    )
    dec = ApprovalDecision(
        project_id=project.id,
        evaluation_id=ev.id,
        action="approve",
        candidate=candidate,
        reason=reason,
        actor=actor,
        from_pipeline_version_id=dep.previous_pipeline_version_id,
        to_pipeline_version_id=target.id,
        revision_before=before,
        revision_after=dep.revision,
        verification=verification,
        clock=clock,
    )
    db.add(dec)
    if ev.incident_id:
        inc = db.get(Incident, ev.incident_id)
        if inc is not None:
            inc.status = "mitigated"
    audit.record(
        db,
        project.workspace_id,
        actor,
        "deployment.approve",
        f"project:{project.id}",
        {
            "evaluation": ev.id,
            "candidate": candidate,
            "reason": reason,
            "to": f"p{target.version}",
            "revision": dep.revision,
        },
        request_id,
    )
    return dec


def reject(
    db: Session,
    ev: CandidateEvaluation,
    candidate: str,
    reason: str,
    actor: str,
    clock: datetime | None,
    request_id: str | None,
) -> ApprovalDecision:
    project = db.get(Project, ev.project_id)
    assert project is not None
    dep = registry.get_deployment(db, project.id)
    dec = ApprovalDecision(
        project_id=project.id,
        evaluation_id=ev.id,
        action="reject",
        candidate=candidate,
        reason=reason,
        actor=actor,
        from_pipeline_version_id=dep.pipeline_version_id,
        to_pipeline_version_id=dep.pipeline_version_id,
        revision_before=dep.revision,
        revision_after=dep.revision,
        verification={},
        clock=clock,
    )
    db.add(dec)
    audit.record(
        db,
        project.workspace_id,
        actor,
        "deployment.reject",
        f"project:{project.id}",
        {"evaluation": ev.id, "candidate": candidate, "reason": reason},
        request_id,
    )
    return dec


def rollback(
    db: Session,
    project: Project,
    reason: str,
    actor: str,
    expected_revision: int,
    clock: datetime | None,
    request_id: str | None,
) -> ApprovalDecision:
    dep = registry.get_deployment(db, project.id, lock=True)
    if dep.previous_pipeline_version_id is None:
        raise ApiError(409, "nothing_to_roll_back", "No previous pipeline version is recorded")
    target = db.get(PipelineVersion, dep.previous_pipeline_version_id)
    assert target is not None
    dep, before, verification = registry.activate(
        db, project, target, expected_revision, actor, clock, PROBE_DEFAULT
    )
    dec = ApprovalDecision(
        project_id=project.id,
        evaluation_id=None,
        action="rollback",
        candidate=None,
        reason=reason,
        actor=actor,
        from_pipeline_version_id=dep.previous_pipeline_version_id,
        to_pipeline_version_id=target.id,
        revision_before=before,
        revision_after=dep.revision,
        verification=verification,
        clock=clock,
    )
    db.add(dec)
    audit.record(
        db,
        project.workspace_id,
        actor,
        "deployment.rollback",
        f"project:{project.id}",
        {"reason": reason, "to": f"p{target.version}", "revision": dep.revision},
        request_id,
    )
    return dec


def now_utc() -> datetime:
    return datetime.now(UTC)
