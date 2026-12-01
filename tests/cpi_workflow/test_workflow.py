from collections import Counter
from datetime import datetime
from pathlib import Path
from threading import Barrier, Lock
import unittest
from unittest.mock import Mock, patch

from zhiyu_finance import jin10_market
from zhiyu_finance.config import MARKET_TZ, ROOT
from zhiyu_finance.cpi_review import MinuteBar, ReviewSnapshot, parse_task
from zhiyu_finance.cpi_workflow import PreparedReview, QuoteReply, ReviewTools, run_review
from zhiyu_finance.jin10_ingest import Jin10ReadTimeout


QUESTION = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"


class CpiWorkflowTest(unittest.TestCase):
    def setUp(self):
        data = (ROOT / "demo" / "fixtures" / "cpi_review.json").read_bytes()
        self.snapshot = ReviewSnapshot.model_validate_json(data)
        self.task = parse_task(QUESTION)
        self.quotes = {quote.code: quote for quote in self.snapshot.quotes}

    def test_quotes_and_news_can_run_in_parallel(self):
        self.task = parse_task("2026年11月美国CPI公布后30分钟，美元指数和现货黄金怎么走")
        barrier = Barrier(3, timeout=5)

        def read_quote(task, prepared, code):
            barrier.wait()
            return QuoteReply(series=self.quotes[code])

        def read_news(task, prepared):
            barrier.wait()
            return self.snapshot.news

        tools = ReviewTools(lambda task: PreparedReview(self.snapshot.event), read_quote, read_news)
        result = run_review(self.task, tools)
        self.assertEqual(result["route"], "cpi_review")
        self.assertIn("XAUUSD）+0.50%", result["answer"])
        self.assertLess(result["answer"].index("DXY）-0.30%"), result["answer"].index("XAUUSD）+0.50%"))
        self.assertEqual(len(result["sources"]), 1)

    def test_only_recoverable_instruments_retry_once(self):
        calls = Counter()
        lock = Lock()

        def read_quote(task, prepared, code):
            with lock:
                calls[code] += 1
                attempt = calls[code]
            if code == "XAUUSD" and attempt == 1:
                incomplete = self.quotes[code].model_copy(update={"klines": self.quotes[code].klines[:1]})
                return QuoteReply(series=incomplete)
            if code == "NQ":
                return QuoteReply(gap="模拟行情超时", retryable=True)
            return QuoteReply(series=self.quotes[code])

        read_news = Mock(return_value=self.snapshot.news)
        prepare = Mock(return_value=PreparedReview(self.snapshot.event))
        tools = ReviewTools(prepare, read_quote, read_news, retry_missing_window=True)
        result = run_review(self.task, tools)
        self.assertEqual(calls, {"XAUUSD": 2, "DXY": 1, "NQ": 2})
        read_news.assert_called_once()
        prepare.assert_called_once()
        self.assertIn("XAUUSD）+0.50%", result["answer"])
        self.assertIn("DXY）-0.30%", result["answer"])
        self.assertIn("NQ）证据不足。模拟行情超时", result["answer"])

    def test_conflicting_prices_and_unavailable_symbol_do_not_retry(self):
        quote = self.quotes["XAUUSD"].model_copy(deep=True)
        quote.klines.append(MinuteBar(time=quote.klines[0].time, close="4150.00"))
        readers = {
            "XAUUSD": QuoteReply(series=quote),
            "DXY": QuoteReply(series=self.quotes["DXY"]),
        }
        read_quote = Mock(side_effect=lambda task, prepared, code: readers[code])
        tools = ReviewTools(
            lambda task: PreparedReview(self.snapshot.event, {"NQ": "目录没有该品种"}),
            read_quote, lambda task, prepared: [], retry_missing_window=True)
        result = run_review(self.task, tools)
        self.assertEqual({call.args[2] for call in read_quote.call_args_list}, {"XAUUSD", "DXY"})
        self.assertEqual(read_quote.call_count, 2)
        self.assertIn("同一时间戳出现冲突价格", result["answer"])
        self.assertIn("NQ）证据不足。目录没有该品种", result["answer"])

    def test_unconfirmed_event_stops_before_data_tools(self):
        read_quote, read_news = Mock(), Mock()
        result = run_review(self.task, ReviewTools(lambda task: "日历缺少目标事件", read_quote, read_news))
        self.assertEqual(result["route"], "refusal")
        self.assertIn("日历缺少目标事件", result["answer"])
        read_quote.assert_not_called()
        read_news.assert_not_called()


class Jin10WorkflowTest(unittest.TestCase):
    def test_live_timeout_retries_the_same_quote(self):
        task = parse_task("2026年11月美国CPI公布后30分钟，现货黄金怎么走")
        event_row = {"title": "美国11月未季调CPI年率", "pub_time": "2026-11-29 20:30", "actual": "3.1"}
        quote = {"code": "XAUUSD", "name": "现货黄金", "klines": [
            {"time": "2026-11-29T20:29:00+08:00", "close": "4180.00"},
            {"time": "2026-11-29T20:59:00+08:00", "close": "4200.90"},
        ]}
        with patch.object(jin10_market, "load_token", return_value="test-only"), \
             patch.object(jin10_market, "Jin10") as jin, \
             patch.object(jin10_market, "quote_catalog", return_value={"XAUUSD": "现货黄金"}), \
             patch.object(jin10_market, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 29, 21, 15, tzinfo=MARKET_TZ)
            jin.return_value.tool_data.side_effect = [[event_row], Jin10ReadTimeout("测试超时"), quote]
            result = jin10_market.live_review(task, Path("unused"))
        calendar, first, second = jin.return_value.tool_data.call_args_list
        self.assertEqual(calendar.args, ("list_calendar", {}))
        self.assertEqual(first, second)
        self.assertIn("XAUUSD）+0.50%", result["answer"])
        self.assertEqual(jin.call_count, 3)


if __name__ == "__main__":
    unittest.main()
