# sentinelml-sdk

A typed Python client for sending predictions and outcomes to a SentinelML server. It uses only the standard library and needs Python 3.9 or later.

```bash
pip install ./packages/sdk          # from a checkout; the package is not published to PyPI
```

```python
from datetime import datetime, timezone
from sentinelml_sdk import SentinelClient

with SentinelClient("http://127.0.0.1:8000", project_id=5, api_key=None) as client:
    client.log_prediction(
        "app-00001",
        datetime.now(timezone.utc),
        {"income": 52000.0, "debt_ratio": 0.31, "region": "north"},
        score=0.12,
        model_version="m1",
        threshold=0.3,
    )
    client.log_outcome("app-00001", label=0)  # later, when the outcome is known
print(client.stats())
```

A complete, runnable example is [`examples/sdk_quickstart.py`](../../examples/sdk_quickstart.py). It creates a project, registers an external model, uploads a reference sample, and sends synthetic predictions and outcomes.

## Behaviour

| Concern | What the client does |
| --- | --- |
| Batching | A background thread sends up to `batch_size` records (500 by default) at least every `flush_interval_s` (2 s by default). |
| Ordering | A single queue keeps the order you logged in, and each batch contains only one record kind. A prediction is therefore always sent before an outcome for it. |
| Retries | It retries 408, 425, 429, 5xx and network errors with exponential backoff and jitter, and honours `Retry-After`. After `max_retries` the batch is counted in `dropped` and `failed_batches`. |
| Non-retryable errors | Other 4xx responses (bad key, unknown project) raise `SentinelError` from `flush()`; the batch is counted as dropped. |
| Server batch limit | On a 413 it splits the batch in half and resends both halves. |
| Backpressure | The queue holds at most `max_queue` records. With `on_full="drop"` (the default), new records are discarded and counted; with `"block"`, the caller waits for space. |
| Validation | Before queueing it rejects non-finite scores, labels other than 0/1, and timezone-naive datetimes. |
| Server results | `stats()` reports `accepted`, `duplicates` and `rejected`. `recent_issues()` holds the last 1,000 per-record errors and warnings. |
| Shutdown | `close()` (or leaving the `with` block) flushes the queue. Anything still queued after `timeout_s` is counted as dropped. |
| Privacy | Feature values are never logged, and records go only to `base_url`. |

An exact repeat of a prediction ID with an identical payload is counted as a duplicate and is not stored twice. The same ID with a different payload is rejected as `conflicting_id`. A label correction is a second `log_outcome` with a later `arrived_at`; as-of reads use the latest arrival at or before the cursor.

An independent second labelling of a sample (a manual review, for example) is sent with
`log_outcome(prediction_id, label, source="audit")`. Audit outcomes are compared with the primary ones to check
label quality; they are never used as corrections.

Tests: `python -m pytest packages/sdk/tests` (they run against a stub server on loopback).
