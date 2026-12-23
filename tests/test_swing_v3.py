import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from indicators import compute_hull_ma
from telegram_pipeline.daily_messages import candidate_fields
from telegram_pipeline.decisions import annotate_decisions
from telegram_pipeline.events import read_events
from telegram_pipeline.outcomes import HORIZONS, track, watch_sample
from telegram_pipeline.setups import classify, close_features, compare_themes
from telegram_pipeline.swing import rank_close

DAY = date(2026, 12, 22)


def frame():
    index = pd.bdate_range(end=str(DAY), periods=220, tz="America/New_York")
    prices = 100 + np.sin(np.arange(len(index)) * .2)
    return pd.DataFrame(dict(High=prices+1, Low=prices-1, Close=prices, Volume=100,
                             ADX=22., Plus_DI=25., Minus_DI=12., Squeeze_On=False,
                             Squeeze_Momentum=0., MACD_Hist=.4, RS_Ratio=1.1), index=index)


def test_hma_uses_full_period_and_only_completed_weeks():
    bars = frame()
    values = close_features(bars)
    json.dumps(values, allow_nan=False)
    for p in (16, 21, 55, 89):
        hma = compute_hull_ma(bars.Close, p)[0]
        assert values[f"hma{p}_delta_pct"] == pytest.approx(100*(hma.iloc[-1]/hma.iloc[-2]-1))
    bars.iloc[-1, bars.columns.get_loc("Close")] *= 2
    assert values["weekly_hma21_pct"] == close_features(bars)["weekly_hma21_pct"]
    assert values["weekly_hma21_pct"] == close_features(bars.iloc[:-2])["weekly_hma21_pct"]
    assert close_features(bars.tail(52))["hma55_delta_pct"] is None


def test_real_turn_after_pullback():
    bars = frame()
    bars["Close"] = np.arange(len(bars), dtype=float) + 100
    bars.loc[bars.index[-5:], "Close"] = [311, 309, 307, 310, 324]
    features = close_features(bars)
    assert features["hma21_prev_pct"] < 0 < features["hma21_delta_pct"]
    assert features["hma21_recovery"] and features["hma55_delta_pct"] > 0


def test_contraction_must_precede_breakout_and_volume_must_fall():
    bars = frame()
    for i, width in enumerate([8, 5, 2]):
        bars.loc[bars.index[-31+i*10:-21+i*10], ["High", "Low", "Volume"]] = [102, 100-width, 150-i*40]
    bars.loc[bars.index[-1], ["High", "Close", "Volume"]] = [104, 103, 300]
    assert close_features(bars.iloc[:-1])["vcp_base"]
    assert close_features(bars)["vcp_break"]
    bars["Volume"] = 100
    assert not close_features(bars)["vcp_break"]


def test_squeeze_needs_positive_rising_momentum_and_three_days():
    bars = frame()
    bars.loc[bars.index[-4:-1], "Squeeze_On"] = True
    assert not close_features(bars)["squeeze_release"]
    bars.loc[bars.index[-1], "Squeeze_Momentum"] = 2
    assert close_features(bars)["squeeze_release"]
    bars.loc[bars.index[-4], "Squeeze_On"] = False
    assert not close_features(bars)["squeeze_release"]


def test_tied_theme_members_and_low_coverage():
    pool = [dict(ticker=t, ret20_pct=v) for t, v in zip("ABCDE", [1, 2, 3, 4, 4])]
    compare_themes(pool, {"small": "ABCD", "sparse": "ABCDEFGHIJ", "TOP list": "ABCDE"})
    assert all("peer_rank" not in r for r in pool)
    compare_themes(pool, {"broad": "ABCDEF", "group": "ABCDE"})
    assert pool[-1]["peer_rank"] == pool[-2]["peer_rank"] == 87.5
    assert pool[-1]["theme_ref"] == "group"


@pytest.mark.parametrize("label,fields", [
    ("신고가 돌파", dict(new_52w_closing_high=True)),
    ("돌파 준비", dict(setup="", vcp_base=True, rvol=.8)),
    ("변동성 폭발", dict(squeeze_release=True, squeeze_days=4)),
    ("매집 징후", dict(pocket_pivot_recent=True, days_since_pocket_pivot=0, cmf=.2, obv_slope=.1)),
    ("정배열 눌림목", dict(ema21_bounce=True, dry_pullback=True)),
    ("HULL 재상승", dict(hma21_recovery=True, hma21_prev_pct=-.1)),
    ("추세 재가속", dict(adx=24, adx_rising=True, dmi_side="상승", macd_rising=True)),
    ("산업 주도주", dict(theme_ref="칩", peer_rank=90, theme_edge20=4)),
    ("옵션 수급", dict(option_signal=True)),
    ("실적 모멘텀", dict(earnings_signal=True, session_gap_pct=1, session_open=99)),
])
def test_each_strategy(label, fields):
    r = dict(setup="20일 돌파", chg=2, rvol=2, rs_ratio=1.02, price=100, hma55_delta_pct=.1,
             hma21_delta_pct=.2, hma60_slope_pct=.5, ret20_pct=5, dist_sma50_pct=2, dist_sma200_pct=10)
    r.update(fields)
    classify(r)
    assert r["playbook"] == label and r["playbook_reason"]


def test_events_reject_after_close_and_do_not_treat_missing_as_zero():
    with TemporaryDirectory() as directory:
        path = Path(directory) / f"{DAY}.json"
        row = dict(options_at="2026-12-22T16:00:00-05:00", options_volume=200,
                   options_prior20_avg=100, call_bto_premium=300, put_bto_premium=20,
                   earnings_at="2026-12-22T16:01:00-05:00", eps_actual=3, eps_consensus_before=2)
        def read():
            path.write_text(json.dumps(dict(market_date=str(DAY), symbols={"X": row})))
            return read_events(DAY, directory)["X"]
        assert read() == {"option_signal": True}
        del row["call_bto_premium"]
        row["earnings_at"] = "2026-12-22T13:00:00Z"
        assert read() == {"earnings_signal": True}
        path.write_text("invalid")
        assert read_events(DAY, directory) == {}


def test_score_and_risk_gates_and_csv_message_fields():
    sample = dict(ticker="XYZ", price=100, chg=2.04, session_prev_close=98, chg_5d=0,
                  latest_bar_date=str(DAY), quality_checked=True, jg_key="BUY", prior_high20=99,
                  prior_rvol=2, atr_pct=2, dist_ema8_pct=1, dollar_volume_20=30e6, adx=26,
                  rs_ratio=1.2, rs_rank_vs_index=98, ret60_pct=14, ret60_percentile=98,
                  dist_sma50_pct=2, dist_sma200_pct=4, hma60_slope_pct=.1, cmf=.3, obv_slope=.4,
                  hma21_delta_pct=.1, hma55_delta_pct=.1, weekly_trend_context="UPTREND")
    plan = dict(plan_entry=100, plan_stop=96, plan_target1=108, plan_state="조건 확인")
    with patch("telegram_pipeline.swing.entry_plan", return_value=plan):
        first = rank_close([sample], DAY)[0]
        assert (first["strength_budget"], first["timing_budget"]) == (70, 100)
        assert rank_close([first], DAY)[0] == first
        scored = rank_close([sample], DAY, events={"XYZ": {"option_signal": True}})[0]
        result = annotate_decisions([scored], DAY)[0]
        assert result["decision"] == "BUY_CANDIDATE" and result["strength_budget"] == 75
        assert candidate_fields(result, DAY)["candidate_group"] == "매수 검토 · 옵션 수급"
        weak = rank_close([dict(sample, hma21_delta_pct=-1, obv_slope=-.2)], DAY)[0]
        assert weak["swing_block"] == "HULL 약세 확인" and weak["qbs_bucket"] != "BUY_NOW"


def test_watch_does_not_contaminate_buys_and_long_horizon_is_mature_only_on_day_60():
    dates = [d.date().isoformat() for d in pd.bdate_range(str(DAY), periods=61)]
    base = dict(playbook="돌파 준비", decision="WATCH", candidate_group="관찰 · 돌파 준비",
                score_version="swing-v3", qbs_score=75)
    watch = watch_sample([dict(base, ticker="A"), dict(base, ticker="B", qbs_score=90)])
    assert [w["ticker"] for w in watch] == ["B"]
    buy = dict(ticker="X", plan_state="조건 확인", score_version="swing-v3", playbook="신고가 돌파")
    prices = {(ticker, d): dict(Open=100, High=120, Low=80, Close=110 if i == 1 else 99)
              for ticker in ("SPY", "B", "X") for i, d in enumerate(dates)}
    first = track(DAY, [buy], calendar=dates[:1], watch=watch)
    assert first["summary"]["60"]["pending"] == 1
    final = track(date.fromisoformat(dates[-1]), [], first, calendar=dates, loader=lambda *_: prices)
    for h in HORIZONS:
        assert final["summary"][str(h)]["n"] == 1
    assert final["by_playbook"]["60"]["swing-v3 · 신고가 돌파"]["worst_drawdown"] == -10
    assert final["watch_stats"]["60"]["swing-v3 · 돌파 준비"]["n"] == 1


def test_offline_snapshot_comparison_costs_missing_and_no_future_fill(tmp_path):
    from tools.backtest_setups import backtest

    sample = dict(ticker="TEST", latest_bar_date=str(DAY), price=100, session_prev_close=100, chg=0,
                  decision="BUY_CANDIDATE", quality_checked=True, score_version="swing-v3",
                  playbook="재가속", rs_ratio=1.1, hma20_slope_pct=1, hma60_slope_pct=1,
                  hma21_delta_pct=-1, hma55_delta_pct=1)
    snapshot = tmp_path / "scan_rows_example_combined_merged.json"
    snapshot.write_text(json.dumps([sample]))
    prices = tmp_path / "bars.csv"
    prices.write_text("date,ticker,Open,High,Low,Close\n2026-12-23,SPY,100,102,98,101\n")
    assert backtest(tmp_path, prices, 10)[0]["missing"] == 1
    with prices.open("a") as f:
        f.write("2026-12-23,TEST,100,105,98,103\n")
    stats = backtest(tmp_path, prices, 10)
    assert len(stats) == 12 and {s["signal"] for s in stats} == {"재가속", "HMA 20/60"}
    assert stats[0]["mean"] == 2.9 and stats[0]["excess"] == 1.9
    assert stats[1]["n"] == 0 and stats[1]["pending"] == 1
    snapshot.write_text(json.dumps([sample, sample]))
    with pytest.raises(ValueError, match="Duplicate ticker"):
        backtest(tmp_path, prices, 10)


@pytest.mark.filterwarnings("ignore::pandas.errors.PerformanceWarning")
def test_history_to_scanner_row_to_ranking():
    from scripts.daily_scan_and_notify import _build_scanner_row

    bars = frame()[["Close", "High", "Low", "Volume"]].copy()
    bars["Open"] = bars.Close - .5
    bars["Volume"] = 1_000_000
    proxy = bars.copy()
    with patch("scripts.daily_scan_and_notify.close_history", return_value=(bars, "test")), \
         patch("scripts.daily_scan_and_notify.yf.Ticker"), \
         patch("indicators.fetch_spy", return_value=proxy), \
         patch("indicators.fetch_market_proxy", return_value=proxy):
        result = _build_scanner_row("TEST", bias_mode="default")
    assert result["ok"], result.get("detail")
    raw = dict(result["row"], quality_checked=True)
    ranked = rank_close([raw], DAY)[0]
    assert ranked["score_version"] == "swing-v3" and ranked["timing_budget"] == 100
    assert ranked["weekly_hma21_pct"] is not None and ranked["hma21_delta_pct"] == raw["hma21_delta_pct"]
    assert ranked["hull_phase"] != "미평가"
    json.dumps(ranked)
