# Benchmarks

Benchmarks replay generated streams through `sentinel_core` and compare SentinelML with two simple
baselines on the same streams. Nothing in a results file is typed by hand: `scripts/bench.py` writes
it, and `scripts/recompute_bench.py` recomputes the summary from the raw runs. The recompute exits
non-zero on any mismatch.

```bash
python scripts/bench.py --profile smoke -j 4       # 4 scenarios x seed 42            (~2 min)
python scripts/bench.py --profile standard -j 4    # 9 scenarios x seeds 42-46        (~15 min)
python scripts/recompute_bench.py --latest         # exit 0 = summary matches runs.jsonl
python scripts/bench.py --profile standard -j 4 --audit-fraction 0.1   # same, with a simulated 10% outcome audit
python scripts/bench.py --profile standard -j 4 --audit-fraction 0.1 --audit-allocation by_segment --segment src_e
```

`--audit-fraction` adds a simulated independent audit (`sentinel_core.sim.audit`): that share of predictions also
gets an audit outcome, recorded from the simulated world before any fault in the primary label feed, with a 2%
reviewer error, arriving 750 events after the prediction. The suite folder gets an `-audit<percent>` suffix and the
manifest records the audit settings. The 10% / 750-event setting was chosen from a sample-size calculation before
any audit suite was run: it gives roughly 30–50 audited records in the faulted segment by decision time.

`--audit-allocation by_segment` spends the same audit budget equally on every source segment instead of in
proportion to traffic (suffix `-byseg`). `--segment src_e` puts every scenario's fault on that segment instead of
the default `src_c` (suffix `-src_e`). Both are recorded in the manifest only when used, so earlier suites keep their
configuration hash. With a uniform 10% audit, label noise on the smallest segment (`src_e`, 11% of traffic) was
diagnosed in 1/10 held-out runs; split by segment, 9/10 (docs/detection.md, "Audit coverage").

Results go to `results/bench-<UTC>-<profile>/` (gitignored) and appear on the `/benchmarks` page.

| file | content |
|---|---|
| `manifest.json` | command, code revision (when the repo has commits), dirty flag, hardware, package versions, config and its hash, run counts |
| `runs.jsonl` | one row per (seed, scenario, strategy). A failed run is a row with `status: failed` and the error |
| `summary.json` | aggregated rows, latency table, notes |

## Streams and scenarios

`sentinel_core.sim` generates a seeded card-transaction stream:
- 10,000 training rows, 2,000 validation rows and 12,000 replay events, 36 s apart;
- outcomes arrive about 500 events late, with jitter.

Each fault is applied from event 3,001 for 5,000 events, to the `src_c` source segment by default:
`unit_scale`, `missing_values`, `harmless_shift`, `concept_change`, `prevalence_change`,
`label_noise`, `delayed_outcomes` and `schema_violation`. `none` is the null stream. Severities are
documented in `sentinel_core/sim/faults.py`.

The generator's truth (`FaultTruth`, clean twin) is read only by `sentinel_core.evaluation`, after the
system's outputs are fixed.

## Strategies

| strategy | what it does | scored on |
|---|---|---|
| `sentinel` | Monitoring policy (maturity rules, Wilson bounds, BH-corrected drift tests, ADWIN), then the investigator, then the recovery protocol. The decision is taken 1,500 events after the first alert; the frozen choice is then confirmed on the next 2,000 rows | detection, diagnosis, repair |
| `fixed_threshold` | Rule-of-thumb monitor on the trailing window at each checkpoint: PSI > 0.2 on any model input, or labelled FPR > reference FPR + 0.05 with ≥ 50 labelled negatives. No maturity rule, no interval, no multiple-testing correction | detection |
| `periodic_retrain` | Retrain the logistic model every 2,000 events on the latest 3,000 rows whose labels have arrived. Each forward row is scored by the model in service at its event time | repair, on the same forward rows as `sentinel` |

## Metric definitions

- **Alarm matching.** An alarm matches the fault episode if its `first_seen` lies in [onset, end + 1,500 events].
  - The earliest matching alarm is the true positive.
  - Later matching alarms are duplicates.
  - Non-matching alarms are false alerts.
  - The null stream has no episode, so every alarm on it is a false alert and its detection rate is undefined.
- **Alert vs incident counts.** SentinelML raises one alert per condition (performance, drift, contract, score) and groups concurrent alerts into incidents.
  - `false_alerts` and `duplicates` count alerts.
  - `false_incidents` and `duplicate_incidents` apply the same rule to incident start times.
- **Detection delay.** First matching alarm time minus onset, in events.
- **Diagnosis accuracy.** Top-1 cause against the injected cause.
  - An abstention counts as wrong.
  - Undefined on the null stream (no abstention is recorded there).
- **Right feature / right segment.** Scored only for runs whose diagnosis is correct. They record whether the named
  hypothesis gives the injected feature and the injected segment (`src_c`). A hypothesis that names no segment
  counts as wrong on segment.
- **Forward ΔAP.** Average precision of the chosen action minus that of the unchanged serving model, on the same future rows (the 2,000 rows after the decision time).
  - The 95% interval comes from a paired moving-block bootstrap (block 100, 400 resamples).
  - A `no_change` choice counts as 0.
- **Recovery %.** 100 × (repaired − impaired) / (clean − impaired) on those rows, where "clean" scores the clean twin.
  - Undefined when clean − impaired < 0.02 AP.
- **Latency.** Wall time in one process on the benchmarking machine:
  - checkpoint compute;
  - alert evaluation over the full history;
  - investigation report;
  - serving-pipeline scoring of 256-row batches.

  It is not a load test.

## Limits

- Synthetic data only. The results describe this simulator and these fault definitions, not production traffic.
- Five seeds per scenario is small. Report rates as counts (for example 5/5), not as percentages with false precision.
- Thresholds and policies were developed against seed 42. Check any change on seeds the policy was not tuned on.
