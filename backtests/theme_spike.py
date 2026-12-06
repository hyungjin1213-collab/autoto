"""거래량 터진 윗꼬리 장대양봉 + '대세 상승 테마/업종'에 속한 종목만 매매하면?

spike_averaging.py 와 같은 신호·매매 규칙(종가매수, +10% 익절, -10% 에 3배 물타기)에
아래 필터를 하나씩 더해 비교합니다.

  필터 없음      기존 결과
  상승 업종      신호일 기준, 종목이 속한 네이버 업종의 최근 20일 수익률이 전체 업종 중 상위 20%
  상승 테마      같은 방식으로 네이버 테마 (한 종목이 여러 테마면 하나라도 상위면 통과)
  자기 추세      종가 > 60일 이동평균, 그리고 60일선이 20일 전보다 높음

업종·테마 지수는 그 그룹 종목들의 일간 수익률을 같은 비중으로 평균해서 직접 만듭니다.
신호일까지의 데이터만 쓰므로 '그날 알 수 있었던 정보'로만 고릅니다.

주의: 업종·테마 '구성 종목'은 오늘 네이버 기준입니다. 특히 테마는 오르고 난 뒤에 묶이는 경우가 많아
(예: 급등한 종목들이 나중에 '○○ 테마'로 분류됨) 과거 성과가 실제보다 좋게 나올 수 있습니다.
업종은 잘 바뀌지 않아 이 문제가 훨씬 적습니다.

Usage (저장소 맨 위 폴더에서):
  python backtests/theme_spike.py --years 5
  python backtests/theme_spike.py --years 5 --group-top 0.1 --group-window 60
"""

import argparse
import sys
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from autoto import prices  # noqa: E402
from backtests import spike_averaging as sa  # noqa: E402

OUTPUT_DIR = ROOT / "output" / "backtests" / "theme_spike"
GROUPS_URL = "https://m.stock.naver.com/api/stocks/{kind}?page={page}&pageSize=100"
GROUP_STOCKS_URL = "https://m.stock.naver.com/api/stocks/{kind}/{no}?page={page}&pageSize=100"


# ---------------------------------------------------------------------------
# 업종·테마 구성 종목 (네이버)

def fetch_json(url):
    import json

    import requests
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    return json.loads(r.content.decode("utf-8"))


def _pages(url_for_page, key, fetch, max_pages=50):
    items = []
    for page in range(1, max_pages + 1):
        data = fetch(url_for_page(page))
        batch = data.get(key) or []
        items += batch
        if not batch or len(items) >= int(data.get("totalCount") or 0):
            break
    return items


def group_members(kind, fetch=fetch_json):
    """{그룹이름: [종목코드, ...]}. kind = industry(업종) / theme(테마)."""
    groups = _pages(lambda pg: GROUPS_URL.format(kind=kind, page=pg), "groups", fetch)
    members = {}
    for g in groups:
        try:
            stocks = _pages(lambda pg: GROUP_STOCKS_URL.format(kind=kind, no=g["no"], page=pg), "stocks", fetch)
        except Exception as e:
            print(f"  {kind} {g.get('name')} 실패: {e}", file=sys.stderr)
            continue
        codes = [s["itemCode"] for s in stocks if s.get("itemCode")]
        if codes:
            members[g["name"]] = codes
    if not members:
        raise RuntimeError(f"네이버 {kind} 구성 종목을 받지 못했습니다")
    return members


# ---------------------------------------------------------------------------
# 필터

def close_matrix(data):
    return pd.DataFrame({code: d["Close"] for code, d in data.items()}).sort_index()


def strong_groups(closes, members, window=20, top=0.2, min_members=10):
    """날짜 x 그룹 True/False: 그 날 그룹의 최근 window일 수익률이 상위 top 비율이고 0보다 큼."""
    logret = np.log(closes / closes.shift(1))
    momentum = {}
    for name, codes in members.items():
        cols = [c for c in codes if c in logret.columns]
        if len(cols) < min_members:
            continue
        daily = logret[cols].mean(axis=1, skipna=True)  # 같은 비중 그룹 지수의 일간 로그수익률
        momentum[name] = daily.rolling(window, min_periods=window).sum()
    mom = pd.DataFrame(momentum)
    rank = mom.rank(axis=1, pct=True, ascending=False)  # 1위 = 가장 작은 값
    return (rank <= top) & (mom > 0)


def allowed_by_groups(strong, members, codes):
    """{종목코드: 날짜별 True/False} - 속한 그룹 중 하나라도 strong 이면 True."""
    by_code = {}
    for name, group_codes in members.items():
        if name not in strong.columns:
            continue
        for code in group_codes:
            by_code.setdefault(code, []).append(name)
    result = {}
    for code in codes:
        names = by_code.get(code)
        result[code] = strong[names].any(axis=1) if names else pd.Series(False, index=strong.index)
    return result


def own_trend(daily, ma=60, slope_days=20):
    m = daily["Close"].rolling(ma).mean()
    return (daily["Close"] > m) & (m > m.shift(slope_days))


def backtest_filtered(data, p, allowed, start=None):
    """allowed: {code: 날짜별 bool} 또는 None. 신호일에 True 인 신호만 매매합니다."""
    start = pd.Timestamp(start) if start else None
    rows = []
    for code, daily in data.items():
        ok = None
        if allowed is not None:
            ok = allowed.get(code)
            if ok is None:
                continue
            ok = ok.reindex(daily.index, fill_value=False).to_numpy()
        busy_until = -1
        for i in sa.find_signals(daily, p):
            if i <= busy_until or (start and daily.index[i] < start) or (ok is not None and not ok[i]):
                continue
            t = sa.simulate(daily, i, p)
            busy_until = i + t["days"]
            rows.append({"code": code, **t})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", type=float, default=5)
    ap.add_argument("--slots", type=int, default=10)
    ap.add_argument("--group-top", type=float, default=0.2, help="상위 몇 % 그룹만 (기본 0.2 = 20%%)")
    ap.add_argument("--group-window", type=int, default=20, help="그룹 수익률을 보는 기간(거래일, 기본 20)")
    ap.add_argument("--min-members", type=int, default=10, help="이 수보다 종목이 적은 그룹은 제외")
    ap.add_argument("--trend-ma", type=int, default=60, help="자기 추세 필터의 이동평균 (기본 60)")
    ap.add_argument("--out", type=Path, default=OUTPUT_DIR)
    for f in fields(sa.Params):
        ap.add_argument(f"--{f.name.replace('_', '-')}", type=type(f.default), default=f.default)
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    p = sa.Params(**{f.name: getattr(args, f.name) for f in fields(sa.Params)})
    codes = list(prices.listing()["Code"])
    end = pd.Timestamp.today().normalize()
    first = end - pd.DateOffset(months=int(args.years * 12))
    fetch_from = first - pd.DateOffset(days=150)  # 그룹 수익률·이동평균을 낼 앞부분
    print(f"종목 {len(codes)}개, {first.date()} ~ {end.date()}", file=sys.stderr)

    filters = {"필터 없음": None}
    data = prices.daily_many(codes, fetch_from, cache_dir=sa.CACHE_DIR)
    closes = close_matrix(data)
    for kind, label in (("industry", "상승 업종"), ("theme", "상승 테마")):
        try:
            members = group_members(kind)
        except Exception as e:
            print(f"{label} 건너뜀: {e}", file=sys.stderr)
            continue
        strong = strong_groups(closes, members, args.group_window, args.group_top, args.min_members)
        print(f"{label}: 그룹 {strong.shape[1]}개 사용", file=sys.stderr)
        filters[label] = allowed_by_groups(strong, members, list(data))
    filters["자기 추세"] = {code: own_trend(d, args.trend_ma) for code, d in data.items()}

    args.out.mkdir(parents=True, exist_ok=True)
    rows = {}
    for label, allowed in filters.items():
        for vname, vp in (("물타기", p), ("물타기 없음", replace(p, add_at=0.0))):
            trades = backtest_filtered(data, vp, allowed, start=first)
            key = f"{label} / {vname}"
            rows[key] = sa.summarize(trades, args.slots)
            if not trades.empty:
                trades.round(4).to_csv(args.out / f"trades_{label.replace(' ', '')}_{vname.replace(' ', '')}.csv",
                                       index=False, encoding="utf-8-sig")

    summary = pd.DataFrame(rows).T  # 행 = 필터/매매방식
    summary.to_csv(args.out / "summary.csv", encoding="utf-8-sig")
    cols = ["매매수", "승률(수익 마감)", "물타기 비율", "평균 수익률(묶인 돈)", "중앙 수익률(묶인 돈)",
            "최악 매매(묶인 돈)", "기간만료 비율", f"포트폴리오({args.slots}칸) 누적", f"포트폴리오({args.slots}칸) 최대낙폭"]
    shown = summary[[c for c in cols if c in summary.columns]].copy()
    for c in shown.columns:
        shown[c] = [sa.fmt(v, c) for v in shown[c]]
    print(shown.to_string())
    print(f"\n결과: {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
