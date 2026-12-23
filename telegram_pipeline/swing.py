"""End-of-session technical ranking. Scores measure evidence, not win probabilities."""
from collections import defaultdict

from .decisions import common_entry_block, number, price_error
from .insights import PLAN_FIELDS, entry_plan
from .rankers import is_truthy, same_session_buy_turn
from .selectors import _is_chase_risk, select_five_day_top_rows
from .setups import BAR_FIELDS, RESULT_FIELDS, classify, compare_themes

VERSION = "swing-v3"
MIN_RR = 1.5
MAX_RISK_PCT = 8.0
MIN_DOLLARS = 20_000_000
SCORE_FIELDS = {
    **BAR_FIELDS, **RESULT_FIELDS,
    "score_version": "점수버전", "strength_score": "종목강도", "timing_score": "진입타이밍",
    "setup": "확인패턴", "swing_block": "보류사유", "risk_pct": "계획손실률(%)",
    "close_rr": "종가반영손익비", "extension_atr": "EMA8이격(ATR)", "rvol": "상대거래량",
    "prior_high20": "직전20일고가", "ema21_bounce": "EMA21반등", "prior_rvol": "직전20일대비거래량",
    "score_detail": "세부점수", "defensive": "하락확산",
}


def bar_features(frame):
    """Only completed candles before the signal bar define resistance and normal volume."""
    result = {"prior_high20": None, "prior_rvol": None, "ema21_bounce": False}
    if len(frame) < 21:
        return result
    prior = frame.iloc[-21:-1]
    last = frame.iloc[-1]
    if "High" in prior:
        highs = [number(v) for v in prior["High"]]
        if all(h is not None and h > 0 for h in highs):
            result["prior_high20"] = max(highs)
    if "Volume" in prior:
        vols = [number(v) for v in prior["Volume"]]
        vol = number(last.get("Volume"))
        if vol is not None and vol >= 0 and all(v is not None and v >= 0 for v in vols) and sum(vols):
            result["prior_rvol"] = vol / (sum(vols) / 20)
    low, close, ema, atr, op = (number(last.get(k)) for k in ("Low", "Close", "EMA21", "ATR", "Open"))
    prev_ema = number(prior.iloc[-1].get("EMA21"))
    if all(v is not None and v > 0 for v in (low, close, ema, atr, op, prev_ema)):
        result["ema21_bounce"] = bool(prev_ema < ema and abs(low-ema) <= 0.5*atr
                                      and close > max(ema, op) and low <= min(close, op))
    return result


def strength(row):
    """Each family has one budget, regardless of the number of scanner hits."""
    def value(k):
        return number(row.get(k)) or 0.0

    rs = min(100, max(0, value("rs_rank_vs_index"))) if value("rs_ratio") > 1 else 0
    medium = min(100, max(0, value("ret60_percentile"))) if value("ret60_pct") > 0 else 0
    ma50, ma200 = value("dist_sma50_pct"), value("dist_sma200_pct")
    rising = ma50 > 0 and value("hma60_slope_pct") > 0
    structure = (row.get("setup") in {"20일 돌파", "52주 종가 신고가", "EMA21 지지 반등"}
                 or is_truthy(row.get("vcp_base")) or is_truthy(row.get("squeeze_release")))
    tight = is_truthy(row.get("atr_contracting")) or is_truthy(row.get("three_weeks_tight"))
    parts = {
        "상대강도": round(.12*rs + .08*medium, 2),
        "추세": 5*sum((ma50 > 0, ma200 > ma50 > 0,
                         row.get("weekly_trend_context") in {"UPTREND", "STRONG_UPTREND"})),
        "추세강도": (5 if value("adx") >= 25 else 3 if value("adx") >= 20 else 0) if rising else 0,
        "수급": 10*(value("cmf") > .05) + 5*(value("obv_slope") > .1),
        "구조": 15 if structure else 10 if tight or is_truthy(row.get("uptrend_persistent")) else 0,
    }
    if row.get("theme_ref"):
        parts["테마"] = round(10 * value("peer_rank") / 100 + 5*(value("theme_edge20") > 0), 2)
    for key, label, weight in (("option_signal", "옵션", 5), ("earnings_signal", "실적", 10)):
        if isinstance(row.get(key), bool):
            parts[label] = weight * row[key]
    return parts


def trigger(row, day, volume):
    """Exclusive setups. Do not score a breakout again as a turn or continuation."""
    if (number(row.get("chg")) or 0) <= 0:
        return "", 0
    high = number(row.get("prior_high20"))
    if high and high > 0 and float(row["price"]) > high:
        return ("20일 돌파", 25) if volume >= 1.5 else ("돌파 거래량 부족", 0)
    if is_truthy(row.get("new_52w_closing_high")):
        return ("52주 종가 신고가", 25) if volume >= 1.5 else ("신고가 거래량 부족", 0)
    if is_truthy(row.get("ema21_bounce")):
        return "EMA21 지지 반등", 22
    if (is_truthy(row.get("squeeze_release")) and volume >= 1.5):
        return "상방 압축 해소", 22
    if is_truthy(row.get("hma21_recovery")) and (number(row.get("hma55_delta_pct")) or 0) > 0:
        return "HULL 재상승", 18
    if same_session_buy_turn(row, day):
        return "HULL·UTBot 중 매수 전환", 18
    distance = number(row.get("drawdown_from_20d_high_pct"))
    if (distance is not None and -2 <= distance <= 0 and is_truthy(row.get("uptrend_persistent"))
            and (number(row.get("dist_sma20_pct")) or 0) > 0 and volume >= 1.2):
        return "고점 부근 추세 지속", 15
    return "", 0


def score_row(row, day, defensive, five_day_top):
    row.update(score_version=VERSION, defensive=defensive)
    if not is_truthy(row.get("quality_checked")) or price_error(row, day):
        row.update(swing_block="데이터 제외", qbs_bucket="EXCLUDE")
        return
    price = float(row["price"])
    atr = (number(row.get("atr_pct")) or 0) * price / 100
    dist = number(row.get("dist_ema8_pct"))
    extension = (price - price/(1+dist/100))/atr if atr > 0 and dist is not None and dist > -100 else None
    # Old snapshots have only the original volume statistic. Never fill missing new bars from it.
    volume = number(row.get("prior_rvol", row.get("volume_ratio_20"))) or 0
    setup, points = trigger(row, day, volume)
    row.update(setup=setup, rvol=volume, extension_atr=extension)
    if row.get("jg_key") in {"BUY", "STRONG_BUY"}:
        row.update(entry_plan(row))
    rr, risk, width = 0, 0, 0
    if row.get("plan_entry"):
        basis = max(price, row["plan_entry"])
        loss = basis - row["plan_stop"]
        rr = (row["plan_target1"] - basis) / loss
        risk = loss / basis * 100
        width = loss / atr if atr else 0
        row.update(close_rr=rr, risk_pct=risk)
    classify(row)
    quality = strength(row)
    budget = 70 + 15*("테마" in quality) + 5*("옵션" in quality) + 10*("실적" in quality)
    timing = {
        "패턴": points,
        "거래량": 15 if volume >= 1.5 else 10 if volume >= 1.2 else 5 if volume >= 1 else 0,
        "이격": 0 if extension is None or not 0 <= extension <= 2 else 10 if extension <= 1 else 5,
        "손익비": 25 if rr >= 2 else 18 if rr >= MIN_RR else 8 if rr >= 1 else 0,
        "손절폭": 10 if 0.5 <= width <= 2.5 and risk <= MAX_RISK_PCT else 0,
    }
    short, medium = (number(row.get(k)) for k in ("hma21_delta_pct", "hma55_delta_pct"))
    if None not in (short, medium):
        # A turn already used as the entry trigger cannot earn a second turn bonus.
        if setup in ("HULL 재상승", "HULL·UTBot 중 매수 전환"):
            timing["HULL"] = 8 if medium > 0 and short > 0 else 0
        else:
            timing["HULL"] = 15 if short > 0 and medium > 0 else 7 if short > 0 else 0
    timing_budget = 100 if "HULL" in timing else 85
    row.update(strength_budget=budget, timing_budget=timing_budget)
    s = round(100 * sum(quality.values()) / budget, 2)
    t = round(100 * sum(timing.values()) / timing_budget, 2)
    row.update(strength_score=s, timing_score=t, qbs_score=round(0.4*s + 0.6*t, 2),
               score_detail=" · ".join(f"{k} {v}" for k, v in {**quality, **timing}.items()),
               qbs_tags=setup, qbs_membership_count=int(bool(points)))
    chase = _is_chase_risk(row, {"five_day_top"} if row["ticker"] in five_day_top else set())
    chase = chase or (extension is not None and extension > 2)
    if chase:
        row["stage"] = "추격 주의"
    threshold = 80 if defensive else 70
    checks = [
        (price < 5 or (number(row.get("dollar_volume_20")) or 0) < MIN_DOLLARS, "가격·거래대금 미달"),
        (is_truthy(row.get("hma_ema_short_entry")) or is_truthy(row.get("hma_ema_short_aligned")), "하락 정렬"),
        ((number(row.get("multi_sell")) or 0) >= 2, "복수 매도 신호"),
        (chase, "추격 주의"),
        (row["hull_phase"] in ("하락 전환", "추세 약화"), "HULL 약세 확인"),
        ("prior_high20" in row and not row["prior_high20"], "돌파 기준가 누락"),
        (extension is None or extension < 0, "ATR·EMA8 조건 미달"),
        ((number(row.get("dist_sma50_pct")) or 0) <= 0, "50일선 미회복"),
        ((number(row.get("rs_ratio")) or 0) <= 1, "SPY 상대강도 미달"),
        (s < threshold, f"종목 강도 {threshold}점 미달"),
        (not points, setup or "매수 패턴 대기"),
        (volume < 1, "평균 거래량 미달"),
        (row.get("plan_state") != "조건 확인", row.get("plan_state") or "전략 미확인"),
        (rr < MIN_RR, "종가 반영 손익비 1.5R 미달"),
        (risk > MAX_RISK_PCT, "계획 손실폭 8% 초과"),
        (price <= row.get("plan_stop", 0) or price < row.get("plan_entry", 0)-0.005, "진입가 미도달"),
        (t < threshold, f"타이밍 {threshold}점 미달"),
    ]
    blocked = common_entry_block(row, day) or next((msg for failed, msg in checks if failed), "")
    row["swing_block"] = blocked
    if not blocked:
        row["qbs_bucket"] = "BUY_NOW"
    elif chase and s >= 70:
        row.update(qbs_bucket="CHASE_WATCH", qbs_risk_flags="chase_risk")
    elif s >= 70 and not common_entry_block(row, day) and is_truthy(row.get("pullback_ready")):
        row["qbs_bucket"] = "PULLBACK_WAIT"
    else:
        row["qbs_bucket"] = "EXCLUDE"


def rank_close(rows, day, *, events=None):
    """Recompute from raw features, never carry a shard's plan or rank into the merge."""
    derived = (set(PLAN_FIELDS) | set(SCORE_FIELDS)) - {"prior_high20", "prior_rvol", "ema21_bounce"}
    derived -= set(BAR_FIELDS)
    derived.update(("candidate_group", "candidate_note"))
    clean = [{k: v for k, v in r.items() if k not in derived and not k.startswith("qbs_")} for r in rows]
    valid = [r for r in clean if is_truthy(r.get("quality_checked")) and not price_error(r, day)]
    compare_themes(valid)
    for r in valid:
        extra = (events or {}).get(r["ticker"], {})
        for key in ("option_signal", "earnings_signal"):
            if isinstance(extra.get(key), bool):
                r[key] = extra[key]
    above = [v > 0 for r in valid if (v := number(r.get("dist_sma20_pct"))) is not None]
    defensive = bool(len(valid) >= 100 and above and sum(above) <= .4*len(above)
                     and sum(float(r["chg"]) > 0 for r in valid) <= .4*len(valid))
    top = {r["ticker"] for r in select_five_day_top_rows(valid)}
    groups = defaultdict(list)
    for row in clean:
        score_row(row, day, defensive, top)
        if row["qbs_bucket"] != "EXCLUDE":
            groups[row["qbs_bucket"]].append(row)
    for group in groups.values():
        group.sort(key=lambda r: (-r["qbs_score"], -r["timing_score"], -r["strength_score"], r["ticker"]))
        for rank, row in enumerate(group, 1):
            row["qbs_rank"] = rank
    return clean
