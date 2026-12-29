# Changelog

## Unreleased (0.1.0)
- Statistical core (`sentinel_core`):
  - seeded stream simulator with eight fault types and a clean twin;
  - classification metrics with Wilson intervals; drift tests with BH correction;
  - maturity-aware alert policy; deterministic investigator with abstention;
  - recovery protocol (paired block bootstrap, frozen winner, forward test).
- API (FastAPI + PostgreSQL):
  - ingestion with de-duplication; registry and sandbox serving; as-of monitoring reads;
  - incidents, evaluations, approvals with revision tokens, rollback;
  - durable job queue with leases; SSE run events;
  - local, private and showcase modes.
- Worker: replay driver and evaluation jobs.
- Web (Next.js): overview with a time cursor, incident replay, drift explorer, recovery, simulation lab, benchmarks, settings.
- SDK (`sentinelml-sdk`): stdlib-only batching client with retries and back-pressure.
- Real data (optional): UCI ElectricityLoadDiagrams20112014 fetch script, adapter with a derived "peak hour" target,
  and `examples/uci_electricity.py`; attribution in NOTICE; documented in `docs/datasets.md`.
- API: `POST /monitor {"as_of"}` backfill (append-only); per-project `monitoring.window_seconds` and
  `checkpoint_seconds` at project creation.
- Outcome audit and monitoring policy `monitor-v3` (`configs/monitoring/monitor-v3.json`; v1 and v2 kept):
  - outcomes carry `source`: `primary` (default) or `audit`, an independent second labelling of a sample.
    Migration `0002` adds the column; audit outcomes are never used as corrections, in metrics or in recovery;
  - monitoring compares audit and primary outcomes; `label_disagreement` fires when a scope's disagreement is
    clearly above 5%;
  - the investigator names label noise when audited outcomes disagree, and rules it out when they agree, so
    label noise and a concept change are no longer tied when an audit exists;
  - SDK `log_outcome(..., source="audit")`; simulation lab "Audited outcomes (%)"; `scripts/bench.py
    --audit-fraction`; a simulated audit in `sentinel_core.sim.audit`.
- Web: visual polish (ambient background, raised panels, home hero with workflow steps, metric cards with a
  status edge); README screenshots in `docs/images/` from a local `demo_flow` run.
- Read-only public showcase, prepared and rehearsed locally, not deployed (`docs/showcase.md`):
  - `infra/docker-compose.showcase.yml`: only Caddy (`infra/Caddyfile`, automatic HTTPS, security headers)
    publishes ports, and it binds to loopback unless `SHOWCASE_BIND` is set. No worker runs in public mode;
  - `scripts/showcase_seed.py` generates the data through the API before anything is published;
    `.env.showcase.example` lists the settings;
  - in showcase mode, a middleware refuses every non-GET request except the lab preview. A new test covers every
    write route in the schema;
  - the API refuses to start in `private` or `showcase` mode with the placeholder secret key, or with one shorter
    than 32 characters;
  - the web header no longer reports the absent worker as down in showcase mode.
- Audit coverage for small segments (no monitoring policy change; still `monitor-v3`):
  - the project overview shows **Audit coverage**: segments with too few audited outcomes for the
    label-disagreement rule, and how much larger their audit would need to be
    (`sentinel_core.monitoring.audit_coverage`);
  - the simulated audit can be split equally by segment (`AuditConfig.allocation="by_segment"`,
    `scripts/bench.py --audit-allocation by_segment`, and the simulation lab's "Audit sampling" field, sent as
    `audit_allocation` on `POST /v1/runs`); `scripts/bench.py --segment` moves every fault to one segment;
  - held out (seeds 300-309, label noise on `src_e`): diagnosed in 1/10 runs with a uniform 10% audit and 9/10 with
    the same budget split by segment, with no extra false alerts; on `src_c`, 10/10 either way;
  - tried and not adopted: reading small segments over a longer window (alerts too late for the diagnosis, and
    reopened after the fault).
- Monitoring policy `monitor-v2` (`configs/monitoring/monitor-v2.json`; `monitor-v1.json` kept):
  - `label_shift`: the labelled positive rate leaves the reference rate (disjoint Wilson intervals at z = 3.29 and a
    ratio of at least 1.25), overall and per segment;
  - `label_delay`: trailing outcome coverage falls 30% below its own lagged median baseline;
  - the investigator separates a base-rate change from a label change by checking that positives still score like
    reference positives, and recommends waiting for labels when outcomes are late. See `docs/detection.md`.
- Investigator: a rise in missing values is checked on every feature, not only on features whose present values
  shifted, so missing-value faults are named instead of abstained on.
- Investigator: missing-value and unseen-category findings are broken down by segment, and the hypotheses for them
  and for a concept change name the one segment affected. The benchmark adds "right feature" and "right segment"
  rates.
- Recovery: the latency guardrail now times all candidates in interleaved rounds and keeps each one's fastest round,
  so a busy machine no longer changes which candidate wins.
- Tests: a real worker process is hard-killed mid-replay and a second process completes the run exactly once.
- Tooling:
  - `scripts/bench.py` and `scripts/recompute_bench.py`;
  - `scripts/backup.py`, `scripts/dev.py`;
  - Dockerfiles, Compose, CI workflow.
- Fixed before release:
  - job-queue lease checks read stale rows;
  - ingest counts were −1 per batch;
  - the investigator's evidence time after a fault ended;
  - `examples/uci_electricity.py` relied on the SDK's 30 s close timeout to send outcomes, so a slow API could drop
    them. It now drains explicitly and aborts unless every record was accepted;
  - the API's stored window summaries dropped `mean_score_pos`/`sd_score_pos`, so the overall `label_shift` alert
    lost its positive-score check in the API (core and benchmarks were unaffected);
  - the web image failed to build from a fresh clone: `apps/web/public` is empty, Git does not keep empty folders,
    and the Dockerfile copies it. The Dockerfile now creates it;
  - on Python 3.12 the lockfile resolved NumPy 2.5, under which pandas 2.3 warns that its own `Timedelta` calls will
    become errors. NumPy is capped below 2.5;
  - the model passed `C=1.0` to `LogisticRegression`, which scikit-learn 1.10 deprecates; it is the default, so the
    argument is dropped with no change in behaviour.
