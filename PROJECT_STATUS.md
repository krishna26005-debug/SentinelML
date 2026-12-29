# SentinelML — project status

Last updated: 2026-12-24 (session 9). Pushed to https://github.com/krishna26005-debug/SentinelML (`main`, at the
owner's request). CI passes on GitHub: all 5 jobs on `ebff4aa`.

## Phase checklist
- [x] 0 Foundation
- [x] 1 First replay
- [x] 2 Scientific core
- [x] 3 Recovery
- [x] 5 Product UI: all routes, two design passes, screenshots at four sizes
- [x] 4 Integrations
  - Done:
    - the SDK and `examples/sdk_quickstart.py`;
    - the optional local LLM summary (`SENTINEL_LOCAL_LLM_URL`). It sends only evidence statements, validates the reply against evidence IDs and numbers, and rejects action verbs. Covered by 8 tests with a loopback stub provider; never run against a real Ollama.
  - UCI Electricity adapter: done, real-data runs recorded (see Session 6).
- [x] 6 Measurement
  - `scripts/bench.py` runs the smoke and standard profiles.
  - Baselines in `sentinel_core.bench.baselines`.
  - Latency table.
  - `scripts/recompute_bench.py` recomputes the summary and fails on any mismatch.
- [~] 7 Release
  - Done:
    - Dockerfiles: images built; containers run non-root (uid 10001 and node).
    - `.dockerignore`, `.env.example`, `scripts/backup.py`, `scripts/dev.py`, `.github/workflows/ci.yml`.
    - README, LICENSE (canonical Apache-2.0 text, md5 86d3f3a9…), NOTICE, CONTRIBUTING, SECURITY, CODE_OF_CONDUCT, CHANGELOG.
    - `docs/architecture.md`, `docs/api.md`, `docs/benchmarks.md`.
  - To do: clean-checkout README rehearsal (including `scripts/dev.py up`, not yet run), release assets. (CI now runs on GitHub and passes.)
- [x] API integration tests on Postgres: `services/api/tests`, 25 tests (one marked `slow`)

## Verified this session (commands run on this machine)
- **Python tests.** `SENTINEL_TEST_DATABASE_URL=…/sentinel_test python -m pytest -o addopts="--import-mode=importlib"`: **101 passed** in 150 s (the 93 below plus 8 LLM-summary tests; final run after all fixes).
  - 59 core, including 4 new baseline tests.
  - 9 SDK.
  - 25 API. The API tests cover:
    - migrations at head and the local workspace bootstrap;
    - duplicate and conflicting IDs; outcome validation; the error envelope; the demo-workspace guard;
    - delayed outcomes and as-of overview/incidents;
    - showcase mode refusing six kinds of mutation with 403;
    - private-mode 401, cross-workspace reads returning 404, viewer writes returning 403;
    - API key scoping, revocation, tampering, and hash-only storage;
    - the origin check and the 413 body limit;
    - queue: idempotent enqueue, lease takeover after a worker crash, final-attempt failure, retry backoff, 8 concurrent claimers, cancel;
    - SSE stream plus `Last-Event-ID` resume, and 404 for an unknown run;
    - end to end: replay → incident → evaluation → forward test → **two concurrent approvals (one 200, one 409)** → stale rollback 409 → rollback → stale approval 409 → audit trail.
- **Static checks.** `ruff check`, `ruff format --check`, and mypy over 56 source files: all clean.
- **Web.** `tsc` clean, ESLint 0 problems, **Vitest 14 passed** (new: `src/lib/format.test.ts`, `src/lib/api.test.ts`), `next build` OK.
- **Playwright** (`SENTINEL_PW_CHANNEL=chrome`): 7/7 passed after the rebuild.
  - The first run failed axe: the wide benchmark table was not keyboard-scrollable. Fixed, then the rerun passed.
- **Benchmark suites** (both verified with `scripts/recompute_bench.py`, exit 0). A tampered copy made the script exit 1.
  - `results/bench-20261221T101329Z-smoke`: 12 rows, 0 failed.
  - `results/bench-20261221T101501Z-standard`: 135 rows (9 scenarios × 5 seeds × 3 strategies), 0 failed, 14 min with `-j 4`.
- **Backup.** `scripts/backup.py backup`: 23 tables, 77,936 rows, 5 artifact files.
  - `restore --target-db sentinel_restore_check`: row counts match. That scratch database was then dropped.
  - Refuses an existing target database and a wrong `--confirm-overwrite` name.
- **Compose rehearsal.**
  - Project `sentinelml-rc` with its own volume, on ports 55433/18000/13000, built from scratch: migrate exited 0, and api, worker and web are healthy.
  - `scripts/demo_flow.py --api http://127.0.0.1:18000` passed every check: diagnosis → frozen data_correction → forward ΔAP +0.243 [0.191, 0.282] → activation (probe 0.989 → 0.463) → next 50 predictions on p2 → rollback (probe 0.989) → stale approval 409 → audit trail.
  - Playwright against the Compose web container (`SENTINEL_WEB_URL=http://127.0.0.1:13000`): 7/7.
  - The stack is stopped, not removed. Remove it with `docker compose -p sentinelml-rc -f infra/docker-compose.yml down -v`.
- **CI on GitHub (2026-12-24):** passes, all 5 jobs on `ebff4aa` (see Session 10).

## Standard benchmark results (seeds 42–46, from summary.json)
| scenario | SentinelML detect / false alerts per run / diagnosis | fixed-threshold detect / false alerts per run | SentinelML action, forward ΔAP | periodic retrain ΔAP |
|---|---|---|---|---|
| none | – / 0 / – | – / 0.8 | – | skipped (no decision point) |
| unit_scale | 5/5 / 0 / 5/5 | 5/5 / 0.2 | data_correction ×5, +0.203; CI low > 0 in 5/5; recovery 100% | −0.006 |
| harmless_shift | 5/5 / 0 / 5/5 | 3/5 / 0.2 | no_change ×5 | −0.006 |
| concept_change | 5/5 / 0 / 5/5 | 5/5 / 0.2 | no_change ×5 (forward test did not confirm a retrain) | −0.004 |
| schema_violation | 5/5 / 0 / 5/5 | 5/5 / 0.2 | no_change ×5 | −0.006 |
| missing_values | 5/5 / 0 / **0/5 (abstains every time)** | 2/5 / 0.2 | no_change ×5 | −0.010 |
| label_noise | 5/5 / 0 / **0/5** | 3/5 / 0.2 | no_change ×5 | −0.014 |
| prevalence_change | **0/5** | 3/5 / 0.2 | – | skipped |
| delayed_outcomes | **0/5** | 4/5 / 0.2 | – | skipped |

Latency, medians on this laptop:
- checkpoint 620 ms (p95 max 1,359 ms);
- 2.5 ms of monitoring per replayed event;
- serving pipeline 13.5 ms per 256-row batch;
- report 1.0 ms;
- one full scenario 56 s.

## Fixed this session
- **Job queue (real bugs, found by the new tests):**
  - `jobs.fail` read a cached `Job`. A worker whose lease had expired could put a job that another worker now held back in the queue. It now does a fresh `SELECT … FOR UPDATE` and returns "lost".
  - `jobs.claim` left a read transaction open for the whole job. Postgres `now()` stayed at the claim time, which delayed lease-expiry detection and pinned a snapshot. It now commits after loading the job.
  - `request_cancel` now takes a locked, fresh read.
- `run_scenario(keep_frames=True)` and per-checkpoint timings support the benchmarks.
- `ruff format` now formats Markdown code blocks (`packages/sdk/README.md`).
- `alembic.ini` now uses `path_separator`.
- **Pause acknowledgement.** On the Compose stack, `demo_flow` once saw 50 post-activation predictions scored by p1. A replay step was in flight when the pause was requested and committed after the client read the clock. Those rows were genuinely scored before activation, so the data was correct, but clients could not tell when a pause had taken effect. The worker now sets `progress.phase = "paused"` when it observes the pause, and `demo_flow` waits for it. Rerun: all checks pass.

## Known limitations / notes
- Detection and diagnosis gaps (current policy `monitor-v3`; updated 2026-12-30, full table in `HANDOFF.md`):
  - **label_noise**: detected, but without an outcome audit the investigator abstains (0/5, 0/10 holdout). With a
    simulated 10% audit it is named 5/5 and 10/10. On a small segment (`src_e`, 11% of traffic) it needs the audit
    split by segment: 9/10, versus 1/10 with a uniform audit. The audit has only been simulated.
  - **prevalence_change**: 5/5, and 9/10 on holdout seeds 100–109 (seed 103 raised no alarm).
  - **unit_scale**: holdout seeds 105 and 109 got "fix upstream" with no repair (hypothesis only plausible).
  - Earlier gaps now closed: under monitor-v1, prevalence_change and delayed_outcomes were detected 0/5, and
    missing_values always abstained. Now all three are detected and diagnosed 5/5 and 10/10 (prevalence_change 9/10).
- Policies were tuned on seed 42. Check any new change on seeds it was not tuned on (100–109, 200–209, 300–309 have
  been used as holdouts).
- Periodic retraining (every 2,000 events, last 3,000 labelled rows) never beat leaving the model alone on the forward rows in this simulator.
- SentinelML raises one alert per condition. Its alert-level duplicates are high (unit_scale 8.4 per run); at incident level they are 0.
- Benchmarks page: on wide tables the diagnosis, ΔAP and recovery columns are off-screen at 1440 px (the table scrolls). Consider a narrower default column set.
- Benchmark suites run before the first commit have an empty `code_revision`; new runs record the commit.
- The SDK is tested on 3.11 here and on Python 3.9 in CI (passing).
- Stored evaluation 1 keeps the old reason wording. The demo probe is an `src_a` record, so it scores the same under p1 and p2.
- Worker takeover mid-replay is tested in-process (`test_worker_takeover.py`) and with a real hard-killed worker process (`test_worker_process_kill.py`). The Compose containers have not been killed this way.

## Session 5 (verified)
- **Clean-checkout rehearsal** (tree copied without generated folders, README followed literally):
  - `uv sync` failed with the OneDrive/cloud hardlink error; `UV_LINK_MODE=copy` works. README now documents it.
  - `pnpm install` OK. `scripts/dev.py up` started migrations, API, worker and web.
  - `scripts/demo_flow.py` passed every check. Frozen hash `a213aa134cac4178`, identical to the Compose run on a separate database.
- **Found:** a worker from an earlier session had kept running after its wrapper shell was stopped. It ran pre-fix code, claimed the demo replay and never acknowledged the pause.
  - Killed by PID.
  - Its replay was then resumed by the new worker (job attempt 2) with no duplicate or missing predictions.
  - README notes how to stop orphaned dev processes.
- **Fixed: replay off-by-one.** The worker's first step used `event_time > start_time`, so event 1 (exactly at start) was never ingested. Every DB replay so far had 11,999 of 12,000 events. The offline benchmark path was not affected.
- **New test** `services/api/tests/test_worker_takeover.py` (slow): a "doomed" worker claims a replay, commits 4 steps, then stops. A rescue worker takes over after the lease expires, and the run finishes with exactly 12,000 distinct predictions on job attempt 2.
- `scripts/dev.py` output is line-buffered (the "started" lines were invisible when redirected).
- **Benchmarks page:** the summary is split into "Detection" and "Diagnosis and repair" tables with short headers. The detection table fits at 1440 px.
- **Playwright:** the screen and axe sweeps had outgrown the 60 s per-test limit (more pages; newest demo project has decision history). They now have 180 s.
  - Full suite 7/7 before the label change; 1440 and axe re-verified after it (2/2).
- **Python:** 102 passed (`SENTINEL_TEST_DATABASE_URL` set). Ruff and mypy clean (`.mypy_cache` had to be cleared once; stale entries gave false attr-defined errors).
- **UCI Electricity licence** (read from https://archive.ics.uci.edu/dataset/321/electricityloaddiagrams20112014):
  - CC BY 4.0, citation: Trindade, A. (2015), doi:10.24432/C58C86.
  - 249 MB zip (678 MB txt): 370 clients × 140,256 quarter-hour kW readings. Time series with no classification target.
  - The OpenML Elec2 page did not render, so its licence is **unverified**; do not use Elec2 until it is.

## Session 6 (verified)
- **UCI Electricity adapter complete:**
  - `scripts/fetch_uci_electricity.py` downloaded and verified the file: zip 261,335,609 B, txt 710,998,915 B (sha256 `d51565f2…124b`), 370 clients; comma decimals confirmed.
  - `sentinel_core.datasets.uci_electricity` (6 tests), `examples/uci_electricity.py`, `docs/datasets.md` (with results), and attribution in NOTICE.
- **New API features:**
  - `POST /monitor {"as_of"}` backfill: append-only, 409 `checkpoint_order`, 422 `as_of_in_future`;
  - per-project `monitoring: {window_seconds, checkpoint_seconds}` on `POST /v1/projects`, 422 `invalid_monitoring`.
  - Both have API tests. OpenAPI and TS types regenerated.
- **Real-data runs** (40 clients, replay Mar–Apr 2013; full table in `docs/datasets.md`):
  - Common to both: 117,120 records accepted, 0 rejected, 0 dropped. Model AP 0.775 on the reference, 0.711 on the replay.
  - 10 h window: 1 incident, "Recall fell". Mostly a window artefact: windows that cover night and morning hours have recall 0.45–0.61 and evening windows 0.85–0.98, against a reference pooled over all hours. This motivated the window override.
  - 24 h window: 1 incident, "Precision fell". Spring has fewer peak hours (0.156 vs 0.192), and precision at the fixed threshold follows positives per day; the lowest days were Sundays and Easter.
  - The investigator abstained in both runs ("inconclusive", recommend monitor). No repair was evaluated.
  - There is no ground truth, so this is not an accuracy claim.
- **Checks:** `scripts/dev.py check` passed 7/7: ruff, format, mypy (58 files), **pytest 110 passed** (251 s), ESLint, tsc, **Vitest 14 passed**.
- **Playwright re-run** against `dev.py up`: **7/7 passed** (4.3 min): screens at four sizes, light theme, axe, keyboard. Real-data project pages `/projects/8` and `/projects/9` return 200.
- **Not re-run after this session's changes:** Compose rehearsal and benchmarks. The core statistics were unchanged; the API gained optional fields.
- **Cleanup:** the dev stack is stopped, with 0 SentinelML python/node processes left. Dev Postgres is still running. The `sentinelml-rc` Compose stack is stopped, not removed.

## Session 7 (verified): monitoring policy monitor-v2
- New rules `label_shift` (base rate vs reference) and `label_delay` (coverage vs its own lagged baseline).
  - The investigator checks whether positives still score like reference positives, which separates a base-rate change
    from a label change.
  - New actions: `wait_for_labels`, and a threshold review.
  - Config: `configs/monitoring/monitor-v2.json`; documented in `docs/detection.md`.
- Recovery latency gate: all candidates are timed in interleaved best-of rounds (`repair/candidates.py`).
  - Before: unit_scale seed 100 chose no_change under `-j 4` and data_correction when run alone.
  - Now it chooses data_correction under `-j 4` too.
- `dev.py check`: 7/7; pytest **114 passed** (271 s); Vitest 14.
- `results/bench-20261221T185302Z-standard`: 135 runs, recompute OK.
  - prevalence_change and delayed_outcomes: detected and diagnosed 5/5 (v1: 0/5).
  - label_noise: abstains 5/5.
  - null stream: 0 false alerts.
- `results/bench-20261221T192637Z-standard` (holdout, seeds 100–109): 270 runs, recompute OK.
  - prevalence_change 9/10 (seed 103: no alarm).
  - label_noise: 1 false alert (seed 107).
  - unit_scale: data_correction 8/10, +0.152; seeds 105 and 109 get fix_upstream (unit hypothesis only plausible;
    pre-existing).
- Latency median checkpoint 1,165 ms standard and 943 ms holdout (v1: 620 ms). Varies with load; not separated from
  the cost of the new rules.
- README, HANDOFF, CHANGELOG and `docs/architecture.md` updated.
- UCI 24 h rerun under v2 (`results/uci-electricity-20261222T103508Z`, project 12): 117,120 accepted, 0 dropped,
  1,237 s.
  - Same single "Precision fell" incident.
  - New `label_shift:*` (2 March, 0.031 vs 0.191). The positive-score check gave z = −6.5, so `prevalence_shift`
    was contradicted.
  - The investigator still abstains. Written up in `docs/datasets.md`.
- Two bugs found by that rerun, both fixed:
  - `examples/uci_electricity.py` left outcomes to the SDK's 30 s close timeout, and one run dropped 8,560 records
    (project 10, discarded). It now drains and aborts unless every record is accepted.
  - The API's `window_summary` dropped `mean_score_pos`/`sd_score_pos`. Fixed, with the regression test
    `services/api/tests/test_monitoring_persistence.py`.
- Playwright against `dev.py up`: **7/7** (10.4 min).
  - The first attempt failed 7/7 on a Next dev "Build Error": os error 32, a `node_modules` file locked, likely by
    OneDrive or AV.
  - After a stack restart, all passed.
- New `services/api/tests/test_worker_process_kill.py`, run at the owner's request:
  - starts a real worker process (lease 5 s) and kills its process tree after at least 2,000 events
    (`taskkill /T /F`; SIGKILL to the process group elsewhere);
  - checks the interpreter pid is gone and the lease still names the dead worker;
  - a second worker process then finishes the run: job attempts 2, a new owner, 12,000 distinct events;
  - passed twice (108 s, 99 s), with no orphan processes.
- Investigator: missing values were never named, and the run abstained on every one.
  - Cause: the `missing_data` hypothesis was built only from flagged drift evidence, and the drift tests ignore nulls,
    so merchant_risk with 14% of values missing tested "stable".
  - Fix: missingness is now checked on every feature's drift evidence. The segment is taken only from the contract
    findings. New test: `test_missing_values_are_named_even_when_the_present_values_look_stable`.
- `results/bench-20261222T163442Z-standard` (135 runs) and `results/bench-20261222T171713Z-standard` (holdout,
  270 runs): recompute OK on both.
  - The only change from the previous suites: missing_values diagnosis went to 5/5 and 10/10 (was 0, abstained).
    Action fix_upstream; recovery no_change.
  - Checkpoint median: 1,155 ms standard and 538 ms holdout, on the same monitoring code. This confirms the latency
    numbers mostly reflect machine load.
- Final `dev.py check`: 7/7; pytest **117 passed** (350 s); Vitest 14.

## Session 8 (2026-12-23, verified): segment localisation
- Code (done, core tests + ruff + mypy pass; web tsc/eslint pass):
  - `drift/integrity.py`: generic `rate_by_segment` (Wilson z = 3.29 lower bound > segment's own reference rate +
    0.05); used by missingness and now unseen_category findings (`by_segment`, `affected_segments`; no `segment`
    key, so alert keys are unchanged).
  - `investigate/investigator.py`: missing_data, schema_change and concept_drift hypotheses name a segment only when
    exactly one is implicated (concept_drift: segments of per-segment performance alerts; overall adds none).
  - `evaluation/scoring.py` `segment_match`; `scripts/bench.py` + `recompute_bench.py` add `feature_match_rate`
    and `segment_match_rate` (old suites still recompute OK); benchmarks page shows "right feature"/"right segment".
  - Tests added: test_drift (missingness by segment, unseen category by segment, segment_match scoring);
    test_monitoring (missing-values segment, concept drift segment).
  - Docs done: `docs/detection.md` ("Which segment a hypothesis names"), `docs/benchmarks.md`, CHANGELOG.
- Benchmarks:
  - `bench-20261222T191815Z-standard` / `bench-20261222T195831Z-standard` (missing-values segment only): recompute
    OK; every old metric identical; segment match 1.0 except concept_change and schema_violation 0.0 (hypotheses named
    no segment) -> fixed above.
  - `bench-20261222T204419Z-standard` (standard, after the fix): recompute OK, old metrics identical, segment match
    1.0 for every diagnosed scenario (label_noise abstains -> none).
  - `bench-20261222T211604Z-standard` (holdout seeds 100–109, after the fix): 270 rows, 0 failed, recompute OK;
    old metrics identical to `bench-20261222T195831Z-standard`; segment match 1.0 for every diagnosed scenario
    (prevalence_change 9/10 diagnosed, label_noise abstains).

- Final `dev.py check` (after starting Docker Desktop; a first attempt had 29 DB errors because Postgres was down):
  7/7; pytest **121 passed** (519 s); Vitest 14. README and HANDOFF updated to the session 8 suites.

- CI rehearsal (local, from `scratchpad/ci-clean`, a copy of the 168 files `git ls-files -co --exclude-standard`
  lists; no secrets, logs, results or data among them):
  - `uv sync --frozen` (needs `UV_LINK_MODE=copy` on this OneDrive machine: uv cache hardlinks fail with os error
    396), ruff check + format, mypy 58 files: clean;
  - pytest `-o addopts="--import-mode=importlib"`: **121 passed** (700 s);
  - SDK on Python 3.9.25 alone (`uv venv -p 3.9`, pytest + SDK only): 9 passed (one warning: the root `timeout`
    pytest option is unknown without pytest-timeout);
  - bench smoke `-j 2` + recompute: 12 rows, 0 failed, OK;
  - web: frozen install, lint, typecheck, Vitest 14, `pnpm build` (12 routes) on Node 26 (CI uses 24);
  - Compose: config OK; **build failed** on the web image (`/web/public` not found: empty folder, not kept by Git).
    Fixed in `infra/web.Dockerfile` (`mkdir -p public` before the build); rebuilt OK; the web image served
    `/benchmarks` with 200 on 127.0.0.1. Scratch images `sentinelml-ci-*` removed.
  - Linux (Docker, from `scratchpad/ci-linux`, mounted read-only and copied in): `python:3.12-bookworm` + uv 0.14.0:
    `uv sync --frozen`, ruff, format, mypy clean; pytest **121 passed, 0 skipped** (169 s), including the worker kill
    test's POSIX branch; 333 DeprecationWarnings, all NumPy's "generic timedelta unit" from pandas 2.3.3 on NumPy
    2.5.5 (not changed: dependency decision). Reproduced in a bare container: `pd.Timedelta(hours=1)` alone warns
    (pandas `timedeltas.pyx` line 1807), so it is not this code. Local `.venv` is Python 3.11.9 / NumPy 2.4.6 (no
    warning); CI and images are 3.12 / NumPy 2.5.5: the lockfile resolves NumPy by Python version. `node:24-bookworm-slim` (Node 24.24.0): frozen install, lint,
    typecheck, Vitest 14, build: OK.

- Dependency fixes ("do what is the best option"):
  - `packages/core/pyproject.toml`: `numpy>=2.1,<2.5`; `uv lock` changed only NumPy (2.5.5 -> 2.4.6 on 3.12).
  - `model/train.py`: dropped `C=1.0` (the default; deprecated in scikit-learn 1.10, used on 3.12).
  - Local `uv sync --frozen` hit OneDrive "Access is denied" on `.venv` dist-info folders twice; the third run
    succeeded and all packages import.
  - Windows `dev.py check`: 7/7, pytest **121 passed** (625 s), Vitest 14.
  - Linux `python:3.12-bookworm` job: 121 passed, **0 warnings** (was 333).
  - Smoke bench `bench-20261223T105403Z-smoke`: recompute OK; all 12 runs identical (every scalar field except
    timings) to the same seed/scenario/strategy in `bench-20261222T204419Z-standard`.
  - Still split by Python version in the lock: scikit-learn 1.9.1 / 1.10.0, SciPy 1.17.1 / 1.18.1.
  - Standard suite on Linux `python:3.12-bookworm` (Python 3.12.16, NumPy 2.4.6, SciPy 1.18.1, scikit-learn 1.10.0,
    pandas 2.3.3): `results/bench-20261223T145306Z-standard-linux-py312`, 135 rows, 0 failed, recompute OK (in the
    container and again on Windows). All 135 runs identical to `bench-20261222T204419Z-standard` in every field
    except timings (`timings`, `*_s`, `*_ms`).

## Session 9 (2026-12-24, verified): outcome audit, policy monitor-v3
Owner said "do what is the best option"; chosen because label noise was the main diagnosis gap (always abstained)
and commit/push/publish need explicit authorisation.
- Core:
  - `sim/audit.py`: `AuditConfig(fraction=0, error_rate=0.02, lag_events=750)`, `audit_outcomes()`; own RNG stream
    (spawn key 1009), records `true_label` of the impaired frame (the world after concept/base-rate changes, before
    label-feed faults). Lives in the simulator; detectors never read it.
  - `monitoring/config.py` + `configs/monitoring/monitor-v3.json`: version monitor-v3; `audit_window_seconds`
    108,000, `audit_min_n` 30, `audit_max_disagreement` 0.05. admin route and worker load monitor-v3.json.
  - `monitoring/engine.py`: `visible()` ignores `source == "audit"`; `audit_agreement()` (as-of safe, latest per
    source, per segment); `trailing["audit"]` only when audit outcomes exist; skipped for stored v1/v2 policies.
  - `monitoring/policy.py`: `label_disagreement` alert (Wilson z = 3.29 lower bound > 0.05, n >= 30), immediate.
  - `investigate/investigator.py`: `ev:audit:<scope>` evidence; label_quality supported when disagreement is
    elevated (score max(concept, 1.5) + 2, segment when one scope), contradicted when the audit's upper bound is below
    the label shift's |observed - reference|; action fix_upstream with label rationale.
  - `bench/offline.py` `run_scenario(..., audit=)`: monitoring gets primary + audit; recovery/baselines primary only.
- API/worker/SDK/web: `OutcomeEvent.source` + check constraint + unique key incl. source; migration `0002`;
  `OutcomeIn.source`; `load_frames` returns source; `recovery.primary_labels()`; `RunConfig.audit_fraction` (in the
  resolved config only when > 0, so old hashes hold); worker sends audit outcomes; SDK `log_outcome(source=)`; lab
  field "Audited outcomes (%)"; incident drawer line for `label_disagreement`; OpenAPI + generated types refreshed.
- Tests added: core 7 (audit never a correction; as-of audit agreement + pre-v3 skip; alert rule; investigator
  supports / rules out / stays tied without audit; simulator audit); API 4 (stored beside primary; compared not used,
  alert end to end; models match migrations; replay sends audit only when asked).
- Seed 42 direct: label_noise with 10% audit -> label_quality supported, src_c (12/44 disagree vs 1-3 elsewhere),
  fix_upstream; concept_change / prevalence_change unchanged; null 0 alerts.
- Benchmarks (all 0 failed, recompute OK):
  - `bench-20261223T191215Z-standard` (monitor-v3, no audit): 135/135 runs identical to `bench-20261222T204419Z`
    except timings.
  - `bench-20261223T195649Z-standard-audit10`: label_noise diagnosis 0/5 -> 5/5, segment 5/5; only other change:
    label_noise duplicates/run 2.6 -> 3.8. Baselines unchanged; null 0 false alerts.
  - `bench-20261223T232419Z-standard-audit10` (holdout 100-109): label_noise 0/10 -> 10/10, segment 10/10;
    duplicates 3.2 -> 5.0; seed 107's existing false alert remains; everything else as `bench-20261222T211604Z`.
- Final `dev.py check`: 7/7, pytest **132 passed** (458 s), Vitest 14. Playwright against `dev.py up`: **7/7**
  (5.3 min), including axe on the lab page with the new field.
- Product path: lab run 6 (`label_noise` preset = segment `src_e`, duration 6000, `audit_fraction` 0.1, project 13
  in the dev DB): incident "Recall fell for src_e" (performance src_e, label_shift src_e, performance *); no
  `label_disagreement`; investigation abstained (concept 2.6 = label quality 2.6). Stored checkpoints: `src_e`
  audit n at most 29 (< `audit_min_n` 30); 8/25 disagreed at 2026-01-08T10:30. Not tuned after the fact: recorded
  as a limit (small segments need a larger audit share or longer look-back).
- Not done: no real audit data has been tried.

## Session 10 (2026-12-24, verified): first commit, push and CI
- Commits at the owner's request: `4fc142a` (initial, 172 files), `1597f10` (docs), `ebff4aa` (CI fix). Remote
  `origin` = https://github.com/krishna26005-debug/SentinelML; `main` tracks `origin/main`.
- First CI run (`1597f10`): python, web, bench-smoke and compose-build passed; `sdk-py39` failed in
  `actions/setup-python` ("The version '3.9' with architecture 'x64' was not found for Ubuntu 26.04").
- Fix: the job installs 3.9 with uv (`uv venv -p 3.9 .venv-sdk`). Same commands run locally first: Python 3.9.25,
  9 passed.
- Second run (`ebff4aa`, https://github.com/krishna26005-debug/SentinelML/actions/runs/51641404337): all 5 jobs passed.
- `scripts/bench.py` now records `code_revision` (checked: `_git()` returned `4fc142a…`, not dirty).
- `gh` is not installed; CI status was read from the public GitHub API.
- At the owner's request, removed the `sentinelml-rc` Compose stack (`down -v --rmi local`: 5 containers, 2 volumes,
  4 built images) and the scratchpad `clean/` copy. The dev Postgres (`sentinelml-db-1`) is untouched.

## Session 11 (2026-12-26, verified; change NOT adopted): small segments and the outcome audit
**Problem.** With a 10% audit, `src_e` (11% of traffic) has about 2,250 x 0.11 x 0.10 = 25 audit/primary pairs in
the 108,000 s window: the window holds 3,000 events, and audit labels arrive 750 events after the prediction. That
is below `audit_min_n` (30), so label noise on `src_e` is never flagged (lab run 6).

**Design (dev seeds 42-46 only)**, scratch analysis of label_noise (30% flips, onset 3001, 6,000 events) on each
segment, mirroring `audit_agreement` and the alert rule:

| option | src_e detected | src_e median delay (events) | false checkpoints | src_e alert linger (events) |
|---|---|---|---|---|
| current: 10% uniform | 0/5 | - | 0 | - |
| 20% uniform audit | 5/5 | 1,749 | 0 | 1,749 |
| 10% stratified by segment | 5/5 | 1,499 | 0 | 1,749 |
| 10% + look-back up to 2x for scopes under `audit_min_n` | 5/5 | 2,999 | 0 | 2,999 |
| 10% + look-back up to 3x | 5/5 | 2,999 | 0 | 2,999 |

Segments a-d were detected 5/5 under every option.

**Chosen: look-back up to 2x, as policy `monitor-v4`.** SentinelML cannot choose how a user samples their audit,
but it can choose how it reads one. This fix costs no extra labelling, and scopes that already reach `audit_min_n`
are read as before. Cost: small segments alert about 1,250 events later, and their alerts stay on about 1,250
events longer, than with a bigger audit. The docs will recommend stratified audits to users who can choose.
Stored policies v1-v3 keep their behaviour.

**Evaluation plan (fixed before any holdout run).**
- Fresh seeds 200-209 (never run before), `--audit-fraction 0.1 --segment src_e`, scenarios `none` and
  `label_noise`.
- Baseline run with the current code (v3) first, then the same command after the change (v4).
- Primary result: label_noise on src_e, the share of runs whose diagnosis is correct (label_quality).
- Secondary: detection delay, false alerts, and duplicates.
- Pass: at least 8/10 correct under v4, with no more false alerts than v3 on `none` and `label_noise`.
- Regression: the standard suite (seeds 42-46) with and without `--audit-fraction 0.1` must match the
  session 9 suites (`bench-20261223T191215Z-standard`, `bench-20261223T195649Z-standard-audit10`) in every
  field but timings. Any difference is reported.
- Whatever the result, it is recorded here, and nothing is tuned against the holdout afterwards.

**Results (holdout seeds 200-209, `--scenarios none label_noise --audit-fraction 0.1 --segment src_e -j 4`,
recompute OK for both).** The benchmark's label_noise lasts 5,000 events, not the lab preset's 6,000.

| | v3 (`bench-20261226T102908Z-standard-audit10-src_e`) | v4 (`bench-20261226T104037Z-standard-audit10-src_e`) |
|---|---|---|
| label_noise diagnosed (label_quality) | 1/10 (8 abstain, 1 wrong) | 6/10 (3 abstain, 1 concept_drift) |
| label_noise detected | 10/10 (by other alerts) | 10/10 |
| label_noise false alerts | 0 | 1 (seed 204) |
| none: false alerts | 0 | 0 |

**Verdict: fails the pass rule** (needs at least 8/10, and no more false alerts than v3). Not adopted. Why, from
inspecting seeds 202, 204 and 209 (to explain the result, not to tune):
- **Too slow for the diagnosis.** On 202 and 209, `label_disagreement:src_e` fired, but 10 and 5 hours after
  the diagnosis was taken (1,500 events after the first alert, a recall alert). The look-back reaches 30 pairs only
  later in the fault.
- **Reopening.** On 204, the alert went quiet, then reopened as `#2`, 1.5 days after the fault ended. Its scope had
  switched back to the long window, which still held rows from the fault period.
- The scratch design analysis did not model the diagnosis deadline or cooldown episodes, so it missed both costs.

**State:** the v4 code, `configs/monitoring/monitor-v4.json`, two new tests and the `scripts/bench.py --segment`
option are in the working tree, uncommitted. The regression suites were not run because the change is not adopted.
Options, for the owner: revert v4 and keep `--segment`; or try another design (for example stratified audit
sampling, or a planner that tells users the per-segment audit rate they need), evaluated on fresh seeds
(300-309).

## Session 11b (2026-12-26, verified): audit sampled by segment, and audit-coverage advice
- **Reverted** the monitor-v4 look-back (core files, both tests, both loaders, `monitor-v4.json`). Kept
  `scripts/bench.py --segment`.
- **Simulator option.** `AuditConfig.allocation`: `uniform` (the default; draws exactly the same rows as before) or
  `by_segment`. `by_segment` spends the same budget equally on each segment: rate = fraction / (segments x share),
  capped at 1. New test in `test_simulation.py`. `bench.py --audit-allocation` is recorded in the manifest only
  when it is not `uniform`. No monitoring policy change: still monitor-v3.
- **Full pipeline on dev seeds 42-46** (`--scenarios none label_noise --audit-fraction 0.1 --segment src_e`,
  output in the scratchpad):
  - label_noise on src_e: uniform 0/5 correct (4 abstain), by_segment 5/5 (segment named 5/5);
  - none: 0 false alerts for both.

**Holdout plan (fixed before the run).**
- Seeds: fresh seeds 300-309, policy monitor-v3, `--audit-fraction 0.1 -j 4`.
- Four suites:
  - A: uniform, `--segment src_e`, scenarios none and label_noise;
  - B: by_segment, `--segment src_e`, scenarios none and label_noise;
  - C: uniform, default segment (src_c), label_noise;
  - D: by_segment, default segment (src_c), label_noise.
- Pass, all three must hold:
  - B label_noise has at least 8/10 correct;
  - B has no more false alerts than A, in either scenario;
  - D has at least as many correct as C (the segments that lose audit share must not get worse).
- Results are recorded here whatever they are, and nothing is tuned against seeds 300-309.

**Holdout results (seeds 300-309, every suite 0 failed, recompute OK).**

| suite | results folder | label_noise correct | false alerts (label_noise / none) |
|---|---|---|---|
| A uniform, src_e | `bench-20261226T110037Z-standard-audit10-src_e` | 1/10 (7 abstain, 2 wrong) | 0 / 0 |
| B by_segment, src_e | `bench-20261226T110752Z-standard-audit10-byseg-src_e` | 9/10 (segment 9/9; seed 307 wrong) | 0 / 0 |
| C uniform, src_c | `bench-20261226T111436Z-standard-audit10` | 10/10 | 1 (seed 307) / - |
| D by_segment, src_c | `bench-20261226T111814Z-standard-audit10-byseg` | 10/10 | 1 (seed 307) / - |

- **Verdict: passes** all three rules.
- On src_c, the seed-307 false alert occurs under both allocations.
- In B, src_e detection delays range from 1,250 to 2,750 events.
- Duplicates per label_noise run: A 2.2, B 2.7.

**Product side: audit-coverage advice.**
- `sentinel_core.monitoring.audit_coverage`: `audit_shortfall` lists segments below `audit_min_n` audited pairs,
  each with the factor its audit rate would need. The factor is the Poisson mean that gives P(N >= min_n) >= 0.9
  (37.2 for 30), divided by the pairs counted now.
- The project overview strip gains **Audit coverage** (`audit_coverage`) once audit outcomes exist. It reads the
  stored checkpoint, so it is as-of safe. The web strip uses 5 columns when it has 5 items.
- Tests: core `test_audit_shortfall_names_segments_below_min_n_and_the_audit_they_need`; the API audit test now
  checks the strip item.
- Limit: a segment with no audited pair at all does not appear in the checkpoint, so it is not listed.
- No monitoring policy change; still monitor-v3.

**Regression.** `bench-20261226T112444Z-standard-audit10` (seeds 42-46, uniform 10% audit, recompute OK): all 135
runs identical to `bench-20261223T195649Z-standard-audit10` except `timings`, with the same config hash
`16a9aa8470e5f953`.

**Checks.**
- `dev.py check`: 7/7, with pytest 134 passed (374 s, test DB set) and Vitest 14.
- Committed as `a70d3b7`; CI passed (5/5).

**Browser check (2026-12-29).** Playwright against `dev.py up`: 7/7 (3.9 min). The screen tests use the
`unit_fault` demo project, which has no audit. So the strip was also screenshotted on project 13 (lab run 6: 10%
audit, label noise on src_e) at 1440 and 390 px. The API returned "4/5, src_e: 17", factor 2.2 (37.2 / 17). Two
problems were found and fixed (uncommitted):
- At 1440 the advice was cut off. The subtitle now starts with it: "src_e: 17 of 30 needed · audit about 2.2× as
  many src_e".
- At 390, five items in two columns left an empty cell. An odd last item now spans the row.

After the fix:
- Screenshots re-checked.
- API audit tests: 4 passed.
- Playwright: 7/7 (6.1 min). An earlier rerun hung after 1/7 while the laptop slept; it was stopped and rerun.

The dev stack is stopped, with 0 SentinelML processes left; dev Postgres is still running.

## Session 11c (2026-12-29, verified): by-segment audit split in the simulation lab
- **API.** `RunConfig.audit_allocation` (`uniform` | `by_segment`, default `uniform`). `resolved()` records it only
  when an audit is on and the split is not uniform, so earlier runs keep their config hash (run 6's stored config
  has no such key). `apps/web/openapi.json` and the generated types were regenerated; the only change is this
  field.
- **Worker.** `build_world` passes it to `AuditConfig`.
- **Web.** The lab has an "Audit sampling" select (in proportion to traffic / equal per source), disabled while the
  audit share is 0. Re-runs carry the setting over.
- **Test.** `test_replay_can_split_the_audit_equally_by_source`: the hash rule holds; a uniform audit follows
  traffic; by_segment keeps the budget and gives each source about 1/5. API audit tests: 5 passed.
- **Full product path, lab run 7** (project 14): label_noise preset (src_e), seed 42, 12,000 events, 10% audit,
  equal per source.
  - Detected (first alert `performance:recall:src_e`, 1,500 events), 0 false alerts.
  - Diagnosis **label_quality**, segment src_e, action fix_upstream.
  - Overview: Audit coverage 5/5.
  - Lab run 6 (identical, uniform audit) abstained, with Audit coverage 4/5 (src_e 17 of 30).
- **Dev server.** Once, the lab page failed to compile with os error 32: a file in `node_modules` was locked by
  another process (likely OneDrive or antivirus). Restarting `dev.py up` fixed it.
- **Checks.**
  - Lab form screenshotted at 1440 px.
  - Playwright 7/7 (4.1 min).
  - `dev.py check` 7/7: pytest 135 passed, Vitest 14.
  - Dev stack stopped, with 0 SentinelML processes left.
  - Uncommitted.

## Session 12 (2026-12-29, verified): Compose rehearsal and demo_flow rerun
- **Stack.** Built from scratch from `05d0546` as project `sentinelml-rc`:
  - ports 127.0.0.1:55433 (db), 18000 (api) and 13000 (web); the worker publishes nothing;
  - `SENTINEL_ALLOWED_ORIGINS` set to the 13000 origin;
  - migrate exited 0, api healthy, worker and web up.
- **`scripts/demo_flow.py --api http://127.0.0.1:18000`: every check passed.**
  - Incident: contract violation on amount_unit (src_c). Diagnosis: unit mismatch, ×100 (measured ×92),
    supported.
  - Validation: data_correction ΔAP +0.155 [0.086, 0.197]. Frozen winner `9cc2f86f68b21c1c`.
  - Approval was blocked before the forward test. Forward: data_correction +0.229 [0.18, 0.283].
  - Activated p2; probe 0.989 → 0.463; the next 50 predictions were scored by p2; rollback brought it back to
    0.989; a stale approval got 409; audit trail: rollback, approve.
- **Playwright against the Compose web container** (`SENTINEL_WEB_URL=http://127.0.0.1:13000`): 7/7 (2.6 min).
- **Changed since session 5:** forward ΔAP +0.243 [0.191, 0.282] and hash `a213aa134cac4178` then; the numbers
  above now. **Correction (later the same day):** this comes from timing, not from library or policy changes.
  - The showcase seed ran the same images an hour later and paused at Jan 07 04:30 instead of 02:00.
  - It measured ×99 and forward ΔAP +0.243 [0.191, 0.282], matching session 5.
  - The replay keeps running while `demo_flow` asks it to pause, so the evaluation data differs from run to run.
- **State.** The stack is stopped, not removed. Dev Postgres is untouched.

## Session 13 (2026-12-29, verified): public showcase prepared, not deployed
The owner chose "prepare only, no deploy". No hosting account, server or domain is involved.
- **Files.** `infra/docker-compose.showcase.yml` (project `sentinelml-showcase`), `infra/Caddyfile` (Caddy 2.11.9,
  pinned by digest), `.env.showcase.example` (an exception in `.gitignore`; `.env.showcase` stays ignored),
  `scripts/showcase_seed.py`, `docs/showcase.md`.
- **Hardening.**
  - `security.check_showcase`: a middleware that refuses every non-GET request in showcase mode except
    `/v1/runs/preview`.
  - `Settings` refuses `private` or `showcase` mode with the placeholder secret key, or one shorter than 32
    characters.
  - The web header ignores the absent worker in showcase mode.
- **Tests.**
  - `test_showcase_refuses_every_write_route_in_the_schema` covers all 21 write routes from the OpenAPI schema
    except the preview. With the middleware call removed, it failed on the first route (422 instead of 403).
  - `test_settings_refuse_the_placeholder_secret_outside_local_mode`.
  - Access tests: 10 passed.
- **Local rehearsal** (random secrets in a scratch file; `SHOWCASE_SITE=http://localhost, http://127.0.0.1`; Caddy
  on 127.0.0.1:18080):
  - The seed ran with the API in local mode and nothing published: `demo_flow` passed every check, and the
    audited replay finished (project 2).
  - After publishing: API mode showcase; only Caddy publishes ports; worker stopped (0 restarts).
  - Through the proxy:
    - 7 write routes returned 403 `read_only_showcase`: create run, reset, delete data, monitor, approve,
      rollback, login;
    - the preview returned 200;
    - all five security headers were present, and `Server` was removed;
    - Playwright 7/7 (4.2 min).
  - Chrome resolves `localhost` to ::1 while Docker binds IPv4, so the rehearsal also serves 127.0.0.1.
  - Docker Desktop stopped once during the rehearsal (not by us). It was restarted, and the containers came back
    by their restart policy.
- **Not exercised:** HTTPS and certificate issuance (no domain). Not covered: rate limiting, monitoring and
  backups of a showcase server.
- **Correction:** `demo_flow`'s numbers vary from run to run because of when the pause lands (see session 12),
  not because of library or policy changes.
- **Checks:** `dev.py check` 7/7, pytest 137 passed, Vitest 14. The showcase stack is stopped, not removed
  (project `sentinelml-showcase`, rehearsal data only). Committed as `bbdee2b`; CI passed.
- **Cleanup:** removed the `sentinelml-showcase` and `sentinelml-rc` stacks (volumes and local images). Only the dev
  Postgres container remains.

## Session 14 (2026-12-30, verified): visual polish and README screenshots
- **Restyle** (`a778c3e`, web only; no data, API or statistics changed):
  - ambient glow behind the content; panels get a top light and a soft shadow (`.ambient`, `.surface` in
    `globals.css`);
  - home: gradient headline, a five-step workflow line, icon tiles, whole-row project links. The row dot shows run
    status only (running pulses, failed or cancelled warn, finished neutral), never model health;
  - overview metric tiles are separate cards with a status-coloured top edge;
  - accent bar on the active nav item; the Next dev badge moved bottom-right, clear of Collapse.
  - Checks: eslint, tsc, Vitest 14, Playwright 7/7 including the axe scan (9.2 min). Dark, light and 390 px
    screenshots reviewed.
- **README screenshots** (`3cc68b8`): five PNGs in `docs/images/` (overview, incident, recovery, drift as of
  Jan 7 12:00, home) at 1440×900, from `scripts/demo_flow.py` against the dev stack.
  - That run passed every check: run 8, project 15, incident 14, evaluation 3. Frozen winner data_correction;
    validation ΔAP +0.155 [0.087, 0.206]; forward ΔAP +0.229 [0.178, 0.286]; activate, rollback and stale-approval
    checks OK. It paused at Jan 07 02:00 (×92), like the session 12 rehearsal.
  - The Next dev badge was hidden with a style tag during capture; nothing else was edited.
- **Hosting advice** (no action): the owner chose not to deploy for now.
- **Local state:** dashboard stopped; dev Postgres running.

## Next steps (in order)
1. Nothing more is planned without the owner's input. `HANDOFF.md` is current.
2. Owner decisions:
   - publishing release assets or packages;
   - any public deployment;

## How to resume
```bash
docker compose -f infra/docker-compose.yml up -d db          # Postgres on 127.0.0.1:55432
.venv/Scripts/python scripts/dev.py check                     # ruff, mypy, pytest, eslint, tsc, vitest
.venv/Scripts/python scripts/dev.py up                        # migrations + api + worker + web (dev)
# API tests need a disposable DB (created already: sentinel_test)
SENTINEL_TEST_DATABASE_URL=postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test \
  PYTHONUTF8=1 .venv/Scripts/python -m pytest -o addopts="--import-mode=importlib"
.venv/Scripts/python scripts/bench.py --profile smoke -j 4 && .venv/Scripts/python scripts/recompute_bench.py --latest
.venv/Scripts/python scripts/backup.py backup
cd apps/web && PATH="$HOME/.local/tools/node-v26.15.1-win-x64:$PATH" node node_modules/next/dist/bin/next build
SENTINEL_PW_CHANNEL=chrome node node_modules/@playwright/test/cli.js test   # needs a finished demo run and next start
```
PowerShell: `$env:SENTINEL_TEST_DATABASE_URL = "postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test"`, then `.venv\Scripts\python -m pytest -o addopts="--import-mode=importlib"`.
