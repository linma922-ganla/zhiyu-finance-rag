from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from zhiyu_finance import jin10_market
from zhiyu_finance.cpi_review import (MinuteBar, ReviewSnapshot, answer_cpi_review,
                                     parse_task, summarize)
from zhiyu_finance.config import MARKET_TZ, ROOT
from zhiyu_finance.finance_rag import FinanceRag
from zhiyu_finance.jin10_ingest import SyncError


QUESTION = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"
FIXTURE = ROOT / "demo" / "fixtures" / "cpi_review.json"


class CpiReviewTest(unittest.TestCase):
    def test_normal_cpi_comparison_keeps_existing_route(self):
        for question in ("美国11月CPI同比实际值比预期差多少",
                         "美国11月CPI公布后，实际值比预期差多少"):
            self.assertIsNone(answer_cpi_review(question, Path("unused")))

    def test_demo_uses_snapshot_even_if_live_is_enabled(self):
        with patch.dict("os.environ", {"ZHIYU_CPI_LIVE": "1", "ZHIYU_CPI_SNAPSHOT": "missing"}), \
             patch.object(jin10_market, "live_review") as live:
            result = FinanceRag(demo=True).answer(QUESTION)
        live.assert_not_called()
        self.assertEqual(result["route"], "cpi_review")
        self.assertIn("合成演示数据", result["answer"])
        self.assertIn("XAUUSD）+0.50%", result["answer"])
        self.assertIn("DXY）-0.30%", result["answer"])
        self.assertIn("NQ）证据不足", result["answer"])
        self.assertEqual(len(result["sources"]), 1)

    def test_unresolved_date_and_gold_type_require_clarification(self):
        for question, message in (
            ("美国CPI公布后半小时，现货黄金怎么走？", "所属年月"),
            ("2026-11-29 美国CPI公布后30分钟，黄金和纳指期货怎么走？", "确认这些品种"),
            ("2026年11月美国核心CPI公布后30分钟，现货黄金怎么走？", "整体 CPI"),
            ("2026年11月美国CPI公布后90分钟，现货黄金怎么走？", "1 至 60 分钟"),
        ):
            with self.subTest(question=question):
                result = answer_cpi_review(question, Path("unused"), demo=True)
                self.assertEqual(result["route"], "refusal")
                self.assertIn(message, result["answer"])

    def test_snapshot_scope_requires_period_and_date_to_match(self):
        result = answer_cpi_review("2026年11月美国CPI在2026-11-28公布后30分钟，现货黄金怎么走",
                                   Path("unused"), demo=True)
        self.assertEqual(result["route"], "refusal")
        self.assertIn("没有所问", result["answer"])

    def test_formal_mode_defaults_to_local_data_and_obeys_snapshot(self):
        with patch.dict("os.environ", {"ZHIYU_CPI_SNAPSHOT": "", "ZHIYU_CPI_LIVE": "0"}):
            self.assertIn("正式复盘需要一份 CPI 快照",
                          answer_cpi_review(QUESTION, Path("unused"))["answer"])
        with patch.dict("os.environ", {"ZHIYU_CPI_SNAPSHOT": str(FIXTURE), "ZHIYU_CPI_LIVE": "1"}):
            self.assertEqual(answer_cpi_review(QUESTION, Path("unused"))["route"], "cpi_review")

    def test_snapshot_requires_the_supported_cpi_series(self):
        snapshot = ReviewSnapshot.model_validate_json(FIXTURE.read_bytes()).model_dump()
        snapshot["event"]["indicator"] = "us_core_cpi_yoy"
        with self.assertRaises(ValidationError):
            ReviewSnapshot.model_validate(snapshot)

    def test_wrong_timestamp_or_invalid_price_rejected(self):
        for stamp, close in (
            ("2026-11-29T20:29:00", "4180"),
            ("2026-11-29T20:29:30+08:00", "4180"),
            ("1795955340000", "4180"),
            ("2026-11-29T20:29:00+08:00", "0"),
            ("2026-11-29T20:29:00+08:00", "NaN"),
        ):
            with self.subTest(stamp=stamp, close=close), self.assertRaises(ValidationError):
                MinuteBar(time=stamp, close=close)

    def test_stale_bar_does_not_stand_in_for_missing_endpoint(self):
        snapshot = ReviewSnapshot.model_validate_json(FIXTURE.read_bytes())
        snapshot.quotes[0].klines[1] = MinuteBar(time="2026-11-29T12:58:00Z", close="4200.90")
        result = summarize(parse_task(QUESTION), snapshot)
        self.assertIn("XAUUSD）证据不足", result["answer"])
        self.assertIn("DXY）-0.30%", result["answer"])
        self.assertNotIn("+0.50%", result["answer"])

    def test_conflicting_endpoint_is_not_used(self):
        snapshot = ReviewSnapshot.model_validate_json(FIXTURE.read_bytes())
        snapshot.quotes[0].klines.append(MinuteBar(time="2026-11-29T12:59:00Z", close="4100.00"))
        result = summarize(parse_task(QUESTION), snapshot)
        self.assertIn("同一时间戳出现冲突价格", result["answer"])
        self.assertIn("DXY）-0.30%", result["answer"])


class Jin10CpiReviewTest(unittest.TestCase):
    ROW = {"title": "美国11月未季调CPI年率", "pub_time": "2026-11-29 20:30",
           "actual": "3.10", "consensus": "3.20"}
    NOW = datetime(2026, 11, 29, 21, 15, tzinfo=MARKET_TZ)

    def test_calendar_filters_core_and_unpublished_and_disambiguates(self):
        task = parse_task(QUESTION)
        core = {**self.ROW, "title": "美国11月核心CPI年率"}
        missing = {**self.ROW, "actual": None}
        future = {**self.ROW, "pub_time": "2026-11-29 22:00"}
        self.assertIsNone(jin10_market.find_release([core, missing, future], task, self.NOW))
        actual_only = jin10_market.find_release([{**self.ROW, "consensus": "--"}], task, self.NOW)
        self.assertIsNotNone(actual_only)
        self.assertIsNone(actual_only.consensus)
        other = {**self.ROW, "pub_time": "2026-11-29 20:31"}
        with self.assertRaises(SyncError):
            jin10_market.find_release([self.ROW, other], task, self.NOW)

    def test_window_end_is_the_request_anchor_and_bad_symbols_are_isolated(self):
        quotes = {"code": "XAUUSD", "name": "现货黄金",
                  "klines": [{"time": int(datetime(2026, 11, 29, 20, minute, tzinfo=MARKET_TZ).timestamp()),
                              "close": close} for minute, close in ((59, "4200.90"), (29, "4180.00"))]}
        with patch.object(jin10_market, "load_token", return_value="test-only"), \
             patch.object(jin10_market, "Jin10") as jin, \
             patch.object(jin10_market, "quote_catalog", return_value={
                 "XAUUSD": "现货黄金", "DXY": "纳斯达克指数"}), \
             patch.object(jin10_market, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.NOW
            jin.return_value.tool_data.side_effect = [[self.ROW], quotes]
            result = jin10_market.live_review(parse_task(QUESTION), Path("unused"))
        expected_time = int(datetime(2026, 11, 29, 20, 59, tzinfo=MARKET_TZ).timestamp())
        self.assertEqual(jin.return_value.tool_data.call_args_list[1].args,
                         ("get_kline", {"code": "XAUUSD", "time": expected_time, "count": 31}))
        self.assertEqual(jin.return_value.tool_data.call_count, 2)
        self.assertIn("XAUUSD）+0.50%", result["answer"])
        self.assertIn("目录的名称与所问口径无法确认", result["answer"])
        self.assertIn("当前品种目录未提供该代码", result["answer"])

    def test_old_event_stops_before_requesting_bars(self):
        with patch.object(jin10_market, "load_token", return_value="test-only"), \
             patch.object(jin10_market, "Jin10") as jin, \
             patch.object(jin10_market, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 1, 0, tzinfo=MARKET_TZ)
            jin.return_value.tool_data.return_value = [self.ROW]
            result = jin10_market.live_review(parse_task(QUESTION), Path("unused"))
        jin.return_value.tool_data.assert_called_once_with("list_calendar", {})
        self.assertIn("24 小时回溯范围", result["answer"])


if __name__ == "__main__":
    unittest.main()
