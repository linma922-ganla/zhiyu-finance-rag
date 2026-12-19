"""Offline acceptance tests. Feed fixtures, credentials and SQLite files are disposable."""
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from zhiyu_finance import import_news, jin10_ingest as ingest, sync_checkpoint, sync_ledger


def item(i, stamp, text="合成数据"):
    return dict(id=str(i), time=stamp, content=text, introduction=text)


def page(*items, cursor=None):
    return {"items": list(items), "has_more": cursor is not None, "next_cursor": cursor}


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        self.now = datetime.fromisoformat("2026-11-30T12:00:00+08:00")
        self.enterContext(patch.object(ingest, "market_now", side_effect=lambda: self.now))
        self.token = self.enterContext(patch.object(ingest, "load_token", return_value="synthetic-only-test-token"))
        self.client = self.enterContext(patch.object(ingest.httpx, "Client"))
        self.jin = self.enterContext(patch.object(ingest, "Jin10")).return_value
        self.jin.tools.return_value = {"list_flash": {}, "list_news": {}}
        self.early = page(item(1, "2026-11-28T17:00:00+08:00"))
        self.recent = page(item(2, "2026-11-30T10:00:00+08:00"))

    def scan(self, *pages, path=None, **options):
        self.jin.page.reset_mock()
        self.jin.page.side_effect = pages
        return ingest.sync(path or self.path, **options)

    def query(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def coverage(self):
        with closing(sqlite3.connect(self.path)) as db:
            return sync_ledger.describe(db, self.now)

    def test_first_scan_118_and_4_pages_has_no_fixed_retention(self):
        def stream(n):
            for i in range(n):
                stamp = (self.now - timedelta(minutes=1 + i * 30)).isoformat()
                if i == n - 1:
                    stamp = "2026-11-28T00:11:12+08:00"
                yield page(item(100 + i, stamp), cursor=str(i) if i < n - 1 else None)
        report = self.scan(*stream(118), *stream(4))
        self.assertFalse(self.client.call_args.kwargs["trust_env"])
        self.assertEqual(ingest.MAX_PAGES, 500)
        self.assertEqual(report["mode"], "backfill")
        self.assertEqual([f["pages"] for f in report["feeds"].values()], [118, 4])
        self.assertEqual([f["stop"] for f in report["feeds"].values()], ["server_end"] * 2)
        self.assertEqual(report["articles"], 122)
        self.assertEqual(report["days_marked"], 1)
        self.assertIn("仅部分覆盖", ingest.format_report(report))
        days = self.coverage()["days"]
        self.assertEqual([days[f"2026-11-{d}"]["status"] for d in (27, 28, 29, 30)],
                         ["missing", "partial", "complete", "partial"])
        self.assertEqual(days["2026-11-30"]["through"], "12:00:00")
        self.assertEqual(days["2026-11-28"]["intervals"], [("00:11:12", "24:00:00")])

    def test_incremental_over_midnight_uses_each_scan_not_latest_article(self):
        self.now = datetime.fromisoformat("2026-11-30T23:56:00+08:00")

        def response(name, schema, cursor):
            if name == "list_flash":
                self.now += timedelta(minutes=2)
            return self.recent
        self.jin.page.side_effect = response
        ingest.sync(self.path)
        self.now += timedelta(hours=30)
        older = page(item(11, "2026-11-30T23:50:59+08:00"), cursor="unused")
        edge = "2026-11-30T23:51:00+08:00"
        first = page(item(12, edge), cursor="continue")
        second = page(item(13, edge), item(12, edge, "合成更新"), cursor="more")
        report = self.scan(first, second, older, older)
        self.assertEqual(report["mode"], "incremental")
        self.assertEqual([f["requested_from"] for f in report["feeds"].values()],
                         [edge, "2026-11-30T23:53:00+08:00"])
        self.assertEqual((report["articles"], report["total_articles"]), (2, 4))
        self.assertEqual(self.query("SELECT text FROM articles WHERE id='jin10:flash:12'"), [("合成更新",)])
        days = self.coverage()["days"]
        self.assertEqual(days["2026-12-01"]["status"], "complete")
        self.assertEqual(days["2026-12-01"]["articles"], 0)
        self.assertEqual(ingest.load_documents(date(2026, 12, 1), self.path), [])
        self.assertEqual(days["2026-11-30"]["status"], "partial")
        self.assertFalse(report["limited"])

    def test_retention_gap_and_same_day_hole_survive_until_bridged(self):
        self.scan(self.early, self.early)
        self.now += timedelta(hours=4)
        late = page(item(3, "2026-11-30T13:00:00+08:00"))
        self.assertTrue(self.scan(late, late)["limited"])
        self.now += timedelta(days=4)
        later = page(item(4, "2026-12-03T15:00:00+08:00"))
        self.scan(later, later)
        days = self.coverage()["days"]
        self.assertEqual(days["2026-11-30"]["intervals"], [("00:00:00", "12:00:00"), ("13:00:00", "16:00:00")])
        self.assertEqual(days["2026-12-01"]["status"], "missing")
        self.assertEqual(days["2026-12-03"]["status"], "partial")
        self.assertEqual(self.coverage()["articles"], 6)
        heads = self.query("SELECT * FROM jin10_heads")
        self.scan(self.early, self.early, day=date(2026, 11, 30))
        self.assertEqual(self.coverage()["days"]["2026-11-30"]["status"], "complete")
        self.assertEqual(heads, self.query("SELECT * FROM jin10_heads"))

    def test_manual_windows_cannot_advance_automatic_heads(self):
        for days, start in [(1, "30"), (3, "28"), (7, "24")]:
            report = self.scan(self.early, self.early, days=days)
            self.assertEqual(report["from"], "2026-11-" + start)
            self.assertEqual(report["mode"], "manual")
            self.assertEqual(report["limited"], days > 1)
        self.assertFalse(self.query("SELECT * FROM jin10_heads"))
        self.assertEqual(self.scan(self.early, self.early)["mode"], "backfill")
        self.assertEqual(self.coverage()["articles"], 2)

    def test_unbounded_empty_feed_and_separate_accounts_cannot_prove_full_day(self):
        self.scan(self.early, page())
        self.token.return_value = "second-synthetic-credential"
        self.scan(page(), self.early)
        day = self.coverage()["days"]["2026-11-29"]
        self.assertTrue(day["flash"] and day["news"])
        self.assertEqual(day["intervals"], [])
        self.assertEqual(day["status"], "partial")

    def test_page_limit_rolls_back_both_feeds(self):
        self.scan(self.early, self.early)
        before = self.coverage()
        heads = self.query("SELECT * FROM jin10_heads")
        self.now += timedelta(days=1)
        with self.assertRaises(ingest.PageLimitError):
            self.scan(self.recent, page(item(4, self.now.isoformat()), cursor="next"), max_pages=1)
        self.assertEqual(self.query("SELECT * FROM jin10_heads"), heads)
        self.assertEqual(self.coverage()["articles"], before["articles"])
        self.assertEqual(self.coverage()["days"]["2026-12-01"]["status"], "missing")
        self.assertFalse(self.query("SELECT * FROM jin10_pending"))

    def interrupt(self, exc=ingest.Jin10ReadError):
        head = page(item(9, "2026-11-30T09:00:00+08:00", "synthetic-private"), cursor="private-cursor")
        with self.assertRaises(exc):
            self.scan(self.recent, head, exc("synthetic failure"))
        for table in ("jin10_heads", "sync_days", "articles", "jin10_spans"):
            self.assertFalse(self.query(f"SELECT * FROM {table}"))
        self.assertEqual(len(self.query("SELECT * FROM jin10_pending")), 2)
        for value in (self.token.return_value, "private-cursor", "synthetic-private"):
            self.assertNotIn(value.encode(), self.path.read_bytes())

    def test_interruption_clock_and_durable_both_feed_resume(self):
        with patch.object(sync_checkpoint, "time", side_effect=[0, 10, 20, 2000]):
            self.interrupt()
        self.now += timedelta(minutes=9)
        with patch.object(sync_checkpoint, "time", return_value=2599):
            report = self.scan(self.early)
        self.assertEqual(self.jin.page.call_args.args, ("list_news", {}, "private-cursor"))
        self.assertTrue(all(f["resumed"] for f in report["feeds"].values()))
        self.assertEqual(report["total_articles"], 3)
        self.assertEqual(report["joint_end"], "2026-11-30T12:00:00+08:00")
        self.assertNotIn("private-cursor", str(report))
        self.assertFalse(self.query("SELECT * FROM jin10_pending"))

    def test_rate_limit_and_expiry(self):
        with patch.object(sync_checkpoint, "time", return_value=100):
            self.interrupt(ingest.Jin10RateLimitError)
        with patch.object(sync_checkpoint, "time", return_value=700):
            report = self.scan(self.early, self.early)
        self.assertFalse(any(f["resumed"] for f in report["feeds"].values()))
        self.assertEqual(report["total_articles"], 2)

    def test_checkpoint_not_shared_with_copy_different_range_or_account(self):
        self.interrupt()
        copy = self.path.with_name("copy.db")
        shutil.copyfile(self.path, copy)
        for options in ({"path": copy}, {"days": 1}, {"max_pages": 200}, {}):
            if not options:
                self.token.return_value = "unrelated-test-account"
            report = self.scan(self.early, self.early, **options)
            self.assertFalse(any(f["resumed"] for f in report["feeds"].values()))
            self.assertEqual(self.jin.page.call_args_list[0].args, ("list_flash", {}, None))

    def test_rejected_cursor_restarts_only_affected_feed(self):
        self.interrupt()
        report = self.scan(ingest.SyncError("opaque"), self.early)
        self.assertEqual([call.args[-1] for call in self.jin.page.call_args_list], ["private-cursor", None])
        self.assertEqual(report["total_articles"], 2)
        self.assertNotIn("private-cursor", str(report))

    def test_corrupt_checkpoint_falls_back_to_new_scan(self):
        self.interrupt()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE jin10_pending SET payload=randomblob(36)")
        self.assertEqual(self.scan(self.early, self.early)["total_articles"], 2)
        self.assertEqual(self.jin.page.call_args_list[0].args[-1], None)

    def test_legacy_db_and_authorized_history_preserve_queries_and_provenance(self):
        old = date(2026, 10, 1)
        row = ingest.normalize(item(7, "2026-10-01T10:00:00+08:00"), "flash")
        ingest.store_articles(self.path, [row], old, old, dict.fromkeys(ingest.FEEDS, "server_end"), old)
        self.assertEqual(self.coverage()["days"][old.isoformat()]["status"], "partial")
        source = self.path.with_suffix(".csv")
        source.write_text("published_at,text\n2026-11-30T02:00:00Z,合成数据\n2026-10-01T09:00:00Z,授权样例\n",
                          encoding="utf-8")
        self.assertEqual(import_news.import_news(source, self.path, merge=True)["articles"], 2)
        self.assertEqual(self.scan(self.recent, self.recent)["mode"], "backfill")
        self.assertEqual(import_news.import_news(source, self.path, merge=True)["duplicates"], 2)
        report = self.coverage()
        self.assertEqual((report["articles"], report["imported"], report["complete"]), (4, 1, 0))
        self.assertEqual(len(ingest.load_documents(old, self.path)), 2)
        self.assertEqual(report["days"][old.isoformat()]["intervals"], [])
        source.write_text("published_at,text\n2026-11-01T02:00:00Z,样例\nbad,no\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            import_news.import_news(source, self.path, merge=True)
        self.assertEqual(self.coverage(), report)

    def test_resume_in_separate_interpreter(self):
        # There is no in-memory fallback in the child. Fail even on a call to
        # the first page of a feed whose checkpoint should have survived.
        self.interrupt()
        program = """
from datetime import datetime
from pathlib import Path
import sys
from unittest.mock import patch
from zhiyu_finance import jin10_ingest as j
with (patch.object(j, 'market_now', return_value=datetime.fromisoformat('2026-11-30T12:02:00+08:00')),
      patch.object(j, 'load_token', return_value='synthetic-only-test-token'),
      patch.object(j, 'Jin10') as stub):
    api = stub.return_value
    api.tools.return_value = dict(list_flash={}, list_news={})
    api.page.return_value = dict(items=[], has_more=False)
    report = j.sync(Path(sys.argv[1]))
    api.page.assert_called_once_with('list_news', {}, 'private-cursor')
    assert report['total_articles'] == 2
"""
        subprocess.run([sys.executable, "-c", program, str(self.path)], timeout=20, check=True)
        self.assertEqual(self.coverage()["articles"], 2)
        self.assertFalse(self.query("SELECT * FROM jin10_pending"))

    def test_rate_limit_during_incremental_does_not_change_previous_heads(self):
        self.scan(self.early, self.early)
        self.now += timedelta(days=1)
        original = self.coverage()
        heads = self.query("SELECT * FROM jin10_heads")
        with self.assertRaises(ingest.Jin10RateLimitError):
            self.scan(page(item(11, self.now.isoformat())), ingest.Jin10RateLimitError("synthetic"))
        self.assertEqual(self.coverage(), original)
        self.assertEqual(heads, self.query("SELECT * FROM jin10_heads"))
        self.now += timedelta(days=1)
        report = self.scan(self.early, self.early)
        self.assertEqual(report["feeds"]["flash"]["requested_from"], "2026-11-30T11:55:00+08:00")
        self.assertFalse(report["feeds"]["flash"]["resumed"])
        self.assertEqual(self.coverage()["days"]["2026-12-01"]["status"], "complete")

    def test_restart_then_timer_use_persisted_incremental_scan(self):
        from zhiyu_finance import credentials, web_sync

        def finished(manager):
            with manager._lock:
                worker = manager._worker
            if worker:
                worker.join(5)
            status = manager.status()
            self.assertFalse(status["running"])
            self.assertNotEqual(status["result"], "error", status["message"])
            return status

        self.enterContext(patch.object(credentials, "STATE_DIR", self.path.parent))
        self.enterContext(patch.object(web_sync, "_token_source", return_value="env"))
        manager = web_sync.WebSync(self.path)
        self.addCleanup(manager.close)
        self.jin.page.side_effect = [self.early, self.early]
        manager.start()
        manager.configure(True, 30)
        self.assertEqual(finished(manager)["result"], "partial")
        manager.close()

        # No job ran overnight. Both scanners must cross yesterday's noon,
        # not stop at this morning's midnight.
        self.now += timedelta(days=1)
        middle = page(item(18, "2026-11-30T22:55:00+08:00"), cursor="next")
        self.jin.page.side_effect = [middle, self.early, middle, self.early]
        manager = web_sync.WebSync(self.path)
        self.addCleanup(manager.close)
        manager.start()
        self.assertEqual(finished(manager)["result"], "success")
        self.assertEqual(self.coverage()["days"]["2026-11-30"]["status"], "complete")
        self.assertEqual(len(ingest.load_documents(date(2026, 11, 30), self.path)), 2)

        self.now += timedelta(days=2)
        self.jin.page.side_effect = [self.early, self.early]
        timer = manager._timer
        timer.cancel()
        with patch.object(web_sync, "current_thread", return_value=timer):
            manager._tick()
        self.assertEqual(finished(manager)["result"], "success")
        self.assertEqual(self.coverage()["days"]["2026-12-02"]["status"], "complete")
        self.assertEqual(self.coverage()["articles"], 4)

    def test_quiet_day_between_records_is_queryable_and_not_missing(self):
        from zhiyu_finance.snapshot import SnapshotRag
        self.scan(self.early, self.early)
        rag = SnapshotRag(self.path)
        self.assertIn("2026-11-29", rag.refresh()["dates"])
        self.assertNotIn("2026-11-29", rag.partial_days)
        self.assertIn("仅部分覆盖", rag.partial_days["2026-11-28"])
        self.assertEqual(rag.articles_in_scope(["2026-11-29"]), [])

    def test_demo_is_read_only_in_cli_and_history_merge(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from zhiyu_finance.__main__ import main
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--demo", "--ingest", "sync"])
        with patch.object(ingest, "DEMO_DB", self.path), self.assertRaises(ingest.SyncError):
            ingest.sync(self.path)
        with patch.object(import_news, "DEMO_DB", self.path), self.assertRaises(ValueError):
            import_news.merge_stream(StringIO(""), ".csv", self.path)
        self.token.assert_not_called()
        self.assertFalse(self.path.exists())
