# SentinelML handoff (2026-12-23)

Everything below was run on one Windows 11 laptop. The code is pushed to https://github.com/krishna26005-debug/SentinelML (`main`). The CI workflow passes on GitHub
(all 5 jobs, commit `ebff4aa`). Nothing has been published, tagged or deployed. Apart from CI, these are local
results; they do not show production readiness.

## What works
- **Incident replay with a paired control.**
  - A generated stream with an injected fault runs through the same ingest, scoring and monitoring code as user data.
  - The timeline can be scrubbed: as-of reads never return data later than the cursor.
  - The first signal is shown separately from label arrival.
  - The investigator weighs competing explanations and can abstain.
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

## Tests run (latest)
| Suite | Result |
|---|---|
| `scripts/dev.py check`: ruff, format, mypy (58 files), pytest, ESLint, tsc, Vitest | 7/7 steps ok |
| pytest (core, API on Postgres, worker takeover incl. a killed OS process, recovery flow) | **121 passed** (519 s) |
| Vitest | **14 passed** |
| Playwright: 4 screen sizes, light theme, axe, keyboard | **7/7 passed** (10.4 min, against `dev.py up` with monitor-v2; earlier also against the Compose web container) |
| `scripts/demo_flow.py`: end-to-end story over HTTP | passed on the Compose stack and on a clean checkout (same frozen hash `a213aa134cac4178`) |
| Benchmark recompute (`scripts/recompute_bench.py`) | exit 0 on the v2 standard and holdout suites; exit 1 on a tampered copy |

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
- Through the full product path (simulation lab run 6: API, worker, ingestion, monitoring), the lab's label-noise preset on `src_e`, the smallest segment (about 11% of traffic), with a 10% audit still abstained: `src_e` never reached the 30-record minimum (at most 29 audited records with labels in the look-back; 8 of 25 disagreed at one point). The minimum was not lowered after seeing this. In the offline benchmark, the same 10% budget split equally by segment fixes it: on held-out seeds 300-309, label noise on `src_e` was diagnosed in 9/10 runs instead of 1/10, with no extra false alerts, and `src_c` stayed at 10/10 (`results/bench-20261226T110752Z-standard-audit10-byseg-src_e`). Through the full product path, lab run 7 (the same preset, seed and 10% budget as run 6, with "Audit sampling: equal per source") named label noise on `src_e` and recommended fixing the label feed, where run 6 abstained. The project overview now shows **Audit coverage**, which names segments with too few audited outcomes and how much larger their audit would need to be. Reading small segments over a longer window was tried and not adopted (held out: 6/10, alerts too late and reopened after the fault).
- Segment naming was measured only where faults hit one segment (`src_c`). A fault spread over several segments makes
  the hypothesis name none; that case has no benchmark scenario.
- The base-rate and delay rules were measured on one simulator and one real stream. The delay rule has never fired
  on real data.
- CI on GitHub: the first run (`1597f10`) failed only in `sdk-py39`. `ubuntu-latest` is now Ubuntu 26.04 and
  `actions/setup-python` has no Python 3.9 build for it, so the job now installs 3.9 with uv. The next run (`ebff4aa`,
  https://github.com/krishna26005-debug/SentinelML/actions/runs/51641404337) passed all 5 jobs: python, web, sdk-py39, bench-smoke, compose-build.
  `actions/checkout@v4` and `setup-python@v5` still target the deprecated Node.js 20 (a warning; the runner forces
  Node 24).
- Before the push, the CI commands were run locally on 2026-12-23 from
  a copy holding only the 168 files Git would track: `uv sync --frozen`, ruff, mypy, pytest (121 passed, importlib
  mode), the SDK on Python 3.9.25 (9 passed), the benchmark smoke run and recompute, the web job (frozen install,
  lint, typecheck, 14 tests, production build) and the Compose build. The Compose build failed on a fresh copy and is
  fixed (see CHANGELOG). The Python and web jobs were also run in Linux containers (`python:3.12-bookworm` with uv
  0.14.0: 121 passed, 0 skipped, including the POSIX kill path; `node:24-bookworm-slim`, Node 24.24.0: lint,
  typecheck, 14 tests, build).
- NumPy is capped below 2.5 (`packages/core/pyproject.toml`). With pandas 2.3.3, NumPy 2.5 warns inside pandas' own
  `Timedelta` constructor that a "generic" unit will become an error (333 warnings in a Linux test run). Lift the cap
  once a pandas release fixes this.
- Python versions differ by environment: the local `.venv` is Python 3.11.9, while CI and the Docker images use
  Python 3.12. The lockfile resolves some packages by Python version: NumPy is now 2.4.6 on both, but scikit-learn is
  1.9.1 on 3.11 and 1.10.0 on 3.12, and SciPy 1.17.1 and 1.18.1. The standard suite was rerun on Linux with Python
  3.12 (`results/bench-20261223T145306Z-standard-linux-py312`, recompute OK): all 135 runs are identical to the
  Windows suite in every field except timings.
- The local LLM summary has never run against a real model server.
- Every benchmark suite in `results/` predates the first commit, so its manifest has an empty `code_revision`. New
  runs record the commit (checked: `scripts/bench.py`'s `_git()` returns `4fc142a…`, not dirty).

## Release readiness
- **CI:** passes on GitHub (all 5 jobs).
- **Ready locally:** builds, tests, Compose, backup/restore, a clean-checkout README run, LICENSE (Apache-2.0),
  NOTICE, SECURITY, CONTRIBUTING, CHANGELOG.
- **Needs the owner:**
  - release assets or tags;
  - any package publishing;
  - any public deployment (showcase mode).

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
- The `sentinelml-rc` Compose stack (containers, volumes, built images) was removed on 2026-12-24 at the owner's
  request.
- The dev database holds UCI projects 8, 9, 11 and 12, plus project 10: a partial run that was aborted after records
  were dropped. Ignore it.
- The UCI download (about 970 MB) is in `data/external/`, which Git ignores.

**Windows note:** the repository sits under OneDrive. Once this session, the Next dev server could not read a file in
`node_modules` (os error 32: file in use), and every page returned 500 until the stack was restarted. If Playwright
fails with a "Build Error" overlay, restart `dev.py up`.
