import numpy as np
import pandas as pd
import pytest

from backtests import spike_averaging as sa
from backtests import theme_spike as ts


def closes_frame(trends, days=40):
    """trends: {code: 일간 수익률}"""
    idx = pd.bdate_range("2025-01-01", periods=days)
    return pd.DataFrame({c: 1000 * (1 + r) ** np.arange(days) for c, r in trends.items()}, index=idx)


def test_strong_groups_ranks_by_recent_return():
    closes = closes_frame({"a1": 0.01, "a2": 0.01, "b1": 0.002, "b2": 0.002, "c1": -0.01, "c2": -0.01})
    members = {"A": ["a1", "a2"], "B": ["b1", "b2"], "C": ["c1", "c2"], "작음": ["a1"]}
    strong = ts.strong_groups(closes, members, window=10, top=0.34, min_members=2)
    assert list(strong.columns) == ["A", "B", "C"]          # 종목 수 부족한 그룹 제외
    last = strong.iloc[-1]
    assert last.to_dict() == {"A": True, "B": False, "C": False}
    assert not strong.iloc[5].any()                          # window 채우기 전에는 False


def test_strong_groups_requires_positive_momentum():
    closes = closes_frame({"a1": -0.001, "a2": -0.001, "c1": -0.01, "c2": -0.01})
    strong = ts.strong_groups(closes, {"A": ["a1", "a2"], "C": ["c1", "c2"]}, window=10, top=0.5, min_members=2)
    assert not strong.iloc[-1].any()  # 1등이어도 하락 중이면 대세 상승 아님


def test_allowed_by_groups_any_membership():
    idx = pd.bdate_range("2025-01-01", periods=3)
    strong = pd.DataFrame({"A": [True, False, False], "B": [False, False, True]}, index=idx)
    allowed = ts.allowed_by_groups(strong, {"A": ["x"], "B": ["x", "y"], "없음": ["z"]}, ["x", "y", "w"])
    assert allowed["x"].tolist() == [True, False, True]
    assert allowed["y"].tolist() == [False, False, True]
    assert allowed["w"].tolist() == [False, False, False]


def test_own_trend():
    idx = pd.bdate_range("2025-01-01", periods=100)
    up = pd.DataFrame({"Close": np.linspace(100, 200, 100)}, index=idx)
    down = pd.DataFrame({"Close": np.linspace(200, 100, 100)}, index=idx)
    assert ts.own_trend(up, ma=20, slope_days=5).iloc[-1]
    assert not ts.own_trend(down, ma=20, slope_days=5).iloc[-1]


def test_backtest_filtered_drops_signals_outside_allowed_days():
    quiet = [(10000, 10100, 9900, 10000, 100_000)] * 20
    spike = (10000, 11500, 9950, 11000, 500_000)
    up = (11000, 12200, 10900, 12000, 1)
    rows = quiet + [spike, up] + quiet[:2] + [spike, up]
    idx = pd.bdate_range("2025-01-01", periods=len(rows))
    d = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx).astype(float)
    p = sa.Params(cost=0.0)
    assert len(ts.backtest_filtered({"A": d}, p, None)) == 2
    only_second = pd.Series(False, index=idx)
    only_second.iloc[24] = True
    got = ts.backtest_filtered({"A": d}, p, {"A": only_second})
    assert len(got) == 1 and got.iloc[0]["entry_date"] == idx[24].date()
    assert ts.backtest_filtered({"A": d}, p, {}).empty  # 그룹에 없는 종목은 제외


def test_group_members_paginates():
    def fetch(url):
        if "/theme?" in url:
            return {"totalCount": 1, "groups": [{"no": 7, "name": "AI"}]}
        page = int(url.split("page=")[1].split("&")[0])
        stocks = {1: [{"itemCode": "000001"}, {"itemCode": "000002"}], 2: [{"itemCode": "000003"}]}[page]
        return {"totalCount": 3, "stocks": stocks}
    assert ts.group_members("theme", fetch=fetch) == {"AI": ["000001", "000002", "000003"]}
