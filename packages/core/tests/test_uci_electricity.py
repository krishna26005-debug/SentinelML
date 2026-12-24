"""UCI electricity adapter: parsing, client selection and the derived target, on small hand-made inputs.

These are fixtures for the adapter's logic only; the real dataset is never substituted."""

import numpy as np
import pandas as pd
import pytest
from sentinel_core.datasets import uci_electricity as uci


def _hourly(days: int = 40, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2013-01-01", periods=24 * days, freq="1h")
    base = 10 + 5 * np.sin(2 * np.pi * idx.hour / 24)
    return pd.DataFrame(
        {
            "MT_001": base + rng.normal(0, 1, len(idx)),
            "MT_002": 2 * base + rng.normal(0, 1, len(idx)),
            "MT_003": np.where(np.arange(len(idx)) < 24 * 20, 0.0, base),  # starts late
        },
        index=idx,
    )


def test_read_hourly_parses_the_source_format(tmp_path):
    lines = ['"";"MT_001";"MT_002"']
    t = pd.Timestamp("2012-01-01 00:15:00")
    for i in range(8):  # two hours of 15-minute readings, comma decimals
        lines.append(f'"{t + pd.Timedelta(minutes=15 * i):%Y-%m-%d %H:%M:%S}";{i + 1},5;4')
    f = tmp_path / "LD.txt"
    f.write_text("\n".join(lines) + "\n")
    h = uci.read_hourly(f, "2012-01-01", "2012-01-02")
    assert list(h.index) == [pd.Timestamp("2012-01-01 00:00"), pd.Timestamp("2012-01-01 01:00")]
    assert h.loc["2012-01-01 00:00", "MT_001"] == pytest.approx((1.5 + 2.5 + 3.5 + 4.5) / 4)
    assert h.loc["2012-01-01 01:00", "MT_002"] == pytest.approx(4.0)


def test_missing_file_raises_instead_of_substituting(tmp_path):
    with pytest.raises(FileNotFoundError, match="fetch_uci_electricity"):
        uci.read_hourly(tmp_path / "absent.txt", "2012-01-01", "2012-02-01")


def test_active_clients_excludes_late_starters():
    assert uci.active_clients(_hourly(), 5) == ["MT_001", "MT_002"]


def test_target_matches_definition_and_times():
    h = _hourly()[["MT_001"]]
    d = uci.derive(h)
    row = d.iloc[len(d) // 2]
    t = row["event_time"].tz_localize(None) - pd.Timedelta(hours=1)  # decision hour start
    x = h["MT_001"]
    window = x[(x.index >= t - pd.Timedelta(days=28)) & (x.index < t)]
    assert row["label"] == int(x[t + pd.Timedelta(hours=1)] > window.quantile(0.8))
    assert row["load_now"] == pytest.approx(x[t] / window.median())
    assert row["label_time"] - row["event_time"] == pd.Timedelta(hours=1)
    assert row["hour_next"] == (t + pd.Timedelta(hours=1)).hour
    assert d["event_time"].min().tz_localize(None) >= h.index[0] + pd.Timedelta(days=28)


def test_features_never_use_the_hour_being_predicted():
    h = _hourly()[["MT_001"]]
    t = h.index[24 * 35]
    bumped = h.copy()
    bumped.loc[t + pd.Timedelta(hours=1), "MT_001"] *= 50  # change only the target hour
    a = uci.derive(h).set_index("prediction_id")
    b = uci.derive(bumped).set_index("prediction_id")
    pid = f"MT_001-{t:%Y%m%d%H}"
    assert a.loc[pid, uci.FEATURES_NUMERIC].equals(b.loc[pid, uci.FEATURES_NUMERIC])
    assert b.loc[pid, "label"] == 1


def test_contract_lists_clients_and_marks_client_as_segment_only():
    c = uci.contract(["MT_001"])
    client = next(f for f in c["fields"] if f["name"] == "client")  # type: ignore[union-attr]
    assert client["categories"] == ["MT_001"] and client["model_input"] is False
