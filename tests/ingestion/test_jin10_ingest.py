# -*- coding: utf-8 -*-
"""同步窗口、覆盖判定、已同步日标记与文案：都不需要联网。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from zhiyu_finance import jin10_ingest as ingest


def row(day: str, ident: str = "", feed: str = "flash") -> dict:
    ident = ident or f"{feed}-{day}"
    return {"id": ident, "feed": feed, "title": "", "text": "快讯",
            "published_at": f"{day}T10:00:00+08:00", "market_date": day,
            "source_url": f"https://jin10.com/{ident}"}


class RangeTest(unittest.TestCase):
    def test_one_day_means_today(self):
        self.assertEqual(ingest.resolve_range(date(2026, 11, 30), 1),
                         (date(2026, 11, 30), date(2026, 11, 30)))

    def test_seven_days_end_today_and_start_six_days_back(self):
        self.assertEqual(ingest.resolve_range(date(2026, 11, 30), 7),
                         (date(2026, 11, 24), date(2026, 11, 30)))

    def test_window_crosses_month_and_year_boundaries(self):
        self.assertEqual(ingest.resolve_range(date(2027, 1, 3), 7),
                         (date(2026, 12, 28), date(2027, 1, 3)))

    def test_explicit_date_wins_over_days(self):
        self.assertEqual(ingest.resolve_range(date(2026, 11, 30), 7, date(2026, 11, 20)),
                         (date(2026, 11, 20), date(2026, 11, 20)))

    def test_zero_or_negative_days_is_rejected(self):
        for days in (0, -3):
            with self.subTest(days=days), self.assertRaises(ValueError):
                ingest.resolve_range(date(2026, 11, 30), days)


class CoverageTest(unittest.TestCase):
    FIRST, LAST = date(2026, 11, 24), date(2026, 11, 30)

    def test_walking_past_the_window_covers_all_of_it(self):
        rows = {"flash": [row("2026-11-29")], "news": [row("2026-11-29", feed="news")]}
        stops = {"flash": "reached_earlier_date", "news": "reached_earlier_date"}
        self.assertEqual(ingest.earliest_covered(rows, stops, self.FIRST, self.LAST), self.FIRST)

    def test_server_end_limits_to_the_oldest_record(self):
        rows = {"flash": [row("2026-11-28"), row("2026-11-30")],
                "news": [row("2026-11-28", feed="news")]}
        stops = {"flash": "server_end", "news": "server_end"}
        self.assertEqual(ingest.earliest_covered(rows, stops, self.FIRST, self.LAST),
                         date(2026, 11, 28))

    def test_one_short_feed_holds_the_whole_window_back(self):
        rows = {"flash": [row("2026-11-28")], "news": [row("2026-11-30", feed="news")]}
        stops = {"flash": "server_end", "news": "server_end"}
        self.assertEqual(ingest.earliest_covered(rows, stops, self.FIRST, self.LAST),
                         date(2026, 11, 30))

    def test_empty_feed_proves_nothing(self):
        rows = {"flash": [], "news": [row("2026-11-30", feed="news")]}
        stops = {"flash": "server_end", "news": "server_end"}
        self.assertIsNone(ingest.earliest_covered(rows, stops, self.FIRST, self.LAST))

    def test_no_feeds_proves_nothing(self):
        self.assertIsNone(ingest.earliest_covered({}, {}, self.FIRST, self.LAST))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "jin10.sqlite3"
        self.stops = {"flash": "server_end", "news": "server_end"}

    def sync_days(self) -> list[str]:
        with closing(sqlite3.connect(self.db)) as connection, connection:
            return [record[0] for record in connection.execute(
                "SELECT market_date FROM sync_days ORDER BY 1")]

    def test_marks_only_from_the_proven_day(self):
        rows = [row("2026-11-28"), row("2026-11-30")]
        marked = ingest.store_articles(self.db, rows, date(2026, 11, 24), date(2026, 11, 30),
                                       self.stops, covered_from=date(2026, 11, 28))
        self.assertEqual(marked, 3)
        self.assertEqual(self.sync_days(), ["2026-11-28", "2026-11-29", "2026-11-30"])

    def test_unproven_run_marks_nothing(self):
        marked = ingest.store_articles(self.db, [], date(2026, 11, 24), date(2026, 11, 30),
                                       self.stops, covered_from=None)
        self.assertEqual(marked, 0)
        self.assertEqual(self.sync_days(), [])

    def test_single_day_window_marks_one_day(self):
        marked = ingest.store_articles(self.db, [row("2026-11-30")],
                                       date(2026, 11, 30), date(2026, 11, 30),
                                       self.stops, covered_from=date(2026, 11, 30))
        self.assertEqual(marked, 1)
        self.assertEqual(self.sync_days(), ["2026-11-30"])

    def test_rows_are_upserted_not_duplicated(self):
        ingest.store_articles(self.db, [row("2026-11-30", ident="shared")],
                              date(2026, 11, 30), date(2026, 11, 30),
                              self.stops, covered_from=date(2026, 11, 30))
        updated = row("2026-11-30", ident="shared")
        updated["text"] = "修订后的正文"
        ingest.store_articles(self.db, [updated], date(2026, 11, 30), date(2026, 11, 30),
                              self.stops, covered_from=date(2026, 11, 30))
        with closing(sqlite3.connect(self.db)) as connection, connection:
            rows = connection.execute("SELECT count(*), max(text) FROM articles").fetchone()
        self.assertEqual(rows, (1, "修订后的正文"))

    def test_coverage_note_survives_a_narrow_window(self):
        """A 7-day request answered back to 3 days must not claim 7."""
        ingest.store_articles(self.db, [row("2026-11-28"), row("2026-11-29"),
                                        row("2026-11-30")],
                              date(2026, 11, 24), date(2026, 11, 30),
                              self.stops, covered_from=date(2026, 11, 28))
        self.assertNotIn("2026-11-24", self.sync_days())
        self.assertNotIn("2026-11-27", self.sync_days())


class NeedsSyncTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "jin10.sqlite3"

    def test_missing_database_needs_sync(self):
        self.assertTrue(ingest.needs_sync(self.db))

    def test_empty_database_needs_sync(self):
        with closing(sqlite3.connect(self.db)) as connection, connection:
            ingest.prepare_db(connection)
        self.assertTrue(ingest.needs_sync(self.db))

    def test_yesterday_is_enough(self):
        from datetime import datetime, timedelta

        yesterday = (datetime.now(ingest.MARKET_TZ).date() - timedelta(days=1)).isoformat()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            ingest.prepare_db(connection)
            connection.execute("INSERT INTO sync_days VALUES (?, 'x', 'server_end', 'server_end')",
                               (yesterday,))
        self.assertFalse(ingest.needs_sync(self.db))

    def test_stale_database_needs_sync(self):
        with closing(sqlite3.connect(self.db)) as connection, connection:
            ingest.prepare_db(connection)
            connection.execute("INSERT INTO sync_days VALUES ('2020-01-01', 'x', 'server_end', 'server_end')")
        self.assertTrue(ingest.needs_sync(self.db))


class FormatTest(unittest.TestCase):
    def test_full_coverage_omits_the_shortfall_sentence(self):
        text = ingest.format_report({"from": "2026-11-28", "to": "2026-11-30",
                                     "covered_from": "2026-11-28", "days_marked": 3,
                                     "feeds": {"flash": {"items": 700},
                                               "news": {"items": 40}}})
        self.assertIn("取回快讯 700 条、资讯 40 条", text)
        self.assertIn("共 3 天标记为已完成", text)
        self.assertNotIn("只回溯到", text)

    def test_short_window_says_so(self):
        text = ingest.format_report({"from": "2026-11-24", "to": "2026-11-30",
                                     "covered_from": "2026-11-28", "days_marked": 3,
                                     "feeds": {"flash": {"items": 1}, "news": {"items": 1}}})
        self.assertIn("服务端只回溯到 2026-11-28", text)

    def test_nothing_proven_is_stated_plainly(self):
        text = ingest.format_report({"from": "2026-11-30", "to": "2026-11-30",
                                     "covered_from": None, "days_marked": 0,
                                     "feeds": {"flash": {"items": 0}, "news": {"items": 0}}})
        self.assertIn("未把任何一天标记为已同步", text)

    def test_up_to_date_short_circuits(self):
        self.assertEqual(ingest.format_report({"up_to_date": True}),
                         "本地已经是最新，没有需要补的日期。")

    def test_note_is_appended_last(self):
        text = ingest.format_report({"from": "2026-11-30", "to": "2026-11-30",
                                     "covered_from": "2026-11-30", "days_marked": 1,
                                     "feeds": {}}, "索引已更新。")
        self.assertTrue(text.endswith("索引已更新。"))


class ResumeTest(unittest.TestCase):
    def test_sse_reply_consumes_end_of_stream_and_survives_late_disconnect(self):
        for disconnect in (False, True):
            ended = []

            def events():
                yield b'data: {"id":1,"result":{"ok":true}}\n\n'
                ended.append(True)
                if disconnect:
                    raise ingest.httpx.ReadError("closed after reply")

            def respond(request):
                return ingest.httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                             content=events())

            with self.subTest(disconnect=disconnect), ingest.httpx.Client(
                    transport=ingest.httpx.MockTransport(respond)) as client:
                self.assertEqual(ingest.Jin10("fake", client).request("initialize", {}), {"ok": True})
                self.assertEqual(ended, [True])

    def test_long_sync_can_resume_after_ten_minutes_of_progress(self):
        from unittest.mock import patch
        day = date(2026, 11, 30)
        first = {"items": [{"id": "1", "time": "2026-11-30T10:00:00+08:00"}],
                 "has_more": True, "next_cursor": "next"}
        end = {"items": [{"id": "2", "time": "2026-11-29T09:00:00+08:00"}],
               "has_more": False}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(ingest, "load_token", return_value="fake"), \
                patch.object(ingest, "Jin10") as factory, patch("zhiyu_finance.sync_checkpoint.time") as clock:
            db = Path(folder) / "audit.sqlite3"
            api = factory.return_value
            api.tools.return_value = {"list_flash": {}, "list_news": {}}
            clock.return_value = 0
            def interrupt(*args):
                if args[-1] is None:
                    return first
                clock.return_value = 720
                raise ingest.Jin10ReadTimeout()
            api.page.side_effect = interrupt
            with self.assertRaises(ingest.Jin10ReadTimeout):
                ingest.sync(db, day=day)
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM jin10_pending").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT count(*) FROM sync_days").fetchone()[0], 0)
            clock.return_value = 780
            api.page.side_effect = [end, end]
            report = ingest.sync(db, day=day)
            self.assertEqual([c.args[-1] for c in api.page.call_args_list], [None, "next", "next", None])
            self.assertEqual((report["days_marked"], report["articles"]), (1, 1))

    def test_page_limit_does_not_mark_a_truncated_window(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder, patch.object(ingest, "load_token", return_value="fake"), \
                patch.object(ingest, "Jin10") as factory:
            db = Path(folder) / "audit.sqlite3"
            api = factory.return_value
            api.tools.return_value = {"list_flash": {}, "list_news": {}}
            api.page.return_value = {"items": [{"id": "1", "time": "2026-11-30T10:00:00+08:00"}],
                                     "has_more": True, "next_cursor": "next"}
            with self.assertRaisesRegex(ingest.SyncError, "分页上限"):
                ingest.sync(db, day=date(2026, 11, 30), max_pages=1)
            with closing(sqlite3.connect(db)) as connection:
                for table in ("sync_days", "articles", "jin10_heads", "jin10_pending"):
                    self.assertEqual(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_resume_keeps_first_page_and_continues_cursor(self):
        from unittest.mock import Mock
        api = Mock()
        first = {"items": [{"id": "1", "time": "2026-11-30T10:00:00+08:00", "content": "A"}],
                 "has_more": True, "next_cursor": "next"}
        final = {"items": [{"id": "2", "time": "2026-11-30T09:00:00+08:00", "content": "B"}],
                 "has_more": False}
        api.page.side_effect = [first, ingest.Jin10ReadTimeout(), final]
        state = {}
        day = date(2026, 11, 30)
        with self.assertRaises(ingest.Jin10ReadTimeout):
            ingest.collect(api, "flash", {}, day, day, 10, state)
        items, count, stop = ingest.collect(api, "flash", {}, day, day, 10, state)
        self.assertEqual([i["text"] for i in items], ["A", "B"])
        self.assertEqual((count, stop), (2, "server_end"))
        self.assertEqual([c.args[-1] for c in api.page.call_args_list], [None, "next", "next"])

    def test_connection_backoff_and_redaction(self):
        from unittest.mock import Mock, patch, call
        api = ingest.Jin10("fake", Mock())
        with patch.object(api, "send", side_effect=ingest.httpx.ConnectTimeout("secret")), patch.object(ingest, "sleep") as delay:
            with self.assertRaises(ingest.Jin10ConnectError) as exc:
                api.request("initialize", {})
            self.assertNotIn("secret", str(exc.exception))
            self.assertEqual(delay.call_args_list, [call(1), call(2)])


if __name__ == "__main__":
    unittest.main()
