import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from demo.build_demo_db import build
from zhiyu_finance.config import EMBED_DIR
from zhiyu_finance.finance_rag import FinanceRag, date_scope

DAYS = ["2026-11-26", "2026-11-28", "2026-11-29"]
TODAY = date(2026, 11, 29)


class DateScopeTests(unittest.TestCase):
    def test_no_date_uses_the_last_seven_days(self):
        query, scope, gap = date_scope("沪指收盘报多少点", DAYS, TODAY)
        self.assertEqual(query, "沪指收盘报多少点")
        self.assertEqual(scope, DAYS)
        self.assertIn("无已同步记录", gap)

    def test_yesterday_is_resolved_against_utc8_today(self):
        query, scope, gap = date_scope("昨日沪指收盘报多少点", DAYS, TODAY)
        self.assertEqual(scope, ["2026-11-28"])
        self.assertIsNone(gap)
        self.assertNotIn("昨日", query)

    def test_explicit_iso_date_is_removed_from_the_query(self):
        query, scope, gap = date_scope("2026-11-28 沪指收盘报多少点", DAYS, TODAY)
        self.assertEqual(scope, ["2026-11-28"])
        self.assertEqual(query, "沪指收盘报多少点")
        self.assertIsNone(gap)

    def test_chinese_date_form_is_accepted(self):
        _, scope, _ = date_scope("11月28日沪指收盘报多少点", DAYS, TODAY)
        self.assertEqual(scope, ["2026-11-28"])

    def test_unsynced_date_yields_an_empty_scope(self):
        _, scope, _ = date_scope("前天沪指收盘报多少点", DAYS, TODAY)
        self.assertEqual(scope, [])

    def test_impossible_date_raises(self):
        with self.assertRaises(ValueError):
            date_scope("2026-02-30 沪指收盘报多少点", DAYS, TODAY)


@unittest.skipUnless(EMBED_DIR.is_dir(), f"需要嵌入模型目录 {EMBED_DIR}")
class DemoCorpusTests(unittest.TestCase):
    """Runs the real pipeline over the synthetic corpus; no token, no network."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.source = root / "demo.sqlite3"
        build(date(2026, 11, 30), cls.source)
        cls.rag = FinanceRag(source=cls.source, index=root / "demo_events.sqlite3")
        cls.stats = cls.rag.refresh()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_index_covers_every_synthetic_article(self):
        corpus = json.loads(
            (Path(__file__).resolve().parent.parent / "demo" / "fixtures" / "demo_corpus.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(self.stats["articles"], len(corpus["items"]))
        self.assertEqual(self.stats["dates"], ["2026-11-26", "2026-11-28", "2026-11-29"])

    def test_collection_brief_lists_members_and_the_missing_one(self):
        result = self.rag.answer("贵金属最近行情怎么样")
        self.assertEqual(result["route"], "glossary_brief")
        self.assertEqual(len(result["sources"]), 3)
        for expected in ("黄金", "白银", "铂金"):
            self.assertIn(expected, result["answer"])
        self.assertIn("证据不足：钯金", result["answer"])

    def test_numbered_question_returns_the_requested_item(self):
        result = self.rag.answer("重要财经数据一览第 2 条是什么")
        self.assertEqual(result["route"], "numbered_events")
        self.assertIn("4.80%", result["answer"])
        self.assertNotIn("5.20%", result["answer"])

    def test_release_question_reports_the_gap_to_expectations(self):
        result = self.rag.answer("美国11月CPI同比实际值比预期差多少")
        self.assertEqual(result["route"], "release")
        self.assertIn("3.10%", result["answer"])
        self.assertIn("低 0.1 个百分点", result["answer"])

    def test_report_subjects_are_answered_separately(self):
        result = self.rag.answer("公司公告汇总里中国石油和中国石化各自有什么消息")
        self.assertEqual(result["route"], "report_subjects")
        self.assertEqual(len(result["sources"]), 2)

    def test_missing_day_is_refused_without_guessing(self):
        result = self.rag.answer("2026-11-27 沪指收盘报多少点")
        self.assertEqual(result["route"], "refusal")
        self.assertIn("没有已同步的新闻", result["answer"])
        self.assertIn("2026-11-29", result["answer"])

    def test_uncovered_member_is_refused_instead_of_quoting_a_sibling(self):
        result = self.rag.answer("2026-11-29 钯金收盘价是多少")
        self.assertEqual(result["route"], "refusal")
        self.assertIn("钯金", result["answer"])
        self.assertNotIn("4182.60", result["answer"])

    def test_exhaustive_request_is_refused(self):
        result = self.rag.answer("把这几天所有快讯逐条列出来")
        self.assertEqual(result["route"], "refusal")

    def test_synthetic_rows_point_outside_the_real_feed(self):
        with self.rag.source.open("rb") as handle:
            payload = handle.read()
        self.assertIn(b"example.invalid", payload)
        self.assertNotIn(b"jin10.com", payload)


if __name__ == "__main__":
    unittest.main()
