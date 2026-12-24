# HTTP API (v1)

The FastAPI service listens on `127.0.0.1:8000`. The interactive schema is at `/docs` and the raw schema at
`/openapi.json`. The web app's TypeScript types are generated from it
(`apps/web/openapi.json` → `src/lib/generated/api.ts`, via `pnpm gen:api`).
The web app reaches the API through its own origin at `/api/*`.

## Conventions
- **Errors** always have the same shape:
  `{"error": {"code": "...", "message": "...", "details": ..., "request_id": "..."}}`.
  Every response carries `X-Request-ID`, and you can send your own.
- **Status codes**:

  | code | meaning |
  |---|---|
  | 401 | not signed in, or the API key is invalid or revoked |
  | 403 | role too low, showcase mode, or a cross-origin browser mutation |
  | 404 | missing, or in a workspace you cannot see (the two are deliberately indistinguishable) |
  | 409 | state conflict: stale `expected_revision`, approval not eligible, replay project, demo workspace |
  | 413 | body or batch too large |
  | 422 | request validation failed |

- **Time.** All times are ISO-8601 with an offset; naive times are treated as UTC.
  `event_time` is when the prediction was made. `observed_at` is when SentinelML received it (default: now).
  `arrived_at` is when the outcome became known (default: now).
- **As-of reads.** Read endpoints accept `as_of`. A prediction is visible if `observed_at ≤ as_of`, and an
  outcome if `arrived_at ≤ as_of`; for a corrected outcome, the latest primary arrival at or before `as_of` wins.
  Nothing later than the cursor is ever returned.

## Authentication
| mode | who you are |
|---|---|
| `local` | no sign-in; local operator with approver rights. Loopback only. |
| `private` | `POST /v1/auth/login` sets an HttpOnly session cookie. Machines use `Authorization: Bearer sk_<prefix>_<secret>` |
| `showcase` | anonymous viewer; every mutation returns 403 `read_only_showcase` |

API keys are created by an approver with `POST /v1/api-keys` (`workspace_id`, `name`, `scopes` from `ingest` /
`read`, optional `project_id`). The full key is shown once; only its SHA-256 hash is stored.
`POST /v1/api-keys/{id}/revoke` disables it.

## Ingesting a model's traffic
1. `POST /v1/projects`: `workspace_id`, `name`, `positive_label`, `contract` (fields with type, range,
   categories, unit, and `model_input`).
   - Optional `monitoring: {window_seconds, checkpoint_seconds}` sets the window sizes; the rest of the policy is the default.
   - Defaults are 10 h and 2.5 h. Limits: window 1 h–30 days, checkpoint 10 min–7 days, and the checkpoint must not exceed the window (`422 invalid_monitoring`).
   - For data with a daily cycle, use a window that covers whole days (86400). See [datasets.md](datasets.md).
2. `POST /v1/projects/{id}/models`: register an external model (`name`, `features`, `threshold`). Metadata
   only; model files are not accepted.
3. `POST /v1/projects/{id}/reference`: a validation snapshot. Each row holds the contract fields plus `__score`
   and `__label`.
4. `POST /v1/projects/{id}/predictions` with `{"records": [...]}` (at most 5,000 per batch). Each record has:
   - `prediction_id`, `event_time`, `features`, `score`, `model_version`;
   - `decision` or `threshold`;
   - optionally `observed_at` and `pipeline_version`.
5. `POST /v1/projects/{id}/outcomes` with `{"records": [{"prediction_id", "label": 0|1, "arrived_at"?, "source"?}]}`.
   `source` is `"primary"` (default) or `"audit"`. An audit outcome is an independent second labelling of a
   sample; it is stored beside the primary outcome, compared with it (see `docs/detection.md`, "Outcome audit"),
   and never treated as a correction.
6. `POST /v1/projects/{id}/monitor` computes a checkpoint now. Replay projects compute their own.
   To backfill historical data, send `{"as_of": "<ISO time>"}`:
   - the checkpoint sees only records with times at or before `as_of`;
   - checkpoints are append-only, so `as_of` must be later than the latest checkpoint (`409 checkpoint_order`, with `details.latest`);
   - `as_of` must not be in the future (`422 as_of_in_future`).
   `examples/uci_electricity.py` uses this to replay two months of real data.

Ingest responses are `{accepted, duplicates, rejected, errors[], warnings[]}`:
- re-sending an identical record counts as a duplicate;
- re-using a `prediction_id` with a different payload is rejected as `conflicting_id`;
- outcomes for unknown predictions are rejected as `unknown_prediction`.

`packages/sdk` wraps these calls with batching and retries.

## Monitoring and incidents
| endpoint | |
|---|---|
| `GET /v1/projects/{id}/overview?as_of=` | state, status sentence, primary action, KPI strip, focus incident |
| `GET /v1/projects/{id}/timeline?as_of=` | checkpoint series used by the timeline |
| `GET /v1/projects/{id}/drift`, `…/features/{f}/distribution` | drift table; binned reference vs current |
| `GET /v1/projects/{id}/incidents?as_of=` | incidents with `active` (conditions still holding) |
| `GET /v1/incidents/{id}`, `…/investigation`, `…/report?format=markdown` (or `json`) | detail, hypotheses with evidence ids, report |
| `PATCH /v1/incidents/{id}` | `status`, `owner`, required `reason` (audited) |

## Recovery
| endpoint | |
|---|---|
| `POST /v1/incidents/{id}/evaluations` | queue a candidate evaluation (no_change, data_correction, retrain_recent, challenger) |
| `GET /v1/evaluations/{id}` | validation results, frozen winner and hash, forward test, per-candidate approval status |
| `POST /v1/evaluations/{id}/approve` | `{candidate, expected_revision, reason}`; only the frozen winner, only after the forward test confirms it |
| `POST /v1/evaluations/{id}/reject` | record a decision, including "keep the serving model" |
| `POST /v1/projects/{id}/rollback` | `{expected_revision, reason}` |
| `GET /v1/projects/{id}/deployment`, `…/decisions` | serving pipeline, revision, decision history |

Activation is transactional: the deployment revision must equal `expected_revision`. Of two concurrent approvals
with the same revision, exactly one succeeds and the other gets 409.

## Simulation lab
| endpoint | |
|---|---|
| `GET /v1/scenarios`, `POST /v1/runs/preview` | catalogue and resolved configuration |
| `POST /v1/runs` | start a seeded replay in the demo workspace (queued for the worker) |
| `POST /v1/runs/{id}/control` | `pause`, `resume`, `speed`, `cancel` |
| `GET /v1/runs/{id}/events` | server-sent events (`event: run`, incrementing `id`). Reconnect with `Last-Event-ID`; the stream ends when the run finishes. Clients fall back to polling `GET /v1/runs/{id}` |
| `GET /v1/runs/{id}/review` | detection and diagnosis scored against the sealed truth (after the run) |
| `POST /v1/workspaces/demo/reset` | deletes demo-workspace replay data only |

## Operations
- `GET /health` (process up), `GET /ready` (database reachable and migrated), `GET /v1/status` (services, workers, mode).
- `GET /v1/audit?workspace_id=` returns the audit log: actor, action, target, details and request id.
- `GET /v1/benchmarks`, `GET /v1/benchmarks/{suite}`, `…/download?format=csv|json` serve suites read from `results/`.
