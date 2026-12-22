from datetime import date
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from telegram_pipeline.decisions import annotate_decisions, market_direction
from telegram_pipeline.final_buy_ranker import scored_sections
from telegram_pipeline.outcomes import track
from telegram_pipeline.swing import bar_features, rank_close, strength

DAY = date(2026, 12, 21)


def symbol(**changes):
    return dict(ticker="TEST", quality_checked=True, price=100, session_prev_close=98,
                chg=2.04, chg_5d=0, latest_bar_date=str(DAY), scan_status="ok", jg_key="BUY",
                hma60_slope_pct=.1, weekly_trend_context="UPTREND", dist_sma20_pct=3,
                dist_sma50_pct=5, dist_sma200_pct=10, dist_ema8_pct=1, atr_pct=2, adx=25,
                rs_ratio=1.1, rs_rank_vs_index=100, ret60_pct=10, ret60_percentile=100,
                cmf=.2, obv_slope=.8, volume_ratio_20=1.8, prior_rvol=1.5, prior_high20=99,
                dollar_volume_20=20_000_000) | changes


def plan(**changes):
    return dict(plan_state="조건 확인", plan_entry=100, plan_stop=96, plan_target1=108) | changes


class SwingTest(TestCase):
    def setUp(self):
        mock = patch("telegram_pipeline.swing.entry_plan", return_value=plan())
        self.plan = mock.start()
        self.addCleanup(mock.stop)

    def score(self, **updates):
        return annotate_decisions(rank_close([symbol(**updates)], DAY), DAY)[0]

    def test_breakout_does_not_use_current_bar_as_resistance(self):
        df = pd.DataFrame(dict(High=[200]+[99]*20+[107], Volume=[3000]+[100]*20+[150],
                               Low=[96]*22, Close=[100]*22, Open=[97]*22,
                               EMA21=[95]*21+[96], ATR=[2]*22))
        features = bar_features(df)
        self.assertEqual(features, dict(prior_high20=99, prior_rvol=1.5, ema21_bounce=True))
        self.assertEqual(self.score(**features)["setup"], "20일 돌파")
        self.assertEqual(self.score(prior_high20=100, ema21_bounce=True)["setup"], "EMA21 지지 반등")
        df.loc[10, "High"] = float("nan")
        self.assertIsNone(bar_features(df)["prior_high20"])
        self.assertIsNone(bar_features(df.iloc[-20:])["prior_rvol"])

    def test_correlated_signals_give_no_bonus(self):
        plain = self.score()
        stacked = self.score(hull_turn_bull_last_date=str(DAY), utbot_buy_last_date=str(DAY),
                             ema21_bounce=True, scan_score=999, final_entry_score=999, new_52w_closing_high=True)
        self.assertEqual(plain["decision"], "BUY_CANDIDATE")
        for k in ("strength_score", "timing_score", "qbs_score"):
            self.assertEqual(plain[k], 100)
            self.assertEqual(stacked[k], plain[k])
        self.assertEqual(strength(symbol(hma60_slope_pct=-1))["추세강도"], 0)
        self.assertEqual(self.score(prior_rvol=1.49, ema21_bounce=True)["decision"], "WATCH")

    def test_exclusions_are_not_overruled_by_score(self):
        for override in (dict(atr_pct=0), dict(quality_checked=False), dict(rs_ratio=1),
                         dict(dist_ema8_pct=6), dict(prior_rvol=None), dict(prior_high20=None),
                         dict(dollar_volume_20=19_999_999), dict(jg_key="SELL"), dict(chg_5d=17),
                         dict(utbot_sell_last_date=str(DAY)), dict(latest_bar_date="2026-12-18"),
                         dict(scan_taxonomy_risk_flags="gap_failure"), dict(strategy_conflict_level="HIGH")):
            with self.subTest(override):
                self.assertNotEqual(self.score(**override)["decision"], "BUY_CANDIDATE")
        self.assertEqual(self.score(jg_key="BUY", plan_state="조건 확인", qbs_rank=88)["qbs_rank"], 1)

    def test_stop_distance_and_rr_are_hard_checks_before_rounding(self):
        for p in (plan(plan_target1=105.9999), plan(plan_entry=99, plan_target1=105),
                  plan(plan_stop=91.99, plan_target1=120), plan(plan_state="진입 대기"),
                  plan(plan_entry=101), dict(plan_state="계획 보류")):
            self.plan.return_value = p
            self.assertNotEqual(self.score()["decision"], "BUY_CANDIDATE")
        self.plan.return_value = plan(plan_stop=92, plan_target1=112)
        self.assertEqual(self.score()["decision"], "BUY_CANDIDATE")

    def test_full_universe_ranking_and_stable_ties(self):
        rows = [symbol(ticker=f"X{i:02}") for i in range(35)]
        ranked = rank_close(rows[::-1], DAY)
        self.assertEqual(ranked[0]["qbs_rank"], 35)
        self.assertEqual(rank_close(ranked, DAY), ranked)
        shown = scored_sections(ranked)["qbs_buy_now"]
        self.assertEqual([x.ticker for x in shown], [r["ticker"] for r in rows[:20]])

    def test_weak_market_and_small_move(self):
        one = symbol(adx=10, cmf=-1)
        self.assertEqual(rank_close([one], DAY)[0]["qbs_bucket"], "BUY_NOW")
        weak = [symbol(ticker=str(i), chg=-2, session_prev_close=100/0.98,
                       dist_sma20_pct=-2, jg_key="SELL") for i in range(100)]
        self.assertNotEqual(rank_close([one]+weak, DAY)[0]["qbs_bucket"], "BUY_NOW")
        self.assertEqual(market_direction(symbol(chg=.2, session_prev_close=99.8, chg_5d=2, score_version="swing-v2")), "UP")

    def test_score_bands_use_frozen_signal(self):
        dates = [str(DAY), "2026-12-22"]
        base = track(DAY, [self.score()], calendar=dates[:1])
        quote = dict(Open=100, Low=99, High=103, Close=101)
        second = track(date.fromisoformat(dates[1]), [], base, calendar=dates,
                       loader=lambda *_: {(t, dates[1]): quote for t in ("TEST", "SPY")})
        self.assertEqual(second["by_version"]["1"]["swing-v2"]["n"], 1)
        self.assertEqual(second["by_score"]["1"]["swing-v2 · 90–100"]["n"], 1)
