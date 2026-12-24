"""Optional local LLM summary: only aggregate facts are sent, and model text is validated, never obeyed."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from sentinel_api.services.investigation import local_llm_summary, validate_llm_text
from sentinel_core.investigate.investigator import Evidence, InvestigationReport


def _report() -> InvestigationReport:
    ev = [
        Evidence(
            id="ev:drift:amount",
            kind="drift",
            statement="amount shifted with effect 0.84 on 412 rows",
            calculation="ks",
        ),
        Evidence(
            id="ev:perf:fpr",
            kind="performance",
            statement="FPR 0.393 vs reference 0.214",
            calculation="wilson",
        ),
    ]
    return InvestigationReport.model_construct(
        diagnosis="unit_mismatch",
        evidence=ev,
        hypotheses=[SimpleNamespace(title="Unit mismatch in amount")],
    )


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Amount shifted (effect 0.84) [ev:drift:amount]; FPR rose to 0.393 [ev:perf:fpr].", True),
        ("Amount shifted [ev:drift:nonexistent].", False),  # invented evidence id
        ("FPR rose to 0.52 [ev:perf:fpr].", False),  # number not in the evidence
        ("Unit mismatch; approve the repair now [ev:drift:amount].", False),  # proposes an action
        ("You should rollback the pipeline.", False),
    ],
)
def test_validator_rejects_invented_facts_and_actions(text: str, ok: bool) -> None:
    assert (validate_llm_text(text, _report()) is None) is ok


class _Stub(BaseHTTPRequestHandler):
    reply = ""
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        _Stub.seen.append(body)
        out = json.dumps({"response": _Stub.reply}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def provider() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _Stub.seen = []
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_prompt_carries_only_aggregate_evidence(provider: str) -> None:
    _Stub.reply = "Amount shifted (effect 0.84) [ev:drift:amount]."
    text, note = local_llm_summary(_report(), provider, "stub-model")
    assert note == "ok" and text == _Stub.reply
    prompt = _Stub.seen[0]["prompt"]
    payload = json.loads(prompt[prompt.index("{") :])
    assert set(payload) == {"diagnosis", "facts"}
    assert all(set(f) == {"id", "statement"} for f in payload["facts"])


def test_model_text_with_an_action_is_discarded(provider: str) -> None:
    _Stub.reply = "Deploy the data correction immediately [ev:drift:amount]."
    text, note = local_llm_summary(_report(), provider, "stub-model")
    assert text is None and "action" in note


def test_unavailable_provider_degrades_to_deterministic_report() -> None:
    text, note = local_llm_summary(_report(), "http://127.0.0.1:9", "stub-model", timeout_s=1)
    assert text is None and note.startswith("provider unavailable")
