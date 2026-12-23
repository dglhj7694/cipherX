"""Three mobile reports from the same checked close. Pure formatting, no live requests."""
from collections import Counter

from .daily_report import changes, market_lines
from .decisions import close_groups, number
from .rankers import is_truthy, same_day_hull_buy_turn, same_day_utbot_buy_turn, same_session_sell_turn
from .swing import MAX_RISK_PCT, MIN_DOLLARS, MIN_RR

MESSAGE_KEYS = ("01_market", "02_setups", "03_risk")
ACTIONS = {"BUY_CANDIDATE": "매수 검토", "WATCH": "관찰", "WAIT": "대기", "RISK": "위험"}
FOCUS = ("스토리지/메모리", "칩설계/가속기", "반도체장비/소재", "네트워킹/광통신",
         "전력/산업인프라", "원자력/SMR", "NVDA 생태계/AI인프라파트너", "우주/항공/UAM")


def _fmt(value, spec=".2f", suffix=""):
    n = number(value)
    return "—" if n is None else format(n, spec) + suffix


def _pct(value):
    return _fmt(value, "+.2f", "%")


def _brief(value, size=42):
    text = " ".join(str(value or "미확인").split())
    return text if len(text) <= size else text[:size-1] + "…"


def _page(title, blocks, footer):
    """Keep headers, complete records and the footer. Count emoji conservatively."""
    text = title
    omitted = False
    for block in filter(None, blocks):
        candidate = text + "\n\n" + block
        if len((candidate + "\n\n" + footer).encode("utf-16-le")) <= 7900:
            text = candidate
        else:
            omitted = True
    if omitted:
        footer += "\n분량을 넘긴 항목은 생략했어요. 전체 종목은 CSV에서 확인하세요."
    return text + "\n\n" + footer


def _returns(stats):
    return " / ".join(_pct(stats.get("median_" + period)) for period in ("1d", "5d", "20d"))


def _theme_detail(t):
    return (f"• {t['theme']} ({t['count']}/{t['total']})  {_returns(t)}\n"
            f"  상승 {_fmt(t['advancing_pct'], '.1f', '%')} · 5일 상대 {_fmt(t['spread5'], '+.2f', '%p')}"
            f" · {t['direction']}\n  {t['movers']}")


def _market(day, rows, valid, info, directory):
    b = info.get("breadth", {})
    up = sum(r["chg"] > 0 for r in valid)
    down = sum(r["chg"] < 0 for r in valid)
    themes = sorted(info.get("themes", []), key=lambda t: (-t["median_1d"], t["theme"]))
    positive = [t for t in themes if t["median_1d"] > 0]
    negative = [t for t in reversed(themes) if t["median_1d"] < 0]
    breadth = f"상승 {up:,} · 하락 {down:,} · 보합 {len(valid)-up-down:,}"
    summary = [f"시장 판정  {info.get('regime', '판단 보류')}  |  {breadth}"]
    if positive and negative:
        summary.append(f"당일 선두는 {positive[0]['theme']}({_pct(positive[0]['median_1d'])}), "
                       f"하락폭이 가장 큰 테마는 {negative[0]['theme']}({_pct(negative[0]['median_1d'])})입니다.")
    if b.get("advancing_pct") is not None and b.get("above20_pct") is not None:
        low = b["advancing_pct"] < 50
        trend = b["above20_pct"] < 50
        summary.append({
            (True, True): "상승 종목과 20일선 위 종목이 모두 절반 미만입니다. 반등이 다른 종목으로 확산되는지 확인하세요.",
            (False, False): "상승 종목과 20일선 위 종목이 모두 절반 이상입니다. 거래량이 동반된 돌파를 따로 확인하세요.",
            (True, False): "상승 종목은 절반 미만이지만 절반 이상이 20일선을 지켰습니다. 지지선 이탈 여부를 확인하세요.",
            (False, True): "절반 이상이 상승했지만 20일선 위 종목은 절반 미만입니다. 추세 회복 여부를 확인하세요.",
        }[low, trend])
    blocks = [
        "\n".join(summary),
        "📊 지수 추종 ETF와 시장 지표\n" + market_lines(directory, day, detailed=True),
        (f"🔎 시장 내부  |  분석 {len(valid):,}/{len(rows):,} · 제외 {len(rows)-len(valid):,}\n"
         f"상승 비율 {_fmt(b.get('advancing_pct'), '.1f', '%')} · 20일선 위 {_fmt(b.get('above20_pct'), '.1f', '%')}\n"
         f"52주 신고가 {b.get('highs', '—')}개 · 거래량 중앙값 {_fmt(b.get('median_volume'), '.2f', '배')}\n"
         f"수익률 중앙값 (1/5/20일)  {_returns(b)}\n"
         "이하 수익률은 1일 / 5일 / 20일 순서입니다. 5일 상대는 전체 분석 종목 중앙값과의 차이입니다."),
    ]
    for label, group in (("🟢 당일 상승 테마", positive), ("🔴 당일 하락 테마", negative)):
        blocks.append(label + " · 상위 3개\n" + ("\n".join(map(_theme_detail, group[:3])) or "해당 없음"))
    by_name = {t["theme"]: t for t in themes}
    focus = [by_name[name] for name in FOCUS if name in by_name]
    if focus:
        lines = []
        for t in focus:
            diffs = [number(t.get(k)) for k in ("median_1d", "median_5d", "median_20d")]
            base = [number(b.get(k)) for k in ("median_1d", "median_5d", "median_20d")]
            edge = " / ".join(_fmt(x-y, "+.1f") if x is not None and y is not None else "—"
                              for x, y in zip(diffs, base))
            lines.append(f"• {t['theme']}  {edge}  {t['direction']}\n"
                         f"  당일 {_pct(t['median_1d'])} · {t['movers']}")
        blocks.append("🧭 관심 테마 상대 수익률 (%p)\n전체 중앙값 대비 1일 / 5일 / 20일\n" + "\n".join(lines))
    for label, cond in (("5일 상승 후 오늘 하락", lambda t: t["median_5d"] > 0 > t["median_1d"]),
                        ("5일 하락 후 오늘 반등", lambda t: t["median_5d"] < 0 < t["median_1d"])):
        found = [t for t in sorted(themes, key=lambda t: -abs(t["median_1d"])) if cond(t)]
        if found:
            blocks.append(f"{label} · {len(found)}개\n" + ", ".join(t["theme"] for t in found[:4]))
    return _page(f"📈 1/3  미국장 마감 · 시장과 테마  |  {day}", blocks,
                 f"총 {len(themes)}개 테마 비교 · 괄호는 분석 수/구성 수입니다. 종목은 여러 테마에 포함될 수 있습니다.")


def _scores(r):
    return f"강도 {_fmt(r.get('strength_score'), '.2f')} · 타이밍 {_fmt(r.get('timing_score'), '.0f')}"


def _turns(r, day):
    names = [s for s, ok in (("HULL", same_day_hull_buy_turn(r, day)), ("UTBot", same_day_utbot_buy_turn(r, day)),
                              ("MACD", r.get("macd_cross") == "상향"), ("DMI", r.get("dmi_cross") == "상향")) if ok]
    return "·".join(names)


def _plan(r, day, approved):
    reason = _brief(r.get("decision_reason"))
    lines = [f"• {r['ticker']}  $" + _fmt(r.get("price")) + f" ({_pct(r['chg'])})  |  {_scores(r)}"]
    lines.append(f"  {_brief(r.get('setup') or '패턴 대기')} · 직전 20일 평균 대비 거래량 {_fmt(r.get('rvol'), '.2f', '배')}")
    lines.append(f"  5일 {_pct(r.get('chg_5d'))} · 20일선 대비 {_pct(r.get('dist_sma20_pct'))}"
                 f" · ADX {_fmt(r.get('adx'), '.1f')} · CMF {_fmt(r.get('cmf'), '+.2f')}")
    flags = _turns(r, day)
    if flags:
        lines.append(f"  당일 상승 전환  {flags}")
    if approved:
        lines.append(f"  {_brief(r.get('plan_strategy'))} · {_brief(r.get('plan_state'))}")
        entry, stop, target, target2 = [number(r.get(key)) for key in
                                        ("plan_entry", "plan_stop", "plan_target1", "plan_target2")]
        if entry and stop and target and 0 < stop < entry < target and r.get("plan_state") == "조건 확인":
            second = f" / {target2:.2f}" if target2 and target2 > target else ""
            lines.append(f"  조건가 {entry:.2f} · 무효화 {stop:.2f} · 목표 {target:.2f}{second}")
        else:
            lines.append("  유효한 진입 계획 확인 전까지 보류")
    else:
        lines.append(f"  보류 · {reason}  |  직전 20일 고가 {_fmt(r.get('prior_high20'))}")
        follow = {"평균 거래량 미달": "거래량이 직전 20일 평균 이상으로 회복되는지 확인",
                  "전략 충돌": "상반된 신호가 해소되고 진입 조건이 충족되는지 확인",
                  "매수 패턴 대기": "거래량을 동반한 돌파나 EMA21 지지 반등 확인",
                  "신고가 거래량 부족": "신고가와 직전 20일 평균의 1.5배 이상 거래량 확인",
                  "돌파 거래량 부족": "돌파 유지와 직전 20일 평균의 1.5배 이상 거래량 확인"}
        if reason in follow:
            lines.append("  다음 확인 · " + follow[reason])
    if number(r.get("close_rr")) is not None:
        lines.append(f"  종가 반영 손익비 {_fmt(r['close_rr'])}R · 계획 손실폭 {_fmt(r.get('risk_pct'), '.2f', '%')}")
    return "\n".join(lines)


def _names(rows, limit=5):
    return ", ".join(r["ticker"] for r in rows[:limit]) or "해당 없음"


def _setups(day, valid):
    limit = 80 if any(is_truthy(r.get("defensive")) for r in valid) else 70
    strong = [r for r in valid if (number(r.get("strength_score")) or 0) >= limit]
    both = [r for r in strong if (number(r.get("timing_score")) or 0) >= limit]
    both.sort(key=lambda r: (-(number(r.get("qbs_score")) or 0), r["ticker"]))
    buys = sorted((r for r in valid if r.get("decision") == "BUY_CANDIDATE"), key=lambda r: r["qbs_rank"])
    watch = [r for r in both if r.get("decision") == "WATCH"]
    other = [r for r in both if r.get("decision") in ("WAIT", "RISK")]
    blocked = Counter(r.get("decision_reason") or "기타" for r in both if r.get("decision") != "BUY_CANDIDATE")
    blocks = [
        (f"최종 매수 검토 {len(buys)}개  |  점수 통과 후 관찰 {len(watch)}개 · 위험/대기 {len(other)}개\n"
         f"분석 {len(valid):,}개 → 강도 {limit}점 이상 {len(strong):,}개 → 타이밍도 {limit}점 이상 {len(both):,}개\n"
         f"최종 조건에 손익비 {MIN_RR}R 이상, 계획 손실폭 {MAX_RISK_PCT:g}% 이하, 전략·위험 심사가 포함됩니다.\n"
         "점수는 100점 만점입니다. 가격은 달러 기준입니다."),
    ]
    if blocked:
        blocks.append("점수 통과 후 제외된 이유\n" + " · ".join(f"{k} {v}개" for k, v in blocked.most_common(5)))
    blocks.append("🟢 매수 검토 · 순위순 최대 5개" if buys else "모든 조건을 통과한 종목이 없습니다.")
    blocks.extend(_plan(r, day, True) for r in buys[:5])
    if len(buys) > 5:
        blocks.append(f"추가 후보 {len(buys)-5}개 · " + _names(buys[5:], 10))
    if other:
        blocks.append("⛔ 점수 통과 후 위험·대기 판정\n" + "\n".join(
            f"• {r['ticker']}  {_scores(r)} · {ACTIONS[r['decision']]} · {_brief(r.get('decision_reason'))}" for r in other[:5]))
    if watch:
        blocks.append("🟡 관찰 · 진입 보류 | 종합점수순 최대 5개\n" + _plan(watch[0], day, False))
        blocks.extend(_plan(r, day, False) for r in watch[1:5])
    monitor = sorted((r for r in strong if r.get("decision") == "WATCH" and not r.get("scan_taxonomy_risk_flags")
                      and (number(r.get("dollar_volume_20")) or 0) >= MIN_DOLLARS and r["price"] >= 5),
                     key=lambda r: (-r["strength_score"], r["ticker"]))
    if monitor:
        def tight(r):
            gap = number(r.get("drawdown_from_20d_high_pct"))
            return (is_truthy(r.get("atr_contracting")) and gap is not None and -2 <= gap <= 0
                    and 0 < (number(r.get("rvol")) or 0) < 1)

        patterns = [
            ("눌림목 대기", [r for r in monitor if r.get("qbs_bucket") == "PULLBACK_WAIT"]),
            ("고점 2% 이내 · ATR과 거래량 축소", [r for r in monitor if tight(r)]),
            ("EMA21 지지 반등", [r for r in monitor if is_truthy(r.get("ema21_bounce"))]),
            ("당일 Pocket Pivot", [r for r in monitor if is_truthy(r.get("pocket_pivot_recent"))
                                  and number(r.get("days_since_pocket_pivot")) == 0]),
            ("CMF > 0.05 · OBV 기울기 > 0.1", [r for r in monitor if (number(r.get("cmf")) or 0) > .05
                                              and (number(r.get("obv_slope")) or 0) > .1]),
            ("당일 상승 전환", [r for r in monitor if _turns(r, day)]),
        ]
        blocks.append("🔍 패턴별 관찰 · 강도순 최대 5개\n" + "\n".join(
            f"{label}  |  {_names(pool)}" for label, pool in patterns)
            + "\n수급 지표는 가격·거래량에 근거한 추정치입니다. 기관 매매 주체를 확인할 수 없습니다.")
        waiting = [r for r in monitor if (number(r.get("timing_score")) or 0) < limit]
        if waiting:
            blocks.append("강도 상위 · 타이밍 미달\n" + "\n".join(
                f"• {r['ticker']}  {_scores(r)} · {_brief(r.get('decision_reason'))}" for r in waiting[:5]))
    return _page(f"🎯 2/3  매수 후보와 관찰 종목  |  {day}", blocks,
                 "관찰 종목은 조건이 충족되지 않았습니다. 다음 시가에 갭이 생기면 손익비와 무효화 가격을 다시 확인하세요.")


def _leaders(name, count, top, valid, direction):
    if not count:
        return name + " · 해당 없음"
    lines = [f"{name} {count}개 · 등락률순"]
    for r in top:
        lines += [f"• {r['ticker']}  {_pct(r['chg'])} · 거래량 {_fmt(r.get('volume_ratio_20'), '.2f', '배')}"
                  f" · 5일 {_pct(r.get('chg_5d'))}",
                  f"  {ACTIONS[r['decision']]} · {_brief(r.get('decision_reason'))} · 20일선 대비 {_pct(r.get('dist_sma20_pct'))}"]
    if count > 5:
        sign = -1 if direction == "STRONG" else 1
        rest = sorted((r for r in valid if r.get("market_direction") == direction),
                      key=lambda r: (sign*r["chg"], r["ticker"]))[5:20]
        lines.append("그 외 · " + _names(rest, 15))
    return "\n".join(lines)


def _performance(performance, version):
    lines = ["📐 동일 모형 매수 후보의 가상 성과"]
    for h in ("1", "5", "20"):
        stats = performance.get("by_version", {}).get(h, {}).get(version, {})
        if stats.get("n"):
            lines.append(f"{h}일 · {stats['n']}건 · 평균 {stats['mean']:+.2f}% · 승률 {stats['win_pct']:.1f}%"
                         f" · SPY 대비 {stats['excess']:+.2f}%p")
        else:
            lines.append(f"{h}일 · 평가 가능한 표본 없음")
    lines.append("신호 다음 거래일 시가부터 보유한 경우입니다. 비용 전 기준이며 미완료·시세 누락 건은 제외합니다.")
    return "\n".join(lines)


def _risk(day, rows, valid, refs):
    _, leaders, laggards = close_groups(valid)
    counts = Counter(r["decision"] for r in valid)
    performance = refs.get("performance", {})
    version = refs.get("insights", {}).get("score_version")
    danger = sorted((r for r in valid if r["decision"] == "RISK" and r["chg"] < 0),
                    key=lambda r: (r["chg"], r["ticker"]))
    turns = sorted((r for r in valid if same_session_sell_turn(r, day)), key=lambda r: (r["chg"], r["ticker"]))
    delta = changes(day, rows, performance.get("days", {}), version=version)
    blocks = [
        " · ".join(f"{label} {counts[action]:,}" for action, label in ACTIONS.items()) +
        "\n강세·약세는 가격 흐름이고, 최종 판단은 종목별 둘째 줄에 표시됩니다.",
        _leaders("🚀 거래량 동반 강세", *leaders[1:], valid, "STRONG"),
        _leaders("📉 거래량 동반 약세", *laggards[1:], valid, "WEAK"),
        ("종가 $5 이상 · 일평균 거래대금 $2천만 이상 · 20일 평균 거래량의 1.5배 이상\n"
         "당일과 5일 등락 방향 일치 · 당일 변동폭 0.5 ATR 이상"),
        "🔄 전 거래일 대비 매수 후보\n" +
        (delta or "변동 내역이 없거나 비교 자료가 없습니다."),
        _performance(performance, version),
    ]
    if danger:
        blocks.append("🚨 위험 판정 중 하락폭 상위\n" + "\n".join(
            f"• {r['ticker']}  {_pct(r['chg'])} · {_brief(r.get('decision_reason'))}" for r in danger[:5]))
    chase = [r for r in valid if r.get("decision_reason") in ("추격 주의", "이격 과열", "급등·거래량 과열")
             and r["chg"] > 0]
    chase.sort(key=lambda r: (-r["chg"], r["ticker"]))
    if chase:
        blocks.append("⚠️ 상승 중 추격 위험 · 등락률순 최대 5개\n" + "\n".join(
            f"• {r['ticker']}  {_pct(r['chg'])} · {_brief(r['decision_reason'])}"
            f" · EMA8 이격 {_fmt(r.get('extension_atr'), '+.2f', ' ATR')}" for r in chase[:5]))
    lines = [f"당일 HULL·UTBot 매도 전환 {len(turns)}개 · 하락률순", _names(turns)]
    for key, name in (("macd_cross", "MACD"), ("dmi_cross", "DMI")):
        available = [r for r in valid if r.get(key)]
        if available:
            for cross in ("상향", "하향"):
                sign = -1 if cross == "상향" else 1
                matches = sorted((r for r in available if r[key] == cross),
                                 key=lambda r: (sign*r["chg"], r["ticker"]))
                lines.append(f"{name} {cross} {len(matches)}개 · {_names(matches)}")
    blocks.append("📍 당일 기술적 신호 · 전체 분석 종목 기준\n" + "\n".join(lines))
    excluded = Counter(r.get("scan_skip_reason") or "other" for r in rows if r.get("decision") == "NO_DATA")
    labels = {"invalid_price": "가격 오류", "missing_close": "종가 미확인", "missing_frame": "시세 없음",
              "insufficient_history": "이력 부족", "wrong_session": "거래일 불일치"}
    restored = sum(r.get("close_source") == "regular_market_close" for r in valid)
    if excluded:
        blocks.append(f"시세 검증 제외 {sum(excluded.values())}개\n" +
                      " · ".join(f"{labels.get(k, k)} {v}" for k, v in excluded.most_common(5)))
    if restored:
        blocks.append(f"정규장 마감 시세로 종가를 복원한 종목 {restored}개 · CSV 종가출처에서 확인")
    return _page(f"📊 3/3  강세·약세와 위험 점검  |  {day}", blocks,
                 "전체 종목별 판단과 세부 점수는 이어지는 통합 CSV에서 확인하세요.")


def daily_messages(day, rows, refs, directory=None):
    valid = [r for r in rows if is_truthy(r.get("quality_checked")) and r.get("decision") in ACTIONS
             and r.get("scan_status") != "skipped" and r.get("latest_bar_date") == str(day)]
    return [_market(day, rows, valid, refs.get("insights", {}), directory),
            _setups(day, valid), _risk(day, rows, valid, refs)]
