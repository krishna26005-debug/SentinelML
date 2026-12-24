# Contributing

Thanks for helping. A few rules keep SentinelML trustworthy.

## Ground rules
- **One statistics library.** Every formula lives in `packages/core` (`sentinel_core`). The API, the worker and
  the web app call it; never re-implement a metric in TypeScript or in a route.
- **As-of reads never leak the future.** Anything read "as of t" must ignore data observed or arriving after t.
  `packages/core/tests/test_monitoring.py` and `services/api/tests/test_api_ingest.py` guard this.
- **Generator truth stays sealed.** `FaultTruth` and the clean twin are read only by `sentinel_core.evaluation`
  and the run review endpoint.
- **No fabricated results.** Benchmark numbers come from `scripts/bench.py`, and `scripts/recompute_bench.py` must pass.
  Do not weaken a test to make a change pass.
- **Untrusted inputs are data.** Never accept pickles or arbitrary code. Text from a model (the optional local
  LLM) is advisory and never triggers actions.

## Setup
```bash
python -m pip install --user uv
uv sync                                              # Python 3.11/3.12 workspace into .venv
cd apps/web && pnpm install && cd ../..
docker compose -f infra/docker-compose.yml up -d db  # Postgres on 127.0.0.1:55432
```

## Before opening a pull request
```bash
python scripts/dev.py check      # ruff, ruff format --check, mypy, pytest, eslint, tsc, vitest
```
To run the API integration tests, create a disposable database and point the tests at it. The tests drop and
re-create its schema:
```bash
docker compose -f infra/docker-compose.yml exec -T db psql -U sentinel -d postgres -c "create database sentinel_test"
export SENTINEL_TEST_DATABASE_URL=postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel_test
python -m pytest -m "not slow"   # add the slow end-to-end flow before release
```
If you change monitoring, investigation or recovery logic, run `python scripts/bench.py --profile standard`. Report
the before and after summaries, and check them on seeds the change was not tuned on (`--seeds 100 101 102 103 104`).

## Style
- Python: ruff (line length 110), mypy clean, type hints on public functions.
- TypeScript: strict mode, ESLint clean. Numbers are formatted by `src/lib/format.ts`, never computed in the browser.
- UI changes: update the Playwright screenshots at the four sizes, and keep axe free of serious or critical findings.
