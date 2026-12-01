from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from tests.ingestion.freshness import coverage, publish_lag


class FreshnessMetricsTest(unittest.TestCase):
    def test_coverage_requires_sync_marker_and_queryable_chunk(self):
        complete, missing, unmarked = "2026-11-29", "2026-11-30", "2026-12-01"
        with TemporaryDirectory() as tmp:
            source, index = Path(tmp) / "source.db", Path(tmp) / "index.db"
            with closing(sqlite3.connect(source)) as db, db:
                db.executescript("""
                    CREATE TABLE sync_days(market_date);
                    CREATE TABLE articles(market_date,id,title,text);
                """)
                db.executemany("INSERT INTO sync_days VALUES (?)", [(complete,), (missing,)])
                db.executemany("INSERT INTO articles VALUES (?,?,?,?)", [
                    (complete, "listed", "新闻", ""), (complete, "no_details", "新闻", ""),
                    (missing, "blank", " ", ""), (unmarked, "hidden", "新闻", "")])
            with closing(sqlite3.connect(index)) as db, db:
                db.executescript("""
                    CREATE TABLE news_chunks(market_date, source_id, part);
                    CREATE TABLE event_details(source_id, part);
                    INSERT INTO event_details VALUES ('listed',0), ('listed',1), ('hidden',0);
                """)
                db.executemany("INSERT INTO news_chunks VALUES (?,?,?)", [
                    (complete, "listed", 0), (complete, "listed", 1),
                    (complete, "no_details", 0), (unmarked, "hidden", 0)])
            score = coverage(source, index, [complete, missing, unmarked],
                             [(complete, "A", ("listed",)), (missing, "A", ("listed",)),
                              (complete, "B", ("no_details",)), (unmarked, "C", ("hidden",))])
        self.assertEqual((score["marked_dates"], score["searchable_dates"]), (2, 1))
        self.assertEqual((score["covered_targets"], score["expected_targets"]), (1, 4))
        self.assertEqual((score["days"][0]["searchable"], score["days"][0]["stored"]), (1, 2))

    def test_lag_uses_timezones_and_flags_future_timestamps(self):
        observed = datetime.fromisoformat("2026-12-01T20:00:00+08:00")
        score = publish_lag(["2026-12-01T11:59:59Z", "2026-12-01T19:59:56+08:00",
                             "2026-12-01T20:00:01+08:00"], observed)
        self.assertEqual((score["sampled"], score["valid"], score["future_timestamps"]), (3, 2, 1))
        self.assertEqual(score["seconds"], {"p50": 1.0, "p95": 4.0})
