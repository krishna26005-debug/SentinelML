# Architecture

```
 browser ──► web (Next.js, :3000) ──/api/*──► api (FastAPI, :8000) ──► PostgreSQL (:55432)
                                                  │  enqueue                 ▲
                                                  ▼                          │ leases, results
                                            jobs table ◄──── worker (replay, evaluation)
 your service ── sentinelml-sdk / HTTP ──► api                    all statistics: sentinel_core
```

## Components
- **`sentinel_core`** (pure Python library) holds every statistical computation:
  - the stream simulator and fault injection;
  - classification metrics with Wilson intervals;
  - drift tests (KS, Wasserstein / IQR, JSD, PSI) with Benjamini–Hochberg q-values;
  - integrity checks; the maturity-aware alert policy and incident grouping;
  - the investigator; candidate repairs; the paired block bootstrap; the evaluation scorer.

  The API, the worker and the benchmarks all import it; the browser only formats numbers.
- **API** owns persistence and access control:
  - ingestion with payload-hash de-duplication;
  - the model and pipeline registry, and sandbox serving;
  - checkpoints and windows, with as-of reads;
  - incidents, evaluations, approvals and the audit log;
  - the job queue.
- **Worker** claims jobs from PostgreSQL with `FOR UPDATE SKIP LOCKED` and a lease, and heartbeats while
  working. If it dies, the lease expires and another worker resumes the job; a job that keeps failing is
  marked failed after `max_attempts`. Job kinds:
  - `replay` drives a seeded stream through the normal ingest → score → checkpoint path;
  - `evaluate` trains and validates candidate repairs.
- **Web** is a Next.js App Router app that talks to the API only through `/api/*`. Live run progress uses SSE, with
  `Last-Event-ID` reconnect and polling as a fallback.

## Time model
Each prediction carries `event_time` (when it was made) and `observed_at` (when SentinelML received it). Each outcome
carries `arrived_at`. Checkpoints are computed every 9,000 s of event time over tumbling 10 h windows plus a trailing
window. They are append-only, so the state at any cursor can be re-read exactly. Alerts are re-derived from checkpoint
history, which makes them deterministic.

A window's performance is reported only when it is mature: outcome coverage ≥ 0.6 and ≥ 20 positives.
Performance alerts require the Wilson interval at z = 3.29 to exclude the reference value.

## Recovery protocol
1. At the decision time, take labelled rows visible then; split them chronologically into train and validation
   blocks. If monitoring estimates a change point, the train block is restricted to rows after it.
2. Build the candidates and score them on the same validation rows. The AP delta against `no_change` gets a
   moving-block bootstrap 95% interval. Guardrails: segment regressions, latency, and minimum positives.
   Latency is batch scoring time, measured for all candidates in interleaved rounds after a warm-up. Each candidate's
   fastest round is compared with min(250 ms, max(3 × no_change, 5 ms)), so a busy machine slows every candidate
   alike instead of failing whichever was timed during a spike.
3. Freeze the selection (winner, configuration, lineage) by hash. Nothing about it can change afterwards.
4. **Forward test.** When outcomes for the next rows have arrived, score the frozen choice against `no_change` on
   those unseen rows.
5. Approval requires all of: the frozen winner; a forward-test interval above 0; the deployment revision unchanged since
   the evaluation; and the caller's `expected_revision`. Activation runs a probe and records the decision; rollback is
   the same transaction in reverse.

## Modes and trust boundaries
- `local` mode: loopback only, no sign-in.
- `private` mode: argon2 passwords, signed cookies, Origin checks, hashed API keys scoped to a workspace or project.
- `showcase` mode: refuses all mutations.
- Model text (optional local LLM) is validated against the evidence and can never trigger an action. Model files
  and pickles are never accepted. See [SECURITY.md](../SECURITY.md).
