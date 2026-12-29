"""One public decision per symbol. Direction and model diagnostics are separate."""
from math import isfinite

from trend_signals import LABELS, SELL, event_on

from .rankers import is_truthy, same_session_sell_turn


def number(value):
    try:
        val = float(value)
        return val if isfinite(val) else None
    except (ValueError, TypeError):
        return None


def price_error(row, day):
    if str(row.get("latest_bar_date", "")) != day.isoformat():
        return "wrong_session"
    price = number(row.get("price"))
    prev = number(row.get("session_prev_close"))
    change = number(row.get("chg"))
    if not price or price <= 0 or not prev or prev <= 0:
        return "invalid_price"
    if change is None or abs((price / prev - 1) * 100 - change) > 0.02:
        return "invalid_change"
    return ""


def market_direction(row):
    """A liquid, volume-confirmed move. This is not an entry signal."""
    if row.get("scan_status") == "skipped":
        return "NO_DATA"
    chg = number(row.get("chg")) or 0
    five = number(row.get("chg_5d")) or 0
    liquid = (not is_truthy(row.get("thin_trade_risk"))
              and (number(row.get("price")) or 0) >= 5
              and (number(row.get("dollar_volume_20")) or 0) >= 20_000_000
              and (number(row.get("volume_ratio_20")) or 0) >= 1.5)
    atr = number(row.get("atr_pct"))
    prev = number(row.get("session_prev_close"))
    price = number(row.get("price"))
    meaningful = not row.get("score_version") or (
        atr and atr > 0 and prev and price and abs(price - prev) >= 0.5 * atr * price / 100
    )
    if liquid and meaningful and chg * five > 0:
        return "STRONG" if chg > 0 else "WEAK"
    return "UP" if chg > 0 else "DOWN" if chg < 0 else "FLAT"


def common_entry_block(row, day):
    if row.get("scan_status") == "skipped" or not is_truthy(row.get("quality_checked", True)):
        return "데이터 제외"
    event = event_on(row, day)
    if event in (*SELL, "DOWN_WATCH", "UP_FAIL"):
        return LABELS[event]
    if market_direction(row) == "WEAK":
        return "거래량 동반 약세"
    if same_session_sell_turn(row, day):
        return "당일 매도 전환"
    warnings = str(row.get("scan_taxonomy_risk_flags") or "").split("+")
    for signal, label in (("gap_failure", "갭 상승 실패"), ("thin_trade", "유동성 부족"),
                          ("multi_sell", "복수 매도 신호"), ("overheat_extension", "이격 과열"),
                          ("volume_climax", "급등·거래량 과열"), ("recent_sell_pressure", "최근 매도 신호"),
                          ("bearish_signal", "약세 신호"), ("high_conflict", "전략 충돌")):
        if signal in warnings:
            return label
    if row.get("scan_taxonomy_primary") == "avoid":
        return "위험 분류"
    if is_truthy(row.get("thin_trade_risk")) or is_truthy(row.get("bearish_gap_failure")):
        return "유동성 또는 갭 하락 위험"
    if (row.get("strategy_conflict_level") == "HIGH"
            or row.get("scan_taxonomy_risk_flags") or row.get("qbs_risk_flags")):
        return "전략 충돌 또는 위험 신호"
    if row.get("jg_key") not in {"BUY", "STRONG_BUY"}:
        return "기본 매수 조건 미충족"
    return ""


def entry_block(row, day):
    risk = common_entry_block(row, day)
    if risk:
        return risk
    if row.get("score_version"):
        return row.get("swing_block", "진입 심사 미완료")
    if not is_truthy(row.get("final_entry_eligible")):
        return "추세·진입·수급 심사 미통과"
    if (number(row.get("volume_ratio_20")) or 0) < 1:
        return "평균 거래량 미달"
    return ""


def annotate_decisions(rows, day, mode="post_close"):
    result = []
    for source in rows:
        row = dict(source)
        direction = market_direction(row)
        if mode != "post_close":
            direction = {"STRONG": "UP", "WEAK": "DOWN"}.get(direction, direction)
        block = entry_block(row, day)
        if direction == "NO_DATA":
            action, why = "NO_DATA", row.get("scan_skip_reason", "데이터 제외")
        elif event_on(row, day) in SELL:
            action, why = "RISK", LABELS[row["trend_event"]]
        elif direction == "WEAK" or row.get("jg_key") in {"SELL", "STRONG_SELL", "WATCH_SELL"}:
            action, why = "RISK", "거래량 동반 약세" if direction == "WEAK" else "매도 신호"
        elif (row.get("scan_taxonomy_primary") == "avoid" or same_session_sell_turn(row, day)
              or is_truthy(row.get("thin_trade_risk")) or is_truthy(row.get("bearish_gap_failure"))):
            action, why = "RISK", block
        elif mode != "post_close":
            action, why = "WATCH", "장중 미확정"
        elif not block and row.get("qbs_bucket") == "BUY_NOW":
            action, why = "BUY_CANDIDATE", row.get("setup") or "엔진·진입 심사·QBS 일치"
        elif row.get("qbs_bucket") == "CHASE_WATCH":
            action, why = "WAIT", "추격 주의"
        elif direction == "STRONG" or row.get("jg_key") in {"BUY", "STRONG_BUY", "WATCH_BUY"}:
            action, why = "WATCH", block or "QBS 확인 대기"
        else:
            action, why = "WAIT", block or "조건 미충족"
        row.update(market_direction=direction, decision=action, decision_reason=why)
        result.append(row)
    return result


def close_groups(rows, limit=5):
    """Rank once per group with deterministic ties for Telegram and the home page."""
    for name, field, match, order in (
        ("매수 검토", "decision", "BUY_CANDIDATE", lambda r: int(r["qbs_rank"])),
        ("거래량 동반 강세", "market_direction", "STRONG", lambda r: -float(r["chg"])),
        ("거래량 동반 약세", "market_direction", "WEAK", lambda r: float(r["chg"])),
    ):
        pool = [r for r in rows if r.get(field) == match and r.get("scan_status") != "skipped"]
        pool.sort(key=lambda r: (order(r), r["ticker"]))
        yield name, len(pool), pool if limit is None else pool[:limit]


def snapshot_cards(rows):
    cards = []
    for name, count, top in close_groups(rows):
        items = [dict(ticker=r["ticker"], change=number(r.get("chg")),
                      volume=number(r.get("rvol") if r["decision"] == "BUY_CANDIDATE" and "rvol" in r
                                    else r.get("volume_ratio_20")), reason=r.get("decision_reason"),
                      decision=r["decision"]) for r in top]
        cards.append(dict(title=name, count=count, items=items))
    return cards


def short_report(rows, day, title, *, mode="post_close", total=None):
    valid = [r for r in rows if r.get("scan_status") != "skipped"]
    size = len(rows) if total is None else total
    up = sum((number(r.get("chg")) or 0) > 0 for r in valid)
    down = sum((number(r.get("chg")) or 0) < 0 for r in valid)
    lines = [f"[{title}] {day} 미국 동부", f"대상 {size:,} · 분석 {len(valid):,} · 제외 {size-len(valid):,}",
             f"상승 {up:,} · 하락 {down:,} · 보합 {len(valid)-up-down:,}"]
    if mode == "pre_market":
        lines[1] = f"대상 {size:,} · 조건 통과 {len(valid):,} · 미통과/미수집 {size-len(valid):,}"
        lines[2] = "조건 통과 종목 중 " + lines[2]
    if not valid:
        return "\n".join(lines + ["분석 가능한 종목이 없어 판단을 보류합니다."])

    def add(name, count, top, close=False):
        lines.extend(["", f"{name}  {count:,}개 중 최대 5개" if count else f"{name}  해당 없음"])
        for r in top:
            volume = number(r.get("volume_ratio_20"))
            vol = f"{volume:.2f}배" if volume is not None else "미확인"
            if mode == "pre_market":
                vol = f"장전 거래대금 ${(number(r.get('effective_dollar_volume')) or 0):,.0f}"
                stamp = str(r.get("pm_asof_et") or "")[11:16]
                vol = f"{stamp} ET · 추정 {vol}"
            reason = r.get("decision_reason")
            if close and r.get("score_version"):
                reason = (f"{r['setup']} · 강도 {r['strength_score']:.1f} · 타이밍 {r['timing_score']} · "
                          f"종가 반영 {r['close_rr']:.2f}R")
                vol = f"상대거래량 {r['rvol']:.2f}배"
            elif close:
                labels = {"final": "진입 심사", "buy": "매수 전환", "trend": "추세 지속",
                          "pocket": "포켓 피벗", "52W": "52주 고점", "pullback": "눌림목",
                          "gap": "갭", "5D": "5일 강세"}
                tags = str(r.get("qbs_tags") or "").split("+")
                reason = "·".join(labels.get(tag, tag) for tag in tags if tag) or reason
            elif mode == "post_close" and number(r.get("chg_5d")) is not None:
                reason = f"5일 {float(r['chg_5d']):+.2f}% · {reason or '관찰'}"
            lines.append(f"• {r['ticker']} {float(r['chg']):+.2f}% · {vol} · {reason or '관찰'}")
    if mode == "post_close":
        for index, (name, count, top) in enumerate(close_groups(valid)):
            add(name, count, top, close=index == 0)
            if index == 0:
                if valid[0].get("score_version"):
                    floor = 80 if valid[0]["defensive"] else 70
                    lines.append(f"강도·타이밍 각 {floor}점 이상 · 손익비 ≥1.5R · 계획 손실폭 ≤8%")
                else:
                    lines.append("기본 매수·진입 심사·QBS 통과, 지정 경고 없음. 주문 전 손절·목표 확인")
        lines.append("종가 $5 이상 · 일평균 $2천만 이상 · 거래량 1.5배 이상 · 1일/5일 방향 일치" + (" · 하루 변동 ≥0.5 ATR" if valid[0].get("score_version") else ""))
    else:
        lines.append("미확정 시세입니다. 매수 판단은 보류합니다.")
        for name, sign in (("상승 관찰", 1), ("하락 관찰", -1)):
            pool = [r for r in valid if sign * r["chg"] > 0]
            pool.sort(key=lambda r: (-sign * r["chg"], r["ticker"]))
            add(name, len(pool), pool[:5])
    lines.append("전체 종목과 판단 근거는 CSV 참고")
    return "\n".join(lines)
