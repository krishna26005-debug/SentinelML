"""Generate the public showcase's data through the API, as any client would (docs/showcase.md).

    python scripts/showcase_seed.py --api http://api:8000      # inside the showcase seed container

1. ``scripts/demo_flow.py``: a unit-mismatch incident, its recovery evaluation, activation and rollback.
2. A label-noise replay on src_e with a 10% outcome audit split equally by source, so the audit evidence and
   the Audit coverage indicator have something to show.

The API must run in ``local`` mode with a worker while this runs, and nothing may be published: local mode
lets every visitor act as an approver. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

AUDIT_RUN = {
    "scenario": "label_noise",
    "seed": 42,
    "segment": "__preset__",
    "label_lag_events": 500,
    "n_replay": 12000,
    "speed": 0,
    "audit_fraction": 0.1,
    "audit_allocation": "by_segment",
}


def call(api: str, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        api + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")  # type: ignore[no-any-return]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--timeout", type=float, default=900, help="seconds to wait for the audit replay")
    a = ap.parse_args()

    health = call(a.api, "GET", "/health")
    print("health:", health, flush=True)
    demo = Path(__file__).with_name("demo_flow.py")
    rc = subprocess.run([sys.executable, str(demo), "--api", a.api], check=False).returncode
    if rc != 0:
        print(f"demo_flow failed (exit {rc}); the showcase would be incomplete", file=sys.stderr)
        return rc

    run = call(a.api, "POST", "/v1/runs", AUDIT_RUN)
    print(f"audit replay: run {run['id']} ({run['label']})", flush=True)
    t0 = time.monotonic()
    while True:
        r = call(a.api, "GET", f"/v1/runs/{run['id']}")
        if r["status"] in ("finished", "failed", "cancelled"):
            break
        if time.monotonic() - t0 > a.timeout:
            print(
                f"audit replay not finished after {a.timeout:.0f} s (status {r['status']})", file=sys.stderr
            )
            return 1
        time.sleep(3)
    if r["status"] != "finished":
        print(f"audit replay ended with status {r['status']}: {r.get('error')}", file=sys.stderr)
        return 1
    print(f"audit replay finished: project {r['project_id']}", flush=True)
    print("seed complete. Next: stop the worker and start the stack without SHOWCASE_API_MODE.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
