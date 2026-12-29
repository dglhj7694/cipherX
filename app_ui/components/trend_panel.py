"""Price transitions on the existing daily chart and combined scanner."""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from signal_clusters import forward_gain
from trend_signals import BUY, SELL, LABELS, timeline

ACTIONS = {"BUY_CANDIDATE": "매수 검토", "WATCH": "관찰", "WAIT": "대기", "RISK": "위험"}


def with_trends(frame):
    if "trend_event" in frame:
        return frame
    closed = frame.attrs.get("completed_through")
    history = frame if closed is None else frame.loc[frame.index.date <= closed]
    events = timeline(history)
    return frame if events.empty else frame.join(events)


def markers(fig, bars):
    if "trend_event" not in bars:
        return
    selected = bars[bars.trend_event.isin(LABELS)]
    if not selected.empty:
        keys = selected.trend_event
        up = keys.isin((*BUY, "UP_WATCH"))
        symbols = ["x" if k.endswith("FAIL") else "circle-open" if k.endswith("WATCH")
                   else "triangle-up" if k in BUY else "triangle-down" for k in keys]
        colors = ["#f9bb61" if k.endswith("FAIL") else "#54e7ba" if b else "#ff7487"
                  for k, b in zip(keys, up)]
        fig.add_trace(go.Scatter(
            x=selected.index.strftime("%Y-%m-%d").tolist(),
            y=(selected.Low * .935).where(up, selected.High * 1.06),
            mode="markers", name="추세 시점", showlegend=False,
            marker=dict(symbol=symbols, size=11, color=colors, line_width=2),
            text=(selected.trend_label + " · " + selected.trend_reason).tolist(),
            hovertemplate="%{x} · %{text}<extra></extra>"), row=1, col=1)
    if bars.trend_guard.notna().any():
        fig.add_trace(go.Scatter(x=bars.index.strftime("%Y-%m-%d").tolist(), y=bars.trend_guard,
                                 name="상승 보호선", mode="lines", connectgaps=False,
                                 line=dict(color="#c2a3ff", dash="dot", width=1.6)), row=1, col=1)


def describe(row):
    parts = [row.get("trend_state"), row.get("trend_label") or "새 신호 없음", row.get("trend_reason")]
    for k, name in (("trigger", "확인선"), ("invalid", "무효화선"), ("guard", "보호선")):
        value = row.get("trend_" + k)
        if pd.notna(value):
            parts.append(f"{name} {value:.4f}")
    return " · ".join(str(s) for s in parts if s)


def current(frame):
    if "trend_event" not in frame:
        return
    past = frame.loc[frame.trend_date.notna()]
    if past.empty:
        return
    last = past.iloc[-1]
    st.markdown(f"**{last.trend_date} 종가**　{describe(last)}")
    st.caption("○ 반전 예고·경고　▲ 상승 확인·재개　▼ 하락 확인·재개 또는 보호선 이탈　× 예고 무효 "
               "　|　신호 발생과 최종 매수 심사는 별도입니다.")
    events = past[past.trend_event.isin(LABELS)]
    if not events.empty:
        with st.expander("최근 추세 신호와 판정 근거", on_change="rerun") as panel:
            if panel.open:
                for _, event in events.tail(10).iloc[::-1].iterrows():
                    st.write(f"{event.trend_date}　{describe(event)}")


def study_table(frame, period, cost):
    frame = with_trends(frame)
    if "trend_event" not in frame:
        return pd.DataFrame()
    move = 100 * forward_gain(frame, period)
    records = []
    for key in (*BUY, "UP_WATCH", *SELL, "DOWN_WATCH"):
        values = move[frame.trend_event == key].dropna()
        if values.empty:
            continue
        bullish = key in (*BUY, "UP_WATCH")
        result = values - cost / 100 if bullish else values
        hit = result.gt(0) if bullish else result.lt(0)
        records.append({"신호": LABELS[key], "완료": len(result), "평가": "비용 후 상승" if bullish else "이후 하락",
                        "일치율(%)": round(100 * hit.mean(), 1), "평균 등락(%)": round(result.mean(), 2),
                        "최저(%)": round(result.min(), 2), "최고(%)": round(result.max(), 2)})
    return pd.DataFrame(records)


def board(refs, day, on_select):
    rows = [r for r in refs.get("trend_events", []) if r.get("trend_date") == day]
    if not rows:
        return
    with st.expander(f"반전·추세 재개·무효화　{len(rows)}개", on_change="rerun") as panel:
        if not panel.open:
            return
        st.caption("보고서 기준일의 기술적 신호입니다. 매수 검토 여부와 위험 사유를 함께 확인하세요.")
        options = {k: f"{v} · {n}개" for k, v in LABELS.items()
                   if (n := sum(r["trend_event"] == k for r in rows))}
        kind = st.selectbox("신호 유형", list(options), format_func=options.get, key="trend_type")
        choices = {r["ticker"]: r for r in rows if r["trend_event"] == kind}
        ticker = st.selectbox("종목 검색", list(choices), key=f"trend_ticker_{kind}_{day}")
        row = choices[ticker]
        st.write(f"최종 {ACTIONS[row['decision']]} · {row['decision_reason']}")
        st.write(describe(row))
        if st.button("추세 차트 열기", key="open_trend_chart"):
            on_select(ticker)
