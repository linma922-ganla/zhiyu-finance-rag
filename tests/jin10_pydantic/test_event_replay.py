import unittest
from unittest.mock import patch

from tests.jin10_pydantic.check_event_replay import capture, check_prices
from zhiyu_finance import jin10_market
from zhiyu_finance.config import ROOT
from zhiyu_finance.cpi_review import ReviewSnapshot, parse_task
from zhiyu_finance.cpi_workflow import PreparedReview, QuoteReply, ReviewTools, snapshot_review


class ReplayTests(unittest.TestCase):
    question = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"

    def setUp(self):
        self.snapshot = ReviewSnapshot.model_validate_json((ROOT / "demo/fixtures/cpi_review.json").read_bytes())
        self.task = parse_task(self.question)

    def test_capture_observes_final_bars_after_a_retry(self):
        series = {item.code: item for item in self.snapshot.quotes}
        attempts = []

        def quote(task, prepared, code):
            if code == "XAUUSD":
                attempts.append(code)
                if len(attempts) == 1:
                    return QuoteReply(gap="测试超时", retryable=True)
            return QuoteReply(series=series.get(code))

        def live(task, source):
            tools = ReviewTools(lambda t: PreparedReview(self.snapshot.event), quote,
                                lambda t, p: self.snapshot.news)
            return jin10_market.run_review(task, tools)

        with patch.object(jin10_market, "live_review", live):
            snapshot, online = capture(self.question)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(snapshot.news, self.snapshot.news)
        for result in (online, snapshot_review(self.task, snapshot)):
            self.assertEqual(check_prices(self.task, snapshot, result), ["XAUUSD", "DXY"])

    def test_oracle_detects_incorrect_return(self):
        result = snapshot_review(self.task, self.snapshot)
        result["answer"] = result["answer"].replace("+0.50%", "+0.05%")
        with self.assertRaisesRegex(ValueError, "XAUUSD"):
            check_prices(self.task, self.snapshot, result)

    def test_oracle_rejects_price_for_missing_symbol(self):
        result = snapshot_review(self.task, self.snapshot)
        result["answer"] = result["answer"].replace("（NQ）证据不足", "（NQ）+0.10%")
        with self.assertRaisesRegex(ValueError, "NQ"):
            check_prices(self.task, self.snapshot, result)
