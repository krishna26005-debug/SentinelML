"""End-to-end demo over HTTP (no API key, no cloud): run → incident → evaluation → approve → rollback.

Usage: python scripts/demo_flow.py [--api http://127.0.0.1:8000] [--scenario unit_fault] [--seed 42]
Prints the run id, project URL and every verified fact. Exits non-zero on any failed check.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

API = "http://127.0.0.1:8000"


def call(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()[:500]}") from None


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        sys.exit(1)


def wait(pred, timeout: float, what: str, every: float = 1.0):  # type: ignore[no-untyped-def]
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(every)
    raise SystemExit(f"timeout waiting for {what}")


def pause(rid: int) -> dict:
    """Pause and wait until the worker acknowledges it (the step in flight, if any, has committed)."""
    call("POST", f"/v1/runs/{rid}/control", {"action": "pause"})
    return wait(
        lambda: (r := call("GET", f"/v1/runs/{rid}"))["progress"].get("phase") == "paused" and r,
        60,
        "pause acknowledgement",
        0.3,
    )


def main() -> None:
    global API
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=API)
    ap.add_argument("--web", default="http://127.0.0.1:3000")
    ap.add_argument("--scenario", default="unit_fault")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--skip-recovery", action="store_true")
    a = ap.parse_args()
    API = a.api.rstrip("/")
    st = call("GET", "/v1/status")
    check(
        all(s["status"] == "ok" for s in st["services"]),
        f"services up: {[(s['name'], s['status']) for s in st['services']]}",
    )
    run = call("POST", "/v1/runs", {"scenario": a.scenario, "seed": a.seed, "speed": 0})
    rid = run["id"]
    print(f"run {rid}: {run['label']} (seed {a.seed}, config {run['config_hash']})")
    run = wait(lambda: (r := call("GET", f"/v1/runs/{rid}"))["project_id"] and r, 120, "project setup")
    pid = run["project_id"]
    interval = 36

    def first_incident():  # type: ignore[no-untyped-def]
        incs = call("GET", f"/v1/projects/{pid}/incidents")
        return incs[-1] if incs else None

    if a.scenario == "null":
        wait(lambda: call("GET", f"/v1/runs/{rid}")["status"] == "finished", 600, "run end", 2)
        check(call("GET", f"/v1/projects/{pid}/incidents") == [], "null stream: no incidents")
        print(f"\nUI: {a.web}/projects/{pid}")
        return
    inc = wait(first_incident, 600, "first incident")
    first = datetime.fromisoformat(inc["first_seen"])
    print(f"incident {inc['id']}: {inc['title']} first seen {first:%Y-%m-%d %H:%M} (event time)")
    ov = call("GET", f"/v1/projects/{pid}/overview?as_of={first.isoformat().replace('+00:00', 'Z')}")
    cov = next(s for s in ov["strip"] if s["key"] == "coverage")
    check(
        ov["state"] in ("investigating", "degraded"),
        f"overview at first signal: {ov['state']} · coverage {cov['display']} ({cov['denominator']})",
    )
    decision = first + timedelta(seconds=interval * 1500)
    wait(
        lambda: datetime.fromisoformat(call("GET", f"/v1/runs/{rid}")["clock"]) >= decision,
        600,
        "decision time",
    )
    run = pause(rid)
    check(run["status"] == "paused", f"replay paused at {run['clock']}")
    if a.skip_recovery:
        call("POST", f"/v1/runs/{rid}/control", {"action": "resume"})
        print(f"\nUI: {a.web}/projects/{pid}")
        return
    rep = call("GET", f"/v1/incidents/{inc['id']}/investigation")
    print(f"diagnosis: {rep['diagnosis']} → {rep['recommended_action']}")
    ev = call("POST", f"/v1/incidents/{inc['id']}/evaluations")
    ev = wait(
        lambda: (
            (e := call("GET", f"/v1/evaluations/{ev['id']}"))["status"]
            in ("forward_pending", "complete", "failed")
            and e
        ),
        300,
        "validation phase",
    )
    check(
        ev["status"] != "failed",
        f"evaluation {ev['id']} validated; frozen winner = {ev['selection']['winner']} ({ev['frozen_hash']})",
    )
    for k, v in ev["validation"]["results"].items():
        d = v.get("ap_delta_vs_no_change") or {}
        print(
            f"    val {k:16} AP={v.get('ap') if v.get('ap') is None else round(v['ap'], 3)}"
            f" Δ={d.get('delta') and round(d['delta'], 3)} CI=[{d.get('ci_low') and round(d['ci_low'], 3)}, {d.get('ci_high') and round(d['ci_high'], 3)}]"
            f" {v.get('abstained') or ''}"
        )
    winner = ev["selection"]["winner"]
    st = ev["approval"].get(winner, {})
    check(not st.get("eligible"), "approval blocked before the forward test completes")
    call("POST", f"/v1/runs/{rid}/control", {"action": "resume"})
    ev = wait(
        lambda: (e := call("GET", f"/v1/evaluations/{ev['id']}"))["status"] == "complete" and e,
        900,
        "forward test",
        2,
    )
    pause(rid)
    for k, v in ev["forward"]["results"].items():
        d = v.get("ap_delta_vs_no_change") or {}
        print(
            f"    fwd {k:16} AP={v.get('ap') if v.get('ap') is None else round(v['ap'], 3)}"
            f" Δ={d.get('delta') and round(d['delta'], 3)} CI=[{d.get('ci_low') and round(d['ci_low'], 3)}, {d.get('ci_high') and round(d['ci_high'], 3)}]"
        )
    dep = call("GET", f"/v1/projects/{pid}/deployment")
    if winner == "no_change":
        call(
            "POST",
            f"/v1/evaluations/{ev['id']}/reject",
            {
                "candidate": "no_change",
                "expected_revision": dep["revision"],
                "reason": "No candidate beat leaving the model alone.",
            },
        )
        check(
            call("GET", f"/v1/projects/{pid}/deployment")["revision"] == dep["revision"],
            "no change: serving revision unchanged",
        )
        call("POST", f"/v1/runs/{rid}/control", {"action": "resume"})
        print(f"\nrun {rid} · project {pid} · UI: {a.web}/projects/{pid}")
        return
    check(ev["approval"][winner]["eligible"], f"{winner} eligible after forward confirmation")
    before = dep["pipeline"]["label"]
    probe = [
        {
            "amount": 4200.0,
            "amount_unit": "minor",
            "account_age_days": 400.0,
            "txn_velocity_24h": 2,
            "merchant_risk": 0.3,
            "device_trust": 0.7,
            "channel": "web",
            "session_noise": 0.0,
            "ui_latency_ms": 200.0,
            "source": "src_c",
        }
    ]
    s0 = call("POST", f"/v1/projects/{pid}/sandbox/predict", {"records": probe})
    res = call(
        "POST",
        f"/v1/evaluations/{ev['id']}/approve",
        {
            "candidate": winner,
            "expected_revision": dep["revision"],
            "reason": "Forward test confirms the unit repair on unseen rows.",
        },
    )
    dep2 = call("GET", f"/v1/projects/{pid}/deployment")
    s1 = call("POST", f"/v1/projects/{pid}/sandbox/predict", {"records": probe})
    check(
        dep2["revision"] == dep["revision"] + 1 and dep2["pipeline"]["label"] != before,
        f"activated {dep2['pipeline']['label']} (rev {dep2['revision']}); verification score {res['verification']['score']:.3f}",
    )
    check(
        s1["pipeline"] == dep2["pipeline"]["label"] and s1["normalized"] != s0["normalized"],
        f"probe (4200 minor units, src_c): {s0['pipeline']} score {s0['predictions'][0]['score']:.3f} → {s1['pipeline']} score {s1['predictions'][0]['score']:.3f}",
    )
    clock = call("GET", f"/v1/runs/{rid}")["clock"]
    call("POST", f"/v1/runs/{rid}/control", {"action": "resume"})
    nxt = wait(
        lambda: (
            (
                p := call(
                    "GET", f"/v1/projects/{pid}/predictions?limit=50&after={clock.replace('+00:00', 'Z')}"
                )
            )["items"]
            and p
        ),
        300,
        "next predictions",
    )
    pvs = {i["pipeline_version"] for i in nxt["items"]}
    check(pvs == {dep2["pipeline"]["label"]}, f"next {len(nxt['items'])} predictions scored by {sorted(pvs)}")
    pause(rid)
    rb = call(
        "POST",
        f"/v1/projects/{pid}/rollback",
        {"expected_revision": dep2["revision"], "reason": "Rehearse rollback: restore p1."},
    )
    s2 = call("POST", f"/v1/projects/{pid}/sandbox/predict", {"records": probe})
    check(
        rb["serving"] == before
        and s2["pipeline"] == before
        and abs(s2["predictions"][0]["score"] - s0["predictions"][0]["score"]) < 1e-12,
        f"rolled back to {rb['serving']}; probe score restored {s2['predictions'][0]['score']:.3f}",
    )
    try:
        call(
            "POST",
            f"/v1/evaluations/{ev['id']}/approve",
            {"candidate": winner, "expected_revision": dep2["revision"], "reason": "stale replay attempt"},
        )
        check(False, "stale approval rejected")
    except SystemExit as e:
        check("409" in str(e), "stale approval rejected (409)")
    decisions = call("GET", f"/v1/projects/{pid}/decisions")
    check(
        [d["action"] for d in decisions][:2] == ["rollback", "approve"],
        f"audit trail: {[d['action'] for d in decisions]}",
    )
    call("POST", f"/v1/runs/{rid}/control", {"action": "resume"})
    print(f"\nrun {rid} · project {pid} · incident {inc['id']} · evaluation {ev['id']}")
    print(f"UI: {a.web}/projects/{pid}   report: {API}/v1/incidents/{inc['id']}/report")


if __name__ == "__main__":
    main()
