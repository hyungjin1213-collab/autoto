import pandas as pd
import pytest

from backtests import spike_averaging as sa


def frame(rows, start="2025-01-01"):
    """rows: (open, high, low, close, volume)"""
    idx = pd.bdate_range(start, periods=len(rows))
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx).astype(float)


QUIET = [(10000, 10100, 9900, 10000, 100_000)] * 20
# 거래량 5배, 시가 10000 -> 고가 11500 -> 종가 11000 (몸통 10%, 윗꼬리 500 = 몸통의 50%)
SPIKE = (10000, 11500, 9950, 11000, 500_000)
P = sa.Params(cost=0.0)


def test_signal_needs_volume_body_and_wick():
    assert sa.find_signals(frame(QUIET + [SPIKE]), P) == [20]
    no_wick = (10000, 11000, 9950, 11000, 500_000)
    small_vol = (10000, 11500, 9950, 11000, 200_000)
    small_body = (10000, 10800, 9950, 10500, 500_000)
    for bar in (no_wick, small_vol, small_body):
        assert sa.find_signals(frame(QUIET + [bar]), P) == []


def test_take_profit_without_averaging():
    d = frame(QUIET + [SPIKE, (11000, 11500, 10800, 11400, 1), (11400, 12200, 11300, 12000, 1)])
    t = sa.simulate(d, 20, P)
    assert t["reason"] == "익절" and not t["added"]
    assert t["exit"] == pytest.approx(12100) and t["days"] == 2
    assert t["ret_on_spent"] == pytest.approx(0.10)


def test_average_down_then_take_profit():
    # 11000 매수 -> 9900 에서 3단위 추가 -> 평단 10175 -> 익절가 11192.5
    d = frame(QUIET + [SPIKE,
                       (10500, 10600, 9800, 10000, 1),     # 장중 물타기, 같은 날 익절 없음
                       (10000, 10500, 9900, 10400, 1),
                       (10400, 11300, 10300, 11200, 1)])
    t = sa.simulate(d, 20, P)
    assert t["added"] and t["reason"] == "물타기후 익절"
    assert t["avg"] == pytest.approx(10175)
    assert t["exit"] == pytest.approx(10175 * 1.1)
    assert t["ret_on_spent"] == pytest.approx(0.10)
    assert t["ret_on_reserved"] == pytest.approx(0.10 * 40700 / 40700)  # 묶인 돈 = 11000 x 3.7 = 투입금


def test_gap_down_fills_at_open_and_timeout():
    p = sa.Params(cost=0.0, max_days=3)
    d = frame(QUIET + [SPIKE,
                       (9000, 9100, 8800, 9000, 1),   # 갭하락: 9000 에 물타기
                       (9000, 9100, 8900, 9000, 1),
                       (9000, 9100, 8900, 9050, 1)])
    t = sa.simulate(d, 20, p)
    assert t["added"] and t["reason"] == "기간만료"
    assert t["avg"] == pytest.approx((11000 + 3 * 9000) / 4)
    assert t["exit"] == 9050


def test_stop_and_open_position():
    p = sa.Params(cost=0.0, add_at=0.0, stop=0.10)
    d = frame(QUIET + [SPIKE, (10500, 10600, 9800, 9900, 1)])
    assert sa.simulate(d, 20, p)["reason"] == "손절"
    still_open = frame(QUIET + [SPIKE, (11000, 11200, 10900, 11100, 1)])
    assert sa.simulate(still_open, 20, P)["reason"] == "보유중"


def test_backtest_skips_signals_while_holding_and_summarizes():
    d = frame(QUIET + [SPIKE, SPIKE, (11000, 13000, 10900, 12500, 1)] + QUIET[:3])
    trades = sa.backtest({"A": d}, P)
    assert len(trades) == 1 and trades.iloc[0]["reason"] == "익절"
    s = sa.summarize(trades, slots=2)
    assert s["매매수"] == 1 and s["포트폴리오(2칸) 누적"] == pytest.approx(0.10 / 3.7 / 2)  # 묶인 돈 3.7단위 중 1단위만 투입
