# SentinelML handoff (2026-12-29)

The code is on GitHub: https://github.com/krishna26005-debug/SentinelML (`main`).
- **CI:** passes on GitHub, all 5 jobs on commit `573d243`.
- **Everything else** below was run on one Windows 11 laptop.
- **Not done:** nothing has been published, tagged or deployed.

These local results do not show production readiness.

## What works
- **Incident replay with a paired control.**
  - A generated stream with an injected fault runs through the same ingest, scoring and monitoring code as user data.
  - The timeline can be scrubbed: as-of reads never return data later than the cursor.
  - The first signal is shown separately from label arrival.
  - The investigator weighs competing explanations and can abstain.
- **Outcome audit (monitoring policy `monitor-v3`).** Outcomes can be sent with `source: "audit"`, as an independent
  second labelling.
  - Audits are compared with the primary labels and never used as corrections.
  - `label_disagreement` fires when they clearly disagree, which lets the investigator name label noise instead of
    abstaining.
  - The project overview shows **Audit coverage**: segments with too few audited outcomes to be checked, and how
    much larger their audit would need to be.
  - The lab and the benchmark can split the audit budget equally by segment.
- **Recovery.**
  - Candidates: no change, data correction, retrain on recent data, challenger.
  - Paired block bootstrap, a frozen winner hash, then a forward test on unseen rows against doing nothing.
  - Approval needs a revision token; rollback is supported.
  - "Leave the model alone" is a real outcome; it wins in most benchmark scenarios.
- **Your own models.**
  - Stdlib-only SDK, or HTTP: external models are metadata only, with no pickle or code upload.
  - Backfill of historical data with `POST /monitor {"as_of"}`, and a per-project metric window.
- **Real data (optional).** UCI ElectricityLoadDiagrams20112014 (CC BY 4.0): a fetch script with sha256, an adapter with
  a documented derived target, and an example (`docs/datasets.md`).
- **Platform.**
  - FastAPI and PostgreSQL, with Alembic migrations.
  - A separate worker on a leased PostgreSQL queue. Crash takeover is tested: a real worker process is hard-killed
    mid-replay, and a second process finishes the run with exactly 12,000 events.
  - SSE with a polling fallback.
  - Modes: local (loopback, no login), private (argon2, cookies, hashed API keys, Origin check) and showcase
    (read-only).
  - Next.js UI: overview, incident replay, drift, recovery, lab, benchmarks, settings.
  - Optional local-LLM summary limited to evidence statements. It is tested only against a stub.
- **Operations.**
  - Docker Compose with non-root images.
  - `scripts/backup.py`: backup and checksummed restore into a scratch database.
  - `scripts/dev.py`: up, check, migrate.

## Tests run (latest, 2026-12-29 unless noted)
| Suite | Result |
|---|---|
| GitHub Actions CI (python, web, sdk-py39, bench-smoke, compose-build) | **5/5 passed** on `573d243` |
| `scripts/dev.py check`: ruff, format, mypy (60 files), pytest, ESLint, tsc, Vitest | 7/7 steps ok |
| pytest (core, API on Postgres, worker takeover incl. a killed OS process, recovery flow, audit) | **135 passed** (335 s) |
| Vitest | **14 passed** |
| Playwright: 4 screen sizes, light theme, axe, keyboard | **7/7 passed** (4.1 min, against `dev.py up`, monitor-v3) |
| Compose stack built from `05d0546` (project `sentinelml-rc`, loopback ports 55433/18000/13000) | migrate exited 0; api healthy; worker and web up |
| `scripts/demo_flow.py` on the Compose stack | **every check passed**: unit mismatch diagnosed, data_correction frozen (`9cc2f86f68b21c1c`), forward ΔAP +0.229 [0.18, 0.283], probe 0.989 → 0.463 → rollback 0.989, stale approval 409 |
| Playwright against the Compose web container (`:13000`) | **7/7 passed** (2.6 min) |
| Benchmark recompute (`scripts/recompute_bench.py`) | exit 0 on every suite cited below; exit 1 on a tampered copy |

## Measured results (monitor-v2, and monitor-v3 with a simulated audit; generated data, 9 scenarios)
Sources:
- standard, seeds 42–46: `results/bench-20261222T204419Z-standard` (135 runs, 0 failed);
- holdout, seeds 100–109, not used for tuning: `results/bench-20261222T211604Z-standard` (270 runs, 0 failed).

Recompute passed on both.

| Scenario | SentinelML detected (std / holdout) | Diagnosis correct | Fixed-threshold detected | SentinelML action (forward ΔAP) |
|---|---|---|---|---|
| none (null stream) | 0 / 0 false alerts | – | 0.8 / 1.3 false alerts per run | – |
| unit_scale | 5/5 / 10/10 | 5/5 / 10/10 | 5/5 / 10/10 | data correction 5/5 (+0.203) and 8/10 (+0.152); every chosen repair's CI above 0 |
| harmless_shift | 5/5 / 10/10 | 5/5 / 10/10 | 3/5 / 4/10 | no change |
| concept_change | 5/5 / 10/10 | 5/5 / 10/10 | 5/5 / 5/10 | no change (retrain not confirmed forward) |
| schema_violation | 5/5 / 10/10 | 5/5 / 10/10 | 5/5 / 10/10 | no change |
| missing_values | 5/5 / 10/10 | 5/5 / 10/10 | 2/5 / 3/10 | no change, fix upstream |
| label_noise | 5/5 / 10/10 | 0/5 / 0/10 (abstains); **5/5 / 10/10 with a 10% audit** | 3/5 / 4/10 | no change |
| prevalence_change | 5/5 / **9/10** | 5/5 / 9/10 | 3/5 / 1/10 | no change, review threshold |
| delayed_outcomes | 5/5 / 10/10 | 5/5 / 10/10 | 4/5 / 5/10 | no change, wait for labels |

- Every correct diagnosis named the injected segment (`src_c`) and, where the fault has one, the injected feature:
  right segment 5/5 and 10/10 per diagnosed scenario (9/9 for prevalence_change in the holdout). Before this
  session, missing-value, concept-change and schema findings named no segment.
- Outcome audit (monitor-v3, `--audit-fraction 0.1`: 10% relabelled, 2% reviewer error, arriving 750 events later):
  `results/bench-20261223T195649Z-standard-audit10` and `results/bench-20261223T232419Z-standard-audit10`, recompute
  OK. label_noise diagnosed 5/5 and 10/10 with segment `src_c`; every other summary row unchanged; duplicates per
  label_noise run 2.6 → 3.8 and 3.2 → 5.0. monitor-v3 without an audit: `results/bench-20261223T191215Z-standard`,
  all 135 runs identical to the monitor-v2 suite except timings.
- Small segments and the audit (monitor-v3, label noise on `src_e` = 11% of traffic, 10% audit, held-out seeds
  300-309, evaluation plan fixed before the run):

  | | uniform audit | same budget split by segment |
  |---|---|---|
  | label noise on `src_e` diagnosed | 1/10 | **9/10** |
  | false alerts on `src_e` (label noise / clean) | 0 / 0 | 0 / 0 |
  | label noise on `src_c` diagnosed | 10/10 | 10/10 |

  Sources: `results/bench-20261226T110037Z-standard-audit10-src_e`, `bench-20261226T110752Z-standard-audit10-byseg-src_e`,
  `bench-20261226T111436Z-standard-audit10` and `bench-20261226T111814Z-standard-audit10-byseg`.
  - Through the full product path, lab run 7 (same preset, seed and budget as run 6, split by segment) named label
    noise on `src_e`; lab run 6 (uniform) abstained.
  - The uniform audit suite on seeds 42-46 (`bench-20261226T112444Z-standard-audit10`) is identical to the session 9
    suite except timings.
  - Tried and not adopted: reading small segments over a longer window. It reached 6/10 on seeds 200-209; its
    alerts came too late for the diagnosis and reopened after the fault.
- Holdout misses:
  - prevalence_change seed 103 raised no alarm;
  - label_noise seed 107 raised one false alert;
  - unit_scale seeds 105 and 109 got "fix upstream" with no repair, because the unit hypothesis was only plausible.
- Under monitor-v1 (`results/bench-20261221T101501Z-standard`), prevalence_change and delayed_outcomes were detected
  0/5.
- A latency-gate bug made unit_scale seed 100's choice depend on machine load. It is fixed: all candidates are now
  timed in interleaved rounds.
- Periodic retraining changed forward ΔAP by −0.014 to +0.002: no material gain over doing nothing.
- Latency medians:
  - checkpoint 983 ms standard and 1,144 ms holdout, with 4 runs sharing the laptop; this varies with load;
  - 3.9 and 4.6 ms of monitoring per event;
  - scoring 11–15 ms per 256 rows.
- Real data (UCI, Mar–Apr 2013, 117,120 records):
  - one incident in each run, and the investigator abstained both times;
  - the 10 h default window produced a time-of-day artefact, which led to the per-project window option;
  - under monitor-v2 the 24 h run also raised `label_shift` (2 March: positive rate 0.031 vs 0.191). The positive-score
    check contradicted a pure base-rate change (positives scored 0.149 vs 0.615, z = −6.5), and the investigator
    still abstained;
  - details are in `docs/datasets.md`. There is no ground truth, so this is not an accuracy claim.

## Known gaps
- Without an outcome audit the investigator still abstains on label noise; it does not name it. With one it does,
  but the audit has only been simulated (an independent reviewer with a fixed 2% error rate); no real audit data
  has been tried, and the 5% tolerance has not been checked against a real reviewer's error rate.
- Small segments need a larger share of the audit. With a uniform 10% audit, `src_e` (11% of traffic) never reaches
  the 30-record minimum, and label noise there is not named (lab run 6). Splitting the budget by segment fixes it in
  the benchmark (9/10 held out) and in the lab (run 7); the lab's default is still uniform. The overview's Audit
  coverage warns when a segment is short, but does not list segments with no audited outcome at all.
- Segment naming was measured only where faults hit one segment (`src_c`). A fault spread over several segments makes
  the hypothesis name none; that case has no benchmark scenario.
- The base-rate and delay rules were measured on one simulator and one real stream. The delay rule has never fired
  on real data.
- CI history: the first run (`1597f10`) failed only in `sdk-py39`, because `ubuntu-latest` is now Ubuntu 26.04 and
  `actions/setup-python` has no Python 3.9 build for it. The job now installs 3.9 with uv, and every run since has
  passed. `actions/checkout@v4` and `setup-python@v5` still target the deprecated Node.js 20; that is a warning only,
  and the runner forces Node 24.
- `scripts/demo_flow.py` does not give the same numbers on every run, although every check passes each time.
  - The replay keeps running while the script asks it to pause, so the pause, and therefore the data the
    evaluation uses, lands at a different event time from run to run.
  - Two runs on the same images an hour apart (2026-12-29):
    - Compose rehearsal: paused at Jan 07 02:00; unit ×92; forward ΔAP +0.229 [0.18, 0.283];
    - showcase seed: paused at Jan 07 04:30; unit ×99; forward ΔAP +0.243 [0.191, 0.282].
  - The showcase seed's values match session 5. An earlier version of this file blamed library and policy
    changes; that was wrong.
- CI's `compose-build` job builds the images but does not start them; the full stack runs only locally.
- NumPy is capped below 2.5 (`packages/core/pyproject.toml`). With pandas 2.3.3, NumPy 2.5 warns inside pandas' own
  `Timedelta` constructor that a "generic" unit will become an error (333 warnings in a Linux test run). Lift the cap
  once a pandas release fixes this.
- Python versions differ by environment: the local `.venv` is Python 3.11.9, while CI and the Docker images use
  Python 3.12. The lockfile resolves some packages by Python version: NumPy is now 2.4.6 on both, but scikit-learn is
  1.9.1 on 3.11 and 1.10.0 on 3.12, and SciPy 1.17.1 and 1.18.1. The standard suite was rerun on Linux with Python
  3.12 (`results/bench-20261223T145306Z-standard-linux-py312`, recompute OK): all 135 runs are identical to the
  Windows suite in every field except timings.
- The local LLM summary has never run against a real model server.
- Benchmark provenance:
  - suites run before the first commit (2026-12-24) have an empty `code_revision`;
  - the session 11 suites record `28f380b` with `dirty: true`, because they ran with the changes that were
    committed afterwards as `a70d3b7`.

## Release readiness
- **CI:** passes on GitHub (all 5 jobs).
- **Ready locally:** builds, tests, Compose, backup/restore, a clean-checkout README run, LICENSE (Apache-2.0),
  NOTICE, SECURITY, CONTRIBUTING, CHANGELOG.
- **Needs the owner:**
  - release assets or tags;
  - any package publishing;
  - any public deployment. The showcase stack is ready and rehearsed locally (`docs/showcase.md`); it needs a
    server and a domain.

## Commands
bash (Git Bash on Windows uses `.venv/Scripts/`; macOS/Linux use `.venv/bin/`):
```bash
docker compose -f infra/docker-compose.yml up -d db
.venv/Scripts/python scripts/dev.py up
SENTINEL_TEST_DATABASE_URL=postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test \
  PYTHONUTF8=1 .venv/Scripts/python scripts/dev.py check
.venv/Scripts/python scripts/demo_flow.py
.venv/Scripts/python scripts/bench.py --profile smoke -j 4 && .venv/Scripts/python scripts/recompute_bench.py --latest
.venv/Scripts/python scripts/backup.py backup
```
PowerShell:
```powershell
docker compose -f infra/docker-compose.yml up -d db
.venv\Scripts\python scripts\dev.py up
$env:PYTHONUTF8 = "1"
$env:SENTINEL_TEST_DATABASE_URL = "postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test"
.venv\Scripts\python scripts\dev.py check
.venv\Scripts\python scripts\demo_flow.py
.venv\Scripts\python scripts\bench.py --profile smoke -j 4; if ($?) { .venv\Scripts\python scripts\recompute_bench.py --latest }
.venv\Scripts\python scripts\backup.py backup
```

## Resuming
Read `PROJECT_STATUS.md` first. It has the phase checklist, every verified result with its command, and the next steps.

**Current local state:**
- The dev Postgres container is running.
- No API, worker or web processes are running.
- No Compose rehearsal stacks remain. On 2026-12-29, `sentinelml-rc` (the full-stack rehearsal) and
  `sentinelml-showcase` (the read-only showcase rehearsal) were removed with their volumes and local images.
  Rebuild them with the commands in README and `docs/showcase.md`.
- The dev database holds:
  - UCI projects 8, 9, 11 and 12;
  - project 10, a partial run that was aborted after records were dropped (ignore it);
  - lab run 6 (project 13, label noise on src_e, uniform 10% audit);
  - lab run 7 (project 14, the same run with the audit split by segment);
  - demo run 8 (project 15, unit mismatch, seed 42), which `demo_flow` drove through evaluation, approval and
    rollback on 2026-12-30. The README screenshots in `docs/images/` come from it.
- The UCI download (about 970 MB) is in `data/external/`, which Git ignores.

**Windows notes:**
- The repository sits under OneDrive. More than once, the Next dev server could not read a file in `node_modules`
  (os error 32: file in use), and pages returned 500 until `dev.py up` was restarted. If Playwright fails with a
  "Build Error" overlay, restart the stack.
- A Playwright run hung once while the laptop slept; rerun it.
- Stopping a background `dev.py up` leaves its child processes running. Stop the whole process tree
  (`taskkill /PID <pid> /T /F`) and check that none remain.
