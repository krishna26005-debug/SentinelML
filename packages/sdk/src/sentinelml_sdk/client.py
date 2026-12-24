"""Buffered, retrying HTTP client for the SentinelML ingestion API (stdlib only)."""

from __future__ import annotations

import json
import logging
import math
import random
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger("sentinelml_sdk")

_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


class SentinelError(Exception):
    """A request the server refused for a reason retrying cannot fix (bad key, unknown project...)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class RecordIssue:
    """A per-record rejection or warning reported by the server."""

    kind: str  # "prediction" | "outcome"
    prediction_id: str | None
    code: str
    message: str


@dataclass
class ClientStats:
    enqueued: int = 0
    sent: int = 0
    accepted: int = 0
    duplicates: int = 0
    rejected: int = 0
    dropped: int = 0  # discarded locally: queue full, or a batch that failed after all retries
    retries: int = 0
    failed_batches: int = 0
    warnings: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class FlushResult:
    complete: bool  # True if the queue drained before the timeout
    pending: int


@dataclass
class _Item:
    kind: str  # "prediction" | "outcome"
    body: dict[str, Any]


def _iso(t: Any, name: str) -> str | None:
    if t is None:
        return None
    if isinstance(t, datetime):
        if t.tzinfo is None:
            raise ValueError(f"{name} must be timezone-aware (use datetime(..., tzinfo=timezone.utc))")
        return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(t, str):
        return t
    raise TypeError(f"{name} must be a datetime or ISO-8601 string")


def _finite(v: Any, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"{name} must be a finite number")
    return float(v)


class SentinelClient:
    """Thread-safe client. Create one per process and reuse it.

    Args:
        base_url: SentinelML API root, e.g. ``http://127.0.0.1:8000``.
        project_id: target project.
        api_key: ``sk_...`` ingestion key (required in private mode; ignored in local mode).
        batch_size: records per request (server limit is 5000 by default).
        flush_interval_s: send at least this often while records are waiting.
        max_queue: bound on buffered records; beyond it ``on_full`` applies.
        on_full: ``"drop"`` (count and discard the new record) or ``"block"`` (wait for space).
        max_retries: attempts after the first for retryable failures (429, 5xx, network).
        backoff_s: base delay; attempt n waits ``backoff_s * 2**n`` with jitter, or ``Retry-After``.
        background: start the sender thread; with False, call ``flush()`` yourself.
    """

    def __init__(
        self,
        base_url: str,
        project_id: int,
        api_key: str | None = None,
        *,
        batch_size: int = 500,
        flush_interval_s: float = 2.0,
        max_queue: int = 20_000,
        on_full: str = "drop",
        timeout_s: float = 10.0,
        max_retries: int = 5,
        backoff_s: float = 0.5,
        max_backoff_s: float = 30.0,
        background: bool = True,
        _sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if on_full not in ("drop", "block"):
            raise ValueError("on_full must be 'drop' or 'block'")
        if batch_size < 1 or max_queue < 1:
            raise ValueError("batch_size and max_queue must be positive")
        self.base_url = base_url.rstrip("/")
        self.project_id = int(project_id)
        self._api_key = api_key
        self.batch_size = batch_size
        self.flush_interval_s = flush_interval_s
        self.max_queue = max_queue
        self.on_full = on_full
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.max_backoff_s = max_backoff_s
        self._sleep = _sleep
        self._q: deque[_Item] = deque()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._send_lock = threading.Lock()
        self._stats = ClientStats()
        self._issues: deque[RecordIssue] = deque(maxlen=1000)
        self._closed = False
        self._thread: threading.Thread | None = None
        if background:
            self._thread = threading.Thread(target=self._run, name="sentinelml-sender", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------------ public API
    def log_prediction(
        self,
        prediction_id: str,
        event_time: Any,
        features: Mapping[str, Any],
        score: float,
        model_version: str,
        *,
        decision: int | None = None,
        threshold: float | None = None,
        pipeline_version: str | None = None,
        observed_at: Any = None,
    ) -> bool:
        """Queue one prediction. Returns False if it was dropped because the queue was full."""
        if not prediction_id or not isinstance(prediction_id, str):
            raise ValueError("prediction_id must be a non-empty string")
        if not isinstance(features, Mapping):
            raise TypeError("features must be a mapping of field name to value")
        body: dict[str, Any] = {
            "prediction_id": prediction_id,
            "event_time": _iso(event_time, "event_time"),
            "features": dict(features),
            "score": _finite(score, "score"),
            "model_version": model_version,
        }
        if decision is not None:
            body["decision"] = int(decision)
        if threshold is not None:
            body["threshold"] = _finite(threshold, "threshold")
        if pipeline_version is not None:
            body["pipeline_version"] = pipeline_version
        if observed_at is not None:
            body["observed_at"] = _iso(observed_at, "observed_at")
        return self._put(_Item("prediction", body))

    def log_outcome(
        self, prediction_id: str, label: int, *, arrived_at: Any = None, source: str = "primary"
    ) -> bool:
        """Queue one outcome (label) for an earlier prediction. Corrections: log again with a later arrival.

        ``source="audit"`` marks an independent second labelling of a sample (for example a manual review).
        It is compared with the primary outcomes to check label quality and is never used as a correction."""
        if not prediction_id or not isinstance(prediction_id, str):
            raise ValueError("prediction_id must be a non-empty string")
        if isinstance(label, bool) or label not in (0, 1):
            raise ValueError("label must be 0 or 1")
        if source not in ("primary", "audit"):
            raise ValueError('source must be "primary" or "audit"')
        body: dict[str, Any] = {"prediction_id": prediction_id, "label": int(label)}
        if arrived_at is not None:
            body["arrived_at"] = _iso(arrived_at, "arrived_at")
        if source != "primary":
            body["source"] = source
        return self._put(_Item("outcome", body))

    def flush(self, timeout_s: float | None = None) -> FlushResult:
        """Send everything queued so far. Blocks until drained or ``timeout_s`` elapses."""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while True:
            with self._lock:
                if not self._q:
                    return FlushResult(True, 0)
            if deadline is not None and time.monotonic() >= deadline:
                with self._lock:
                    return FlushResult(False, len(self._q))
            self._send_one_batch()

    def close(self, timeout_s: float | None = 30.0) -> FlushResult:
        """Flush and stop the sender thread. Records still queued after ``timeout_s`` are counted as dropped."""
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        res = self.flush(timeout_s)
        if not res.complete:
            with self._lock:
                self._stats.dropped += len(self._q)
                self._q.clear()
            log.warning("sentinelml: %d records not sent before close timeout", res.pending)
        return res

    def stats(self) -> ClientStats:
        with self._lock:
            return ClientStats(**vars(self._stats))

    def recent_issues(self) -> list[RecordIssue]:
        """Up to the last 1000 per-record rejections and warnings from the server."""
        with self._lock:
            return list(self._issues)

    def __enter__(self) -> SentinelClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ internals
    def _put(self, item: _Item) -> bool:
        with self._cv:
            if self._closed:
                raise RuntimeError("client is closed")
            while len(self._q) >= self.max_queue:
                if self.on_full == "drop":
                    self._stats.dropped += 1
                    return False
                self._cv.wait(timeout=0.5)
            self._q.append(item)
            self._stats.enqueued += 1
            if len(self._q) >= self.batch_size:
                self._cv.notify_all()
        return True

    def _run(self) -> None:
        while True:
            with self._cv:
                if self._closed:
                    return
                if len(self._q) < self.batch_size:
                    self._cv.wait(timeout=self.flush_interval_s)
                if self._closed:
                    return
                empty = not self._q
            if not empty:
                try:
                    self._send_one_batch()
                except Exception as e:  # never let the sender thread die
                    with self._lock:
                        self._stats.last_error = f"{type(e).__name__}: {e}"
                    log.warning("sentinelml: send failed: %s", type(e).__name__)

    def _take_batch(self) -> list[_Item]:
        """Leading run of same-kind records (keeps predictions ahead of their outcomes)."""
        with self._cv:
            if not self._q:
                return []
            kind = self._q[0].kind
            batch: list[_Item] = []
            while self._q and self._q[0].kind == kind and len(batch) < self.batch_size:
                batch.append(self._q.popleft())
            self._cv.notify_all()  # space for blocked producers
            return batch

    def _send_one_batch(self) -> None:
        with self._send_lock:
            batch = self._take_batch()
            if batch:
                self._deliver(batch)

    def _deliver(self, batch: list[_Item]) -> None:
        kind = batch[0].kind
        path = f"/v1/projects/{self.project_id}/{'predictions' if kind == 'prediction' else 'outcomes'}"
        try:
            _status, body = self._post_with_retry(path, {"records": [i.body for i in batch]})
        except SentinelError as e:
            if e.status == 413 and len(batch) > 1:  # server limit below our batch size: split
                half = len(batch) // 2
                self._deliver(batch[:half])
                self._deliver(batch[half:])
                return
            self._fail(batch, f"{e.status} {e.code}")
            raise
        except Exception as e:  # retries exhausted (network or 5xx)
            self._fail(batch, f"{type(e).__name__}: {e}")
            return
        with self._lock:
            self._stats.sent += len(batch)
            self._stats.accepted += int(body.get("accepted", 0))
            self._stats.duplicates += int(body.get("duplicates", 0))
            self._stats.rejected += int(body.get("rejected", 0))
            for err in body.get("errors", []):
                self._issues.append(
                    RecordIssue(kind, err.get("prediction_id"), err.get("code", "?"), err.get("message", ""))
                )
            for w in body.get("warnings", []):
                self._stats.warnings += 1
                self._issues.append(
                    RecordIssue(kind, w.get("prediction_id"), w.get("code", "?"), w.get("message", ""))
                )
        if body.get("rejected"):
            log.warning("sentinelml: %d %s record(s) rejected; see recent_issues()", body["rejected"], kind)

    def _fail(self, batch: list[_Item], why: str) -> None:
        with self._lock:
            self._stats.failed_batches += 1
            self._stats.dropped += len(batch)
            self._stats.last_error = why
        log.warning("sentinelml: dropped batch of %d after failure: %s", len(batch), why)

    def _post_with_retry(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        attempt = 0
        while True:
            try:
                return self._post(path, data)
            except _Retryable as e:
                if attempt >= self.max_retries:
                    raise RuntimeError(f"gave up after {attempt + 1} attempts: {e.reason}") from None
                delay = e.retry_after
                if delay is None:
                    delay = min(self.max_backoff_s, self.backoff_s * (2**attempt))
                    delay *= 0.5 + random.random() / 2  # jitter
                attempt += 1
                with self._lock:
                    self._stats.retries += 1
                self._sleep(delay)

    def _post(self, path: str, data: bytes) -> tuple[int, dict[str, Any]]:
        headers = {"content-type": "application/json", "user-agent": "sentinelml-sdk/0.1.0"}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                err = json.loads(raw).get("error", {})
            except (ValueError, AttributeError):
                err = {}
            if e.code in _RETRY_STATUS:
                ra = e.headers.get("retry-after") if e.headers else None
                raise _Retryable(
                    f"HTTP {e.code}", float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
                ) from None
            raise SentinelError(
                e.code, err.get("code", "http_error"), err.get("message", str(e.reason))
            ) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise _Retryable(type(e).__name__, None) from None


class _Retryable(Exception):
    def __init__(self, reason: str, retry_after: float | None) -> None:
        super().__init__(reason)
        self.reason, self.retry_after = reason, retry_after
