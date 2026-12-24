"""SentinelML Python client: log predictions now, outcomes when they arrive.

Standard library only. Records are buffered in a bounded, order-preserving queue and sent in batches
by a background thread, so a prediction is always sent before an outcome that refers to it.

    from sentinelml_sdk import SentinelClient

    with SentinelClient("http://127.0.0.1:8000", project_id=1) as client:
        client.log_prediction("txn-1", event_time, {"amount": 42.0, ...}, score=0.12, model_version="m1")
        client.log_outcome("txn-1", label=0)
    print(client.stats())

Feature values are never written to logs. Nothing is sent anywhere except ``base_url``.
"""

from __future__ import annotations

from sentinelml_sdk.client import (
    ClientStats,
    FlushResult,
    RecordIssue,
    SentinelClient,
    SentinelError,
)

__all__ = ["ClientStats", "FlushResult", "RecordIssue", "SentinelClient", "SentinelError"]
__version__ = "0.1.0"
