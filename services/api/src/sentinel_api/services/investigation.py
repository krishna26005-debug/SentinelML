"""Investigation service: builds the deterministic report from stored, as-of evidence.

Optional local LLM summary (off by default): only the *deterministic report's* evidence
statements are sent (never raw rows); the reply is validated — any evidence id it cites
must exist and every number it contains must appear in the evidence — otherwise the
deterministic summary is kept and the rejection reason is reported.
"""

from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime
from typing import Any

from sentinel_core.investigate.investigator import (
    InvestigationContext,
    InvestigationReport,
    build_report,
    evidence_time,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel_api.models import Incident, ModelVersion, Project
from sentinel_api.services import monitoring as mon
from sentinel_api.settings import get_settings


def build_incident_report(
    db: Session, project: Project, incident: Incident, as_of: datetime
) -> InvestigationReport:
    # Evidence comes from the incident's active period, as known at the cursor (see evidence_time).
    alerts = [a for a in mon.alerts_as_of(db, project, as_of) if a.incident_id == incident.id]
    activity, cps = mon.alert_activity_as_of(db, project, as_of)
    t_ev = evidence_time(
        as_of, [(a.type, a.first_seen, activity.get(a.key, a.first_seen)) for a in alerts], cps
    )
    cp = mon.checkpoint_as_of(db, project, t_ev)
    mv = db.scalar(
        select(ModelVersion).where(ModelVersion.project_id == project.id).order_by(ModelVersion.version)
    )
    ref, _ = mon.load_reference(db, project)
    ctx = InvestigationContext(
        as_of=cp["as_of"] if cp else as_of.isoformat(),
        model_version=f"m{mv.version}" if mv else None,
        model_inputs=list(mv.features) if mv else [],
        feature_importance=dict(mv.feature_importance or {}) if mv else {},
        trailing=cp["trailing"] if cp else {"integrity": [], "drift": {}, "outcomes": {}},
        windows=mon.windows_as_of(db, project, as_of),
        alerts=[
            {
                "key": a.key,
                "type": a.type,
                "severity": a.severity,
                "title": a.title,
                "segment": a.segment,
                "feature": a.feature,
                "evidence": a.evidence,
                "first_seen": a.first_seen.isoformat(),
            }
            for a in alerts
        ],
        reference_metrics=ref.metrics,
    )
    report = build_report(ctx)
    s = get_settings()
    if s.local_llm_url:
        summary, note = local_llm_summary(report, s.local_llm_url, s.local_llm_model)
        if summary is not None:
            report.llm_summary = summary
            report.mode = "deterministic+local_llm_summary"
        else:
            report.llm_summary = None
            report.summary += f"\n[local LLM summary rejected or unavailable: {note}]"
    return report


NUM = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?")


def validate_llm_text(text: str, report: InvestigationReport) -> str | None:
    """Return None if valid, else a reason. Unknown evidence ids and unsupported numbers are rejected."""
    ids = set(re.findall(r"ev:[\w:.\-|*#]+", text))
    known = {e.id for e in report.evidence}
    unknown = ids - known
    if unknown:
        return f"unknown evidence reference {sorted(unknown)[0]}"
    allowed_text = " ".join([e.statement for e in report.evidence] + [h.title for h in report.hypotheses])
    allowed = {float(x) for x in NUM.findall(allowed_text)}
    for tok in NUM.findall(text):
        v = float(tok)
        if v not in allowed and not any(abs(v - a) < 1e-9 for a in allowed) and v not in (0.0, 1.0, 2.0, 3.0):
            return f"unsupported number {tok}"
    if re.search(r"\b(approve|activate|deploy|rollback|execute|run)\b", text, re.I):
        return "summary proposes an action; actions are not accepted from model text"
    return None


def local_llm_summary(
    report: InvestigationReport, url: str, model: str, timeout_s: float = 8.0
) -> tuple[str | None, str]:
    facts = [{"id": e.id, "statement": e.statement} for e in report.evidence[:30]]
    prompt = (
        "Summarise this ML incident for an engineer in at most 4 sentences. Use only the facts given. "
        "Cite evidence ids in brackets. Do not recommend actions.\n"
        + json.dumps({"diagnosis": report.diagnosis, "facts": facts})
    )
    body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    try:
        req = urllib.request.Request(
            url.rstrip("/") + "/api/generate", data=body, headers={"content-type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            data = json.loads(r.read().decode())
        text = str(data.get("response", "")).strip()
    except Exception as e:  # provider absent, timeout, malformed
        return None, f"provider unavailable ({type(e).__name__})"
    if not text:
        return None, "empty response"
    reason = validate_llm_text(text, report)
    if reason:
        return None, reason
    return text, "ok"


def report_markdown(project: Project, incident: Incident, report: InvestigationReport) -> str:
    lines = [
        f"# Incident #{incident.ordinal}: {incident.title}",
        "",
        f"- Project: {project.name} (id {project.id})",
        f"- Model version: {report.model_version}",
        f"- As of: {report.as_of}",
        f"- Report mode: {report.mode}",
        f"- Diagnosis: {report.diagnosis}",
        f"- Recommended action: {report.recommended_action} — {report.action_rationale}",
        "",
        "## Hypotheses",
        "",
    ]
    for h in report.hypotheses:
        lines += [
            f"### {h.title} — {h.status} (score {h.score:.2f})",
            f"- Supporting: {', '.join(h.supporting) or 'none'}",
            f"- Contradicting: {', '.join(h.contradicting) or 'none'}",
            f"- Limitation: {h.limitation}",
            f"- Next check: {h.next_check}",
            "",
        ]
    lines += [
        "## Evidence",
        "",
        "| id | statement | value | n | window | calculation |",
        "|---|---|---|---|---|---|",
    ]
    for e in report.evidence:
        win = " → ".join(x[:16] for x in (e.window or []) if x)
        val = "" if e.value is None else f"{e.value:.4g}"
        lines.append(f"| `{e.id}` | {e.statement} | {val} | {e.n or ''} | {win} | {e.calculation} |")
    if report.repair:
        lines += [
            "",
            "## Proposed repair",
            "",
            f"- {report.repair.step.model_dump()}",
            f"- Identifiable: {report.repair.identifiable} ({report.repair.identified_records} records)",
            f"- Rationale: {report.repair.rationale}",
        ]
    lines += ["", "Reproduce: GET /v1/incidents/{id}/report?as_of=" + report.as_of]
    return "\n".join(lines)


def to_dict(report: InvestigationReport) -> dict[str, Any]:
    return report.model_dump(mode="json")
