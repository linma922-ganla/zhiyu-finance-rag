from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from zhiyu_finance.import_news import import_news
from zhiyu_finance.snapshot import SnapshotRag


class NewsImportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.root / "new.db"
        self.source = self.root / "input.jsonl"
        self.item = dict(published_at="2028-12-31T17:10:20Z", text="美油收盘价为 55.40 美元/桶。")

    def write(self, *items):
        self.source.write_text("\n".join(json.dumps(i, ensure_ascii=False) for i in items), encoding="utf-8")

    def test_jsonl_normalizes_market_day_deduplicates_and_preserves_independent_articles(self):
        self.write(self.item, dict(self.item, published_at="2029-01-01T01:10:20+08:00"),
                   dict(self.item, title="银价", text="现货白银收盘价为 27.34 美元/盎司。", feed="news"))
        report = import_news(self.source, self.out)
        self.assertEqual(report, {"articles": 2, "duplicates": 1, "days": 1})
        result = SnapshotRag(self.out).answer("2029-01-01 WTI收盘价")
        self.assertEqual(result["facts"][0]["value"], "55.40")
        self.assertTrue(result["sources"][0]["source_id"].startswith("local:"))
        self.assertIn("个人导入", result["answer"])
        self.assertEqual(SnapshotRag(self.out).answer("2028-12-31 WTI收盘价")["route"], "refusal")

    def test_csv_with_bom_quoted_comma_and_multiline_text(self):
        for label, newline in (("lf", "\n"), ("crlf", "\r\n")):
            with self.subTest(line_ending=label):
                source = self.root / f"{label}.csv"
                target = self.root / f"{label}.db"
                expected = "第一行,继续" + newline + "第二行"
                source.write_text(f'published_at,title,text{newline}2029-03-01T00:00:00+08:00,标题,"{expected}"{newline}',
                                  encoding="utf-8-sig", newline="")
                import_news(source, target)
                with closing(sqlite3.connect(target)) as db:
                    text, = db.execute("SELECT text FROM articles").fetchone()
                    self.assertEqual(text, expected)

    def test_bad_record_rolls_back_even_after_valid_data(self):
        for bad in [dict(self.item, published_at="2029-01-01"), dict(self.item, text=" "),
                    dict(self.item, feed="unknown"), dict(self.item, api_key="secret"),
                    dict(self.item, text="A\0B"), {}, []]:
            self.write(self.item, bad)
            with self.assertRaisesRegex(ValueError, "第 2 行") as caught:
                import_news(self.source, self.out)
            self.assertNotIn("secret", str(caught.exception))
            self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_no_overwrite_even_when_another_writer_wins_the_race(self):
        self.write(self.item)
        link = Path.hardlink_to

        def race(out, temp):
            out.write_bytes(b"existing")
            link(out, temp)

        with patch.object(Path, "hardlink_to", race), self.assertRaises(FileExistsError):
            import_news(self.source, self.out)
        with self.assertRaises(FileExistsError):
            import_news(self.source, self.out)
        self.assertEqual(self.out.read_bytes(), b"existing")

    def test_invalid_files_and_duplicate_columns(self):
        for name, data in [("a.jsonl", ""), ("b.jsonl", '{"text":"a","text":"b"}'),
                           ("c.jsonl", "invalid"), ("d.csv", "text,text,published_at\n"),
                           ("e.csv", "text,published_at,url\n"), ("a.txt", "test")]:
            with self.subTest(name):
                path = self.root / name
                path.write_text(data, encoding="utf-8")
                with self.assertRaises(ValueError):
                    import_news(path, self.out)
                self.assertFalse(self.out.exists())
