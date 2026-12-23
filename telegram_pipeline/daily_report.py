"""Shared session checks and compact dashboard summary. No live quotes here."""
from datetime import timedelta
from pathlib import Path

from scripts.market_clock import sessions
from .decisions import number
from .rankers import is_truthy


def market_lines(directory, day, *, detailed=False):
    missing = "시장 지표 미확인 · 종목 분석만 제공"
    if not directory:
        return missing
    files = list(Path(directory).glob("market_daily_briefing_core_*.txt"))
    if len(files) != 1:
        return missing
    try:
        lines = files[0].read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return missing
    if f"- 기준 세션: {day:%Y.%m.%d} 미국장 마감" not in lines:
        return missing
    fields = ("- NASDAQ100", "- S&P500", "- DOW", "- RUSSELL2000", "- VIX", "- 10Y", "- DXY")
    if detailed:
        fields += ("- USD/KRW", "- WTI:", "- Relative Strength:", "- 강한 섹터:", "- 약한 섹터:")
    values = [line[2:100] for line in lines if line.startswith(fields)]
    return "\n".join(values[:len(fields)]) or missing


def changes(day, rows, history, *, version=None):
    previous = sessions(day - timedelta(days=1))[-1][1].date().isoformat()
    if previous not in history or str(day) not in history:
        return ""
    old = history[previous]
    new = history.get(str(day), [])
    versions = {p.get("score_version", "legacy") for p in old + new}
    if version:
        versions.add(version)
    if len(versions) > 1:
        return "이전 거래일과 모형이 달라 후보 변동 비교를 생략합니다."
    before = {p["ticker"]: i for i, p in enumerate(old, 1)}
    after = {p["ticker"]: i for i, p in enumerate(new, 1)}
    reasons = {r["ticker"]: r.get("decision_reason") or "시세 제외" for r in rows}
    added = [t for t in after if t not in before]
    rising = [f"{t} {before[t]}→{i}" for t, i in after.items() if t in before and i < before[t]]
    removed = [f"{t}({reasons.get(t, '대상 제외')})" for t in before if t not in after]
    return "\n".join(f"{label} · " + ", ".join(group[:5]) for label, group in
                     (("신규", added), ("순위 상승", rising), ("후보 제외", removed)) if group)


def daily_summary(base, day, rows, refs, directory):
    overview = market_lines(directory, day)
    valid = [r for r in rows if r.get("quality_checked")]
    ordered = sorted(valid, key=lambda r: (-(number(r.get("strength_score")) or 0), r["ticker"]))
    monitor = [r for r in ordered if r.get("decision") == "WATCH" and not r.get("scan_taxonomy_risk_flags")
               and (number(r.get("strength_score")) or 0) >= 70 and r["price"] >= 5
               and (number(r.get("dollar_volume_20")) or 0) >= 20_000_000]
    pullback = [r["ticker"] for r in monitor if r.get("qbs_bucket") == "PULLBACK_WAIT"]
    tight = [r["ticker"] for r in monitor if is_truthy(r.get("atr_contracting"))
             and (v := number(r.get("drawdown_from_20d_high_pct"))) is not None and -2 <= v <= 0
             and 0 < (number(r.get("rvol")) or 0) < 1]
    danger = [r for r in valid if r.get("decision") == "RISK"]
    danger.sort(key=lambda r: (r["chg"], r["ticker"]))
    performance = refs.get("performance", {})
    extra = []
    delta = changes(day, rows, performance.get("days", {}), version=refs.get("insights", {}).get("score_version"))
    if delta:
        extra.append(delta)
    for name, tickers in (("눌림목 대기", pullback), ("고점 부근 변동성·거래량 축소", tight)):
        extra.append(name + " · " + (", ".join(tickers[:5]) or "해당 없음"))
    if danger:
        extra.append("위험 경고 중 하락 상위 · " + ", ".join(
            f"{r['ticker']} {r['chg']:+.1f}%" for r in danger[:5]))
    for direction, label, sign in (("STRONG", "강세", -1), ("WEAK", "약세", 1)):
        pool = sorted((r for r in valid if r.get("market_direction") == direction),
                      key=lambda r: (sign*r["chg"], r["ticker"]))
        if len(pool) > 5:
            extra.append(f"{label} 6~{min(20, len(pool))}위 · " + ", ".join(r["ticker"] for r in pool[5:20]))
    versions = performance.get("by_version", {})
    version = refs.get("insights", {}).get("score_version")
    for h in ("1", "5", "20"):
        stats = versions.get(h, {}).get(version, {})
        if stats.get("n"):
            extra.append(f"{h}일 · {stats['n']}건 · 평균 {stats['mean']:+.2f}% · "
                         f"승률 {stats['win_pct']:.1f}% · SPY 대비 {stats['excess']:+.2f}%p (비용 전)")
    # Keep the decision block intact. Drop optional tails before splitting a mobile message.
    head, _, body = base.partition("\n")
    message = f"{head}\n{overview}\n\n{body}"
    if len(message) > 3500:
        message = base
    for block in extra:
        if len(message) + len(block) + 1 <= 3500:
            message += "\n" + block
    return message
