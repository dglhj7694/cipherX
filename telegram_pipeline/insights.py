"""End-of-day market breadth, thematic participation and conditional entry plans."""
from statistics import median

from sectors import SECTOR_GROUPS
from services.beginner_trade_guide import build_beginner_trade_guide
from .decisions import number, price_error
from .rankers import is_truthy

# Exclude portfolios and curated watchlists from cross-theme comparisons.
PORTFOLIOS = ("TOP ", "2026 ", "주도섹터 ", "전시바벨 ", "모건스탠리 ")
PLAN_FIELDS = {
    "plan_state": "전략계획상태", "plan_strategy": "기준전략", "plan_entry": "조건부진입",
    "plan_stop": "무효화가격", "plan_target1": "목표1", "plan_target2": "목표2",
    "plan_rr": "1차손익비R", "plan_note": "확인사항", "themes": "관련테마",
}


def entry_plan(row):
    guide = build_beginner_trade_guide({
        **row, "judgment": row["jg_key"], "strategy_visible_results": row.get("strategies") or [],
        "summary_date": row.get("latest_bar_date"),
    })
    entry, stop, target, target2 = (number(guide.get(k)) for k in
                                    ("entry_price", "stop_loss", "target_1", "target_2"))
    valid = (guide["direction"] == "LONG" and entry and stop and target and 0 < stop < entry < target)
    if not valid:
        return {"plan_state": "계획 보류", "plan_note": "유효한 매수 전략과 가격 조건 확인 필요"}
    rr = (target - entry) / (entry - stop)
    state = "조건 확인" if guide["sizing_available"] else "진입 대기"
    if rr < 1:
        state = "손익비 부족"
    return {
        "plan_state": state, "plan_strategy": guide["strategy_label"],
        "plan_entry": entry, "plan_stop": stop, "plan_target1": target,
        "plan_target2": target2 if target2 and target2 > target else None,
        "plan_rr": round(rr, 2),
        "plan_note": guide["sizing_block_reason"] or guide["entry_reference"],
    }


def _median(rows, field):
    values = [v for row in rows if (v := number(row.get(field))) is not None]
    return round(median(values), 2) if values else None


def _participation(rows):
    above = [num > 0 for r in rows if (num := number(r.get("dist_sma20_pct"))) is not None]
    return {
        "count": len(rows),
        "advancing_pct": round(sum(float(r["chg"]) > 0 for r in rows) * 100 / len(rows), 1),
        "above20_pct": round(sum(above) * 100 / len(above), 1) if above else None,
        "median_1d": _median(rows, "chg"), "median_5d": _median(rows, "chg_5d"),
        "median_20d": _median(rows, "ret20_pct"),
        "median_volume": _median(rows, "volume_ratio_20"),
        "highs": sum(is_truthy(r.get("new_52w_high")) for r in rows),
    }


def profile_health(artifacts, day, prior):
    health = []
    for source in artifacts:
        profile = source["primary_profile"]
        rows = source["rows"]
        count = len({r["ticker"] for r in rows})
        valid = len({r["ticker"] for r in rows if r.get("scan_status") != "skipped" and not price_error(r, day)})
        baseline = prior.get(profile)
        if not count or valid < count * 0.8 or (baseline and count < baseline * 0.8):
            raise RuntimeError(f"Insufficient {profile} coverage: {valid}/{count}, prior={baseline}")
        health.append(dict(profile=profile, count=count, valid=valid, previous=baseline))
    return health


def enrich_close(rows, groups=None):
    valid = {r["ticker"]: r for r in rows if r.get("quality_checked") and number(r.get("chg")) is not None}
    if not valid:
        return {}
    breadth = _participation(list(valid.values()))
    a, b = breadth["advancing_pct"], breadth["above20_pct"]
    regime = "판단 보류"
    if len(valid) >= 100 and b is not None:
        regime = "상승 확산" if min(a, b) >= 60 else "하락 확산" if max(a, b) <= 40 else "혼조"
    themes, memberships = [], {}
    for name, symbols in (SECTOR_GROUPS if groups is None else groups).items():
        if name.startswith(PORTFOLIOS):
            continue
        universe = {t.upper().replace(".", "-") for t in symbols}
        members = sorted(universe & valid.keys())
        for ticker in members:
            memberships.setdefault(ticker, []).append(name)
        if len(members) < max(5, len(universe) * 0.6):
            continue
        stats = _participation([valid[t] for t in members])
        if stats["median_5d"] is None or breadth["median_5d"] is None:
            continue
        edge = round(stats["median_5d"] - breadth["median_5d"], 2)
        direction = "혼조"
        if edge > 0 and stats["median_5d"] > 0 and stats["advancing_pct"] >= 60:
            direction = "강세"
        elif edge < 0 and stats["median_5d"] < 0 and stats["advancing_pct"] <= 40:
            direction = "약세"
        elif edge > 0 and stats["median_5d"] > 0 and stats["median_1d"] < 0:
            direction = "강세 후 조정"
        elif edge < 0 and stats["median_5d"] < 0 and stats["median_1d"] > 0:
            direction = "약세 후 반등"
        leaders = sorted(members, key=lambda t: -float(valid[t]["chg"]))
        movers = leaders if stats["median_1d"] >= 0 else leaders[::-1]
        themes.append(dict(stats, theme=name, total=len(universe), spread5=edge, direction=direction,
                           movers=", ".join(f"{t} {float(valid[t]['chg']):+.1f}%" for t in movers[:3])))
    themes.sort(key=lambda x: (-x["spread5"], x["theme"]))
    plans, watch = [], []
    version = next(iter(valid.values())).get("score_version")
    for ticker, row in valid.items():
        row["themes"] = " · ".join(memberships.get(ticker, []))
        if row.get("decision") == "BUY_CANDIDATE":
            plan = ({k: row[k] for k in PLAN_FIELDS if k in row} if version else entry_plan(row))
            if version:
                plan.update({k: row.get(k) for k in ("strength_score", "timing_score", "score_version",
                            "setup", "playbook", "playbook_reason", "stage", "qbs_score", "score_detail", "risk_pct", "close_rr", "rvol")})
            row.update(plan)
            plans.append(dict(plan, ticker=ticker, rank=int(row["qbs_rank"]), price=round(row["price"], 2)))
        elif (version and row.get("decision") == "WATCH" and (row.get("strength_score") or 0) >= 70
              and (number(row.get("dollar_volume_20")) or 0) >= 20_000_000 and row["price"] >= 5
              and not row.get("scan_taxonomy_risk_flags")):
            watch.append({k: row.get(k) for k in ("ticker", "strength_score", "timing_score", "decision_reason", "setup", "playbook")})
    watch.sort(key=lambda r: (-r["strength_score"], -r["timing_score"], r["ticker"]))
    return {"regime": regime, "breadth": breadth, "themes": themes, "watch": watch[:10], "score_version": version,
            "plans": sorted(plans, key=lambda x: x["rank"])}


def report_context(context, performance):
    if not context:
        return ""
    b = context["breadth"]
    ma = f"{b['above20_pct']}%" if b["above20_pct"] is not None else "미확인"
    lines = [f"시장 폭 · {context['regime']} · 상승 {b['advancing_pct']}% · 20일선 위 {ma}"]
    for direction in ("강세", "약세", "강세 후 조정", "약세 후 반등"):
        found = [t for t in context["themes"] if t["direction"] == direction]
        if direction.startswith("약세"):
            found.reverse()
        if found:
            labels = [f"{t['theme']} {t['median_5d']:+.1f}%" for t in found[:3]]
            lines.append(f"{direction} 테마(5일 중앙값) · " + ", ".join(labels))
    if context["plans"]:
        ready = sum(p["plan_state"] == "조건 확인" for p in context["plans"])
        lines.extend(["", f"진입 조건 충족 {ready}개 중 최대 10개 · 조건가 / 무효화 / 1차 목표 (USD)"])
        ordered = sorted(context["plans"], key=lambda p: (p["plan_state"] != "조건 확인", p["rank"]))
        for p in ordered[:10]:
            detail = ""
            if p.get("plan_entry"):
                detail = (f" · {p['plan_entry']:.2f} / {p['plan_stop']:.2f} / "
                          f"{p['plan_target1']:.2f} · {p['plan_rr']:.2f}R")
            lines.append(f"{p['ticker']} · {p['plan_state']}{detail}")
        lines.append("실적 일정과 다음 시가의 갭은 별도 확인")
    if context.get("watch"):
        lines.append("강도 상위 관찰 · 매수 보류")
        for w in context["watch"][:3]:
            lines.append(f"• {w['ticker']} · 강도 {w['strength_score']:.1f} · 타이밍 {w['timing_score']} · {w['decision_reason']}")
    summary = performance.get("summary", {}).get("5", {})
    if context.get("score_version"):
        summary = performance.get("by_version", {}).get("5", {}).get(context["score_version"], {})
    if summary.get("n"):
        lines.append(f"동일 모형 5일 보유 성과 · {summary['n']}건 · 평균 {summary['mean']:+.2f}% · "
                     f"SPY 대비 {summary['excess']:+.2f}%p (비용 전)")
    return "\n".join(lines)
