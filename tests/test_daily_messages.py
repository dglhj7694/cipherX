import os
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd
import requests

from scripts.daily_scan_and_notify import _cross_direction, _send_telegram_if_enabled
from telegram_pipeline.daily_messages import daily_messages
from telegram_pipeline.insights import enrich_close
from telegram_pipeline.sender import send_daily_once

DAY = date(2026, 12, 22)


def row(symbol, action="WATCH", **fields):
    values = dict(ticker=symbol, quality_checked=True, latest_bar_date=str(DAY), price=20, chg=1, chg_5d=2,
                  ret20_pct=3, strength_score=90, timing_score=72, score_version="swing-v2",
                  decision=action, decision_reason="평균 거래량 미달", market_direction="UP",
                  qbs_score=79, rvol=.68, dollar_volume_20=30_000_000, qbs_rank=1)
    return dict(values, **fields)


class DailyMessagesTests(TestCase):
    def test_three_reports_separate_watch_risk_and_no_data(self):
        rows = [row("ABC", ema21_bounce=True, macd_cross="상향", hull_turn_bull_last_date=str(DAY)),
                row("DEF", "RISK", decision_reason="약세 신호", dmi_cross="하향"),
                row("OLD", latest_bar_date="2026-12-21"), row("BAD", "NO_DATA", quality_checked=False)]
        pages = daily_messages(DAY, rows, {})
        self.assertEqual(len(pages), 3)
        for n, page in enumerate(pages, 1):
            self.assertIn(f"{n}/3", page)
            self.assertIn(str(DAY), page)
            self.assertNotIn("BAD", page)
            self.assertNotIn("OLD", page)
        self.assertIn("시장 지표 미확인", pages[0])
        self.assertIn("최종 매수 검토 0개", pages[1])
        self.assertIn("타이밍도 70점 이상 2개", pages[1])
        self.assertIn("위험 · 약세 신호", pages[1])
        self.assertNotIn("DEF", pages[1].split("🟡")[1])
        self.assertIn("HULL·MACD", pages[1])
        self.assertIn("DMI 하향 1개 · DEF", pages[2])
        self.assertNotIn("조건가", pages[1])

    def test_plan_ranking_threshold_and_performance_version(self):
        ready = dict(plan_state="조건 확인", plan_entry=20, plan_stop=19, plan_target1=22,
                     plan_target2=24, close_rr=2, risk_pct=5, defensive=True, timing_score=84)
        rows = [row("BBB", "BUY_CANDIDATE", qbs_rank=2, **ready), row("AAA", "BUY_CANDIDATE", **ready),
                row("CCC", timing_score=79)]
        stats = {"n": 4, "mean": 2, "win_pct": 75, "excess": 1.2}
        refs = dict(insights=enrich_close(rows, {}), performance={
            "by_version": {"1": {"swing-v2": stats}, "5": {"old": stats}},
            "days": {"2026-12-21": [{"ticker": "OLD"}], str(DAY): []}})
        _, setups, risk = daily_messages(DAY, rows, refs)
        self.assertIn("타이밍도 80점 이상 2개", setups)
        self.assertLess(setups.index("AAA"), setups.index("BBB"))
        self.assertIn("조건가 20.00 · 무효화 19.00 · 목표 22.00 / 24.00", setups)
        self.assertIn("1일 · 4건", risk)
        self.assertIn("5일 · 평가 가능한 표본 없음", risk)
        self.assertIn("모형이 달라", risk)
        self.assertNotIn("후보 제외 · OLD", risk)

    def test_sector_medians_and_large_bundle(self):
        rows = [row(f"S{i:02}", "BUY_CANDIDATE" if i < 10 else "WATCH", qbs_rank=i+1,
                    chg=i+1, ret20_pct=10+i, decision_reason="한글🚀"*500, plan_strategy="🚀"*500,
                    market_direction="STRONG", plan_state="조건 확인", plan_entry=20,
                    plan_stop=19, plan_target1=23) for i in range(60)]
        groups = {"전력/산업인프라": [r["ticker"] for r in rows[:5]]}
        info = enrich_close(rows, groups)
        self.assertEqual(info["themes"][0]["median_20d"], 12)
        pages = daily_messages(DAY, rows, {"insights": info})
        self.assertIn("+3.00% / +2.00% / +12.00%", pages[0])
        self.assertIn("S00", pages[1])
        self.assertIn("S59", pages[2])
        for page in pages:
            self.assertLessEqual(len(page.encode("utf-16-le")), 8192)

    def test_latest_bar_cross_only(self):
        frame = pd.DataFrame(dict(up=[True, False], down=[False, True]))
        self.assertEqual(_cross_direction(frame, "up", "down"), "하향")
        self.assertIsNone(_cross_direction(frame, "up", "absent"))

    @patch("telegram_pipeline.sender.time.sleep")
    @patch("telegram_pipeline.sender.requests.post")
    def test_preflight_and_partial_failure_no_replay(self, post, sleep):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "stocks.csv"
            path.write_text("ticker\nABC")
            for bad in (["one"], ["one", "two", ""], ["one", "two", "🚀"*2049]):
                with self.assertRaises(ValueError):
                    send_daily_once("key", "room", bad, path, str(DAY))
            post.assert_not_called()
            ok = Mock(ok=True, status_code=200)
            ok.json.return_value = {"ok": True, "result": {"message_id": 12}}
            post.side_effect = [ok, requests.ReadTimeout("uncertain")]
            with patch.dict(os.environ, TELEGRAM_BOT_TOKEN="key", TELEGRAM_CHAT_ID="room"):
                with self.assertRaisesRegex(RuntimeError, "delivery uncertain"):
                    _send_telegram_if_enabled(SimpleNamespace(dry_run=False, skip_telegram=False),
                        summary_text="dashboard", csv_path=path, scan_label="combined", run_at_kst=datetime.now(),
                        message_texts=["market", "setups", "risk"], daily_date=DAY)
            self.assertEqual([c.kwargs["data"]["text"] for c in post.call_args_list], ["market", "setups"])
