"""On-demand price, volume and synchronized buy/sell events."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from app_ui.components import trend_panel
from signal_clusters import SIGNALS, WINDOWS, cluster_snapshot, signal_timeline, study

GREEN, RED = "#46D7A3", "#FA7886"


def compact_chart(frame, bars=63):
    timeline = signal_timeline(frame)
    df = frame.tail(bars)
    x = df.index.strftime("%Y-%m-%d").tolist()
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=.04,
                        row_heights=[.59, .14, .27])
    fig.add_trace(go.Candlestick(x=x, open=df.Open, high=df.High, low=df.Low, close=df.Close,
                                 increasing_line_color=GREEN, decreasing_line_color=RED,
                                 name="일봉", showlegend=False), row=1, col=1)
    for key, color in [("MA20", "#E8BE56"), ("MA50", "#EA8452"), ("MA200", "#75B8EC"), ("HMA", GREEN)]:
        if key in df:
            fig.add_trace(go.Scatter(x=x, y=df[key], name=key, mode="lines",
                                     line=dict(color=color, width=1.4)), row=1, col=1)
    if not timeline.empty:
        mask = timeline.loc[df.index, "cluster_first"]
        fig.add_trace(go.Scatter(x=df.index[mask].strftime("%Y-%m-%d").tolist(),
                                 y=df.Low[mask] * .977, name="5일 3종 첫 도달", mode="markers",
                                 marker=dict(symbol="diamond", size=10, color="#FFD46D"),
                                 hovertemplate="%{x} · 5일 3종 첫 도달<extra></extra>"), row=1, col=1)
    trend_panel.markers(fig, df)
    fig.add_trace(go.Bar(x=x, y=df.Volume, marker_color=np.where(df.Close >= df.Open, GREEN, RED),
                         showlegend=False, name="거래량"), row=2, col=1)
    grid = []
    for _, buy, sell, _ in SIGNALS:
        b, s = (df.get(key, pd.Series(np.nan, index=df.index)) for key in (buy, sell))
        grid.append(np.select([b.eq(True) & s.eq(True), s.eq(True), b.eq(True), b.isna() | s.isna()],
                              [3, 2, 1, 4], default=0))
    labels = np.array(["없음", "매수", "매도", "충돌", "미확인"])
    fig.add_trace(go.Heatmap(x=x, y=[s[0] for s in SIGNALS], z=grid, zmin=0, zmax=4,
                             text=labels[np.array(grid)].tolist(), showscale=False, xgap=1, ygap=2,
                             colorscale=["#223247", GREEN, RED, "#E8BE56", "#667484"],
                             hovertemplate="%{x} · %{y} · %{text}<extra></extra>"), row=3, col=1)
    fig.update_xaxes(type="category", categoryorder="array", categoryarray=x,
                     rangeslider_visible=False, nticks=5)
    fig.update_yaxes(row=3, col=1, autorange="reversed")
    fig.update_layout(height=560, margin=dict(l=4, r=6, t=4, b=5), template="plotly_dark",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      legend=dict(orientation="h", y=1.04), hovermode="x")
    return fig


def show_chart(frame, ticker, key):
    if frame.empty or not {"Open", "High", "Low", "Close", "Volume"}.issubset(frame):
        st.info("일봉 자료가 부족합니다.")
        return
    frame = trend_panel.with_trends(frame)
    snapshot = cluster_snapshot(frame)
    choices = [n for n in (63, 126) if n < len(frame)] + [len(frame), "전체 지표"]
    mode = st.radio("차트 범위", choices, horizontal=True, key=f"{key}_range",
                    format_func=lambda x: f"{x}일" if isinstance(x, int) else x)
    if snapshot:
        counts = "　·　".join(f"{n}일 {snapshot.get(f'cluster_{n}d', '—')}종" for n in WINDOWS)
        st.markdown(f"**{counts}**")
        st.caption(("◆ 5일 3종 첫 도달　" if snapshot["cluster_first"] else "") +
                   (snapshot["cluster_sequence"] or "최근 5일 매수 신호 없음") +
                   ("　|　매도 " + snapshot["cluster_conflict"] if snapshot["cluster_conflict"] else ""))
    else:
        st.caption("신호 집계에 필요한 연속 일봉이나 지표가 부족합니다.")
    trend_panel.current(frame)
    if mode == "전체 지표":
        from chart import build_chart
        fig = build_chart(frame, ticker)
    else:
        fig = compact_chart(frame, mode)
        st.caption("초록 매수 · 빨강 매도 · 노랑 충돌 · 회색 미확인　|　장중 일봉은 미확정입니다.")
    st.plotly_chart(fig, key=f"{key}_plot", theme=None, width="stretch", config={"displaylogo": False})


def _summary(name, group):
    return {"조건": name, "표본": len(group),
            "승률(%)": round(100 * group.net.gt(0).mean(), 1),
            "평균(%)": round(group.net.mean(), 2), "중앙값(%)": round(group.net.median(), 2),
            "최저(%)": round(group.net.min(), 2), "SPY 대비(%p)": round(group.excess.mean(), 2),
            "SPY 표본": group.excess.count()}


def show_study(frame, key):
    st.subheader("지표 조합별 성과")
    period = st.radio("보유 거래일", WINDOWS, index=1, horizontal=True, key=f"{key}_hold")
    cost = st.selectbox("왕복 거래비용 (bp)", [0, 10, 30], index=1, key=f"{key}_fee")
    closed = frame.attrs.get("completed_through")
    if closed is not None:
        frame = frame.loc[frame.index.date <= closed]
    transitions = trend_panel.study_table(frame, period, cost)
    if not transitions.empty:
        st.markdown("**추세 시점별 비교**")
        st.dataframe(transitions, hide_index=True, width="stretch")
        st.caption("다음 시가부터 만기 종가 기준입니다. 상승은 비용 차감 후 양수, 매도 점검은 이후 실제 가격 하락을 "
                   "일치로 셉니다. 하락률은 공매도 수익률이 아닙니다. 예고와 확인의 표본이 겹칠 수 있습니다.")
    rows = study(frame, period, cost)
    if rows.empty:
        st.info("해당 기간에 완료된 신호 표본이 없습니다.")
        return
    st.caption("다음 거래일 시가부터 만기 종가까지 · 거래별 동일 비중 · 미완료 및 누락 제외. "
               "조건과 보유 기간이 겹칠 수 있습니다. 매수 심사 전 표본이며 과거 승률은 예측값이 아닙니다.")
    groups = [("당일 1종", rows[rows.cluster_1d == 1]), ("당일 2종 이상", rows[rows.cluster_1d >= 2]),
              ("5일 3종 첫 도달", rows[rows.cluster_first])]
    st.dataframe(pd.DataFrame([_summary(name, group) for name, group in groups if len(group)]),
                 hide_index=True, width="stretch")
    options = {"당일 조합": "signals"}
    if "regime" in rows:
        options["시장 환경"] = "regime"
    view = st.radio("세부 비교", list(options), horizontal=True, key=f"{key}_groupby")
    breakdown = [_summary(name, group) for name, group in rows.groupby(options[view])]
    st.dataframe(pd.DataFrame(breakdown).sort_values("표본", ascending=False), hide_index=True, width="stretch")
    history = rows[["signals", "cluster_first", "net", "excess"]].rename(columns={
        "signals": "당일 신호", "cluster_first": "5일 3종 첫 도달", "net": "수익률(%)", "excess": "SPY 대비(%p)"})
    st.download_button("개별 사례 CSV", history.to_csv(date_format="%Y-%m-%d").encode("utf-8-sig"),
                       "signal_history.csv", "text/csv", key=f"{key}_trades")
