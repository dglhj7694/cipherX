import os
from datetime import date
from unittest import TestCase
from unittest.mock import Mock, patch

from app_ui.pages import home_page
from telegram_pipeline.insights import enrich_close, entry_plan, profile_health, report_context
from telegram_pipeline.outcomes import measure, track
from telegram_pipeline.publisher import _upsert_file, previous_close


class CloseInsightsTests(TestCase):
    def test_theme_breadth_and_exclusions(self):
        rows = [dict(ticker=str(n), quality_checked=True, chg=2 if n < 6 else -1,
                     chg_5d=7 if n < 6 else -3, dist_sma20_pct=n-4, volume_ratio_20=2)
                for n in range(12)]
        rows.append(dict(ticker="BAD", quality_checked=False, chg=200))
        context = enrich_close(rows, {
            "강한 테마": ["0", "0", "1", "2", "3", "4", "BAD"],
            "약한 테마": list(map(str, range(6, 12))),
            "표본 부족": ["1", "2"],
            "누락 다수": list(map(str, range(30))),
            "TOP 워치리스트": list(map(str, range(7))),
        })
        self.assertEqual(context["breadth"]["count"], 12)
        self.assertEqual(context["breadth"]["advancing_pct"], 50)
        self.assertEqual([t["direction"] for t in context["themes"]], ["강세", "약세"])
        self.assertEqual(context["themes"][0]["count"], 5)
        self.assertNotIn("themes", rows[-1])
        self.assertIn("강한 테마", report_context(context, {}))

    def test_one_missing_profile_cannot_hide_in_aggregate(self):
        row = dict(ticker="EX", latest_bar_date="2026-12-21", price=10, session_prev_close=10, chg=0)
        sources = [{"primary_profile": "example", "rows": [row]}]
        day = date(2026, 12, 21)
        self.assertEqual(profile_health(sources, day, {})[0]["valid"], 1)
        with self.assertRaises(RuntimeError):
            profile_health(sources, day, {"example": 5})
        row["latest_bar_date"] = "2026-12-18"
        with self.assertRaises(RuntimeError):
            profile_health(sources, day, {})

    def test_no_proxy_or_missing_prices(self):
        row = dict(ticker="X", jg_key="BUY", price=10, strategies=[
            dict(id="p", direction="LONG", status="ACTIVE", implementation_level="proxy",
                 entry_price=10, stop_loss=9, target_1=13)])
        self.assertEqual(entry_plan(row)["plan_state"], "계획 보류")

    @patch("telegram_pipeline.insights.build_beginner_trade_guide")
    def test_plan_integrity(self, guide):
        guide.return_value = dict(direction="LONG", entry_price=100, stop_loss=98, target_1=103,
                                  target_2=102, strategy_label="demo", sizing_available=True,
                                  sizing_block_reason="", entry_reference="조건가")
        plan = entry_plan({"jg_key": "BUY"})
        self.assertEqual(plan["plan_rr"], 1.5)
        self.assertIsNone(plan["plan_target2"])
        guide.return_value["target_1"] = 101
        self.assertEqual(entry_plan({"jg_key": "BUY"})["plan_state"], "손익비 부족")
        guide.return_value["stop_loss"] = 110
        self.assertNotIn("plan_entry", entry_plan({"jg_key": "BUY"}))

    def test_raw_token_response(self):
        client = Mock()
        payload = {"sections": [], "market_date": "2026-12-21"}
        client.get.return_value.json.return_value = payload
        actual = home_page.fetch_digest_from_github(repo="org/repo", branch="data", token="test", session=client)
        self.assertEqual(actual, payload)
        self.assertEqual(client.get.call_args.kwargs["headers"]["Accept"], "application/vnd.github.raw+json")

    @patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_REPOSITORY": "org/repo"})
    @patch("telegram_pipeline.publisher.requests.get")
    def test_prior_snapshot_and_conflict(self, get):
        meta = Mock(status_code=200)
        meta.json.return_value = {"sha": "before"}
        data = Mock(status_code=200)
        data.json.return_value = {"market_date": "2026-12-21", "briefing_refs": {"performance": {"version": 1}}}
        get.side_effect = [meta, data, meta, data, meta]
        self.assertEqual(previous_close(date(2026, 12, 22)), ({"version": 1}, "before"))
        with self.assertRaisesRegex(RuntimeError, "newer"):
            previous_close(date(2026, 12, 18))
        with self.assertRaisesRegex(RuntimeError, "changed"):
            _upsert_file("org/repo", "data", "latest.json", "{}", "test", "test", expected_sha="other")


class OutcomeTests(TestCase):
    def setUp(self):
        from scripts.market_clock import calendars
        dates = calendars.get_calendar("NYSE").valid_days("2026-11-25", "2027-01-15")
        self.sessions = [d.date().isoformat() for d in dates]
        self.plan = dict(ticker="EX", plan_strategy="breakout", plan_state="조건 확인")
        self.bars = {}
        for i, day in enumerate(self.sessions):
            self.bars["EX", day] = dict(Open=100, High=150, Low=80, Close=100+i)
            self.bars["SPY", day] = dict(Open=50, High=53, Low=48, Close=51)
        self.loader = Mock(return_value=self.bars)

    def run_at(self, n, previous=None, plans=None):
        return track(date.fromisoformat(self.sessions[n]), plans or [], previous,
                     calendar=self.sessions[:n+1], loader=self.loader)

    def test_calendar_no_lookahead_and_immutable_replay(self):
        first = self.run_at(0, plans=[self.plan])
        self.loader.assert_not_called()
        self.assertEqual(first["summary"]["1"], {"n": 0, "pending": 1, "missing": 0})
        self.assertEqual(self.run_at(0, first), first)
        second = self.run_at(1, first, [self.plan])
        self.assertTrue(second["days"][self.sessions[1]][0]["repeat"])
        record = second["days"][self.sessions[0]][0]["results"]["1"]
        self.assertEqual(record["start"], "2026-11-27")
        self.assertEqual((record["gain"], record["excess"], record["mae"], record["mfe"]), (1, -1, -20, 50))
        self.assertEqual(first["days"][self.sessions[0]][0]["results"], {})
        self.assertEqual(self.run_at(4, first)["summary"]["5"]["n"], 0)
        self.assertEqual(self.run_at(5, first)["summary"]["5"]["mean"], 5)
        settled = self.run_at(20, first)
        self.assertEqual(settled["summary"]["20"]["excess"], 18)
        self.assertEqual(settled["by_strategy"]["20"]["breakout"]["win_pct"], 100)
        self.assertEqual(settled["ready"]["20"]["n"], 1)
        self.loader.reset_mock()
        self.assertEqual(self.run_at(20, settled), settled)
        self.loader.assert_not_called()
        with self.assertRaises(ValueError):
            self.run_at(1, settled)

    def test_missing_session_does_not_shift_exit_or_become_zero(self):
        first = self.run_at(0, plans=[self.plan])
        missing = self.bars.pop(("EX", self.sessions[3]))
        fifth = self.run_at(5, first)
        self.assertEqual(fifth["summary"]["5"], {"n": 0, "pending": 0, "missing": 1})
        self.bars["EX", self.sessions[3]] = missing
        sixth = self.run_at(6, fifth)
        self.assertEqual(sixth["summary"]["5"]["mean"], 5)
        self.bars["SPY", self.sessions[1]]["Open"] = 0
        self.assertIsNone(measure("EX", self.sessions[1:2], self.bars))

    def test_download_failure_is_visible(self):
        self.loader.side_effect = TimeoutError
        first = self.run_at(0, plans=[self.plan])
        self.assertEqual(self.run_at(1, first)["summary"]["1"]["missing"], 1)
