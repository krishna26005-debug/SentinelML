"""Connect your own classifier to SentinelML with the Python SDK (standard library + sentinelml_sdk only).

What it does, against a local SentinelML API (default http://127.0.0.1:8000):
  1. creates a project with a small feature contract in your own workspace (never the demo workspace),
  2. registers an *external* model version (metadata only: SentinelML never receives your model),
  3. uploads a reference sample (features + score + label from your validation set),
  4. logs predictions with the SDK, then outcomes as they "arrive", and runs a checkpoint.

The rows here are SYNTHETIC, generated below so the script runs anywhere. Replace ``make_rows`` with
your own scoring loop. Usage:

    python examples/sdk_quickstart.py [--api http://127.0.0.1:8000] [--api-key sk_...]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

from sentinelml_sdk import SentinelClient

CONTRACT = {
    "name": "loan_applications",
    "version": 1,
    "positive_label": "default",
    "segment_field": "region",
    "fields": [
        {"name": "income", "type": "number", "min": 0, "max": 1e7, "unit": "USD/year"},
        {"name": "debt_ratio", "type": "number", "min": 0, "max": 10},
        {"name": "region", "type": "category", "categories": ["north", "south", "east", "west"]},
        {"name": "request_id_len", "type": "integer", "model_input": False, "description": "logged, unused"},
    ],
}
FEATURES = ["income", "debt_ratio", "region"]


def call(api: str, method: str, path: str, body: object | None, key: str | None) -> dict:
    headers = {"content-type": "application/json"}
    if key:
        headers["authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def make_rows(n: int, rng: random.Random) -> list[dict]:
    """Synthetic applications with a known logistic relation (stand-in for your data + model)."""
    rows = []
    for _ in range(n):
        income = math.exp(rng.gauss(10.8, 0.5))
        debt = max(0.0, rng.gauss(0.35, 0.15))
        region = rng.choice(["north", "south", "east", "west"])
        z = -2.2 + 3.0 * debt - 0.8 * (math.log(income) - 10.8)
        score = 1 / (1 + math.exp(-z))
        label = int(rng.random() < score)
        rows.append(
            {
                "income": round(income, 2),
                "debt_ratio": round(debt, 4),
                "region": region,
                "request_id_len": rng.randint(8, 16),
                "score": score,
                "label": label,
            }
        )
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--n", type=int, default=1500)
    a = ap.parse_args()
    rng = random.Random(7)

    ws = [w for w in call(a.api, "GET", "/v1/workspaces", None, a.api_key) if w["kind"] != "demo"]
    if not ws:
        print("No non-demo workspace is available to this identity.", file=sys.stderr)
        return 2
    name = f"loans-quickstart-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    p = call(
        a.api,
        "POST",
        "/v1/projects",
        {"workspace_id": ws[0]["id"], "name": name, "positive_label": "default", "contract": CONTRACT},
        a.api_key,
    )
    print(f"project {p['id']} ({name}) in workspace {ws[0]['slug']}")
    mv = call(
        a.api,
        "POST",
        f"/v1/projects/{p['id']}/models",
        {"name": "loans-logit", "features": FEATURES, "threshold": 0.3},
        a.api_key,
    )
    ref = make_rows(1000, rng)
    call(
        a.api,
        "POST",
        f"/v1/projects/{p['id']}/reference",
        {
            "name": "validation-2026Q1",
            "threshold": 0.3,
            "model_version_id": mv["id"],
            "rows": [
                {
                    **{k: r[k] for k in (*FEATURES, "request_id_len")},
                    "__score": r["score"],
                    "__label": r["label"],
                }
                for r in ref
            ],
        },
        a.api_key,
    )

    now = datetime.now(timezone.utc)
    rows = make_rows(a.n, rng)
    with SentinelClient(a.api, p["id"], api_key=a.api_key, batch_size=500) as client:
        for i, r in enumerate(rows):  # predictions spread over the last 10 hours
            t = now - timedelta(hours=10) + timedelta(seconds=i * 36000 / a.n)
            client.log_prediction(
                f"app-{i:05d}",
                t,
                {k: r[k] for k in (*FEATURES, "request_id_len")},
                score=r["score"],
                model_version=f"m{mv['version']}",
                decision=int(r["score"] >= 0.3),
                threshold=0.3,
            )
        client.flush()
        for i, r in enumerate(rows[: int(a.n * 0.8)]):  # 80% of outcomes have arrived
            client.log_outcome(f"app-{i:05d}", r["label"])
    s = client.stats()
    print(
        f"sdk: enqueued={s.enqueued} accepted={s.accepted} duplicates={s.duplicates} "
        f"rejected={s.rejected} dropped={s.dropped} retries={s.retries}"
    )
    cp = call(a.api, "POST", f"/v1/projects/{p['id']}/monitor", None, a.api_key)
    ov = call(a.api, "GET", f"/v1/projects/{p['id']}/overview", None, a.api_key)
    print(f"checkpoint {cp.get('as_of')}: state={ov['state']} — {ov['sentence']}")
    print(f"open the UI: http://127.0.0.1:3000/projects/{p['id']}")
    return 0 if s.rejected == 0 and s.dropped == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
