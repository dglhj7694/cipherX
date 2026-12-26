"""Portable report of first crossings, without ranking or remote dependencies."""
from html import escape

LABELS = {"BUY_CANDIDATE": "매수 검토", "WATCH": "관찰", "WAIT": "대기", "RISK": "위험"}


def cluster_report(rows, day):
    valid = [r for r in rows if r.get("quality_checked") is True
             and r.get("latest_bar_date") == str(day) and r.get("decision") in LABELS
             and r.get("scan_status") != "skipped"]
    measured = [r for r in valid if isinstance(r.get("cluster_first"), bool)]
    items = []
    for r in measured:
        if not r["cluster_first"]:
            continue
        items.append({
            "ticker": r["ticker"], "state": LABELS[r["decision"]],
            "reason": r.get("decision_reason") or "—", "sequence": r["cluster_sequence"],
            "count": r["cluster_5d"], "groups": r["cluster_groups"],
            "sell": r["cluster_conflict"], "n": r.get("cluster_n3", 0),
            "avg": r.get("cluster_avg3"), "win": r.get("cluster_win3"),
            "low": float(r.get("price") or 0) < 5,
        })
    items.sort(key=lambda x: (list(LABELS.values()).index(x["state"]), -x["groups"], x["ticker"]))
    return dict(day=str(day), valid=len(valid), measured=len(measured), items=items)


def portable_html(report):
    def safe(value):
        return escape(str(value))

    def card(item):
        n = item["n"]
        history = (f'{n}건 · 승률 {item["win"]:.1f}% · 평균 {item["avg"]:+.2f}%'
                   if n else "완료 표본 없음")
        warning = "5달러 미만 · " if item["low"] else ""
        sell = "매도 신호 " + item["sell"] if item["sell"] else "매도 신호 없음"
        return f"""<article data-state="{safe(item['state'])}" data-ticker="{safe(item['ticker'])}">
        <header><strong>{safe(item['ticker'])}</strong><b>{safe(item['state'])}</b></header>
        <p>{safe(warning + item['reason'])}</p><div>{safe(item['sequence'])}</div>
        <p>{safe(item['count'])}종 · {safe(item['groups'])}개 역할 · {safe(sell)}</p>
        <footer>과거 3일　{safe(history)}</footer></article>"""

    options = "".join(f"<option>{s}</option>" for s in LABELS.values())
    cards = "".join(card(item) for item in report["items"])
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cipherX · {safe(report['day'])} 신호 밀집</title>
<style>
*{{box-sizing:border-box}}body{{background:#0d1625;color:#edf4ff;margin:24px auto;max-width:1120px;
padding:0 16px;font:15px/1.6 system-ui,sans-serif;word-break:keep-all}}
h1{{font-size:26px;margin:10px 0}}p,footer{{color:#b4c5dc;font-size:14px}}div,b{{color:#65e6bc}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px}}
header,nav{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}header{{justify-content:space-between}}
article,select,input{{background:#162439;border:1px solid #324560;border-radius:12px;padding:16px}}
select,input{{color:inherit;font-size:15px;padding:10px}}input{{width:155px}}nav{{margin:20px 0}}
strong{{font-size:21px}}article[data-state="위험"] b{{color:#ff949c}}
footer{{border-top:1px solid #324560;padding-top:9px}}article p{{margin:8px 0}}
</style><header><strong>cipherX</strong>미국장 {safe(report['day'])} 기준</header>
<h1>5거래일 안에 매수 신호 3종 이상 첫 도달</h1>
<p>분석 {report['measured']:,} / 유효 {report['valid']:,}개 · 갱신되지 않는 과거 기록입니다.
최종 판정과 위험 사유를 함께 확인하세요. 같은 날은 +, 발생 순서는 →로 표시합니다.</p>
<nav><input id="q" placeholder="티커 검색" aria-label="티커 검색"><select id="filter" aria-label="최종 판정">
<option value="">전체 판정</option>{options}</select><output>{len(report['items'])}개</output></nav>
<main>{cards}</main><p>Stoch Slow · MACD · Hull · DMI · SuperTrend 중 최근 5거래일 종류 수가
3개 미만에서 3개 이상으로 바뀐 종목입니다. 반복된 지표는 한 번 셉니다.
과거 수익률은 종목별 동일 조건의 다음 거래일 시가부터 3거래일 종가까지 왕복 비용 0.10%를
차감한 값입니다. 표본이 적거나 겹칠 수 있으며 미래 수익을 예측하지 않습니다.</p>
<script>
const q=document.querySelector('#q'),f=document.querySelector('#filter');
function update(){{
 let n=0;
 for(const a of document.querySelectorAll('article')){{
 a.hidden=!!((f.value&&a.dataset.state!==f.value)||!a.dataset.ticker.includes(q.value.trim().toUpperCase()));
 if(!a.hidden)n++;
 }}
 document.querySelector('output').textContent=n+'개';
}}
q.oninput=f.onchange=update;
</script></html>"""
