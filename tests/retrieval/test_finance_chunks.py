import unittest

from zhiyu_finance.finance_chunks import event_chunks, news_heading, numbered_events


class StubTokenizer:
    """One token per character; enough to exercise the budget logic."""

    model_max_length = 512

    def __call__(self, text, add_special_tokens=False, verbose=False):
        return {"input_ids": list(range(len(text)))}


def hard_slice(text):
    return [text]


class NumberedEventTests(unittest.TestCase):
    def test_splits_consecutive_numbers(self):
        entries = numbered_events("1. 甲项内容。2. 乙项内容。3. 丙项内容。")
        self.assertEqual([entry.number for entry in entries], [1, 2, 3])
        self.assertEqual([entry.group for entry in entries], [1, 1, 1])
        self.assertEqual(entries[1].text, "乙项内容。")

    def test_rejects_gap_in_numbering(self):
        self.assertEqual(numbered_events("1. 甲项内容。3. 丙项内容。"), [])

    def test_rejects_single_item(self):
        self.assertEqual(numbered_events("1. 只有一条。"), [])

    def test_splits_next_group_after_short_list(self):
        entries = numbered_events("1. 甲。2. 乙。\n1. 丙。2. 丁。")
        self.assertEqual([entry.number for entry in entries], [1, 2, 1, 2])
        self.assertEqual([entry.group for entry in entries], [1, 1, 2, 2])

    def test_keeps_preamble_as_separate_chunk(self):
        entries = numbered_events("导语一句话。1. 甲项。2. 乙项。")
        self.assertEqual(entries[0].number, 0)
        self.assertEqual(entries[0].text, "导语一句话。")
        self.assertEqual([entry.number for entry in entries[1:]], [1, 2])


class HeadingTests(unittest.TestCase):
    def test_strips_inline_title_when_it_matches(self):
        self.assertEqual(news_heading("数据一览", "【数据一览】1. 甲。"), ("数据一览", "1. 甲。"))

    def test_keeps_heading_when_title_differs(self):
        self.assertEqual(news_heading("另一标题", "【数据一览】正文"), ("另一标题", "【数据一览】正文"))


class EventChunkTests(unittest.TestCase):
    def test_short_event_stays_whole(self):
        chunks = event_chunks("现货黄金收报 4182.60 美元/盎司，涨 0.35%。", StubTokenizer(), 90, hard_slice)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].text, "现货黄金收报 4182.60 美元/盎司，涨 0.35%。")

    def test_long_event_splits_on_sentence_boundaries(self):
        text = "。".join(["这是一句用于测试的话"] * 20) + "。"
        chunks = event_chunks(text, StubTokenizer(), 30, hard_slice)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk.text) <= 30 for chunk in chunks))
        # 拼接后除句间补的空格，内容一字不少。
        self.assertEqual("".join(chunk.text for chunk in chunks).replace(" ", ""),
                         text.replace(" ", ""))

    def test_numbered_events_keep_their_number(self):
        chunks = event_chunks("1. 甲项。2. 乙项。", StubTokenizer(), 90, hard_slice)
        self.assertEqual([chunk.number for chunk in chunks], [1, 2])


if __name__ == "__main__":
    unittest.main()
