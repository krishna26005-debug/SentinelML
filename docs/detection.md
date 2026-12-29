# Detection: monitoring policy `monitor-v3`

All rules live in `sentinel_core.monitoring` and are configured by `configs/monitoring/monitor-v3.json`.
`monitor-v3` is `monitor-v2` plus the outcome-audit rule below; without audit outcomes the two behave identically.
Projects whose stored policy is `monitor-v1` or `monitor-v2` keep that behaviour even if audit outcomes arrive. The
policy is a pure function of stored checkpoints, so recomputing it gives the same alerts. Every checkpoint sees
only records visible at its `as_of`:
- a prediction is visible once `observed_at ≤ as_of`;
- an outcome is visible once `arrived_at ≤ as_of`.

## Inputs

**Trailing window.** Detection inputs come from the trailing window `(as_of − window, as_of]`.

**Tumbling windows.** Metric windows are aligned to the project's origin.
- A window is **mature** when outcome coverage is ≥ `min_label_coverage` (0.6) and it holds ≥ `min_positives`
  positives (20; 10 per segment).
- Performance claims are suppressed until a window is mature.

**Reference.** The reference is the validation snapshot uploaded for the serving model. It holds scores and
labels, and segment values when the contract has a `segment_field`.

## Rules

| Type | Fires when | Persistence |
|---|---|---|
| `contract` | Integrity findings (source contract, range, unseen category, missing field) in the trailing window with count ≥ 10 and rate ≥ 2% | immediate |
| `input_drift` | A feature's BH-adjusted q ≤ 0.001 **and** effect ≥ cutoff. The effect is Wasserstein / reference IQR ≥ 0.25 for numbers, and Jensen–Shannon ≥ 0.02 for categories. A p-value alone never alerts | 2 checkpoints |
| `score_drift` | Model-score Wasserstein / IQR ≥ 0.25 and KS p ≤ 0.001 | 2 checkpoints |
| `performance` | In the latest mature window, the Wilson interval (z = 3.29) for precision or recall lies entirely below reference − 0.05, or the interval for FPR lies entirely above reference + 0.05. Checked overall and per segment | immediate |
| `error_rate_change` | ADWIN (δ = 0.002) alarm on per-prediction Brier contributions, in label-arrival order, after 500 labels | immediate |
| `label_shift` | See below | 2 checkpoints |
| `label_delay` | See below | 2 checkpoints |
| `label_disagreement` | See "Outcome audit" below. Only when audit outcomes exist | immediate |

**Episodes and incidents.**
- An alert key that stops firing must stay quiet for 8 checkpoints before it can open a new episode.
- An incident stays open while any of its alerts holds, and for 12 checkpoints afterwards. Alerts first seen in
  that span join it.

### `label_shift` (new in v2)

**Window.** The latest tumbling window whose outcome coverage is ≥ 0.6 and which has ≥ 100 labelled rows
(overall, or per segment).

**Test.** The positive rate among labelled rows is compared with the reference rate for the same scope. The rule
fires when both hold:
- the two Wilson intervals (z = 3.29) are disjoint, so the reference's own sampling error counts;
- the point estimates differ by a factor of at least 1.25.

**Why coverage only.** The rule uses coverage alone, not the positive-count maturity rule. Otherwise a falling
base rate would hide itself as "insufficient positives".

### `label_delay` (new in v2)

**Test.** For trailing outcome coverage (overall, or per segment), the Wilson upper bound (z = 3.29) is below
(1 − 0.3) × baseline. The scope needs ≥ 100 predictions.

**Baseline.** The median of that scope's coverage over the previous 24 checkpoints, skipping the latest 4 so the
baseline does not contain the change. A baseline needs ≥ 8 points and a value ≥ 0.2.

**Scope of the rule.** It reports a *change* in how fast outcomes arrive. A stream that has always been slow
does not alert. This is an observability alert: it says performance cannot be judged there yet, not that the
model changed.

## Outcome audit (new in v3)

An **audit outcome** is an independent second labelling of a sample of predictions: a manual review, a
chargeback reconciliation, a second annotator. It is sent like any outcome, with `source: "audit"`.
- **Never a correction.** Audit outcomes never enter the performance, coverage, prevalence or recovery
  calculations; those use primary outcomes only.
- **Comparison.** At each checkpoint, for predictions from the last `audit_window_seconds` (108,000 s, 3,000 events
  at the demo's spacing) that have both an audit and a primary outcome visible at `as_of`, monitoring counts how often
  they disagree, overall and per segment.
- **Alert.** `label_disagreement` fires when a scope has at least `audit_min_n` (30) such records and the Wilson
  lower bound (z = 3.29) of its disagreement rate exceeds `audit_max_disagreement` (5%). The tolerance includes the
  reviewer's own error rate.

### Audit coverage

A segment is read only once it has `audit_min_n` pairs in the window, so a small or rarely audited segment can stay
below that for a whole incident, and its label problems are then never flagged.
- **The arithmetic, at the demo's settings.** The window holds 3,000 events, but an audit outcome arrives 750 events
  after its prediction, so about 2,250 events in each window can have one. A segment with 11% of traffic and a 10%
  audit therefore averages 2,250 x 0.11 x 0.10 = 25 pairs, fewer than 30.
- **What the project page shows.** Once audit outcomes exist, the overview strip gains **Audit coverage**: how many
  segments have at least `audit_min_n` pairs at the cursor. For the smallest segment short of that, it shows how
  many times its current audit rate it would need. That is the Poisson mean at which the pair count reaches
  `audit_min_n` with 90% probability, divided by the count now (`sentinel_core.monitoring.audit_coverage`). It is
  advice for whoever runs the audit, not an alert. Segments with no audited pair at all are not listed.
- **What to do about it.** Sample the audit by segment rather than in proportion to traffic: the same budget split
  equally over segments gives each about 2,250 x (0.10 / 5) = 45 pairs per window here. The simulator offers this
  as `AuditConfig(allocation="by_segment")`, `scripts/bench.py --audit-allocation by_segment` and the lab's
  "Audit sampling: equal per source". Held out (seeds
  300-309, label noise on `src_e`), this took the diagnosis from 1/10 runs to 9/10, with no extra false alerts.
  On `src_c`, which gets slightly less audit this way, it stayed at 10/10.
- **What did not work.** Reading small segments over a longer window (monitor-v4 draft, not adopted). On held-out
  seeds it alerted too late for the diagnosis, and it reopened alerts after the fault had ended. See
  PROJECT_STATUS.md, session 11.

## Investigator use of the label rules

**Label delay.** It becomes the `label_delay` hypothesis, and the recommended action is "wait for labels".

**Positive-rate change.** It is ambiguous: a real base-rate change (P(Y) moves, P(X|Y) fixed), corrupted labels
and a concept change can all move the observed positive rate. The investigator separates them with one check:
- **The check.** Under a pure base-rate change, labelled positives keep their reference score distribution. The
  investigator computes a two-sample z for the mean score of labelled positives, window against reference (using
  the reference SD for both).
- **|z| < 2.** This supports a **base-rate change**. The recommended action is to review the threshold, not to
  retrain.
- **|z| > 3.29.** This contradicts a base-rate change. Labelled positives no longer look like positives, so
  corrupted labels and a concept change explain the evidence equally well. Without an audit they get equal
  scores, and the investigator **abstains** rather than guess.

**Audit evidence.** An audit separates the two, because label noise makes audited outcomes disagree with the
recorded ones while a concept or base-rate change does not:
- **Disagreement above tolerance** (Wilson lower bound > 5% in some scope) **supports label quality**. The
  hypothesis names the segment when exactly one scope is elevated. The action is "fix upstream": fix the labelling
  source, and do not retrain or judge the model on these labels.
- **Agreement rules label noise out.** Moving a scope's positive rate from the reference value to the observed one
  needs at least that difference in flipped labels. When the audit's Wilson upper bound for the same scope is below
  that difference, the label-quality hypothesis is contradicted, and a concept change no longer ties with it.
- **No audit, or too few audited records:** behaviour is unchanged.

## Missing values

Drift tests compare the values that are present. A feature that loses 15% of its values at random can therefore keep
its reference distribution and test as "stable". For that reason the investigator checks the missing rate of
**every** feature, shifted or not:
- **Threshold.** A rise of more than 5 percentage points over the reference rate becomes a `missing_data` hypothesis
  for that feature.
- **Evidence.** The drift evidence and any missingness contract finding for the feature support it.
- **Segment.** The missingness contract check breaks counts down by segment. A segment is *affected* when the
  Wilson lower bound (z = 3.29) of its missing rate exceeds its own reference rate by more than 5 points. The
  hypothesis names a segment only when exactly one is affected. The distribution's top segment is never used: it
  says nothing about where the values went missing.
- **Action.** Fix upstream. No automatic repair is proposed.

## Which segment a hypothesis names

A hypothesis names a segment only when the evidence points at exactly one; otherwise it names none.
- **Missing values and unseen categories.** These use the per-segment contract breakdown described above: the
  segment's Wilson lower bound (z = 3.29) must exceed its own reference rate by more than 5 points.
- **Concept change.** The segments of the per-segment `performance` alerts. The overall alert adds no segment.
- **Base-rate change and late outcomes.** The segments of the per-segment `label_shift` or `label_delay` alerts.
- **Harmless shift.** The segment the drift concentrates in.
- **Unit mismatch.** The segment whose values sit near a power-of-ten ratio of the reference.
