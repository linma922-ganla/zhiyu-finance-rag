"""Jin10 web management without using the real network, corpus or account."""
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from zhiyu_finance import credentials, jin10_ingest, web_sync
from zhiyu_finance.web_sync import WebSync, WebSyncError


class WebSyncTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "data" / "news.sqlite3"
        self.secret = "test-token-12345678901234567890"
        self.enterContext(patch.dict(os.environ, JIN10_MCP_TOKEN=""))
        self.enterContext(patch.object(credentials, "STATE_DIR", self.root / "settings"))
        self.has = self.enterContext(patch.object(credentials, "has_token", return_value=True))
        self.save = self.enterContext(patch.object(credentials, "save_token"))
        self.verify = self.enterContext(patch.object(jin10_ingest, "verify_token"))
        self.fetch = self.enterContext(patch.object(jin10_ingest, "sync",
                                                    return_value={"articles": 10, "days_marked": 1}))
        self.enterContext(patch.object(web_sync, "WINDOWS", True))
        self.app = self.service()

    def service(self, path=None):
        service = WebSync(path or self.db)
        self.addCleanup(service.close)
        service.start()
        return service

    def finished(self, service):
        deadline = monotonic() + 3
        while service.status()["running"]:
            self.assertLess(monotonic(), deadline, "worker did not finish")
            sleep(.01)
        return service.status()

    def test_idle_without_schedule_or_token(self):
        self.has.return_value = False
        self.assertFalse(self.app.status()["configured"])
        self.assertIsNone(self.app._timer)
        with self.assertRaises(WebSyncError):
            self.app.sync(1)
        with self.assertRaises(WebSyncError):
            self.app.configure(True)
        self.fetch.assert_not_called()

    def test_token_not_echoed_and_not_saved_until_validated(self):
        with self.assertRaises(WebSyncError):
            self.app.save_token("short")
        self.verify.assert_not_called()
        self.verify.side_effect = RuntimeError(self.secret)
        with self.assertRaises(WebSyncError) as err:
            self.app.save_token(self.secret)
        self.assertNotIn(self.secret, str(err.exception))
        self.save.assert_not_called()
        self.assertFalse(self.app.status()["verifying"])
        self.verify.side_effect = None
        self.verify.return_value = self.secret
        state = self.app.save_token(self.secret)
        self.save.assert_called_once_with(self.secret)
        self.assertNotIn(self.secret, json.dumps(state))
        self.assertTrue(state["configured"])
        self.fetch.assert_not_called()

    def test_forbid_plaintext_fallback_and_shadowed_credentials(self):
        with patch.object(web_sync, "WINDOWS", False):
            self.assertFalse(self.app.status()["can_save"])
            with self.assertRaises(WebSyncError):
                self.app.save_token(self.secret)
        with patch.dict(os.environ, JIN10_MCP_TOKEN=self.secret):
            self.assertEqual(self.app.status()["token_source"], "env")
            with self.assertRaises(WebSyncError):
                self.app.save_token(self.secret)
        self.save.assert_not_called()
        self.verify.assert_not_called()

    def test_manual_sync_runs_in_background_and_excludes_other_jobs(self):
        entered, release = Event(), Event()

        def fetch(path, *, days, direct):
            entered.set()
            release.wait(3)
            return {"articles": 23, "days_marked": 2}

        self.fetch.side_effect = fetch
        try:
            self.assertTrue(self.app.sync(7)["running"])
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.app.status()["running"])
            with self.assertRaises(WebSyncError) as err:
                self.app.sync(1)
            self.assertEqual(err.exception.status_code, 409)
            with self.assertRaises(WebSyncError):
                self.app.save_token(self.secret)
        finally:
            release.set()
        state = self.finished(self.app)
        self.fetch.assert_called_once_with(self.db.resolve(), days=7, direct=True)
        self.assertEqual(state["result"], "partial")
        self.assertIn("2/7", state["message"])
        self.assertTrue(state["last_sync"])

    def test_server_end_reports_partial_dates_without_claiming_full_days(self):
        self.fetch.return_value = {"articles": 2434, "days_marked": 3,
                                   "feeds": {"flash": {"stop": "server_end"}}}
        self.app.sync(7)
        state = self.finished(self.app)
        self.assertEqual(state["result"], "partial")
        self.assertIn("3/7", state["message"])
        self.assertIn("末页", state["message"])
        self.assertIn("部分数据", state["message"])
        self.assertIsNone(state["retry_at"])

    def test_schedule_persists_per_database_and_stops(self):
        self.app.configure(True, 30)
        self.assertEqual(self.finished(self.app)["result"], "success")
        self.fetch.assert_called_once_with(self.db.resolve(), days=None, direct=True)
        timer = self.app._timer
        self.assertEqual(timer.interval, 1800)
        self.app.close()
        self.assertTrue(timer.finished.is_set())
        other = self.service(self.root / "other.db")
        self.assertFalse(other.status()["auto"])
        restored = self.service()
        self.assertEqual(self.finished(restored)["interval"], 30)
        self.assertEqual(self.fetch.call_count, 2)
        with patch.object(web_sync, "current_thread", return_value=restored._timer):
            restored._timer.cancel()
            restored._tick()
        self.finished(restored)
        self.assertEqual(self.fetch.call_count, 3)
        self.assertTrue(all(call.kwargs["days"] is None for call in self.fetch.call_args_list))
        restored.configure(False, 15)
        self.assertIsNone(restored._timer)
        self.assertFalse(self.service().status()["auto"])

    def test_bad_settings_and_redacted_errors(self):
        for interval in (0, 1, True, 60.0):
            with self.assertRaises(WebSyncError):
                self.app.configure(True, interval)
        for days in (0, 2, 8, True, 1.0):
            with self.assertRaises(WebSyncError):
                self.app.sync(days)
        self.fetch.side_effect = RuntimeError(self.secret)
        self.app.sync(3)
        state = self.finished(self.app)
        self.assertEqual(state["result"], "error")
        self.assertNotIn(self.secret, json.dumps(state))
        self.assertIsNone(self.app._timer)

    def test_verify_blocks_manual_sync_and_preserves_old_settings_on_error(self):
        def verify(token, *, direct):
            self.assertTrue(self.app.status()["verifying"])
            with self.assertRaises(WebSyncError):
                self.app.sync(3)

        self.verify.side_effect = verify
        self.app.save_token(self.secret)
        self.fetch.assert_not_called()
        with patch.object(web_sync.os, "replace", side_effect=OSError):
            with self.assertRaises(WebSyncError):
                self.app.configure(True)
        self.assertFalse(self.app.status()["auto"])

    def test_network_choice_and_one_delayed_retry(self):
        self.assertTrue(self.app.status()["direct"])
        self.app.configure(False, 60, False)
        self.assertFalse(self.service().status()["direct"])
        self.fetch.side_effect = jin10_ingest.Jin10ConnectError(self.secret)
        self.app.sync(7)
        state = self.finished(self.app)
        self.assertTrue(state["retry_at"])
        self.assertNotIn(self.secret, str(state))
        self.fetch.assert_called_once_with(self.db.resolve(), days=7, direct=False)
        timer = self.app._timer
        self.assertEqual(timer.interval, 60)
        timer.cancel()
        with patch.object(web_sync, "current_thread", return_value=timer):
            self.app._tick(7)
        self.assertIsNone(self.finished(self.app)["retry_at"])
        self.assertEqual(self.fetch.call_count, 2)

    def test_no_retry_on_limit_or_auth_failure(self):
        for kind in [jin10_ingest.Jin10RateLimitError, jin10_ingest.Jin10AuthError]:
            self.fetch.side_effect = kind(self.secret)
            self.app.sync(1)
            state = self.finished(self.app)
            self.assertIsNone(state["retry_at"])
            self.assertNotIn(self.secret, str(state))

    def test_diagnostics_are_actionable_and_do_not_echo_provider_or_database_errors(self):
        private = "https://private.invalid/?token=" + self.secret
        busy = sqlite3.OperationalError(private)
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        for error, action in (
            (jin10_ingest.Jin10AuthError(private), "重新验证"),
            (jin10_ingest.Jin10RateLimitError(private), "核对账户剩余额度"),
            (jin10_ingest.Jin10ProxyError(private), "切换为直连"),
            (jin10_ingest.Jin10ConnectError(private), "切换为系统代理"),
            (jin10_ingest.Jin10ReadTimeout(private), "响应超时"),
            (jin10_ingest.Jin10ReadError(private), "稍后重试"),
            (jin10_ingest.PageLimitError(private), "缩小同步范围"),
            (jin10_ingest.SyncError(private), "接口权限"),
            (PermissionError(private), "读写权限"),
            (busy, "等待其他同步"),
            (sqlite3.DatabaseError(private), "新闻库目录"),
            (RuntimeError(private), "验证金十授权"),
        ):
            with self.subTest(kind=type(error).__name__):
                self.fetch.side_effect = error
                self.app.sync(1)
                state = self.finished(self.app)
                self.assertEqual(state["result"], "error")
                self.assertIn(action, state["message"])
                self.assertNotIn("private.invalid", str(state))
                self.assertNotIn(self.secret, str(state))

    def test_diagnosis_uses_the_configured_proxy_and_token_source(self):
        self.app.configure(False, direct=False)
        self.verify.side_effect = jin10_ingest.Jin10ConnectError(self.secret)
        with self.assertRaises(WebSyncError) as err:
            self.app.save_token(self.secret)
        self.assertIn("切换为直连", str(err.exception))
        self.assertNotIn(self.secret, str(err.exception))
        with patch.dict(os.environ, JIN10_MCP_TOKEN=self.secret):
            self.fetch.side_effect = jin10_ingest.Jin10AuthError(self.secret)
            self.app.sync(1)
            state = self.finished(self.app)
            self.assertIn("重启服务", state["message"])
            self.assertNotIn(self.secret, str(state))

    def test_auto_retry_keeps_incremental_range_and_serializes_import(self):
        def fail(path, *, days, direct):
            with self.assertRaises(WebSyncError) as err:
                self.app.import_history("csv", "irrelevant")
            self.assertEqual(err.exception.status_code, 409)
            raise jin10_ingest.Jin10ReadError(self.secret)

        self.fetch.side_effect = fail
        self.app.configure(True, 15)
        self.assertTrue(self.finished(self.app)["retry_at"])
        timer = self.app._timer
        timer.cancel()
        with patch.object(web_sync, "current_thread", return_value=timer):
            self.app._tick(*timer.args)
        self.assertFalse(self.finished(self.app)["retry_at"])
        self.assertEqual(self.fetch.call_count, 2)
        self.assertTrue(all(call.kwargs["days"] is None for call in self.fetch.call_args_list))
        self.assertEqual(self.app._timer.interval, 900)
