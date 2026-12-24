"""SDK behaviour against a scripted stub server on loopback (no SentinelML server needed)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sentinelml_sdk import SentinelClient, SentinelError

T0 = datetime(2026, 1, 5, tzinfo=timezone.utc)


class Stub:
    """Records requests; replies from a script of (status, headers, body) then 200s with accepted counts."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict, list]] = []
        self.script: list[tuple[int, dict, dict]] = []
        self.max_records: int | None = None
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_POST(self) -> None:
                n = int(self.headers["content-length"])
                body = json.loads(self.rfile.read(n))
                recs = body["records"]
                stub.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, recs))
                if stub.script:
                    status, headers, payload = stub.script.pop(0)
                elif stub.max_records is not None and len(recs) > stub.max_records:
                    status, headers, payload = 413, {}, {"error": {"code": "batch_too_large", "message": "x"}}
                else:
                    status, headers = 200, {}
                    payload = {"accepted": len(recs), "duplicates": 0, "rejected": 0, "errors": []}
                raw = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


def client(stub: Stub, **kw) -> SentinelClient:
    kw.setdefault("background", False)
    kw.setdefault("_sleep", lambda s: None)
    return SentinelClient(stub.url, project_id=7, **kw)


def pred(c: SentinelClient, i: int) -> bool:
    return c.log_prediction(f"p{i}", T0, {"amount": 1.0 * i}, score=0.1, model_version="m1")


def test_batches_and_preserves_prediction_before_outcome(stub):
    c = client(stub, batch_size=3)
    for i in range(4):
        pred(c, i)
    c.log_outcome("p0", 1, arrived_at=T0)
    pred(c, 9)
    assert c.flush().complete
    kinds = [(p.rsplit("/", 1)[1], len(r)) for p, _, r in stub.requests]
    assert kinds == [("predictions", 3), ("predictions", 1), ("outcomes", 1), ("predictions", 1)]
    s = c.stats()
    assert (s.enqueued, s.sent, s.accepted, s.dropped) == (6, 6, 6, 0)
    assert stub.requests[0][2][0]["event_time"] == "2026-01-05T00:00:00Z"


def test_retries_5xx_and_honours_retry_after(stub):
    slept: list[float] = []
    stub.script = [(503, {}, {}), (429, {"Retry-After": "7"}, {})]
    c = client(stub, _sleep=slept.append)
    pred(c, 1)
    c.flush()
    assert len(stub.requests) == 3
    assert slept[1] == 7.0 and 0 < slept[0] <= 0.5
    assert c.stats().retries == 2 and c.stats().accepted == 1


def test_gives_up_after_max_retries_and_counts_drop(stub):
    stub.script = [(503, {}, {})] * 10
    c = client(stub, max_retries=2)
    pred(c, 1)
    pred(c, 2)
    c.flush()
    s = c.stats()
    assert len(stub.requests) == 3
    assert (s.failed_batches, s.dropped, s.accepted) == (1, 2, 0)
    assert "gave up" in (s.last_error or "")


def test_auth_error_is_not_retried_and_surfaces(stub):
    stub.script = [(401, {}, {"error": {"code": "unauthenticated", "message": "Sign in required"}})]
    c = client(stub)
    pred(c, 1)
    with pytest.raises(SentinelError) as e:
        c.flush()
    assert e.value.status == 401 and len(stub.requests) == 1 and c.stats().dropped == 1


def test_splits_batch_on_413(stub):
    stub.max_records = 2
    c = client(stub, batch_size=5)
    for i in range(5):
        pred(c, i)
    c.flush()
    assert sorted(len(r) for _, _, r in stub.requests if len(r) <= 2) == [1, 2, 2]
    assert c.stats().accepted == 5


def test_drop_when_queue_full_is_counted(stub):
    c = client(stub, max_queue=3)
    results = [pred(c, i) for i in range(5)]
    assert results == [True, True, True, False, False]
    assert c.stats().dropped == 2
    c.flush()
    assert c.stats().accepted == 3


def test_server_rejections_are_reported(stub):
    stub.script = [
        (
            200,
            {},
            {
                "accepted": 1,
                "duplicates": 0,
                "rejected": 1,
                "errors": [{"index": 1, "prediction_id": "p2", "code": "non_finite", "message": "amount"}],
            },
        )
    ]
    c = client(stub)
    pred(c, 1)
    pred(c, 2)
    c.flush()
    assert c.stats().rejected == 1
    assert c.recent_issues()[0].code == "non_finite"


def test_api_key_header_and_background_close(stub):
    with SentinelClient(stub.url, 7, api_key="sk_ab_cd", flush_interval_s=0.05) as c:
        pred(c, 1)
    assert stub.requests and stub.requests[0][1]["authorization"] == "Bearer sk_ab_cd"
    assert c.stats().accepted == 1
    with pytest.raises(RuntimeError):
        pred(c, 2)


def test_local_validation():
    c = SentinelClient("http://127.0.0.1:9", 1, background=False)
    with pytest.raises(ValueError):
        c.log_prediction("p", T0, {}, score=float("nan"), model_version="m1")
    with pytest.raises(ValueError):
        c.log_prediction("p", datetime(2026, 1, 1), {}, score=0.1, model_version="m1")
    with pytest.raises(ValueError):
        c.log_outcome("p", 2)
    assert c.stats().enqueued == 0
