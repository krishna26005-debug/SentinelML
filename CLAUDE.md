# SentinelML — guide for Claude Code sessions

Read `PROJECT_STATUS.md` first: it holds the phase checklist, the commands actually run, and the next step.

## Layout
- `packages/core` (`sentinel_core`): ALL statistics: simulation, faults, metrics, drift, detectors, alert policy,
  investigator, recovery protocol, evaluator, offline replay. Workers, API and benchmarks import it.
  Never re-implement a formula in TypeScript or in the API.
- `services/api` (`sentinel_api`): FastAPI, SQLAlchemy models, Alembic (`services/api/alembic`), services
  (ingest, registry/serving, monitoring persistence + as-of reads, recovery, jobs queue), routes.
- `services/worker` (`sentinel_worker`): PostgreSQL-leased job loop; replay driver; evaluation jobs.
- `packages/sdk` (`sentinelml_sdk`): stdlib-only client.
- `apps/web`: Next.js App Router UI (reads API through `/api/*` rewrite). See apps/web/AGENTS.md: Next 16 docs live
  in `apps/web/node_modules/next/dist/docs/`.
- `configs/`: versioned monitoring policy. `docs/`: design, schemas, calculations. `scripts/`: dev entry points.

## Toolchain on this machine
- Python via `python -m uv` (uv installed with pip --user). Node is a portable install at
  `~/.local/tools/node-v26.15.1-win-x64` (prepend to PATH). pnpm 10.
- Postgres: `docker compose -f infra/docker-compose.yml up -d db` (127.0.0.1:55432).
- On Windows set `PYTHONUTF8=1` before Python edits/scripts (default cp1252 breaks non-ASCII).

## Rules
- Generator truth (`FaultTruth`, clean twin) is read only by `sentinel_core.evaluation` and the run review endpoint.
- As-of reads must never return data with time > cursor. Tests in `packages/core/tests/test_monitoring.py`.
- Do not weaken tests; do not fabricate results. Results come from `scripts/bench.py` into `results/` (gitignored).
- Do not commit/push unless the owner asks.
