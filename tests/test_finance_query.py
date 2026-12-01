import unittest

from zhiyu_finance.finance_news import collection_lookups
from zhiyu_finance.finance_query import (CONTEXT_NAMES, entities, find_lookups, read_glossary,
                           spelling_pattern, word_key)


class GlossaryTests(unittest.TestCase):
    def test_glossary_loads_with_expected_sections(self):
        data = read_glossary()
        self.assertEqual(len(data["entries"]), data["input_count"])
        self.assertTrue(data["news_topics"])

    def test_word_key_is_case_and_width_insensitive(self):
        self.assertEqual(word_key("  ＷＴＩ "), "wti")

    def test_ambiguous_short_names_are_not_resolved(self):
        lookup, _ = entities()
        for name in ("纳指", "中石油"):
            self.assertNotIn(word_key(name), lookup)

    def test_context_names_are_never_resolved(self):
        lookup, _ = entities()
        for name in CONTEXT_NAMES:
            self.assertNotIn(word_key(name), lookup)


class SpellingTests(unittest.TestCase):
    def test_spellings_of_one_index_share_an_entity(self):
        lookup, _ = entities()
        entity = lookup[word_key("上证综指")]
        self.assertEqual(entity.name, lookup[word_key("沪指")].name)
        for spelling in ("沪指", "上证指数", "上证综指", "上证综合", "沪综指"):
            self.assertIn(spelling, entity.spellings)

    def test_find_lookups_expands_to_every_spelling(self):
        lookups = find_lookups("昨日上证综指收盘报多少点")
        self.assertEqual(len(lookups), 1)
        spellings = [spelling for spelling, _ in lookups[0].queries]
        self.assertEqual(len(spellings), 6)
        self.assertIn("上海证券交易所综合股价指数", spellings)
        self.assertIn("昨日上证综指收盘报多少点", [query for _, query in lookups[0].queries])

    def test_product_suffix_blocks_spelling_expansion(self):
        # “上证指数ETF”说的是产品本身，不能把上证指数的别名当成同一主体扩写。
        names = [lookup.entity.name for lookup in find_lookups("上证指数ETF最近净值")]
        self.assertNotIn("上海证券交易所综合股价指数", names)

    def test_spelling_pattern_respects_ascii_boundaries(self):
        pattern = spelling_pattern(["WTI"])
        self.assertTrue(pattern.search("WTI 原油收报"))
        self.assertFalse(pattern.search("WTIQ 指数"))


class CollectionTests(unittest.TestCase):
    def test_precious_metals_expand_to_four_benchmarks(self):
        lookups = collection_lookups("贵金属最近行情怎么样")
        self.assertEqual([lookup.entity.name for lookup in lookups], ["黄金", "白银", "铂金", "钯金"])
        self.assertTrue(all(lookup.use_entity_pattern for lookup in lookups))

    def test_question_qualifiers_are_kept_in_every_variant(self):
        lookups = collection_lookups("昨日贵金属行情怎么样")
        self.assertTrue(all("昨日" in query for lookup in lookups for _, query in lookup.queries))

    def test_plain_topic_question_does_not_expand(self):
        self.assertEqual(collection_lookups("贵金属是什么"), [])


if __name__ == "__main__":
    unittest.main()
