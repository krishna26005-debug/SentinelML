"""Adapter for the UCI ElectricityLoadDiagrams20112014 dataset (real data, CC BY 4.0).

Trindade, A. (2015). ElectricityLoadDiagrams20112014 [Dataset]. UCI Machine Learning Repository.
https://doi.org/10.24432/C58C86. Fetch it with ``scripts/fetch_uci_electricity.py``; nothing here
generates or substitutes data. If the file is missing, ``read_hourly`` raises.

The source has 15-minute kW readings for 370 Portuguese clients, stamped at the *end* of each interval,
in recorded local clock time. The dataset page notes daylight-saving artefacts; they are kept as recorded.
The source has no classification target, so this module derives one. The derivation is a modelling choice,
documented here and in docs/datasets.md:

* Hourly energy ``x_t`` (kWh) for the hour starting at ``t`` = sum of the four readings in it / 4.
* **Target** for decision time ``t``: is the next hour's energy ``x_{t+1}`` above the client's 80th
  percentile of hourly energy over the trailing 28 days ``[t-28d, t)``? This is a "peak hour" alert that
  a utility might act on.
* **Features** known at the end of hour ``t``, scaled by the client's trailing 28-day median ``m_t``:
  ``load_now = x_t/m_t``, ``load_same_hour_yesterday = x_{t+1-24h}/m_t``,
  ``load_same_hour_last_week = x_{t+1-168h}/m_t``, ``mean_last_24h = mean(x_{t-23h..t})/m_t``, plus
  ``hour_next`` and ``weekday_next`` of hour ``t+1`` and the client id.
* ``event_time`` (when the prediction is made) is the end of hour ``t``. The outcome is known at the end of
  hour ``t+1``, so ``label_time = event_time + 1h``.

Rows without 28 days of history, or with a zero trailing median, are dropped.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

FEATURES_NUMERIC = [
    "load_now",
    "load_same_hour_yesterday",
    "load_same_hour_last_week",
    "mean_last_24h",
    "hour_next",
    "weekday_next",
]
SEGMENT = "client"
TRAILING = "28D"
PEAK_QUANTILE = 0.8


def read_hourly(
    path: str | Path,
    start: str,
    end: str,
    clients: list[str] | None = None,
    chunksize: int = 20_000,
) -> pd.DataFrame:
    """Hourly kWh per client (columns) for hours starting in [start, end). Index: naive recorded time."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{p} not found: run scripts/fetch_uci_electricity.py first")
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    parts = []
    usecols = None if clients is None else [0, *clients]
    for chunk in pd.read_csv(
        p,
        sep=";",
        decimal=",",
        index_col=0,
        usecols=usecols,  # type: ignore[arg-type]
        chunksize=chunksize,
        dtype={c: "float32" for c in clients} if clients else None,
    ):
        idx = pd.to_datetime(chunk.index) - pd.Timedelta(minutes=15)  # label by interval start
        chunk.index = idx
        chunk = chunk[(idx >= t0) & (idx < t1)]
        if len(chunk):
            parts.append(chunk.astype("float32"))
        elif len(parts) and idx.min() >= t1:
            break
    if not parts:
        raise ValueError(f"no readings between {start} and {end}")
    q = pd.concat(parts)
    bad = [c for c in q.columns if not pd.api.types.is_numeric_dtype(q[c])]
    if bad:
        raise ValueError(f"non-numeric columns {bad[:3]}: unexpected file format")
    return q.resample("1h").sum(min_count=1) / 4.0


def active_clients(hourly: pd.DataFrame, n: int, max_zero_share: float = 0.01) -> list[str]:
    """First ``n`` clients (column order) whose share of zero-energy hours is at most ``max_zero_share``.

    Clients that started or stopped within the period have long zero runs and are excluded."""
    zero_share = (hourly.fillna(0) <= 0).mean()
    ok = [str(c) for c in hourly.columns if zero_share[c] <= max_zero_share]
    return ok[:n]


def derive(hourly: pd.DataFrame) -> pd.DataFrame:
    """One row per (client, decision hour t), with features, target and times. Long format."""
    rows = []
    for client in hourly.columns:
        x = hourly[client].astype("float64")
        med = x.rolling(TRAILING, closed="left", min_periods=24 * 28).median()
        q80 = x.rolling(TRAILING, closed="left", min_periods=24 * 28).quantile(PEAK_QUANTILE)
        nxt = x.shift(-1)
        df = pd.DataFrame(
            {
                "load_now": x / med,
                "load_same_hour_yesterday": x.shift(23) / med,
                "load_same_hour_last_week": x.shift(167) / med,
                "mean_last_24h": x.rolling(24, min_periods=24).mean() / med,
                "target_next": nxt,
                "q80": q80,
                "median": med,
            },
            index=x.index,
        )
        df = df[(med > 0) & med.notna() & q80.notna() & nxt.notna()]
        df = df.replace([np.inf, -np.inf], np.nan).dropna()
        idx = pd.DatetimeIndex(df.index)
        nxt_hour = idx + pd.Timedelta(hours=1)
        df["hour_next"] = nxt_hour.hour.astype(int)
        df["weekday_next"] = nxt_hour.weekday.astype(int)
        df["label"] = (df["target_next"] > df["q80"]).astype(int)
        df[SEGMENT] = str(client)
        df["event_time"] = nxt_hour.tz_localize("UTC")
        df["label_time"] = df["event_time"] + pd.Timedelta(hours=1)
        df["prediction_id"] = [f"{client}-{t:%Y%m%d%H}" for t in df.index]
        rows.append(df.drop(columns=["target_next", "q80", "median"]))
    out = pd.concat(rows).sort_values(["event_time", SEGMENT]).reset_index(drop=True)
    return out


def contract(clients: list[str]) -> dict[str, object]:
    """Feature contract for the derived stream (API ``POST /v1/projects``)."""
    num = [
        {"name": f, "type": "number", "min": 0}
        for f in ("load_now", "load_same_hour_yesterday", "load_same_hour_last_week", "mean_last_24h")
    ]
    return {
        "name": "uci_electricity_peak_hour",
        "version": 1,
        "positive_label": "peak_hour",
        "segment_field": SEGMENT,
        "fields": [
            *num,
            {"name": "hour_next", "type": "integer", "min": 0, "max": 23},
            {"name": "weekday_next", "type": "integer", "min": 0, "max": 6},
            {"name": SEGMENT, "type": "category", "categories": clients, "model_input": False},
        ],
    }
