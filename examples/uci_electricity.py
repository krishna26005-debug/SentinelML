"""Real data through SentinelML: UCI ElectricityLoadDiagrams20112014 (CC BY 4.0).

    python scripts/fetch_uci_electricity.py          # once (~249 MB download)
    python examples/uci_electricity.py               # API must be running (scripts/dev.py up)

What it does, as a user of SentinelML would:
1. Reads the real readings and derives a "peak hour" classification stream with
   ``sentinel_core.datasets.uci_electricity`` (target and features documented in docs/datasets.md).
2. Trains its own model, a scikit-learn logistic regression, on Feb–Oct 2012. The threshold maximises F1 on
   Nov–Dec 2012. SentinelML never sees the model, only its scores.
3. Creates a project, registers the model as external, and uploads a reference: a seeded sample of
   Jan–Feb 2013 scored rows.
4. Sends Mar–Apr 2013 predictions through the SDK. Each outcome arrives one hour after its prediction,
   with the true historical timestamps.
5. Backfills checkpoints every 6 hours through ``POST /monitor {"as_of": ...}`` (append-only), then
   prints the incidents and the final overview. It writes a summary to results/uci-electricity-<UTC>/.

There is no injected fault and no ground truth about "incidents": whatever SentinelML reports here is what
it found in real data. The output is reported as is.

Attribution: Trindade, A. (2015). ElectricityLoadDiagrams20112014 [Dataset]. UCI Machine Learning
Repository. https://doi.org/10.24432/C58C86
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sentinel_core.datasets import uci_electricity as uci
from sentinelml_sdk import SentinelClient
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "external" / "uci-electricity" / "LD2011_2014.txt"
X = uci.FEATURES_NUMERIC


def call(api: str, method: str, path: str, body: object | None = None, key: str | None = None) -> Any:
    headers = {"content-type": "application/json"}
    if key:
        headers["authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        api + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()[:400]}") from None


def between(d: pd.DataFrame, a: str, b: str) -> pd.DataFrame:
    t = d["event_time"]
    return d[(t >= pd.Timestamp(a, tz="UTC")) & (t < pd.Timestamp(b, tz="UTC"))]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--clients", type=int, default=40)
    ap.add_argument("--checkpoint-hours", type=int, default=6)
    ap.add_argument("--reference-rows", type=int, default=10_000)
    ap.add_argument(
        "--window-hours",
        type=int,
        default=None,
        help="metric window; default is the policy default (10 h). This stream has a daily cycle, so 24 compares "
        "whole days with a whole-day reference (see docs/datasets.md)",
    )
    a = ap.parse_args()
    t_start = time.perf_counter()

    print(f"reading {DATA} ...", flush=True)
    hourly = uci.read_hourly(DATA, "2011-12-01", "2013-05-02")
    clients = uci.active_clients(hourly.loc["2012-01-01":"2013-05-01"], a.clients)
    if len(clients) < a.clients:
        print(f"only {len(clients)} clients meet the activity rule", file=sys.stderr)
    d = uci.derive(hourly[clients])
    fit, tune = between(d, "2012-02-01", "2012-11-01"), between(d, "2012-11-01", "2013-01-01")
    ref, replay = between(d, "2013-01-01", "2013-03-01"), between(d, "2013-03-01", "2013-05-01")
    print(
        f"{len(clients)} clients · rows: fit {len(fit):,} tune {len(tune):,} reference {len(ref):,} "
        f"replay {len(replay):,} · peak-hour rate {d['label'].mean():.3f}",
        flush=True,
    )

    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    model.fit(fit[X], fit["label"])
    s_tune = model.predict_proba(tune[X])[:, 1]
    grid = np.linspace(0.05, 0.95, 91)
    thr = float(grid[int(np.argmax([f1_score(tune["label"], s_tune >= g) for g in grid]))])
    s_ref = model.predict_proba(ref[X])[:, 1]
    print(
        f"model: logistic on {len(X)} features · threshold {thr:.2f} (max F1 on Nov–Dec 2012) · "
        f"AP tune {average_precision_score(tune['label'], s_tune):.3f} ref {average_precision_score(ref['label'], s_ref):.3f}",
        flush=True,
    )

    ws = [w for w in call(a.api, "GET", "/v1/workspaces", key=a.api_key) if w["kind"] != "demo"]
    if not ws:
        raise SystemExit("no non-demo workspace available")
    name = f"uci-electricity-{datetime.now(UTC):%Y%m%d%H%M%S}"
    p = call(
        a.api,
        "POST",
        "/v1/projects",
        {
            "workspace_id": ws[0]["id"],
            "name": name,
            "description": "UCI ElectricityLoadDiagrams20112014 (CC BY 4.0), derived peak-hour target",
            "positive_label": "peak_hour",
            "contract": uci.contract(clients),
            **(
                {"monitoring": {"window_seconds": a.window_hours * 3600, "checkpoint_seconds": 6 * 3600}}
                if a.window_hours
                else {}
            ),
        },
        a.api_key,
    )
    mv = call(
        a.api,
        "POST",
        f"/v1/projects/{p['id']}/models",
        {"name": "peak-hour-logit", "features": X, "threshold": thr},
        a.api_key,
    )
    sample = ref.sample(n=min(a.reference_rows, len(ref)), random_state=0)
    s_sample = model.predict_proba(sample[X])[:, 1]
    rows = [
        {
            **{k: (int(r[k]) if k in ("hour_next", "weekday_next") else float(r[k])) for k in X},
            "client": r["client"],
            "__score": float(s),
            "__label": int(r["label"]),
        }
        for (_, r), s in zip(sample.iterrows(), s_sample, strict=True)
    ]
    call(
        a.api,
        "POST",
        f"/v1/projects/{p['id']}/reference",
        {"name": "jan-feb-2013-sample", "threshold": thr, "model_version_id": mv["id"], "rows": rows},
        a.api_key,
    )
    print(f"project {p['id']} ({name}); reference {len(rows):,} rows", flush=True)

    s_rep = model.predict_proba(replay[X])[:, 1]
    with SentinelClient(a.api, p["id"], api_key=a.api_key, batch_size=1000, max_queue=200_000) as c:
        for (_, r), s in zip(replay.iterrows(), s_rep, strict=True):
            t = r["event_time"].to_pydatetime()
            c.log_prediction(
                r["prediction_id"],
                t,
                {
                    **{k: (int(r[k]) if k in ("hour_next", "weekday_next") else float(r[k])) for k in X},
                    "client": r["client"],
                },
                score=float(s),
                model_version=f"m{mv['version']}",
                decision=int(s >= thr),
                threshold=thr,
                observed_at=t,
            )
        c.flush(timeout_s=600)
        for _, r in replay.iterrows():
            c.log_outcome(r["prediction_id"], int(r["label"]), arrived_at=r["label_time"].to_pydatetime())
        # close() waits only 30 s; drain explicitly so a slow API does not turn into dropped records.
        c.flush(timeout_s=1800)
    st = c.stats()
    print(
        f"sdk: accepted {st.accepted:,} duplicates {st.duplicates} rejected {st.rejected} dropped {st.dropped}",
        flush=True,
    )
    if st.dropped or st.rejected or st.accepted != 2 * len(replay):
        # Monitoring a partial stream would describe the transport, not the data: stop instead.
        raise SystemExit(f"aborting: {2 * len(replay):,} records expected, {st.accepted:,} accepted")

    start = replay["event_time"].min().floor("h") + pd.Timedelta(hours=a.window_hours or 10)
    end = replay["label_time"].max().ceil("h")
    times = pd.date_range(start, end, freq=f"{a.checkpoint_hours}h")
    for i, t in enumerate(times):
        call(a.api, "POST", f"/v1/projects/{p['id']}/monitor", {"as_of": t.isoformat()}, a.api_key)
        if i % 40 == 0:
            print(f"  checkpoint {i + 1}/{len(times)} as of {t:%Y-%m-%d %H:%M}", flush=True)

    incs = call(a.api, "GET", f"/v1/projects/{p['id']}/incidents", key=a.api_key)
    ov = call(a.api, "GET", f"/v1/projects/{p['id']}/overview", key=a.api_key)
    print(f"\n{len(incs)} incident(s):")
    for i in sorted(incs, key=lambda x: x["first_seen"]):
        print(
            f"  #{i['ordinal']} {i['title']} · {i['severity']} · first {i['first_seen'][:16]} · {i['evidence_status']}"
        )
    print(f"\noverview: {ov['state']} — {ov['sentence']}")
    out = ROOT / "results" / f"uci-electricity-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(
        json.dumps(
            {
                "command": " ".join(["python", "examples/uci_electricity.py", *sys.argv[1:]]),
                "project_id": p["id"],
                "clients": clients,
                "rows": {
                    "fit": len(fit),
                    "tune": len(tune),
                    "reference_sample": len(rows),
                    "replay": len(replay),
                },
                "peak_rate": {"fit": float(fit["label"].mean()), "replay": float(replay["label"].mean())},
                "threshold": thr,
                "ap": {
                    "tune": float(average_precision_score(tune["label"], s_tune)),
                    "reference": float(average_precision_score(ref["label"], s_ref)),
                    "replay": float(average_precision_score(replay["label"], s_rep)),
                },
                "sdk": {
                    "accepted": st.accepted,
                    "duplicates": st.duplicates,
                    "rejected": st.rejected,
                    "dropped": st.dropped,
                },
                "checkpoints": len(times),
                "window_hours": a.window_hours or 10,
                "incidents": incs,
                "overview": {"state": ov["state"], "sentence": ov["sentence"]},
                "elapsed_s": time.perf_counter() - t_start,
            },
            indent=2,
            default=str,
        )
    )
    print(f"summary: {out / 'summary.json'} · {time.perf_counter() - t_start:.0f} s")
    print(f"UI: http://127.0.0.1:3000/projects/{p['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
