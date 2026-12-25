from datetime import date

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from scanner_csv import build_detected_signal_payload, scanner_rows_to_csv_bytes
from signal_clusters import BUYS, SELLS, cluster_snapshot, signal_timeline, study
from telegram_pipeline.cluster_report import cluster_report, portable_html
from telegram_pipeline.daily_messages import candidate_fields
from telegram_pipeline.technical_buy_signal_ranker import _detected_signal_hits
from tools.backtest_setups import signals


def sample():
    dates = pd.bdate_range("2026-12-07", "2026-12-24")
    frame = pd.DataFrame(False, index=dates, columns=BUYS + SELLS)
    frame["Open"] = frame["Close"] = frame["High"] = frame["Low"] = 100.
    frame["Volume"] = 1000.
    frame.loc[dates[6], BUYS[0]] = True
    frame.loc[dates[7], BUYS[0]] = True
    frame.loc[dates[8], [BUYS[2], BUYS[4]]] = True
    frame.loc[dates[9], SELLS[2]] = True
    return frame


def test_crossing_distinct_roles_and_session_clock():
    f = sample()
    result = cluster_snapshot(f.iloc[:9])
    assert [result["cluster_" + str(n) + "d"] for n in (1, 3, 5)] == [2, 3, 3]
    assert result["cluster_groups"] == 2
    assert result["cluster_sequence"] == "Stoch → Stoch → Hull+SuperTrend"
    assert result["cluster_first"] is True and result["cluster_n3"] == 0
    assert result["cluster_events"][-1]["days_ago"] == 0
    assert cluster_snapshot(f.iloc[:10])["cluster_conflict"] == "Hull"
    assert not cluster_snapshot(f.iloc[:10])["cluster_first"]
    assert signal_timeline(f).cluster_first.sum() == 1
    assert cluster_snapshot(f.drop(columns=BUYS[0])) == {}
    assert cluster_snapshot(f.iloc[:9].drop(f.index[5])) == {}
    assert cluster_snapshot(f.iloc[::-1]) == {}
    assert cluster_snapshot(f.iloc[:9].assign(Close=900.)) == result
    assert b"cluster_first" in scanner_rows_to_csv_bytes([result])


def test_weekend_and_today_age():
    f = sample().iloc[:11].copy()
    f.loc[f.index[-2:], BUYS[:2]] = [[True, False], [False, True]]
    p = build_detected_signal_payload(frame=f, recent_window=5, combo_registry={}, transition_cfg={},
                                      core_signal_cfg={k: {"dir": "buy"} for k in BUYS[:2]},
                                      localize_signal_fn=lambda key, *_: (key, ""), localize_combo_fn=None)
    assert [e["days_ago"] for e in p["core_items"]] == [0, 1]
    hits, _, _ = _detected_signal_hits({"cluster_events": cluster_snapshot(f)["cluster_events"]},
                                       f.index[-1].date())
    assert set(BUYS[:3]+[BUYS[4]]) <= set(hits)


def test_no_same_bar_fill_and_no_missing_or_pending_as_zero():
    f = sample()
    f["SPY_Open"] = f["SPY_Close"] = 100.
    f.loc[f.index[9], "Open"] = 200
    f.loc[f.index[11], "Close"] = 220
    f.loc[f.index[11], "SPY_Close"] = 103
    t = study(f, 3, 10, only_first=True)
    assert len(t) == 1 and t.net.iloc[0] == pytest.approx(9.9)
    assert t.excess.iloc[0] == pytest.approx(6.9)
    assert study(f.iloc[:11], only_first=True).empty
    assert study(f.drop(f.index[9]), only_first=True).empty
    f.loc[f.index[10], "Close"] = None
    assert study(f, only_first=True).empty


def test_first_crossing_does_not_promote_risk_or_cheap_tickers():
    day = date(2026, 12, 17)
    row = dict(ticker="TEST", quality_checked=True, decision="RISK", decision_reason="<취소>",
               price=2, session_prev_close=2, chg=0, latest_bar_date=str(day), **cluster_snapshot(sample().iloc[:9]))
    assert not candidate_fields(row, day)
    items = list(signals([row], day))
    assert items and all(k[1] == "RISK" for _, k in items)
    report = cluster_report([row, dict(row, quality_checked=False), dict(row, latest_bar_date="")], day)
    assert report["measured"] == 1 and len(report["items"]) == 1
    html = portable_html(report)
    assert "5달러 미만" in html and "&lt;취소&gt;" in html and "<취소>" not in html
    assert "첫 도달" in candidate_fields(dict(row, decision="BUY_CANDIDATE", price=20), day)["candidate_note"]


def test_chart_and_study_app():
    at = AppTest.from_string("""
import pandas as pd
from app_ui.components.signal_chart import show_chart, show_study
from signal_clusters import BUYS, SELLS
f = pd.DataFrame(False, index=pd.bdate_range('2026-12-07', '2026-12-24'), columns=BUYS + SELLS)
f['Open'] = f['Close'] = f['High'] = f['Low'] = f['Volume'] = 100.
f.loc[f.index[6], BUYS[:3]] = True
show_chart(f, 'TEST', 'chart')
show_study(f, 'stats')
show_chart(f.iloc[:0], 'NONE', 'empty')
show_study(f.iloc[:0], 'none')
""").run(timeout=30)
    assert not at.exception and len(at.get("plotly_chart")) == 1
    assert len(at.info) == 2 and len(at.dataframe) == 2
    at.radio[1].set_value(10).run()
    assert not at.exception and len(at.info) == 3


def test_chart_is_lazy_and_supports_tab_switching():
    at = AppTest.from_string("""
from unittest.mock import patch
import pandas as pd
import ui_localized as ui
from signal_clusters import BUYS, SELLS
f = pd.DataFrame(False, index=pd.bdate_range('2026-12-07', '2026-12-24'), columns=BUYS + SELLS)
f['Open'] = f['Close'] = f['High'] = f['Low'] = f['Volume'] = 100.
f.loc[f.index[6], BUYS[:3]] = True
with patch.object(ui, "render_price_header"), patch.object(ui, "render_beginner_trade_guide"), patch.object(ui, "render_company_details", side_effect=AssertionError):
    ui.render_analysis({"meta": {"ticker": "TEST"}, "chart_frame": f}, key_prefix="slow")
""").run(timeout=30)
    assert not at.exception and not at.get("plotly_chart")
    at.session_state["slow_tabs"] = "차트"
    at.run()
    assert not at.exception and len(at.get("plotly_chart")) == 1
    at.session_state["slow_tabs"] = "성과/검증"
    at.run()
    assert not at.exception and not at.get("plotly_chart") and len(at.dataframe) == 2


def test_filters_and_no_lookahead():
    from scanner_filters import apply_scan_filter
    f = sample()
    row = cluster_snapshot(f.iloc[:9])
    for name in ["5일 3종 첫 도달", "당일 2종 이상"]:
        assert apply_scan_filter([{}, row], name) == [row]
    pd.testing.assert_frame_equal(signal_timeline(f).iloc[:9], signal_timeline(f.iloc[:9]))


def test_home_supplement_is_optional_and_date_bound():
    from unittest.mock import patch
    from app_ui.pages import home_page as home
    at = AppTest.from_string("""
from datetime import date
from unittest.mock import patch
from app_ui.pages import home_page as home
from types import SimpleNamespace
import streamlit as st
with patch.object(home, 'last_close', return_value=date(2026,12,23)), \
     patch.object(home, '_build_telegram_board_rows', return_value=[]), \
     patch.object(home, '_board_missing_metric_tickers', return_value=['TEST']), \
     patch.object(home, '_fetch_board_market_metric_lookup', return_value={}) as lookup:
    for day in ['2026-12-22','2026-12-23']:
        home._render_telegram_visual_board(SimpleNamespace(market_date=day), on_select_ticker=lambda _: None)
    st.text(str(lookup.call_count))
""").run(timeout=30)
    assert not at.exception and len(at.toggle) == 1 and at.text[0].value == "0"
    at.toggle[0].set_value(True).run()
    assert not at.exception and at.text[0].value == "1"
    bars = pd.DataFrame({"Close": [100, 110, 999]}, index=pd.date_range("2026-12-22", periods=3))
    home._fetch_board_market_metric_lookup.clear()
    with patch("yfinance.download", return_value=bars):
        lookup = home._fetch_board_market_metric_lookup(("TEST",), "2026-12-23")
        assert lookup["TEST"]["price"] == 110
        assert not home._fetch_board_market_metric_lookup(("TEST",), "2026-12-28")
    home._fetch_board_market_metric_lookup.clear()
