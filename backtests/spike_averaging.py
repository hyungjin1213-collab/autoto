"""거래량 터진 윗꼬리 장대양봉 종가매수 + 물타기 백테스트.

신호 (그날 일봉)
  - 거래량 >= 직전 20일 평균 x 3                       --vol-mult, --vol-window
  - 장대양봉: (종가-시가)/시가 >= 8%                     --min-body
  - 윗꼬리: (고가-종가) >= 몸통(종가-시가) x 0.3         --min-wick
  - 거래대금 10억 이상, 주가 1,000원 이상                --min-amount, --min-price

매매
  1. 신호일 종가에 1단위 매수
  2. 평단 +10% 에 닿으면 전량 익절                        --take-profit
  3. 그 전에 첫 매수가 -10% 에 닿으면 3단위 추가 매수      --add-at, --add-mult
     (평단 = 첫 매수가 x 0.925, 익절가 = 평단 x 1.10 = 첫 매수가 x 1.0175)
  4. 물탄 뒤 평단 대비 손절은 기본 없음                    --stop 0.15 (= -15%)
  5. 120거래일 안에 안 끝나면 종가에 정리                  --max-days
  왕복 비용 0.25% (매수·매도 금액 기준)                    --cost

같은 신호에 물타기 없이 (B) 익절/기간만료만, (C) -10% 손절을 적용한 결과도 나란히 계산해
물타기가 실제로 도움이 되는지 비교합니다.

하루 안에 물타기 가격과 익절가에 모두 닿은 날은 순서를 알 수 없으므로
불리한 쪽(먼저 빠져서 물타고, 그날은 익절 못 함)으로 가정합니다.

Usage (저장소 맨 위 폴더에서):
  python backtests/spike_averaging.py --years 5
  python backtests/spike_averaging.py --years 3 --min-body 0.1 --stop 0.15
  python backtests/spike_averaging.py --codes 005930 000660
"""

import argparse
import sys
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from autoto import prices  # noqa: E402

OUTPUT_DIR = ROOT / "output" / "backtests" / "spike_averaging"
CACHE_DIR = ROOT / ".cache" / "prices"


@dataclass(frozen=True)
class Params:
    vol_mult: float = 3.0       # 거래량 >= 직전 vol_window일 평균 x vol_mult
    vol_window: int = 20
    min_body: float = 0.08      # (종가-시가)/시가
    min_wick: float = 0.3       # (고가-종가) / (종가-시가)
    min_amount: float = 1e9     # 신호일 거래대금 (원)
    min_price: float = 1000
    take_profit: float = 0.10   # 평단 대비 익절
    add_at: float = 0.10        # 첫 매수가 대비 이만큼 빠지면 물타기 (0 = 물타기 안 함)
    add_mult: float = 3.0       # 물타기 수량 (첫 매수 대비 배수)
    stop: float = 0.0           # 손절: 물타기 있으면 평단 대비, 없으면 매수가 대비 (0 = 없음)
    max_days: int = 120         # 최대 보유 거래일
    cost: float = 0.0025        # 왕복 비용 (매수 금액 기준으로 부과)


def find_signals(daily, p):
    """신호일의 위치(정수 인덱스) 목록."""
    o, h, c, v = daily["Open"], daily["High"], daily["Close"], daily["Volume"]
    avg_vol = v.shift(1).rolling(p.vol_window).mean()
    body = c - o
    hit = (
        (v >= avg_vol * p.vol_mult)
        & (body / o >= p.min_body)
        & ((h - c) >= body * p.min_wick)
        & (c * v >= p.min_amount)
        & (c >= p.min_price)
    )
    return [i for i, ok in enumerate(hit.to_numpy()) if ok]


def simulate(daily, i, p):
    """신호일 i 종가에 들어간 한 번의 매매. 끝나지 않았으면 reason='보유중'."""
    o, h, l, c = (daily[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    dates = daily.index
    entry = float(c[i])
    add_px = entry * (1 - p.add_at)
    units, spent, added = 1.0, entry, False
    reserved = entry * (1 + (p.add_mult * (1 - p.add_at) if p.add_at > 0 else 0))
    exit_px = reason = None
    last = min(i + p.max_days, len(daily) - 1)

    for j in range(i + 1, last + 1):
        added_today = False
        if p.add_at > 0 and not added and l[j] <= add_px:
            fill = min(o[j], add_px)  # 갭하락이면 시가에 체결
            units += p.add_mult
            spent += fill * p.add_mult
            added = added_today = True
        avg = spent / units
        tp = avg * (1 + p.take_profit)
        stop_px = avg * (1 - p.stop) if p.stop > 0 else None
        if stop_px is not None and l[j] <= stop_px:  # 손절은 물탄 날에도 적용 (불리한 쪽)
            exit_px, reason = min(o[j], stop_px), "손절"
        elif h[j] >= tp and not (added_today and o[j] > add_px):  # 장중 물타기한 날은 익절 안 함
            exit_px, reason = max(o[j], tp), ("물타기후 익절" if added else "익절")
        if reason:
            break
    else:
        j = last
        if last == i + p.max_days:
            exit_px, reason = float(c[j]), "기간만료"
        else:
            exit_px, reason = float(c[j]), "보유중"

    pnl = exit_px * units - spent - spent * p.cost
    return {
        "entry_date": dates[i].date(), "exit_date": dates[j].date(), "days": j - i,
        "entry": entry, "exit": float(exit_px), "added": added, "reason": reason,
        "avg": spent / units, "spent": spent, "reserved": reserved,
        "ret_on_spent": pnl / spent,        # 실제 들어간 돈 기준
        "ret_on_reserved": pnl / reserved,  # 물타기용으로 묶어둔 돈까지 포함한 기준
        "amount": float(c[i] * daily["Volume"].iloc[i]),
    }


def backtest(daily_by_code, p, start=None):
    """종목별로 신호를 찾아 매매. 보유 중에는 같은 종목 새 신호는 건너뜁니다."""
    start = pd.Timestamp(start) if start else None
    rows = []
    for code, daily in daily_by_code.items():
        busy_until = -1
        for i in find_signals(daily, p):
            if i <= busy_until or (start and daily.index[i] < start):
                continue
            t = simulate(daily, i, p)
            busy_until = i + t["days"]
            rows.append({"code": code, **t})
    return pd.DataFrame(rows)


def portfolio(trades, slots=10):
    """자금을 slots 칸으로 나눠 칸마다 한 매매씩. 신호가 몰리면 거래대금 큰 순서로, 칸이 없으면 건너뜀.

    들어갈 때마다 그 시점 계좌(확정 손익 반영)의 1/slots 를 '물타기까지 포함한 금액'으로 묶습니다 (복리).
    반환: (청산일별 계좌 가치 Series, 실제로 들어간 매매 수)
    """
    import heapq

    done = trades[trades["reason"] != "보유중"].sort_values(["entry_date", "amount"], ascending=[True, False])
    equity, pending, curve, taken = 1.0, [], {}, 0  # pending: (exit_date, seq, pnl)
    for seq, t in enumerate(done.itertuples()):
        while pending and pending[0][0] < t.entry_date:  # 오늘 이전에 끝난 매매를 계좌에 반영
            day, _, pnl = heapq.heappop(pending)
            equity += pnl
            curve[day] = equity
        if len(pending) >= slots:
            continue
        heapq.heappush(pending, (t.exit_date, seq, equity / slots * t.ret_on_reserved))
        taken += 1
    for day, _, pnl in sorted(pending):
        equity += pnl
        curve[day] = equity
    return pd.Series(curve, dtype=float).sort_index(), taken


def summarize(trades, slots):
    done = trades[trades["reason"] != "보유중"]
    if done.empty:
        return {"매매수": 0}
    equity, taken = portfolio(trades, slots)
    return {
        "매매수": len(done),
        "승률(수익 마감)": (done["ret_on_spent"] > 0).mean(),
        "물타기 비율": done["added"].mean(),
        "평균 수익률(투입금)": done["ret_on_spent"].mean(),
        "평균 수익률(묶인 돈)": done["ret_on_reserved"].mean(),
        "중앙 수익률(묶인 돈)": done["ret_on_reserved"].median(),
        "최악 매매(묶인 돈)": done["ret_on_reserved"].min(),
        "평균 보유일": done["days"].mean(),
        "기간만료 비율": (done["reason"] == "기간만료").mean(),
        "손절 비율": (done["reason"] == "손절").mean(),
        f"포트폴리오({slots}칸) 매매수": taken,
        f"포트폴리오({slots}칸) 누적": float(equity.iloc[-1] - 1) if len(equity) else 0.0,
        f"포트폴리오({slots}칸) 최대낙폭": float((equity / equity.cummax() - 1).min()) if len(equity) else 0.0,
        "보유중(미포함)": int((trades["reason"] == "보유중").sum()),
    }


def variants(p):
    """사용자 전략과 비교 대상들."""
    return {
        "A. 물타기 (전략)": p,
        "B. 물타기 없음": replace(p, add_at=0.0),
        "C. 물타기 없이 -10% 손절": replace(p, add_at=0.0, stop=0.10),
    }


def fmt(v, key):
    if pd.isna(v):
        return "-"
    if "매매수" in key or "보유중" in key:
        return f"{int(v):,}"
    if "보유일" in key:
        return round(v, 1)
    return f"{v * 100:.1f}%"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", type=float, default=5, help="최근 몇 년 (기본 5)")
    ap.add_argument("--codes", nargs="*", help="종목코드 직접 지정 (기본: 코스피·코스닥 전체)")
    ap.add_argument("--slots", type=int, default=10, help="포트폴리오 동시 보유 칸 수 (기본 10)")
    ap.add_argument("--out", type=Path, default=OUTPUT_DIR)
    for f in fields(Params):
        ap.add_argument(f"--{f.name.replace('_', '-')}", type=type(f.default), default=f.default)
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    p = Params(**{f.name: getattr(args, f.name) for f in fields(Params)})
    codes = args.codes or list(prices.listing()["Code"])
    end = pd.Timestamp.today().normalize()
    first = end - pd.DateOffset(months=int(args.years * 12))
    fetch_from = first - pd.DateOffset(days=60)  # 거래량 평균을 낼 앞부분
    print(f"종목 {len(codes)}개, {first.date()} ~ {end.date()}, 조건 {p}", file=sys.stderr)
    data = prices.daily_many(codes, fetch_from, cache_dir=CACHE_DIR)

    args.out.mkdir(parents=True, exist_ok=True)
    table = {}
    for name, vp in variants(p).items():
        trades = backtest(data, vp, start=first)
        if not trades.empty:
            trades.round(4).to_csv(args.out / f"trades_{name[0]}.csv", index=False, encoding="utf-8-sig")
        if name.startswith("A") and not trades.empty:
            done = trades[trades["reason"] != "보유중"]
            by_year = done.groupby(pd.to_datetime(done["entry_date"]).dt.year).agg(
                매매수=("ret_on_reserved", "size"), 승률=("ret_on_spent", lambda r: (r > 0).mean()),
                물타기=("added", "mean"), 평균수익률_묶인돈=("ret_on_reserved", "mean"))
            by_year.round(4).to_csv(args.out / "by_year.csv", encoding="utf-8-sig")
            by_reason = done.groupby("reason").agg(
                매매수=("ret_on_reserved", "size"), 평균수익률_묶인돈=("ret_on_reserved", "mean"),
                평균보유일=("days", "mean"))
            by_reason.round(4).to_csv(args.out / "by_reason.csv", encoding="utf-8-sig")
        table[name] = summarize(trades, args.slots)

    summary = pd.DataFrame(table)
    summary.to_csv(args.out / "summary.csv", encoding="utf-8-sig")
    shown = summary.apply(lambda col: [fmt(v, k) for k, v in zip(summary.index, col)])
    print(shown.to_string())
    print(f"\n결과: {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
