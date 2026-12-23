from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from scripts.daily_scan_and_notify import _sufficient_coverage
from scripts.quote_retry import MissingDailyClose, close_history, retry_cache_lock
from unittest.mock import Mock, patch
from scripts.market_clock import NY, in_window, last_close
from scripts.realtime_premarket_scan import premarket_bars, verify_premarket_shards
from telegram_pipeline.decisions import annotate_decisions, price_error, short_report, snapshot_cards
from telegram_pipeline.scan_taxonomy import _superseded

DAY = date(2026, 12, 21)


class ScannerQualityTest(unittest.TestCase):
    @patch("scripts.quote_retry.time.sleep")
    def test_lock_retry_is_bounded(self, sleep):
        fetch = Mock(side_effect=[RuntimeError("database is locked"), 42])
        self.assertEqual(retry_cache_lock(fetch)(), 42)
        sleep.assert_called_once_with(0.25)
        for cause, calls in (("database is locked", 3), ("bad ticker", 1)):
            fail = Mock(side_effect=RuntimeError(cause))
            with self.assertRaises(RuntimeError):
                retry_cache_lock(fail)()
            self.assertEqual(fail.call_count, calls)

    def test_only_missing_completed_close_is_reconstructed(self):
        index = pd.DatetimeIndex(["2026-12-18", "2026-12-21"], tz=NY)
        adjusted = pd.DataFrame({"Close": [10., float("nan")], "Volume": [100, 200]}, index=index)
        raw = adjusted.assign(Open=10., High=12., Low=9., Dividends=0.)
        raw["Adj Close"] = adjusted.Close
        metadata = dict(symbol="ABC", currency="USD", regularMarketPrice=11.,
                        regularMarketTime=datetime(2026, 12, 21, 16, 0, 2, tzinfo=NY),
                        regularMarketDayHigh=12., regularMarketDayLow=9., regularMarketVolume=200)

        def load(other=raw, **overrides):
            quote = Mock(history_metadata={**metadata, **overrides})
            quote.history.side_effect = [adjusted, other]
            return close_history(quote, "ABC", "2y", DAY)

        restored, source = load()
        self.assertEqual(source, "regular_market_close")
        self.assertEqual(restored.Close.tolist(), [10., 11.])
        self.assertEqual(restored.iloc[-1]["Open"], 10.)
        self.assertTrue(pd.isna(adjusted.Close.iloc[-1]))
        quote = Mock()
        quote.history.return_value = restored
        self.assertEqual(close_history(quote, "ABC", "2y", DAY)[1], "daily")
        quote.history.assert_called_once()
        for mismatch in (dict(symbol="OTHER"), dict(currency="CAD"),
                         dict(regularMarketPrice=13.), dict(regularMarketVolume=201),
                         dict(regularMarketTime=datetime(2026, 12, 21, 15, 59, tzinfo=NY)),
                         dict(regularMarketTime=datetime(2026, 12, 18, 16, 0, tzinfo=NY)),
                         dict(regularMarketTime=datetime(2026, 12, 21, 17, 0, tzinfo=NY))):
            with self.subTest(mismatch=mismatch), self.assertRaises(MissingDailyClose):
                load(**mismatch)
        for bad in (raw.assign(Dividends=1.), raw.assign(Close=10.1), raw.iloc[:-1],
                    raw.assign(**{"Adj Close": [8., float("nan")]})):
            with self.assertRaises(MissingDailyClose):
                load(bad)

    def test_clock(self):
        self.assertFalse(in_window(datetime(2026, 12, 25, 10, tzinfo=NY), "early_session"))
        self.assertEqual(last_close(datetime(2026, 12, 25, 16, tzinfo=NY)), date(2026, 12, 24))
        self.assertFalse(in_window(datetime(2026, 11, 27, 13, tzinfo=NY), "early_session"))
        self.assertTrue(in_window(datetime(2026, 11, 27, 13, tzinfo=NY), "post_close"))
        for month, hour in ((12, 15), (7, 14)):
            now = datetime.fromisoformat(f"2026-{month:02}-21T{hour}:00:00+00:00")
            self.assertTrue(in_window(now, "early_session"))
            self.assertFalse(in_window(now, "pre_market"))
        self.assertEqual(last_close(datetime(2026, 12, 21, 9, tzinfo=NY)), date(2026, 12, 18))

    def test_premarket_bars(self):
        now = datetime(2026, 12, 21, 7, 1, tzinfo=NY)
        index = pd.DatetimeIndex(["2026-12-18 19:55", "2026-12-21 03:55", "2026-12-21 04:00",
                                  "2026-12-21 07:00", "2026-12-21 07:00", "2026-12-21 07:05"],
                                 tz=NY).tz_convert("UTC")
        data = pd.DataFrame({k: range(1, 7) for k in ("Open", "Close", "High", "Low", "Volume")}, index=index)
        self.assertEqual(premarket_bars(data, now).Close.tolist(), [3, 5])
        self.assertTrue(premarket_bars(data.iloc[:3], now).empty)
        self.assertTrue(premarket_bars(data.tz_localize(None), now).empty)

    def test_incomplete_shards(self):
        now = datetime(2026, 12, 21, 7, tzinfo=NY)
        with TemporaryDirectory() as td:
            folder = Path(td)
            for i in range(2):
                meta = dict(shard_count=2, shard_index=i, run_at_kst=now.isoformat())
                (folder / f"run_meta_shard{i}.json").write_text(json.dumps(meta))
                (folder / f"scan_rows_shard{i}.json").write_text("[]")
                if i == 0:
                    with self.assertRaises(RuntimeError):
                        verify_premarket_shards(folder, now)
            verify_premarket_shards(folder, now)
            with self.assertRaises(RuntimeError):
                verify_premarket_shards(folder, now.replace(day=22))

    def test_coverage_boundary(self):
        self.assertFalse(_sufficient_coverage(0, 0))
        self.assertFalse(_sufficient_coverage(79, 100))
        self.assertTrue(_sufficient_coverage(80, 100))

    def test_bad_quotes(self):
        row = dict(latest_bar_date=DAY.isoformat(), price=102, chg=2, session_prev_close=100)
        self.assertFalse(price_error(row, DAY))
        for override in (dict(price=0), dict(price=float("nan")), dict(chg=0),
                         dict(session_prev_close=None), dict(latest_bar_date="2026-12-18")):
            self.assertTrue(price_error(row | override, DAY))

    def test_direction_vs_candidate(self):
        row = dict(ticker="XYZ", price=102, chg=2, chg_5d=3, volume_ratio_20=2, dollar_volume_20=30e6,
                   jg_key="BUY", final_entry_eligible=True, qbs_bucket="BUY_NOW", qbs_rank=1)
        result = annotate_decisions([row], DAY)
        self.assertEqual(result[0]["decision"], "BUY_CANDIDATE")
        self.assertIn("XYZ", short_report(result, DAY, "종가"))
        for override in (dict(scan_taxonomy_primary="avoid"), dict(utbot_sell_last_date=str(DAY)),
                         dict(strategy_conflict_level="HIGH"), dict(final_entry_eligible=False),
                         dict(qbs_risk_flags="risk"), dict(jg_key="SELL"), dict(quality_checked=False)):
            item = annotate_decisions([row | override], DAY)[0]
            self.assertEqual(item["market_direction"], "STRONG")
            self.assertNotEqual(item["decision"], "BUY_CANDIDATE")
        self.assertEqual(annotate_decisions([row], DAY, "early_session")[0]["decision"], "WATCH")
        self.assertEqual(annotate_decisions([row | dict(chg=-1, chg_5d=-2)], DAY)[0]["decision"], "RISK")

    def test_dashboard_matches_decisions(self):
        from app_ui.pages import home_page
        row = dict(ticker="TEST", decision="RISK", market_direction="STRONG", chg=12.5,
                   volume_ratio_20=3, decision_reason="<warning>")
        cards = snapshot_cards([row])
        self.assertEqual([c["count"] for c in cards], [0, 1, 0])
        payload = {"briefing_refs": {"decision_cards": cards, "decision_summary": "report"}}
        digest = home_page.telegram_digest_from_payload(payload)
        markup = home_page._decision_cards_html(digest)
        self.assertIn("TEST", markup)
        self.assertIn("&lt;warning&gt;", markup)
        self.assertEqual(home_page.build_telegram_digest_message(payload), "report")

    def test_opposite_turn_dates(self):
        row = dict(utbot_buy_last_date=str(DAY), utbot_sell_last_date="2026-12-18")
        self.assertEqual(_superseded(row, DAY), {"UTBot_Sell"})
        self.assertFalse(_superseded(row | dict(utbot_sell_last_date=str(DAY)), DAY))
