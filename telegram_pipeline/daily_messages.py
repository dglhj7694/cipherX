"""Three mobile reports from the same checked close. Pure formatting, no live requests."""
from collections import Counter

from trend_signals import LABELS, SELL, event_on

from .daily_report import changes, market_lines
from .decisions import close_groups, number
from .rankers import is_truthy, same_day_hull_buy_turn, same_day_utbot_buy_turn, same_session_sell_turn
from .swing import MIN_DOLLARS
from .outcomes import HORIZONS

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
    """Keep all records. The sender paginates oversized Telegram reports."""
    return "\n\n".join([title, *filter(None, blocks), footer])


def _returns(stats):
    return " / ".join(_pct(stats.get("median_" + period)) for period in ("1d", "5d", "20d"))


def _theme_detail(t, movers):
    return (f"• {t['theme']} ({t['count']}/{t['total']})  {_returns(t)}\n"
            f"  상승 {_fmt(t['advancing_pct'], '.1f', '%')} · 5일 상대 {_fmt(t['spread5'], '+.2f', '%p')}"
            f" · {t['direction']}\n  {movers}")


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
    def theme_movers(theme):
        members = [r for r in valid if theme["theme"] in str(r.get("themes") or "").split(" · ")]
        sign = -1 if theme["median_1d"] >= 0 else 1
        members.sort(key=lambda r: (sign * r["chg"], r["ticker"]))
        return ", ".join(f"{r['ticker']} {r['chg']:+.1f}%" for r in members) or "구성 종목 미확인"

    neutral = [t for t in themes if t["median_1d"] == 0]
    for label, group in (("🟢 당일 상승 테마", positive), ("🔴 당일 하락 테마", negative),
                         ("⚪ 당일 보합 테마", neutral)):
        blocks.append(f"{label} · {len(group)}개\n" +
                      ("\n".join(_theme_detail(t, theme_movers(t)) for t in group) or "해당 없음"))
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
                         f"  당일 {_pct(t['median_1d'])}")
        blocks.append("🧭 관심 테마 상대 수익률 (%p)\n전체 중앙값 대비 1일 / 5일 / 20일\n" + "\n".join(lines))
    for label, cond in (("5일 상승 후 오늘 하락", lambda t: t["median_5d"] > 0 > t["median_1d"]),
                        ("5일 하락 후 오늘 반등", lambda t: t["median_5d"] < 0 < t["median_1d"])):
        found = [t for t in sorted(themes, key=lambda t: -abs(t["median_1d"])) if cond(t)]
        if found:
            blocks.append(f"{label} · {len(found)}개\n" + ", ".join(t["theme"] for t in found))
    return _page(f"📈 1/3  미국장 마감 · 시장과 테마  |  {day}", blocks,
                 f"총 {len(themes)}개 테마 비교 · 괄호는 분석 수/구성 수입니다. 종목은 여러 테마에 포함될 수 있습니다.")


def _names(rows):
    return ", ".join(r["ticker"] for r in rows) or "해당 없음"


def _turns(r, day):
    names = [s for s, ok in (("HULL", same_day_hull_buy_turn(r, day)), ("UTBot", same_day_utbot_buy_turn(r, day)),
                              ("MACD", r.get("macd_cross") == "상향"), ("DMI", r.get("dmi_cross") == "상향")) if ok]
    return "·".join(names)


def _pattern(r, day, approved):
    """One primary pattern per ticker. A confirmed candidate follows the scoring engine's setup."""
    if r.get("playbook") and r.get("playbook_reason"):
        return r["playbook"], _brief(r["playbook_reason"], 55)
    setup = r.get("setup")
    vol = _fmt(r.get("rvol"), ".2f", "배")
    turns = _turns(r, day)
    gap = number(r.get("drawdown_from_20d_high_pct"))
    if setup in ("20일 돌파", "돌파 거래량 부족"):
        return "20일 고점 돌파", f"직전 고가 {_fmt(r.get('prior_high20'))} 돌파" if number(r.get("prior_high20")) else "20일 고점 돌파"
    if setup in ("52주 종가 신고가", "신고가 거래량 부족"):
        return "52주 신고가", f"종가 신고가 · 거래량 {vol}" if approved else "52주 종가 경신"
    if setup == "EMA21 지지 반등":
        return "21일선 지지 반등", f"EMA21 지지 후 {_pct(r.get('chg'))}"
    if setup == "HULL·UTBot 중 매수 전환":
        return "추세 전환", (turns or "HULL 또는 UTBot") + " 상승 전환"
    if setup == "고점 부근 추세 지속":
        return "고점 부근 추세 지속", f"20일 고점 대비 {_pct(gap)}"
    if approved:
        return "기타 매수 패턴", _brief(setup or r.get("plan_strategy") or "진입 심사 통과", 21)
    if is_truthy(r.get("pocket_pivot_recent")) and number(r.get("days_since_pocket_pivot")) == 0:
        return "포켓 피벗", f"최근 하락일 거래량 상회 · {_pct(r.get('chg'))}"
    if is_truthy(r.get("ema21_bounce")):
        return "21일선 지지 반등", f"EMA21 지지 후 {_pct(r.get('chg'))}"
    if (is_truthy(r.get("atr_contracting")) and gap is not None and -2 <= gap <= 0
            and 0 < (number(r.get("rvol")) or 0) < 1):
        return "돌파 대기", f"고점 대비 {_pct(gap)} · 변동폭·거래량 축소"
    if r.get("qbs_bucket") == "PULLBACK_WAIT":
        return "눌림목", f"20일 고점 대비 {_pct(gap)}" if gap is not None else "상승 추세 중 조정"
    if turns:
        return "추세 전환", turns + " 상승 전환"
    if (number(r.get("cmf")) or 0) > .05 and (number(r.get("obv_slope")) or 0) > .1:
        return "수급 개선 신호", f"CMF {_fmt(r['cmf'], '+.2f')} · OBV 상승"
    return "추가 신호 대기", f"강도 {_fmt(r.get('strength_score'), '.0f')}점"


def candidate_fields(r, day):
    """Shared Telegram and CSV labels. Never promote a WATCH or RISK decision."""
    if (not is_truthy(r.get("quality_checked")) or r.get("scan_status") == "skipped"
            or r.get("latest_bar_date") != str(day)):
        return {}
    action = r.get("decision")
    approved = action == "BUY_CANDIDATE"
    limit = 80 if is_truthy(r.get("defensive")) else 70
    reason = _brief(r.get("decision_reason"), 21)
    if not approved:
        if (number(r.get("strength_score")) or 0) < limit:
            return {}
        if (action != "WATCH" or r.get("scan_taxonomy_risk_flags")
                or (number(r.get("dollar_volume_20")) or 0) < MIN_DOLLARS
                or (number(r.get("price")) or 0) < 5):
            if action not in ACTIONS or (number(r.get("timing_score")) or 0) < limit:
                return {}
            return {"candidate_group": "심사 제외", "candidate_note": f"{ACTIONS[action]} · {reason}"}
    pattern, signal = _pattern(r, day, approved)
    if r.get("score_version") == "swing-v3":
        signal = f"{_fmt(r.get('qbs_score'), '.1f')}점 · {signal}"
    if approved:
        rr = number(r.get("close_rr"))
        note = signal + (f" · 손익비 {rr:.2f}R" if rr else "")
        group = "매수 검토"
    else:
        if reason == "평균 거래량 미달" and number(r.get("rvol")) is not None:
            reason = f"거래량 {_fmt(r['rvol'])}배로 부족"
        if reason in ("신고가 거래량 부족", "돌파 거래량 부족"):
            reason = f"거래량 {_fmt(r.get('rvol'))}배로 1.5배 미달"
        note = f"{signal} · {reason}"
        group = "관찰"
    event = event_on(r, day)
    if event in LABELS:
        note += f" · {LABELS[event]}"
    if r.get("cluster_first") is True:
        note += f" · 5일 {r['cluster_5d']}종 첫 도달 ({r['cluster_sequence']})"
        if r.get("cluster_conflict"):
            note += f" · 매도 신호 {r['cluster_conflict']}"
        n = r.get("cluster_n3", 0)
        if n:
            note += f" · 과거 3일 {n}건 평균 {r['cluster_avg3']:+.2f}% (왕복 0.1% 반영)"
    return {"candidate_group": f"{group} · {pattern}", "candidate_note": note}


def _setups(day, valid):
    limit = 80 if any(is_truthy(r.get("defensive")) for r in valid) else 70
    strong = [r for r in valid if (number(r.get("strength_score")) or 0) >= limit]
    both = sum((number(r.get("timing_score")) or 0) >= limit for r in strong)
    buys = sum(r.get("decision") == "BUY_CANDIDATE" for r in valid)
    groups = {}
    ordered = sorted(valid, key=lambda r: (
        0 if r["decision"] == "BUY_CANDIDATE" else 1,
        r["qbs_rank"] if r["decision"] == "BUY_CANDIDATE" else -(number(r.get("qbs_score")) or 0),
        r["ticker"]))
    for r in ordered:
        fields = candidate_fields(r, day)
        if fields:
            groups.setdefault(fields["candidate_group"], []).append(f"• {r['ticker']} — {fields['candidate_note']}")

    blocks = [f"분석 {len(valid):,}개 → 강도 {limit}점 이상 {len(strong):,}개 → 타이밍도 {limit}점 이상 {both}개",
              f"🟢 최종 매수 검토 {buys}개" + ("" if buys else " · 조건 충족 종목 없음")]
    if any(r.get("score_version") == "swing-v3" for r in valid):
        blocks.append("종합점수는 강도 40%와 타이밍 60%를 합한 값입니다. 각 항목을 따로 심사합니다.")
    for prefix, heading in (("매수 검토", ""), ("관찰", "🟡 관찰 · 매수 조건 미충족"),
                            ("심사 제외", "⛔ 점수는 통과했지만 심사에서 제외")):
        first = True
        for key, lines in groups.items():
            section, _, pattern = key.partition(" · ")
            if section != prefix:
                continue
            title = (heading + "\n" if heading and first else "")
            if pattern:
                title += f"▸ {pattern} ({len(lines)}개)\n"
            elif title:
                title = title.rstrip() + f" ({len(lines)}개)\n"
            blocks.append(title + "\n".join(lines))
            first = False
    return _page(f"🎯 2/3  유형별 매수 후보  |  {day}", blocks,
                 "종목당 대표 유형 1개 · 조건에 해당하는 종목 전체 표시\n거래량은 직전 20거래일 평균 대비 배수입니다.\n진입·무효화·목표 가격 및 상세 점수는 CSV에서 확인하세요.")


def _leaders(name, count, ranked):
    if not count:
        return name + " · 해당 없음"
    lines = [f"{name} {count}개 · 등락률순"]
    for r in ranked:
        lines += [f"• {r['ticker']}  {_pct(r['chg'])} · 거래량 {_fmt(r.get('volume_ratio_20'), '.2f', '배')}"
                  f" · 5일 {_pct(r.get('chg_5d'))}",
                  f"  {ACTIONS[r['decision']]} · {_brief(r.get('decision_reason'))} · 20일선 대비 {_pct(r.get('dist_sma20_pct'))}"]
    return "\n".join(lines)


def _performance(performance, version):
    lines = ["📐 동일 모형 매수 후보의 가상 성과"]
    for h in map(str, HORIZONS):
        stats = performance.get("by_version", {}).get(h, {}).get(version, {})
        if stats.get("n"):
            lines.append(f"{h}일 · {stats['n']}건 · 평균 {stats['mean']:+.2f}% · 승률 {stats['win_pct']:.1f}%"
                         f" · SPY 대비 {stats['excess']:+.2f}%p")
        else:
            lines.append(f"{h}일 · 평가 가능한 표본 없음")
    lines.append("신호 다음 거래일 시가부터 보유한 경우입니다. 비용 전 기준이며 미완료·시세 누락 건은 제외합니다.")
    return "\n".join(lines)


def _risk(day, rows, valid, refs):
    _, leaders, laggards = close_groups(valid, limit=None)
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
        _leaders("🚀 거래량 동반 강세", *leaders[1:]),
        _leaders("📉 거래량 동반 약세", *laggards[1:]),
        ("종가 $5 이상 · 일평균 거래대금 $2천만 이상 · 20일 평균 거래량의 1.5배 이상\n"
         "당일과 5일 등락 방향 일치 · 당일 변동폭 0.5 ATR 이상"),
        "🔄 전 거래일 대비 매수 후보\n" +
        (delta or "변동 내역이 없거나 비교 자료가 없습니다."),
        _performance(performance, version),
    ]
    exits = [r for r in valid if event_on(r, day) in SELL]
    if exits:
        blocks.append("보유 종목 매도 점검 · 종가 기준, 공매도 신호 아님\n" + "\n".join(
            f"• {r['ticker']}  {LABELS[r['trend_event']]} · {_brief(r.get('trend_reason'), 60)}"
            for r in sorted(exits, key=lambda r: r["ticker"])))
    if danger:
        blocks.append("🚨 위험 판정 중 하락 종목 · 하락률순\n" + "\n".join(
            f"• {r['ticker']}  {_pct(r['chg'])} · {_brief(r.get('decision_reason'))}" for r in danger))
    chase = [r for r in valid if r.get("decision_reason") in ("추격 주의", "이격 과열", "급등·거래량 과열")
             and r["chg"] > 0]
    chase.sort(key=lambda r: (-r["chg"], r["ticker"]))
    if chase:
        blocks.append("⚠️ 상승 중 추격 위험 · 등락률순\n" + "\n".join(
            f"• {r['ticker']}  {_pct(r['chg'])} · {_brief(r['decision_reason'])}"
            f" · EMA8 이격 {_fmt(r.get('extension_atr'), '+.2f', ' ATR')}" for r in chase))
    fading = [r for r in valid if r.get("hull_phase") in ("추세 약화", "하락 전환")]
    if fading:
        fading.sort(key=lambda r: (r["chg"], r["ticker"]))
        blocks.append(f"📉 HULL 추세 약화·하락 {len(fading)}개 · 하락률순\n" + "\n".join(
            f"• {r['ticker']}  {_pct(r['chg'])} · " + ("HMA21·55 하락, -DI 우위"
                if r["hull_phase"] == "하락 전환" else "HMA21 하락, OBV 약화") for r in fading))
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
                      " · ".join(f"{labels.get(k, k)} {v}" for k, v in excluded.most_common()))
    if restored:
        blocks.append(f"정규장 마감 시세로 종가를 복원한 종목 {restored}개 · CSV 종가출처에서 확인")
    return _page(f"📊 3/3  강세·약세와 위험 점검  |  {day}", blocks,
                 "전체 종목별 판단과 세부 점수는 이어지는 통합 CSV에서 확인하세요.")


def daily_messages(day, rows, refs, directory=None):
    valid = [r for r in rows if is_truthy(r.get("quality_checked")) and r.get("decision") in ACTIONS
             and r.get("scan_status") != "skipped" and r.get("latest_bar_date") == str(day)]
    return [_market(day, rows, valid, refs.get("insights", {}), directory),
            _setups(day, valid), _risk(day, rows, valid, refs)]
