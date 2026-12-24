"""Deterministic investigator.

Stages (each typed, each unit-tested):
  1. collect_evidence(context)      -> list[Evidence]
  2. rank_hypotheses(evidence, ctx) -> list[Hypothesis]
  3. propose_checks(hypotheses)     -> list[Check]
  4. propose_repair(hypotheses, ev) -> RepairProposal | None
  5. build_report(...)              -> InvestigationReport

The investigator sees only monitoring outputs visible at ``as_of`` (the same
checkpoint data the dashboard shows). It never receives generator truth, the
clean twin or simulator configuration. Shifted distributions are *supporting*
evidence only; the report states when a diagnosis is inconclusive.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from sentinel_core.metrics.classification import wilson_interval
from sentinel_core.model.pipeline import UnitNormalization

Action = Literal[
    "wait_for_labels",
    "evaluate_data_correction",
    "evaluate_retraining",
    "no_model_change",
    "fix_upstream",
    "monitor",
]


class Evidence(BaseModel):
    id: str
    kind: str
    statement: str
    value: float | None = None
    n: int | None = None
    window: list[str] | None = None
    calculation: str
    model_version: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class Hypothesis(BaseModel):
    id: str
    cause: str
    title: str
    score: float
    status: Literal["supported", "plausible", "weak", "contradicted"]
    supporting: list[str]
    contradicting: list[str]
    limitation: str
    next_check: str
    feature: str | None = None
    segment: str | None = None


class Check(BaseModel):
    hypothesis_id: str
    description: str


class RepairProposal(BaseModel):
    kind: Literal["unit_normalization"]
    step: UnitNormalization
    identifiable: bool
    identified_records: int
    rationale: str
    evidence: list[str]


class InvestigationReport(BaseModel):
    as_of: str
    model_version: str | None
    mode: Literal["deterministic", "deterministic+local_llm_summary"] = "deterministic"
    diagnosis: str
    top_cause: str | None
    abstained: bool
    recommended_action: Action
    action_rationale: str
    evidence: list[Evidence]
    hypotheses: list[Hypothesis]
    checks: list[Check]
    repair: RepairProposal | None
    summary: str
    llm_summary: str | None = None


class InvestigationContext(BaseModel):
    as_of: str
    model_version: str | None = None
    model_inputs: list[str]
    feature_importance: dict[str, float] = Field(default_factory=dict)  # permutation importance on reference
    trailing: dict[str, Any]
    windows: list[dict[str, Any]]
    alerts: list[dict[str, Any]]
    reference_metrics: dict[str, Any]
    segment_field: str = "source"


def _near_power_of_ten(factor: float) -> tuple[bool, int]:
    if factor <= 0:
        return False, 0
    lg = math.log10(factor)
    k = round(lg)
    return (k != 0 and abs(lg - k) < 0.12), k


# ---------- stage 1 ----------
def collect_evidence(ctx: InvestigationContext) -> list[Evidence]:
    ev: list[Evidence] = []
    tr = ctx.trailing
    win: list[str] | None = [str(tr["start"]), str(tr["end"])] if tr.get("start") and tr.get("end") else None
    mv = ctx.model_version
    for f in tr.get("integrity", []):
        seg = f.get("segment")
        ev.append(
            Evidence(
                id=f"ev:contract:{f['check']}:{f['feature']}:{seg or 'all'}",
                kind="contract",
                statement=f"{f['count']} of {f['n']} records"
                + (f" from {seg}" if seg else "")
                + f" violate {f['check'].replace('_', ' ')} on {f['feature']}"
                + (
                    f" (expected {f.get('expected')}, observed {f.get('observed')})"
                    if f.get("expected")
                    else ""
                )
                + (
                    f" (concentrated in {', '.join(f['affected_segments'])})"
                    if f.get("affected_segments")
                    else ""
                ),
                value=f["rate"],
                n=f["n"],
                window=win,
                calculation=f"integrity.{f['check']}",
                model_version=mv,
                details={k: v for k, v in f.items() if k not in ("rate", "n")},
            )
        )
    for name, d in (tr.get("drift") or {}).items():
        if d.get("effect") is None:
            continue
        flagged = bool(d.get("flagged"))
        segs = d.get("segments") or {}
        ranked = sorted(
            (
                (s, v.get("wasserstein_norm"))
                for s, v in segs.items()
                if v.get("wasserstein_norm") is not None
            ),
            key=lambda x: -x[1],
        )
        conc = None
        if len(ranked) >= 2 and ranked[0][1] > 0:
            rest = max(ranked[1][1], 1e-9)
            conc = ranked[0][1] / rest
        ev.append(
            Evidence(
                id=f"ev:drift:{name}",
                kind="drift" if flagged else "stable",
                statement=(
                    f"{name} shifted (effect {d['effect']:.3f}, q={d['qvalue']:.2g})"
                    if flagged and d.get("qvalue") is not None
                    else f"{name} within tolerance (effect {d['effect']:.3f})"
                ),
                value=d["effect"],
                n=d.get("n_cur"),
                window=win,
                calculation="wasserstein/IQR + KS (BH)"
                if d["type"] == "numeric"
                else "JSD base 2 + chi2 (BH)",
                model_version=mv,
                details={
                    "model_input": d.get("model_input"),
                    "qvalue": d.get("qvalue"),
                    "n_ref": d.get("n_ref"),
                    "top_segment": ranked[0][0] if ranked else None,
                    "top_segment_effect": ranked[0][1] if ranked else None,
                    "concentration": conc,
                    "missing_cur": d.get("missing_cur"),
                    "missing_ref": d.get("missing_ref"),
                    "unseen": d.get("unseen"),
                },
            )
        )
    for key, sig in (tr.get("scale_signatures") or {}).items():
        feat, seg = key.split("|", 1)
        near, k = _near_power_of_ten(sig["implied_factor"])
        ev.append(
            Evidence(
                id=f"ev:scale:{feat}:{seg}",
                kind="scale_signature",
                statement=f"{feat} for {seg}: quantiles q10–q90 scaled by ×{sig['implied_factor']:.1f} "
                f"(spread of log10 ratios {sig['ratio_spread']:.3f})",
                value=sig["implied_factor"],
                n=sig["n_cur"],
                window=win,
                calculation="quantile_ratio_signature",
                model_version=mv,
                details={**sig, "near_power_of_ten": near, "power": k},
            )
        )
    sd = tr.get("score_drift") or {}
    if sd.get("wasserstein_norm") is not None:
        ev.append(
            Evidence(
                id="ev:score_drift",
                kind="score_drift",
                statement=f"Model score distribution effect {sd['wasserstein_norm']:.3f} (KS p={sd.get('ks_pvalue') or float('nan'):.2g})",
                value=sd["wasserstein_norm"],
                n=sd.get("n_cur"),
                window=win,
                calculation="wasserstein/IQR on scores",
                model_version=mv,
            )
        )
    o = tr.get("outcomes") or {}
    cov = o.get("coverage_trailing") or {}
    ev.append(
        Evidence(
            id="ev:coverage",
            kind="coverage",
            statement=f"Outcome coverage in the trailing window: {cov.get('k', 0)} of {cov.get('n', 0)} predictions labelled",
            value=cov.get("value"),
            n=cov.get("n"),
            window=win,
            calculation="labelled/predictions",
            model_version=mv,
        )
    )
    audit = tr.get("audit") or {}
    if audit:
        tol, z, min_n = float(audit["tolerance"]), float(audit["z"]), int(audit["min_n"])
        scopes = [(None, audit["overall"])] + [(str(s), v) for s, v in sorted(audit["segments"].items())]
        for seg, v in scopes:
            k, n = int(v["k"]), int(v["n"])
            if n < min_n:
                continue
            lo, hi = wilson_interval(k, n, z)
            assert lo is not None and hi is not None
            ev.append(
                Evidence(
                    id=f"ev:audit:{seg or '*'}",
                    kind="audit",
                    statement=f"Audit sample{f' for {seg}' if seg else ''}: {k} of {n} audited outcomes disagree "
                    f"with the recorded label ({k / n:.3f} [{lo:.3f}, {hi:.3f}]; tolerated {tol:.2f})",
                    value=k / n,
                    n=n,
                    window=[str(audit["start"]), str(audit["end"])],
                    calculation="wilson.audit_disagreement",
                    model_version=mv,
                    details={"segment": seg, "ci_low": lo, "ci_high": hi, "tolerance": tol},
                )
            )
    for a in ctx.alerts:
        if a["type"] == "performance":
            e = a["evidence"]
            ev.append(
                Evidence(
                    id=f"ev:perf:{a['key']}",
                    kind="performance",
                    statement=f"{a['title']}: {e['value']:.3f} [{e['ci_low']:.3f}, {e['ci_high']:.3f}] vs reference {e['reference']:.3f}"
                    f" ({e['k']}/{e['n']})",
                    value=e["value"],
                    n=e["n"],
                    window=e["window"],
                    calculation=e["calculation"],
                    model_version=mv,
                    details={
                        "segment": a.get("segment"),
                        "reference": e["reference"],
                        "coverage": e.get("coverage"),
                    },
                )
            )
        if a["type"] in ("label_shift", "label_delay"):
            e = a["evidence"]
            base = e["reference"] if a["type"] == "label_shift" else e["baseline"]
            what = "positive rate" if a["type"] == "label_shift" else "outcome coverage"
            vs = "reference" if a["type"] == "label_shift" else "usual"
            ev.append(
                Evidence(
                    id=f"ev:{a['type']}:{a['key']}",
                    kind=a["type"],
                    statement=f"{a['title']}: {what} {e['value']:.3f} [{e['ci_low']:.3f}, {e['ci_high']:.3f}] "
                    f"vs {vs} {base:.3f} ({e['k']}/{e['n']})",
                    value=e["value"],
                    n=e["n"],
                    window=e["window"],
                    calculation=e["calculation"],
                    model_version=mv,
                    details={
                        "segment": a.get("segment"),
                        "reference": base,
                        "positive_score_z": _positive_score_z(e) if a["type"] == "label_shift" else None,
                    },
                )
            )
        if a["type"] == "error_rate_change":
            e = a["evidence"]
            ev.append(
                Evidence(
                    id=f"ev:adwin:{a['key']}",
                    kind="adwin",
                    statement=f"ADWIN: labelled squared error {e['brier_before']:.3f} → {e['brier_recent']:.3f}",
                    value=e["brier_recent"],
                    n=e["n"],
                    window=[e["event_time"], e["label_arrival"]],
                    calculation=e["calculation"],
                    model_version=mv,
                )
            )
    for f, imp in ctx.feature_importance.items():
        ev.append(
            Evidence(
                id=f"ev:sensitivity:{f}",
                kind="sensitivity",
                statement=f"Model sensitivity to {f}: permutation AP drop {imp:.3f} on the reference period",
                value=imp,
                calculation="permutation_importance(AP, reference, n_repeats=5)",
                model_version=mv,
                details={"describes": "model"},
            )
        )
    return ev


def _positive_score_z(e: dict[str, Any]) -> float | None:
    """Two-sample z for the mean score of labelled positives, window vs reference (reference SD for both).
    A pure base-rate change keeps P(X|Y), so this stays near 0; corrupted labels or a concept change move it."""
    m, mr, sd = e.get("mean_score_pos"), e.get("reference_mean_score_pos"), e.get("reference_sd_score_pos")
    k, kr = e.get("k") or 0, e.get("reference_k") or 0
    if m is None or mr is None or not sd or k < 2 or kr < 2:
        return None
    return float((m - mr) / (sd * math.sqrt(1 / k + 1 / kr)))


# ---------- stage 2 ----------
def rank_hypotheses(evidence: list[Evidence], ctx: InvestigationContext) -> list[Hypothesis]:
    by = {e.id: e for e in evidence}
    hyps: list[Hypothesis] = []
    drift = [e for e in evidence if e.kind == "drift"]
    drift_inputs = [e for e in drift if e.details.get("model_input")]
    perf = [e for e in evidence if e.kind == "performance"]
    adwin = [e for e in evidence if e.kind == "adwin"]
    cov = by.get("ev:coverage")
    cov_v = cov.value if cov and cov.value is not None else 0.0
    score = by.get("ev:score_drift")
    score_shift = bool(score and score.value is not None and score.value >= 0.25)

    for e in evidence:
        if e.kind != "scale_signature":
            continue
        feat, seg = e.id.split(":")[2], e.id.split(":")[3]
        sup, con = [e.id], []
        s = 1.0
        if e.details.get("near_power_of_ten") and e.details.get("ratio_spread", 1) < 0.08:
            s += 1.5
        else:
            con.append(e.id)
            s -= 1.0
        contracts = [c for c in evidence if c.kind == "contract" and c.details.get("segment") == seg]
        if contracts:
            sup += [c.id for c in contracts]
            s += 1.5
        d = by.get(f"ev:drift:{feat}")
        if d and d.details.get("top_segment") == seg and (d.details.get("concentration") or 0) > 3:
            sup.append(d.id)
            s += 0.5
        sup += [p.id for p in perf if p.details.get("segment") in (seg, None)]
        hyps.append(
            Hypothesis(
                id=f"h:unit_mismatch:{feat}:{seg}",
                cause="unit_mismatch",
                feature=feat,
                segment=seg,
                title=(
                    f"Unit mismatch: {feat} from {seg} reported ≈×{10 ** e.details.get('power', 0):g} "
                    f"(measured ×{e.value:.0f})"
                )
                if e.details.get("near_power_of_ten")
                else f"Possible unit mismatch: {feat} from {seg} scaled ×{e.value:.1f}",
                score=s,
                status="supported" if s >= 3 else "plausible" if s >= 1.5 else "weak",
                supporting=sup,
                contradicting=con,
                limitation="A constant quantile ratio is also produced by any multiplicative change; the upstream unit field "
                "and the source owner are the independent confirmation.",
                next_check=f"Confirm the {seg} unit contract with its owner; evaluate a scoped unit normalisation on held-out rows.",
            )
        )
        hyps.append(
            Hypothesis(
                id=f"h:population_shift:{feat}:{seg}",
                cause="population_shift",
                feature=feat,
                segment=seg,
                title=f"Genuine change in {feat} behaviour for {seg}",
                score=1.0 - (1.5 if e.details.get("near_power_of_ten") else 0) - (1.0 if contracts else 0),
                status="weak" if e.details.get("near_power_of_ten") else "plausible",
                supporting=[] if e.details.get("near_power_of_ten") else [e.id],
                contradicting=[e.id] + [c.id for c in contracts]
                if e.details.get("near_power_of_ten")
                else [],
                limitation="Real spending changes rarely rescale every quantile by an exact power of ten.",
                next_check="Compare against business volume for the source; check whether unrelated features moved.",
            )
        )
    # A rise in missing values is checked on every feature, shifted or not: the drift tests compare the
    # values that are present, so a feature can lose 15% of its values and still look "stable".
    for e in evidence:
        if e.kind not in ("drift", "stable") or e.details.get("missing_cur") is None:
            continue
        if (e.details.get("missing_cur") or 0) - (e.details.get("missing_ref") or 0) <= 0.05:
            continue
        feat = e.id.split(":", 2)[2]
        if any(h.feature == feat for h in hyps):
            continue
        contracts = [c for c in evidence if c.kind == "contract" and c.details.get("feature") == feat]
        miss_segs = {str(c.details["segment"]) for c in contracts if c.details.get("segment")}
        for c in contracts:
            miss_segs.update(map(str, c.details.get("affected_segments") or []))
        hyps.append(
            Hypothesis(
                id=f"h:missing_data:{feat}",
                cause="missing_data",
                feature=feat,
                # from the contract findings only: the distribution's top segment says nothing about
                # where values went missing
                segment=next(iter(miss_segs)) if len(miss_segs) == 1 else None,
                title=f"Missing values in {feat}",
                score=2.5,
                status="supported",
                supporting=[e.id] + [c.id for c in contracts],
                contradicting=[],
                limitation="Missingness mechanism (random vs informative) is not identifiable from inputs alone.",
                next_check="Inspect the upstream extractor; compare imputed vs observed rows once labels arrive.",
            )
        )
    for e in drift:
        feat = e.id.split(":", 2)[2]
        # a unit field moving together with its measured field is part of the same hypothesis
        if any(
            h.feature == feat or (h.cause == "unit_mismatch" and feat == f"{h.feature}_unit") for h in hyps
        ):
            for h in hyps:
                if h.cause == "unit_mismatch" and feat == f"{h.feature}_unit" and e.id not in h.supporting:
                    h.supporting.append(e.id)
            continue
        if e.details.get("unseen"):
            feat_contracts = [
                c for c in evidence if c.kind == "contract" and c.details.get("feature") == feat
            ]
            unseen_segs = {
                str(sg)
                for c in feat_contracts
                if c.details.get("check") == "unseen_category"
                for sg in (c.details.get("affected_segments") or [])
            }
            hyps.append(
                Hypothesis(
                    id=f"h:schema_change:{feat}",
                    cause="schema_change",
                    feature=feat,
                    segment=next(iter(unseen_segs)) if len(unseen_segs) == 1 else None,
                    title=f"Schema change: unseen values in {feat}",
                    score=2.5,
                    status="supported",
                    supporting=[e.id] + [c.id for c in feat_contracts],
                    contradicting=[],
                    limitation="An unseen category may be a legitimate new value rather than an error.",
                    next_check="Confirm the category with the producer and update the contract or the mapping.",
                )
            )
            continue
        used = bool(e.details.get("model_input"))
        imp_ev = by.get(f"ev:sensitivity:{feat}")
        if not used:
            sup = [e.id]
            con = [p.id for p in perf]
            s = 2.5 - 1.5 * len(perf)
            hyps.append(
                Hypothesis(
                    id=f"h:harmless_shift:{feat}",
                    cause="harmless_input_shift",
                    feature=feat,
                    segment=e.details.get("top_segment"),
                    title=f"Shift in {feat}, which the model does not use",
                    score=s,
                    status="supported" if s >= 2 else "plausible" if s > 0 else "contradicted",
                    supporting=sup,
                    contradicting=con,
                    limitation="Harm can only be ruled out for outcomes that have arrived; immature cohorts remain uncertain.",
                    next_check="Keep monitoring mature-window performance by segment; no model change is indicated.",
                )
            )
        else:
            sup = (
                [e.id] + ([imp_ev.id] if imp_ev and (imp_ev.value or 0) > 0.01 else []) + [p.id for p in perf]
            )
            hyps.append(
                Hypothesis(
                    id=f"h:population_shift:{feat}",
                    cause="population_shift",
                    feature=feat,
                    segment=e.details.get("top_segment"),
                    title=f"Population shift in model input {feat}",
                    score=1.0 + 0.5 * len(perf),
                    status="plausible",
                    supporting=sup,
                    contradicting=[],
                    limitation="Distribution shift alone does not establish harm or cause.",
                    next_check="Check mature-window performance on the shifted segment before any change.",
                )
            )
    shift = [e for e in evidence if e.kind == "label_shift"]
    delay = [e for e in evidence if e.kind == "label_delay"]
    label_moved: list[Evidence] = []
    if shift:
        # A base-rate change keeps P(X|Y): labelled positives keep their reference score distribution.
        zs = [(e, e.details.get("positive_score_z")) for e in shift]
        consistent = [e for e, z in zs if z is not None and abs(z) < 2.0]
        label_moved = [e for e, z in zs if z is not None and abs(z) > 3.29]
        s = 2.0 + (1.0 if consistent and not label_moved else 0.0) - (2.5 if label_moved else 0.0)
        segs = sorted({str(e.details["segment"]) for e in shift if e.details.get("segment")})
        hyps.append(
            Hypothesis(
                id="h:prevalence_shift",
                cause="prevalence_shift",
                segment=segs[0] if len(segs) == 1 else None,
                title="Base rate changed (P(Y) moved)" + (f" for {', '.join(segs)}" if segs else ""),
                score=s,
                status="supported" if s >= 2.5 else "plausible" if s >= 1.5 else "contradicted",
                supporting=[e.id for e in shift if e not in label_moved],
                contradicting=[e.id for e in label_moved],
                limitation="A base-rate change and a concept change can co-occur; precision and FPR at a fixed "
                "threshold move with prevalence even when the model is unchanged.",
                next_check="Confirm the base-rate change with the data owner; review the decision threshold on recent "
                "mature labels before considering a retrain.",
            )
        )
    if perf or adwin:
        con = [d.id for d in drift_inputs] + (["ev:score_drift"] if score_shift else [])
        s = 1.0 + 0.8 * len(perf) + 0.5 * len(adwin) - 1.2 * len(con)
        perf_segs = sorted({str(p.details["segment"]) for p in perf if p.details.get("segment")})
        hyps.append(
            Hypothesis(
                id="h:concept_drift",
                cause="concept_drift",
                segment=perf_segs[0] if len(perf_segs) == 1 else None,
                title="Suspected concept change (P(Y|X) moved)",
                score=s,
                status="plausible" if s >= 1.5 and not con else "weak" if s > 0 else "contradicted",
                supporting=[p.id for p in perf] + [a.id for a in adwin],
                contradicting=con,
                limitation="A detector alarm or a metric drop cannot prove a change in P(Y|X); label quality or "
                "prevalence changes can produce the same signal.",
                next_check="Retrain on recent mature labels and compare against the unchanged model on future rows.",
            )
        )
    concept_score = s if (perf or adwin) else 0.0
    audits = [e for e in evidence if e.kind == "audit"]
    # An independent audit separates corrupted labels from a changed world: label noise makes audited outcomes
    # disagree with the recorded ones; a concept or base-rate change does not.
    elevated = [e for e in audits if (e.details.get("ci_low") or 0) > (e.details.get("tolerance") or 1)]
    agreeing = []
    for e in label_moved:
        # moving the positive rate from the reference to the observed value needs at least |difference| of the
        # labels in that scope flipped; an audit whose upper bound is below that rules label noise out there
        need = abs((e.value or 0) - (e.details.get("reference") or 0))
        scope = next((a for a in audits if a.details.get("segment") == e.details.get("segment")), None)
        if scope is not None and (scope.details.get("ci_high") or 1) < need:
            agreeing.append(scope)
    if perf or adwin or elevated:
        if elevated:
            lq, status = max(concept_score, 1.5) + 2.0, "supported"
        elif agreeing:
            lq, status = 0.0, "contradicted"
        elif label_moved:
            # positives no longer look like reference positives and no audit separates the causes:
            # corrupted labels and a concept change explain the evidence equally well, so score them equally
            lq, status = max(concept_score, 1.5), "plausible"
        else:
            lq, status = 0.6, "weak"
        lq_segs = sorted({str(e.details["segment"]) for e in elevated if e.details.get("segment")})
        hyps.append(
            Hypothesis(
                id="h:label_quality",
                cause="label_quality",
                segment=lq_segs[0] if len(lq_segs) == 1 else None,
                title="Outcome quality changed (label noise or late corrections)",
                score=lq,
                status=status,  # type: ignore[arg-type]
                supporting=[p.id for p in perf] + [e.id for e in label_moved] + [e.id for e in elevated],
                contradicting=list(dict.fromkeys(e.id for e in agreeing)),
                limitation="An audit is a sample with its own error rate; label noise and a concept change can "
                "co-occur."
                if audits
                else "Label noise is not identifiable from predictions and labels alone.",
                next_check="Fix the labelling source for the affected scope; do not retrain on these labels."
                if elevated
                else "Audit a sample of recent outcomes with an independent labelling source.",
            )
        )
    if delay:
        segs = sorted({str(e.details["segment"]) for e in delay if e.details.get("segment")})
        hyps.append(
            Hypothesis(
                id="h:label_delay",
                cause="label_delay",
                segment=segs[0] if len(segs) == 1 else None,
                title="Outcomes arriving later than usual" + (f" for {', '.join(segs)}" if segs else ""),
                score=3.0,
                status="supported",
                supporting=[e.id for e in delay] + ["ev:coverage"],
                contradicting=[],
                limitation="Late outcomes hide performance; they do not show that the model is fine or broken.",
                next_check="Check the outcome pipeline for the affected scope; judge performance once outcomes arrive.",
            )
        )
    if not perf and cov_v < 0.6 and (drift_inputs or score_shift) and not delay:
        hyps.append(
            Hypothesis(
                id="h:immature_outcomes",
                cause="label_delay",
                title="Impact not yet measurable: outcomes immature",
                score=0.5,
                status="plausible",
                supporting=["ev:coverage"],
                contradicting=[],
                limitation="Performance claims are suppressed until coverage and positive support are sufficient.",
                next_check="Wait for outcomes or inspect a pre-fault window with the replay cursor.",
            )
        )
    hyps.sort(key=lambda h: -h.score)
    validate_references(hyps, evidence)
    return hyps


def validate_references(hyps: list[Hypothesis], evidence: list[Evidence]) -> None:
    """Every evidence reference in a hypothesis must resolve to stored evidence."""
    known = {e.id for e in evidence}
    for h in hyps:
        for ref in h.supporting + h.contradicting:
            if ref not in known:
                raise ValueError(f"hypothesis {h.id} references unknown evidence {ref}")


# ---------- stage 3 ----------
def propose_checks(hyps: list[Hypothesis]) -> list[Check]:
    return [
        Check(hypothesis_id=h.id, description=h.next_check) for h in hyps[:4] if h.status != "contradicted"
    ]


# ---------- stage 4 ----------
def propose_repair(hyps: list[Hypothesis], evidence: list[Evidence]) -> RepairProposal | None:
    top = next((h for h in hyps if h.cause == "unit_mismatch" and h.status == "supported"), None)
    if top is None or top.feature != "amount":
        return None
    sig = next(e for e in evidence if e.id == f"ev:scale:{top.feature}:{top.segment}")
    power = int(sig.details["power"])
    contracts = [
        e
        for e in evidence
        if e.kind == "contract"
        and e.details.get("segment") == top.segment
        and e.details.get("check") == "source_contract"
    ]
    observed = contracts[0].details.get("observed", []) if contracts else []
    identified = contracts[0].details.get("count", 0) if contracts else 0
    from_unit = observed[0] if observed else "minor"
    step = UnitNormalization(
        field=top.feature,
        unit_field=f"{top.feature}_unit",
        from_unit=from_unit,
        to_unit="major",
        factor=10.0 ** (-power),
        scope_field="source",
        scope_values=[top.segment] if top.segment else None,
    )
    ok = identified > 0
    return RepairProposal(
        kind="unit_normalization",
        step=step,
        identifiable=ok,
        identified_records=int(identified),
        rationale=(
            "Records are identified by the upstream unit field, not by magnitude; conversion is idempotent "
            "and leaves records already in major units unchanged."
            if ok
            else "Abstain: no record is independently identified as minor units. Converting by magnitude would guess."
        ),
        evidence=[sig.id] + [c.id for c in contracts],
    )


# ---------- stage 5 ----------
INPUT_SIDE_ALERTS = frozenset({"contract", "input_drift", "score_drift"})


def evidence_time(
    as_of: datetime, alerts: list[tuple[str, datetime, datetime]], checkpoints: list[datetime]
) -> datetime:
    """When to read the trailing-window evidence for an incident.

    ``alerts`` holds (alert type, first checkpoint, last checkpoint at which its condition held), as known
    at ``as_of``; ``checkpoints`` are the checkpoint times at or before ``as_of``.

    Input-side signals (contract, input drift, score drift) describe the rows in the trailing window, so
    evidence is read at the latest checkpoint where the largest number of them held at once. During an
    episode that is normally the cursor itself; after it, it is the last moment before the signals began
    to clear, while the affected rows were still in the window. The choice depends only on which
    detectors were firing, never on what the resulting diagnosis would be.

    Performance and error-rate alerts lag by the outcome delay; read alone after the affected rows have
    left the window, they make a data problem look like a change in P(Y|X). They set the time only when
    the incident has no input-side signal. Never later than ``as_of``.
    """
    if not alerts:
        return as_of
    inputs = [(f, last) for kind, f, last in alerts if kind in INPUT_SIDE_ALERTS]
    if not inputs:
        return min(as_of, max(last for _, _, last in alerts))
    best_t, best_n = None, 0
    for t in checkpoints:
        if t > as_of:
            continue
        n = sum(1 for f, last in inputs if f <= t <= last)
        if n > 0 and n >= best_n:
            best_t, best_n = t, n
    return best_t if best_t is not None else min(as_of, max(last for _, last in inputs))


def build_report(ctx: InvestigationContext) -> InvestigationReport:
    evidence = collect_evidence(ctx)
    hyps = rank_hypotheses(evidence, ctx)
    checks = propose_checks(hyps)
    repair = propose_repair(hyps, evidence)
    perf = [e for e in evidence if e.kind == "performance"]
    top = hyps[0] if hyps else None
    second = hyps[1] if len(hyps) > 1 else None
    abstain = (
        top is None
        or top.status not in ("supported", "plausible")
        or (second is not None and top.score - second.score < 0.5 and top.cause != second.cause)
    )
    cov = next((e for e in evidence if e.id == "ev:coverage"), None)
    if top is None:
        action: Action = "monitor"
        why = "No alert evidence in the trailing window."
    elif top.cause == "unit_mismatch":
        if repair and repair.identifiable:
            action, why = (
                "evaluate_data_correction",
                "A scoped, idempotent unit normalisation addresses the supported cause without retraining.",
            )
        else:
            action, why = (
                "fix_upstream",
                "Unit mismatch supported but records are not independently identifiable; fix at the source.",
            )
    elif top.cause == "harmless_input_shift" and top.status == "supported":
        action, why = (
            "no_model_change",
            "The shifted feature is not a model input and no performance change is demonstrated.",
        )
    elif top.cause in ("missing_data", "schema_change"):
        action, why = "fix_upstream", "Integrity failure: repair the producer before judging the model."
    elif top.cause == "label_delay" and top.status == "supported" and not abstain:
        action, why = (
            "wait_for_labels",
            "Outcomes are arriving later than usual; fix the outcome feed, and judge the model once they arrive.",
        )
    elif top.cause == "prevalence_shift" and not abstain:
        action, why = (
            "monitor",
            "The base rate changed. Review the decision threshold with the data owner; this evidence alone "
            "does not call for retraining.",
        )
    elif top.cause == "label_quality" and top.status == "supported" and not abstain:
        action, why = (
            "fix_upstream",
            "Audited outcomes disagree with the recorded labels: fix the labelling source, and do not retrain "
            "or judge the model on these labels.",
        )
    elif top.cause == "concept_drift" and not abstain:
        action, why = (
            "evaluate_retraining",
            "Performance moved without input shift; evaluate recent-window retraining against no change.",
        )
    elif not perf and cov and (cov.value or 0) < 0.6:
        action, why = "wait_for_labels", "Outcome coverage is too low to measure impact."
    else:
        action, why = "monitor", "Evidence is inconclusive."
    diagnosis = (
        "Inconclusive: competing explanations are not separated by the available evidence."
        if abstain
        else f"{top.title} ({top.status})"
        if top
        else "No incident evidence"
    )
    summary_lines = [diagnosis, f"Recommended action: {action.replace('_', ' ')} — {why}"]
    if top:
        summary_lines.append(f"Supporting evidence: {', '.join(top.supporting[:4])}.")
        if top.contradicting:
            summary_lines.append(f"Contradicting evidence: {', '.join(top.contradicting[:4])}.")
        summary_lines.append(f"Limitation: {top.limitation}")
    return InvestigationReport(
        as_of=ctx.as_of,
        model_version=ctx.model_version,
        diagnosis=diagnosis,
        top_cause=None if abstain or top is None else top.cause,
        abstained=abstain,
        recommended_action=action,
        action_rationale=why,
        evidence=evidence,
        hypotheses=hyps,
        checks=checks,
        repair=repair,
        summary="\n".join(summary_lines),
    )
