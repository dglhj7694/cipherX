"""Point-in-time inputs and strategy labels for the daily close."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from statistics import median

from sectors import SECTOR_GROUPS
from .decisions import number
from .insights import PORTFOLIOS
from .rankers import is_truthy


BAR_FIELDS = {
    **{f"hma{p}_delta_pct": f"HMA{p}일기울기%" for p in (16, 21, 55, 89)},
    "weekly_hma21_pct": "완료주HMA21기울기%", "hma21_prev_pct": "전일HMA21기울기%",
    "hma21_recovery": "HMA21조정후재상승", "vcp_base": "3구간수축근사",
    "vcp_break": "전일수축후돌파", "dry_pullback": "조정거래량감소",
    "rs_high60": "RS60일신고가", "squeeze_days": "직전압축일수",
    "squeeze_release": "상방압축해소", "adx_rising": "ADX상승",
    "dmi_side": "DMI우위", "macd_rising": "MACD히스토그램상승",
}
RESULT_FIELDS = {
    "theme_ref": "비교테마", "theme_edge20": "테마20일초과%p", "peer_rank": "테마내20일백분위",
    "hull_phase": "HULL상태", "hull_aligned": "일주봉동반상승",
    "stage": "추세단계", "playbook": "대표전략", "playbook_reason": "전략근거",
    "strategy_hits": "일치전략", "strength_budget": "강도평가가능배점",
    "timing_budget": "타이밍평가가능배점", "option_signal": "옵션확인",
    "earnings_signal": "실적확인",
}


def _slopes(close, period, count=1):
    from indicators import compute_hull_ma
    # Only the last count+1 HMA observations are needed.
    window = period + int(period ** .5) + count
    if len(close) < window:
        return [None] * count
    values = compute_hull_ma(close.iloc[-window:], period)[0].iloc[-count-1:].tolist()
    return [number(100 * (b / a - 1)) if a > 0 else None for a, b in zip(values, values[1:])]


def _base(frame):
    """Three consecutive ten-session ranges, decreasing volume, near resistance."""
    if len(frame) < 30 or not {"High", "Low", "Close", "Volume"} <= set(frame.columns):
        return False
    bars = frame.iloc[-30:][["High", "Low", "Close", "Volume"]]
    if bars.isna().any().any() or (bars <= 0).any().any() or (bars.High < bars.Low).any():
        return False
    parts = [bars.iloc[i:i+10] for i in (0, 10, 20)]
    widths = [p.High.max() / p.Low.min() - 1 for p in parts]
    volumes = [p.Volume.mean() for p in parts]
    ratio = bars.Close.iloc[-1] / bars.High.max()
    return bool(widths[0] > widths[1] > widths[2] > 0 and widths[2] <= .7 * widths[0]
                and volumes[0] > volumes[1] > volumes[2] and .95 <= ratio <= 1)


def close_features(frame):
    if len(frame) < 2 or "Close" not in frame:
        return {}
    close = frame["Close"]
    changes = _slopes(close, 21, 7)
    prev, now = changes[-2:]
    data = {f"hma{p}_delta_pct": _slopes(close, p)[0] for p in (16, 55, 89)}
    data.update(hma21_delta_pct=now, hma21_prev_pct=prev,
                hma21_recovery=bool(None not in changes and prev < 0 < now and max(changes[:-2]) > 0))
    if hasattr(close.index, "day_of_week"):
        weeks = close.resample("W-FRI").last()
        # A live partial week must not masquerade as a completed weekly close.
        data["weekly_hma21_pct"] = _slopes(weeks.loc[:close.index[-1]], 21)[0]

    def rising(key):
        a, b = (number(v) for v in frame[key].iloc[-2:]) if key in frame else (None, None)
        return a is not None and b is not None and a < b

    last = frame.iloc[-1]
    plus, minus = (number(last.get(k)) for k in ("Plus_DI", "Minus_DI"))
    if None not in (plus, minus):
        data["dmi_side"] = "상승" if plus > minus else "하락" if plus < minus else "중립"
    data.update(adx_rising=rising("ADX"), macd_rising=rising("MACD_Hist"), vcp_base=_base(frame))
    data["vcp_break"] = bool(_base(frame.iloc[:-1]) and close.iloc[-1] > frame.High.iloc[-31:-1].max())
    if len(frame) >= 21 and "Volume" in frame:
        vol = frame.Volume.iloc[-21:-1]
        data["dry_pullback"] = bool((vol > 0).all() and close.iloc[-2] < close.iloc[-6]
                                    and vol.iloc[-5:].mean() < .8 * vol.iloc[:-5].mean())
    if "RS_Ratio" in frame and len(frame) >= 61:
        rs = frame["RS_Ratio"].iloc[-61:]
        data["rs_high60"] = bool((rs > 0).all() and rs.iloc[-1] > max(1, rs.iloc[:-1].max()))
    if "Squeeze_On" in frame:
        days = 0
        for value in reversed(frame["Squeeze_On"].iloc[:-1].tolist()):
            if not is_truthy(value) or number(value) is None:
                break
            days += 1
        data["squeeze_days"] = days
        data["squeeze_release"] = bool(days >= 3 and number(last["Squeeze_On"]) == 0
            and (number(last.get("Squeeze_Momentum")) or 0) > 0 and rising("Squeeze_Momentum"))
    return data


def compare_themes(rows, groups=SECTOR_GROUPS):
    returns = {r["ticker"]: v for r in rows if (v := number(r.get("ret20_pct"))) is not None}
    if not returns:
        return
    baseline = median(returns.values())
    peers = defaultdict(list)
    for name, members in groups.items():
        if name.startswith(PORTFOLIOS):
            continue
        universe = {t.upper().replace(".", "-") for t in members}
        pool = universe & returns.keys()
        if len(pool) < max(5, .6 * len(universe)):
            continue
        values = sorted(returns[t] for t in pool)
        edge = median(values) - baseline
        for ticker in pool:
            v = returns[ticker]
            rank = (bisect_left(values, v) + bisect_right(values, v) - 1) * 50 / (len(values)-1)
            # Use the most specific covered group, independent of performance.
            peers[ticker].append((len(universe), name, edge, rank))
    for row in rows:
        if choices := peers.get(row["ticker"]):
            _, name, edge, rank = min(choices)
            row.update(theme_ref=name, theme_edge20=round(edge, 3), peer_rank=round(rank, 2))


def classify(r):
    def val(k):
        return number(r.get(k)) or 0

    short, medium = val("hma21_delta_pct"), val("hma55_delta_pct")
    prev = number(r.get("hma21_prev_pct"))
    turn = prev is not None and prev <= 0 < short
    recovery = medium > 0 and turn and is_truthy(r.get("hma21_recovery"))
    aligned = short > 0 and medium > 0 and val("weekly_hma21_pct") > 0
    adx = val("adx") >= 20 and is_truthy(r.get("adx_rising"))
    vol = val("rvol")
    rs = val("rs_ratio") > 1
    positive = val("chg") > 0
    pivot = is_truthy(r.get("pocket_pivot_recent")) and number(r.get("days_since_pocket_pivot")) == 0
    phases = [
        (short < 0 and medium < 0 and r.get("dmi_side") == "하락", "하락 전환"),
        (short < 0 and val("obv_slope") < 0, "추세 약화"),
        (recovery, "눌림목 재상승"), (turn, "상승 전환"),
        (short > 0 and medium > 0 and adx and vol >= 1.2 and prev is not None and short > prev, "상승 가속"),
        (short > 0 and medium > 0, "상승 지속"),
        (prev is not None and short > prev and val("squeeze_days") >= 3, "상승 준비"),
    ]
    phase = next((label for ok, label in phases if ok), "혼조" if prev is not None else "미평가")
    r.update(hull_phase=phase, hull_aligned=aligned)
    breakout = r["setup"] in ("20일 돌파", "52주 종가 신고가")
    leader = val("theme_edge20") > 0 and val("peer_rank") >= 80 and val("ret20_pct") > 0 and rs
    hits = []

    def match(condition, name, note, stage):
        if condition:
            hits.append((name, note, stage))

    multiple = f"거래량 {vol:.2f}배"
    match(r.get("earnings_signal") and positive and vol >= 1.5 and val("session_gap_pct") > 0
          and val("price") >= val("session_open") > 0, "실적 모멘텀", f"EPS 예상 상회·갭 유지 · {multiple}", "상승 돌파")
    match(r.get("option_signal") and breakout, "옵션 수급", f"신규 콜 매수 우세·저항 돌파 · {multiple}", "상승 돌파")
    match(positive and is_truthy(r.get("squeeze_release")) and vol >= 1.5,
          "변동성 폭발", f"압축 {int(val('squeeze_days'))}일 후 상방 해소 · {multiple}", "상승 돌파" if breakout else "상승 전환")
    match(breakout and is_truthy(r.get("new_52w_closing_high")),
          "신고가 돌파", f"52주 종가 신고가 · {multiple}", "상승 돌파")
    match(breakout and is_truthy(r.get("vcp_break")), "수축 후 돌파", f"3단계 수축 후 고점 돌파 · {multiple}", "상승 돌파")
    match(positive and recovery and rs, "HULL 재상승", "HMA55 상승 유지 · HMA21 조정 후 반등", "눌림목 회복")
    match(positive and is_truthy(r.get("ema21_bounce")) and is_truthy(r.get("dry_pullback"))
          and val("dist_sma200_pct") > val("dist_sma50_pct") > 0,
          "정배열 눌림목", "조정 거래량 감소 · EMA21 지지 반등", "눌림목 회복")
    match(positive and pivot and val("obv_slope") > 0 and val("cmf") > 0,
          "매집 징후", "포켓 피벗 · OBV 상승 · CMF 양수" + (" · HMA21 전환" if turn else ""), "매집 징후")
    match(positive and adx and r.get("dmi_side") == "상승" and is_truthy(r.get("macd_rising"))
          and short > 0 and medium > 0, "추세 재가속", "ADX 상승 · +DI 우위 · MACD 개선", "상승 지속")
    match(not breakout and rs and is_truthy(r.get("vcp_base")) and 0 < vol < 1,
          "돌파 준비", "3구간 변동폭·거래량 감소 · SPY 대비 강세", "돌파 대기")
    match(leader and positive and val("dist_sma50_pct") > 0 and val("hma60_slope_pct") > 0,
          "산업 주도주", f"{r.get('theme_ref')} 20일 백분위 {val('peer_rank'):.0f} · SPY 대비 강세", "상승 지속")
    name, reason, stage = hits[0] if hits else ("", "", phase)
    if breakout:
        stage = "상승 돌파"
    elif is_truthy(r.get("ema21_bounce")) and not hits:
        stage = "눌림목 회복"
    if phase in ("추세 약화", "하락 전환"):
        stage = phase
    elif stage == "미평가" and r.get("setup") == "고점 부근 추세 지속":
        stage = "상승 지속"
    if stage == "미평가" and r.get("setup") == "HULL·UTBot 중 매수 전환":
        stage = "상승 전환"
    if reason and is_truthy(r.get("rs_high60")):
        reason += " · RS 60일 신고가"
    r.update(playbook=name, playbook_reason=reason, stage=stage,
             strategy_hits=" · ".join(hit[0] for hit in hits))
