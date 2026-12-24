"""Input integrity checks, evaluated before distribution statistics.

Checks: range violations, unit-field contract by source, missingness vs reference,
unseen categories and unexpected sources. Each finding carries counts so it can be
traced to a sample size.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sentinel_core.metrics.classification import wilson_interval
from sentinel_core.schema import FeatureContract

# Same evidence bar as the performance alerts (z = 3.29, two-sided 99.9%).
SEGMENT_Z = 3.29


def rate_by_segment(
    bad_cur: pd.Series, bad_ref: pd.Series | None, cur: pd.DataFrame, ref: pd.DataFrame, segment_field: str
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Per-segment counts of flagged rows, and the segments whose flagged rate is clearly above their own
    reference rate: the Wilson lower bound (z = 3.29) exceeds the segment's reference rate by more than 5 points.
    ``bad_cur``/``bad_ref`` are boolean masks aligned with ``cur``/``ref``."""
    if segment_field not in cur.columns:
        return {}, []
    by: dict[str, dict[str, Any]] = {}
    affected: list[str] = []
    for seg, idx in cur.groupby(segment_field, sort=True).groups.items():
        sub = bad_cur.loc[idx]
        k, n = int(sub.sum()), len(sub)
        r = 0.0
        if bad_ref is not None and segment_field in ref.columns:
            rs = bad_ref[ref[segment_field] == seg]
            r = float(rs.mean()) if len(rs) else 0.0
        lo, _ = wilson_interval(k, n, SEGMENT_Z)
        by[str(seg)] = {"count": k, "n": n, "rate": k / n if n else None, "ref_rate": r}
        if lo is not None and lo - r > 0.05:
            affected.append(str(seg))
    return by, affected


def missing_by_segment(
    col: pd.Series, cur: pd.DataFrame, ref: pd.DataFrame, feature: str, segment_field: str
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Per-segment missing counts and the segments clearly above their own reference missing rate."""
    bad_ref = ref[feature].isna() if feature in ref.columns else None
    return rate_by_segment(col.isna(), bad_ref, cur, ref, segment_field)


def integrity_findings(
    cur: pd.DataFrame, ref: pd.DataFrame, contract: FeatureContract, segment_field: str = "source"
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    n = len(cur)
    if n == 0:
        return findings
    for f in contract.fields:
        if f.name not in cur.columns:
            findings.append({"check": "missing_field", "feature": f.name, "count": n, "n": n, "rate": 1.0})
            continue
        col = cur[f.name]
        if f.type in ("number", "integer"):
            vals = pd.to_numeric(col, errors="coerce")
            bad = pd.Series(False, index=vals.index)
            if f.min is not None:
                bad |= vals < f.min
            if f.max is not None:
                bad |= vals > f.max
            if bad.any():
                findings.append(_f("range", f.name, int(bad.sum()), n, bounds=[f.min, f.max]))
        if f.type == "category" and f.categories:
            unseen = col.notna() & ~col.isin(f.categories)
            if unseen.any():
                vals_unseen = sorted(map(str, col[unseen].unique()))[:10]
                ref_unseen = (
                    ref[f.name].notna() & ~ref[f.name].isin(f.categories) if f.name in ref.columns else None
                )
                by_seg, affected = rate_by_segment(unseen, ref_unseen, cur, ref, segment_field)
                findings.append(
                    _f(
                        "unseen_category",
                        f.name,
                        int(unseen.sum()),
                        n,
                        values=vals_unseen,
                        by_segment=by_seg,
                        affected_segments=affected,
                    )
                )
        miss_cur = float(col.isna().mean())
        miss_ref = float(ref[f.name].isna().mean()) if f.name in ref.columns and len(ref) else 0.0
        if miss_cur - miss_ref > 0.05 and col.isna().sum() >= 10:
            by_seg, affected = missing_by_segment(col, cur, ref, f.name, segment_field)
            findings.append(
                _f(
                    "missingness",
                    f.name,
                    int(col.isna().sum()),
                    n,
                    ref_rate=miss_ref,
                    by_segment=by_seg,
                    affected_segments=affected,
                )
            )
    # source-level unit contract (independently observable upstream field)
    if segment_field in cur.columns:
        for src, expected in contract.source_contracts.items():
            sub = cur[cur[segment_field] == src]
            for field, exp in expected.items():
                if field in sub.columns and len(sub):
                    bad = sub[field].notna() & (sub[field] != exp)
                    if bad.any():
                        findings.append(
                            _f(
                                "source_contract",
                                field,
                                int(bad.sum()),
                                len(sub),
                                segment=src,
                                expected=exp,
                                observed=sorted(map(str, sub.loc[bad, field].unique()))[:5],
                            )
                        )
        known = set(contract.source_contracts) or set(ref[segment_field].unique())
        new_src = sorted(set(map(str, cur[segment_field].dropna().unique())) - known)
        if new_src:
            cnt = int(cur[segment_field].isin(new_src).sum())
            findings.append(_f("unexpected_source", segment_field, cnt, n, values=new_src))
    return findings


def _f(check: str, feature: str, count: int, n: int, **extra: Any) -> dict[str, Any]:
    return {
        "check": check,
        "feature": feature,
        "count": count,
        "n": n,
        "rate": count / n if n else np.nan,
        **extra,
    }
