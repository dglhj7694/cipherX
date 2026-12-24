from datetime import date, datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from scripts.daily_session import daily_target, fallback_target, manual_resend_target, should_run
from scripts.market_clock import NY
from telegram_pipeline.daily_report import changes, market_lines, daily_summary
from telegram_pipeline.publisher import previous_close, published_close_for_resend
from telegram_pipeline.sender import send_daily_once

DAY = date(2026, 12, 22)


class DailySessionTest(unittest.TestCase):
    def test_summer_winter_and_late_schedule(self):
        for month, utc in [(7, 20), (12, 21)]:
            for minute in (14, 15):
                at = datetime(2026, month, 22, utc, minute, tzinfo=timezone.utc)
                self.assertEqual(daily_target(at), at.date() if minute == 15 else None)
        self.assertEqual(daily_target(datetime(2026, 12, 23, 9, 29, tzinfo=NY)), DAY)
        self.assertIsNone(daily_target(datetime(2026, 12, 23, 9, 30, tzinfo=NY)))

    def test_holidays_weekend_and_manual(self):
        self.assertIsNone(daily_target(datetime(2026, 12, 25, 16, 15, tzinfo=NY)))
        self.assertIsNone(daily_target(datetime(2026, 12, 26, 1, tzinfo=NY)))
        self.assertEqual(daily_target(datetime(2026, 12, 19, 2, tzinfo=NY)), date(2026, 12, 18))
        self.assertEqual(daily_target(datetime(2026, 11, 27, 16, 15, tzinfo=NY)), date(2026, 11, 27))
        self.assertEqual(daily_target(datetime(2026, 12, 26, 1, tzinfo=NY), manual=True), date(2026, 12, 24))

    def test_recovery_slots_and_external_trigger(self):
        for hour, minute in ((17, 17), (18, 17)):
            at = datetime(2026, 12, 22, hour, minute, tzinfo=NY)
            self.assertEqual(daily_target(at), DAY)
        branch = "ops/close-fallback-2026-12-22"
        self.assertEqual(fallback_target(DAY, branch, "2026-12-22\n"), DAY)
        self.assertIsNone(fallback_target(DAY, branch, ""))
        self.assertIsNone(fallback_target(DAY, branch, "2026-12-21"))
        self.assertIsNone(fallback_target(DAY, "main", str(DAY)))
        self.assertIsNone(fallback_target(DAY, "ops/close-fallback-2026-12-21", str(DAY)))
        self.assertIsNone(fallback_target(None, branch, str(DAY)))

    def test_duplicate_guard(self):
        snapshot = dict(market_date=str(DAY), briefing_refs=dict(combined_universe=True))
        self.assertFalse(should_run(DAY, snapshot))
        self.assertTrue(should_run(DAY, None))
        self.assertTrue(should_run(DAY, dict(snapshot, market_date="2026-12-21")))
        with self.assertRaises(RuntimeError):
            should_run(DAY, dict(snapshot, market_date="2026-12-23"))
        with self.assertRaises(RuntimeError):
            should_run(DAY, dict(snapshot, briefing_refs={}))
        with patch.dict(os.environ, DAILY_MARKET_DATE=str(DAY)), patch(
            "telegram_pipeline.publisher.latest_snapshot", return_value=(snapshot, "blob")
        ), self.assertRaisesRegex(RuntimeError, "duplicate"):
            previous_close(DAY)

    def test_explicit_resend_preserves_automatic_guard_and_history(self):
        branch = f"ops/manual-rescan-{DAY}"
        self.assertEqual(manual_resend_target(DAY, branch, str(DAY)), DAY)
        self.assertIsNone(manual_resend_target(DAY, branch, "2026-12-21"))
        self.assertIsNone(manual_resend_target(DAY, f"ops/close-fallback-{DAY}", str(DAY)))
        snapshot = dict(market_date=str(DAY), briefing_refs=dict(combined_universe=True,
                                                                  performance={"days": {str(DAY): []}}))
        self.assertFalse(should_run(DAY, snapshot))
        self.assertTrue(should_run(DAY, snapshot, resend=True))
        with self.assertRaises(RuntimeError):
            should_run(DAY, None, resend=True)
        with self.assertRaises(RuntimeError):
            should_run(DAY, dict(snapshot, market_date="2026-12-21"), resend=True)
        with patch("telegram_pipeline.publisher.latest_snapshot", return_value=(snapshot, "blob")):
            self.assertEqual(published_close_for_resend(DAY), {"days": {str(DAY): []}})
            with self.assertRaises(RuntimeError):
                published_close_for_resend(date(2026, 12, 23))

    def test_overview_is_session_bound_and_optional(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "market_daily_briefing_core_1.txt"
            path.write_text("- 기준 세션: 2026.12.22 미국장 마감\n- S&P500 (SPY): 500\n- BTC: 10", encoding="utf8")
            self.assertNotIn("SPY", market_lines(tmp, date(2026, 12, 21)))
            self.assertEqual(market_lines(tmp, DAY), "S&P500 (SPY): 500")
            self.assertIn("SPY", daily_summary("title\nbody", DAY, [], {}, tmp))
            self.assertLessEqual(len(daily_summary("X\n"+"Z"*3470, DAY, [], {}, tmp)), 3500)
        self.assertIn("미확인", market_lines(None, DAY))

    def test_candidate_changes_exclude_missing_days(self):
        def cohort(tickers):
            return [{"ticker": t, "score_version": "v2"} for t in tickers]
        history = {str(DAY): cohort(["B", "C"])}
        self.assertEqual(changes(DAY, [], history), "")
        history["2026-12-21"] = cohort(["A", "B"])
        delta = changes(DAY, [{"ticker": "A", "decision_reason": "진입 대기"}], history)
        self.assertIn("B 2→1", delta)
        self.assertIn("신규 · C", delta)
        self.assertIn("A(진입 대기)", delta)

    @patch("telegram_pipeline.sender.time.sleep")
    @patch("telegram_pipeline.sender.requests.post")
    def test_three_messages_and_csv_or_visible_failure(self, post, sleep):
        accepted = Mock(ok=True, status_code=200)
        accepted.json.return_value = {"ok": True, "result": {"message_id": 88, "document": {"file_id": "receipt", "file_size": 10}}}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "stocks.csv"
            path.write_text("ticker\nABC")
            args = ("token", "chat", ["market", "setups", "risk"], path, str(DAY))
            post.return_value = accepted
            send_daily_once(*args)
            self.assertEqual([c.args[0].split("/")[-1] for c in post.call_args_list], ["sendMessage"] * 3 + ["sendDocument"])
            self.assertEqual([c.kwargs["data"]["text"] for c in post.call_args_list[:3]], args[2])
            post.reset_mock()
            post.side_effect = [accepted] * 3 + [requests.Timeout("do not log token")]
            with self.assertRaisesRegex(RuntimeError, "sendDocument delivery uncertain"):
                send_daily_once(*args)
            self.assertEqual(post.call_count, 4)
            post.reset_mock(side_effect=True)
            post.return_value = Mock(ok=False, status_code=400)
            post.return_value.json.return_value = {"ok": False, "error_code": 400}
            with self.assertRaisesRegex(RuntimeError, "rejected sendMessage"):
                send_daily_once(*args)
            post.assert_called_once()

    @patch("telegram_pipeline.sender.time.sleep")
    @patch("telegram_pipeline.sender.requests.post")
    def test_retry_only_the_rejected_attachment(self, post, sleep):
        def response(status, **body):
            r = Mock(ok=status == 200, status_code=status)
            r.json.return_value = body
            return r

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "stocks.csv"
            content = b"ticker\nABC"
            path.write_bytes(content)
            message = response(200, ok=True, result={"message_id": 1})
            document = response(200, ok=True, result={
                "message_id": 2, "document": {"file_id": "id", "file_size": len(content)}})
            post.side_effect = [
                message, message, message, requests.ConnectTimeout("secret"),
                response(429, ok=False, parameters={"retry_after": 3}), document,
            ]
            args = ("token", "chat", ["market", "setups", "risk"], path, str(DAY))
            send_daily_once(*args)
            self.assertEqual([c.args[0].split("/")[-1] for c in post.call_args_list],
                             ["sendMessage"] * 3 + ["sendDocument"] * 3)
            for call in post.call_args_list[3:]:
                self.assertEqual(call.kwargs["files"]["document"][1], content)
                self.assertEqual(call.kwargs["timeout"], 300)
            sleep.assert_called_with(3)
            for bad in (message, response(200, ok=True, result={
                    "message_id": 3, "document": {"file_id": "id", "file_size": 1}}),
                    requests.ReadTimeout("secret")):
                post.reset_mock()
                post.side_effect = [message] * 3 + [bad]
                with self.assertRaisesRegex(RuntimeError, "sendDocument delivery uncertain") as exc:
                    send_daily_once(*args)
                self.assertNotIn("secret", str(exc.exception))
                self.assertEqual(post.call_count, 4)
