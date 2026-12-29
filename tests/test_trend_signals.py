from datetime import date

import numpy as np
import pandas as pd
import pandas_market_calendars as calendars
import pytest
from streamlit.testing.v1 import AppTest

from app_ui.components.trend_panel import study_table
from scanner_csv import scanner_rows_to_csv_bytes
from scanner_filters import apply_scan_filter
from signal_clusters import BUYS, SELLS
from telegram_pipeline.decisions import annotate_decisions
from tools.backtest_setups import signals
from trend_signals import FILTERS, LABELS, close_report, snapshot, timeline


DATES = calendars.get_calendar("NYSE").valid_days("2025-11-20", "2026-04-01").tz_localize(None)


def bars(values, direction=1):
    y = np.array(values, dtype=float)
    if direction < 0:
        y = 200-y
    df = pd.DataFrame(False, index=DATES[:len(y)], columns=BUYS + SELLS)
    df["Close"] = df["Open"] = y
    df["Low"], df["High"], df["Volume"] = y - (.4 if direction > 0 else .1), y + (.1 if direction > 0 else .4), 1000.
    return df


def turn(direction=1):
    df = bars([*range(130, 100, -1), 102, 105, 108, 107, 100], direction)
    df.loc[df.index[30], (BUYS if direction > 0 else SELLS)[0]] = True
    df.loc[df.index[31], "Volume"] = 1500
    return df


@pytest.mark.parametrize("side,prefix", [(1, "UP"), (-1, "DOWN")])
def test_separate_watch_from_confirmation_and_failure(side, prefix):
    df = turn(side)
    out = timeline(df)
    assert out.trend_event.iloc[30:32].tolist() == [prefix+"_WATCH", prefix+"_TURN"]
    assert out.trend_origin.iloc[31] == df.index[30].date().isoformat()
    assert out.trend_trigger.iloc[30] == out.trend_trigger.iloc[31]
    assert not out.trend_event.iloc[25:30].any()
    pd.testing.assert_frame_equal(out.iloc[:31], timeline(df.iloc[:31]))
    df.loc[df.index[31], "Volume"] = 80
    assert not timeline(df).trend_event.iloc[31]
    df.loc[df.index[31], ["Open","High","Low","Close"]] = 100 - side
    assert timeline(df).trend_event.iloc[31] == prefix+"_FAIL"


def test_breakout_requires_sufficient_volume_and_fresh_support():
    for side, name in [(1,"UP_RESUME"), (-1,"DOWN_RESUME")]:
        df = bars([*range(71,101), 102], side)
        df.loc[df.index[-1], "Volume"] = 1700
        assert timeline(df).trend_event.iloc[-1] == ""
        df.loc[df.index[-2], (BUYS if side > 0 else SELLS)[1]] = True
        assert timeline(df).trend_event.iloc[-1] == name
        df.loc[df.index[-1], "Volume"] = 500
        assert timeline(df).trend_event.iloc[-1] == ""


def test_watch_expires_and_opposing_signal_cancels_evidence():
    f = bars([*range(130,100,-1),102,102,102,102,102,102,106])
    f.loc[f.index[30], BUYS[0]] = True
    out = timeline(f)
    assert out.trend_origin.iloc[34] and not out.trend_origin.iloc[35]
    assert out.trend_event.iloc[36] == ""
    f.loc[f.index[30], SELLS[0]] = True
    assert timeline(f).trend_event.iloc[30] == ""


def test_guard_never_loosens_and_uses_previous_close():
    out = timeline(turn())
    guard = out.trend_guard.iloc[31:34]
    assert guard.notna().all() and guard.is_monotonic_increasing
    assert out.trend_event.iloc[-1] == "EXIT"
    assert out.trend_guard.iloc[-1] == guard.iloc[-1]


def test_bad_prices_gaps_and_incomplete_days():
    f = turn()
    day = f.index[-1].date()
    assert snapshot(f,day)["trend_event"] == "EXIT"
    for x in (f.iloc[::-1], f.drop(f.index[29]), f.drop(columns=[BUYS[0]]), f.iloc[:-1]):
        assert snapshot(x,day) == {}
    for col, value in [("High", 1), ("Volume", np.inf), ("Open", 0), ("Low", np.nan)]:
        bad = f.copy()
        bad.loc[bad.index[30], col] = value
        assert snapshot(bad,day) == {}


def test_end_to_end_risk_override_and_stale_report():
    f = turn()
    day = f.index[-1].date()
    row = dict(ticker="TEST", latest_bar_date=str(day), quality_checked=True, price=100,
               session_prev_close=100, chg=0, jg_key="BUY", final_entry_eligible=True,
               volume_ratio_20=2, qbs_bucket="BUY_NOW", **snapshot(f,day))
    risk = annotate_decisions([row], day)[0]
    assert risk["decision"] == "RISK" and risk["decision_reason"] == LABELS["EXIT"]
    assert close_report([risk],day)[0]["trend_event"] == "EXIT"
    assert b"trend_guard" in scanner_rows_to_csv_bytes([risk])
    assert any(k[0] == "trend-v1" and k[1] == "RISK" for _,k in signals([risk],day))
    preset = next(k for k,v in FILTERS.items() if "EXIT" in v)
    assert apply_scan_filter([risk], preset, today=day) == [risk]
    stale = dict(risk, trend_date="2000-01-01")
    assert not apply_scan_filter([stale],preset) and not close_report([stale], day)
    assert annotate_decisions([stale], day)[0]["decision"] == "BUY_CANDIDATE"
    assert annotate_decisions([dict(row,trend_event="DOWN_WATCH")],day)[0]["decision"] == "WATCH"
    blocked = dict(row, trend_event="UP_TURN", thin_trade_risk=True)
    assert annotate_decisions([blocked],day)[0]["decision"] == "RISK"


def test_price_outcomes_are_not_short_profits_and_exclude_pending():
    df = turn(-1)
    assert study_table(df.iloc[:32], 3, 10).empty
    table = study_table(df, 1, 30).set_index("신호")
    assert table.loc[LABELS["DOWN_TURN"], "평균 등락(%)"] == 0
    assert table.loc[LABELS["DOWN_TURN"], "일치율(%)"] == 0
    df.loc[df.index[32], "Open"] = 94
    table = study_table(df, 1, 30).set_index("신호")
    assert table.loc[LABELS["DOWN_TURN"], "평균 등락(%)"] < 0
    assert table.loc[LABELS["DOWN_TURN"], "일치율(%)"] == 100


def test_real_components_hide_unfinished_close_and_display_history():
    at = AppTest.from_string("""
import pandas as pd
from app_ui.components.signal_chart import show_chart,show_study
from signal_clusters import BUYS, SELLS
import pandas_market_calendars as calendars
idx=calendars.get_calendar("NYSE").valid_days("2025-11-20", "2026-04-01").tz_localize(None)[:35]
df=pd.DataFrame(False,index=idx,columns=BUYS+SELLS)
df["Open"]=df["Close"]=[*range(130,100,-1),102,105,108,107,100]
df["High"]=df.Close+.1
df["Low"]=df.Close-.4
df["Volume"]=1000
df.loc[idx[30],BUYS[0]]=True
df.attrs["completed_through"]=idx[31].date()
show_chart(df,"TEST","a")
show_study(df,"b")
""").run(timeout=30)
    assert not at.exception and len(at.get("plotly_chart")) == 1
    assert any("상승 반전 확인" in m.value for m in at.markdown)
    assert not any("상승 보호선 이탈" in m.value for m in at.markdown)


def test_repeat_breakouts_do_not_generate_duplicate_alerts():
    df = bars([*range(71,101),102,104,106])
    df.loc[df.index[30:], "Volume"] = 1750
    df.loc[df.index[30], BUYS[3]] = True
    assert timeline(df).trend_event.iloc[30:].tolist() == ["UP_RESUME", "", ""]


def test_board_only_exposes_matching_close():
    at = AppTest.from_string("""
from app_ui.components.trend_panel import board
day='2026-01-12'
row=dict(ticker="TEST", decision="RISK", decision_reason="보호선 이탈", trend_date=day,
         trend_event="EXIT", trend_label="상승 보호선 이탈", trend_guard=104.5)
board({},day,lambda t:None)
board({"trend_events":[row]}, "2026-01-13",lambda t:None)
board({"trend_events":[row]},day,lambda t:None)
""").run(timeout=30)
    assert not at.exception and len(at.expander)==1
    at.session_state[at.expander[0].proto.id] = True
    at.run(timeout=30)
    assert not at.exception and at.selectbox[1].value == "TEST"
    assert any("최종 위험" in m.value for m in at.markdown)
