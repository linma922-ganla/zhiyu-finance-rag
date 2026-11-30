import unittest

from finance_news import (canonical_news_query, match_news_brief, named_collection_targets,
                          news_sentences)
from finance_rag import release_difference


def row(identifier, title, text, market_date="2026-11-28", feed="news"):
    return {
        "id": identifier, "feed": feed, "title": title, "text": text,
        "published_at": f"{market_date}T18:00:00+08:00", "market_date": market_date,
        "source_url": f"https://example.invalid/{identifier}",
    }


class ReleaseDifferenceTests(unittest.TestCase):
    def test_lower_than_expected_is_reported_with_unit(self):
        self.assertEqual(release_difference("3.10%", "3.20%", "市场预期"),
                         "实际值比市场预期低 0.1 个百分点。")

    def test_higher_than_prior_keeps_plain_unit(self):
        self.assertEqual(release_difference("5.4", "5.0", "前值"), "实际值比前值高 0.4。")

    def test_equal_values_report_no_change(self):
        self.assertEqual(release_difference("2.5", "2.5", "前值"), "实际值与前值持平。")

    def test_different_units_are_not_subtracted(self):
        self.assertIsNone(release_difference("3.1", "3.2美元", "市场预期"))


class TargetTests(unittest.TestCase):
    def test_bare_member_without_aliases_is_still_recognised(self):
        targets = named_collection_targets("昨日钯金收盘价是多少")
        self.assertEqual([name for name, _ in targets], ["钯金"])

    def test_member_pattern_does_not_match_a_sibling_metal(self):
        (_, pattern), = named_collection_targets("昨日钯金收盘价是多少")
        self.assertFalse(pattern.search("现货黄金收报 4182.60 美元/盎司"))

    def test_generic_word_question_names_no_member(self):
        self.assertEqual(named_collection_targets("最近有什么消息"), [])


class NewsBriefTests(unittest.TestCase):
    def test_regional_brief_lists_numbered_updates(self):
        rows = [row("d1", "中东局势跟踪（11月28日）",
                    "1. 伊朗方面表示，霍尔木兹海峡通行正常。2. 美方称，将继续推进相关谈判。"
                    "3. 多家媒体报道，地区航班已部分恢复。")]
        result = match_news_brief("中东最近发生了什么", rows)
        self.assertIsNotNone(result)
        self.assertEqual(result["route"], "news_brief")
        self.assertEqual(len(result["sources"]), 3)
        self.assertIn("霍尔木兹", result["answer"])

    def test_launch_date_is_computed_from_publication_year(self):
        rows = [row("d2", "香港黄金中央清算系统将启用",
                    "香港特区政府宣布，香港黄金中央清算系统将于明年首季正式启用。",
                    market_date="2026-11-26", feed="flash")]
        result = match_news_brief("香港黄金中央清算系统什么时候启用", rows)
        self.assertIsNotNone(result)
        self.assertIn("2027 年第一季度", result["answer"])

    def test_unrelated_question_returns_nothing(self):
        self.assertIsNone(match_news_brief("如何申请退款", []))

    def test_sentences_keep_numbered_items_readable(self):
        sentences = news_sentences(row("d3", "标题", "【标题】1. 甲项。2. 乙项。"))
        self.assertIn("甲项。", sentences)
        self.assertIn("乙项。", sentences)
        self.assertTrue(all(sentence.strip() for sentence in sentences))


class CanonicalQueryTests(unittest.TestCase):
    def test_transliterated_name_is_unified(self):
        self.assertEqual(canonical_news_query("川普表示将加征关税"), "特朗普表示将加征关税")
        self.assertEqual(canonical_news_query("Trump 签署法案"), "特朗普 签署法案")


if __name__ == "__main__":
    unittest.main()
