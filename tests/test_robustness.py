import io
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from datetime import date, datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from zhiyu_finance import finance_rag, generator, jin10_ingest as ingest
from zhiyu_finance.__main__ import main


DAY = date(2026, 11, 29)
STOPS = {"flash": "server_end", "news": "server_end"}


def new_chat_app():
    from zhiyu_finance.app import ChatApp

    return ChatApp.__new__(ChatApp)


def article(ident="first", text="黄金上涨。"):
    return dict(id=ident, feed="flash", title="", text=text,
                published_at="2026-11-29T10:00:00+08:00", market_date=DAY.isoformat(),
                source_url="https://flash.jin10.com/detail/1")


class CorpusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "news.sqlite3"
        self.rag = finance_rag.FinanceRag(self.source, self.source.with_name("index.sqlite3"))

    def store(self, row, covered=DAY):
        return ingest.store_articles(self.source, [row], DAY, DAY, STOPS, covered)

    def test_missing_uninitialized_and_blank_corpus_refuse(self):
        self.assertIn("找不到金十本地库", self.rag.answer("黄金怎么走")["answer"])
        self.source.touch()
        with self.assertRaises(finance_rag.EmptyCorpusError):
            self.rag.refresh()
        self.store(article(text=" "))
        result = self.rag.answer("黄金怎么走")
        self.assertEqual(result["route"], "refusal")
        self.assertIn("还没有可检索", result["answer"])
        self.assertFalse(result["sources"])

    def test_index_only_reports_empty_database_without_traceback(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["--source", str(self.source), "--index", str(self.rag.index),
                                   "--index-only"]), 1)
        self.assertIn("请先完成新闻同步", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_invalid_and_overlong_questions_are_refused_before_any_io(self):
        with patch.object(self.rag, "refresh") as refresh, patch.object(self.rag, "review") as review:
            for query in ("2026-11-290 黄金怎么走", "２９８０－０２－３０黄金怎么走", "2月30日当周就业"):
                with self.subTest(query=query):
                    self.assertIn("日期无效", self.rag.answer(query)["answer"])
            long_query = "美国 CPI 复盘" + "黄金" * finance_rag.MAX_QUESTION_CHARS
            self.assertIn("超过 512 个字符", self.rag.answer(long_query)["answer"])
        refresh.assert_not_called()
        review.assert_not_called()

    def test_invalid_sync_timestamp_preserves_usable_dates_with_note(self):
        self.store(article())
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE sync_days SET recorded_at='bad date'")
        with patch.object(self.rag, "update_chunks", return_value=0):
            self.assertEqual(self.rag.refresh()["dates"], [DAY.isoformat()])
        self.assertIn("同步时刻无效", self.rag.partial_days[DAY.isoformat()])

    def test_same_second_and_uncovered_edits_invalidate_index(self):
        with (patch.object(self.rag, "update_chunks", return_value=1) as update,
              patch.object(ingest, "datetime", wraps=datetime) as clock):
            clock.now.return_value = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
            self.store(article())
            self.rag.refresh()
            self.store(article(text="黄金下跌，修订。"))
            self.rag.refresh()
            self.store(article(text="黄金持平，再次修订。"), covered=None)
            self.rag.refresh()
            self.rag.refresh()
        self.assertEqual(update.call_count, 3)

    def test_empty_corpus_worker_keeps_processing_sync_tasks(self):
        app = new_chat_app()
        app.demo, app.force_reindex = True, False
        app._make_rag, app._log, app._run_sync = Mock(return_value=self.rag), Mock(), Mock()
        app.ui_q = Mock()
        app.task_q = Mock()
        app.task_q.get.side_effect = [("sync", (1, 3)), StopIteration]
        with self.assertRaises(StopIteration):
            app._worker_loop()
        self.assertEqual(app.ui_q.put.call_args.args[0][0], "init_error")
        self.assertIn("新闻同步", app.ui_q.put.call_args.args[0][2])
        app._run_sync.assert_called_once_with(1, 3)

    def test_concurrent_writers_keep_both_articles_and_revisions(self):
        start = threading.Barrier(2)

        def write(ident):
            start.wait(timeout=5)
            return self.store(article(ident=ident))

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(write, "first")
            second = pool.submit(write, "second")
            self.assertEqual((first.result(timeout=8), second.result(timeout=8)), (1, 1))
        with closing(sqlite3.connect(self.source)) as db:
            self.assertEqual(db.execute("SELECT id FROM articles ORDER BY id").fetchall(), [("first",), ("second",)])
            self.assertEqual(db.execute("SELECT revision FROM corpus_revision").fetchone(), (2,))

    def test_lock_timeout_leaves_no_partial_write_and_allows_retry(self):
        self.store(article())
        with closing(sqlite3.connect(self.source)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with patch.object(ingest, "DB_WRITE_TIMEOUT", 0.01):
                with self.assertRaisesRegex(ingest.SyncError, "另一个任务"):
                    self.store(article("second"))
            self.assertEqual(holder.execute("SELECT id FROM articles").fetchall(), [("first",)])
            self.assertEqual(holder.execute("SELECT revision FROM corpus_revision").fetchone(), (1,))
        self.assertEqual(self.store(article("second")), 1)

    def test_missing_model_directory_and_files_have_actionable_messages(self):
        fake_sentence_transformers = ModuleType("sentence_transformers")
        fake_sentence_transformers.SentenceTransformer = Mock(side_effect=OSError("missing weights"))
        with patch.object(finance_rag, "EMBED_DIR", self.source.parent / "missing"):
            with self.assertRaisesRegex(generator.LocalModelError, "ZHIYU_EMBED_DIR"):
                _ = self.rag.encoder
        with (patch.object(finance_rag, "EMBED_DIR", self.source.parent),
              patch.dict(sys.modules, {"sentence_transformers": fake_sentence_transformers})):
            with self.assertRaisesRegex(generator.LocalModelError, "嵌入模型文件缺失"):
                _ = self.rag.encoder
        fake_torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False), float32=object())
        fake_hf = SimpleNamespace(AutoTokenizer=Mock(), AutoModelForCausalLM=Mock())
        fake_hf.AutoModelForCausalLM.from_pretrained.side_effect = OSError("missing weights")
        with (patch.object(generator, "GEN_DIR", self.source.parent),
              patch.object(generator, "_model", None),
              patch.dict("os.environ", {"ZHIYU_GEN_DEVICE": "cpu"}),
              patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_hf})):
            with self.assertRaisesRegex(generator.LocalModelError, "ZHIYU_GEN_DIR"):
                generator._load()
        fake_hf.AutoModelForCausalLM.from_pretrained.assert_called_once()

    def test_model_does_not_truncate_the_question_or_evidence(self):
        tokenizer, model = Mock(), Mock()
        model.config.max_position_embeddings = 400
        tokenizer.apply_chat_template.return_value.input_ids.shape = (1, 360)
        with (patch.object(generator, "_tokenizer", tokenizer),
              patch.object(generator, "_model", model),
              patch.dict(sys.modules, {"torch": ModuleType("torch")})):
            with self.assertRaisesRegex(generator.PromptTooLong, "输入上限"):
                generator.generate_local("证据与问题", max_new_tokens=50)
        self.assertFalse(tokenizer.apply_chat_template.call_args.kwargs["truncation"])
        model.generate.assert_not_called()


class Jin10FailureTests(unittest.TestCase):
    def test_auth_failures_have_one_safe_recovery_message(self):
        for response in (httpx.Response(401, text="private body"), httpx.Response(403),
                         httpx.Response(200, json={"id": 1, "error": {"code": 401}}),
                         httpx.Response(200, json={"id": 1, "result": {
                             "isError": True, "structuredContent": {"status": "403"}}})):
            with self.subTest(response=response):
                with httpx.Client(transport=httpx.MockTransport(lambda _: response)) as client:
                    with self.assertRaisesRegex(ingest.Jin10AuthError, "重新验证") as caught:
                        ingest.Jin10("sk-secret", client).tool_data("list_flash", {})
                self.assertNotIn("sk-secret", str(caught.exception))
                self.assertNotIn("private body", str(caught.exception))

    def test_token_validation_failure_survives_tk_callback_delay(self):
        app = new_chat_app()
        app.root, app._log = Mock(), Mock()
        failed, succeeded = Mock(), Mock()
        error = ingest.Jin10AuthError(ingest.AUTH_MESSAGE)
        with patch.object(ingest, "verify_token", side_effect=error):
            app._validate_token("sk-secret", succeeded, failed)
        _, callback, arg = app.root.after.call_args.args
        callback(arg)
        failed.assert_called_once_with(error)
        succeeded.assert_not_called()

    def test_non_connect_timeouts_are_classified_without_repeating_request(self):
        for error in (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout):
            with self.subTest(error=error):
                handler = Mock(side_effect=error("private transport data"))
                with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                    with self.assertRaisesRegex(ingest.SyncError, "超时") as caught:
                        ingest.Jin10("sk-secret", client).request("initialize", {})
                handler.assert_called_once()
                self.assertNotIn("private transport data", str(caught.exception))

    def test_late_feed_timeout_does_not_store_first_feed(self):
        with (patch.object(ingest, "load_token", return_value="sk-secret"),
              patch.object(ingest, "Jin10") as jin,
              patch.object(ingest, "collect", side_effect=[
                  ([article()], 1, "server_end"), ingest.Jin10ReadTimeout("list_news 超时"),
              ]),
              patch.object(ingest.sync_ledger, "publish") as store):
            jin.return_value.tools.return_value = dict.fromkeys(ingest.FEEDS.values(), {})
            with self.assertRaisesRegex(ingest.Jin10ReadTimeout, "list_news"):
                ingest.sync(Path(self.enterContext(tempfile.TemporaryDirectory())) / "unused.sqlite3", days=1)
        store.assert_not_called()

    def test_invalid_article_timestamp_and_day_count_have_safe_errors(self):
        for stamp in ("2026-02-30T10:00:00+08:00", 20261129, "9999-12-31T23:59:59-12:00"):
            with self.subTest(stamp=stamp):
                with self.assertRaisesRegex(ingest.SyncError, "发布时间无效"):
                    ingest.normalize({"time": stamp}, "flash")
        with self.assertRaisesRegex(ingest.SyncError, "有效日期范围"):
            ingest.sync(Path("unused.sqlite3"), days=10**12)

class DesktopStreamTests(unittest.TestCase):
    def test_gui_owns_log_only_while_running(self):
        original = sys.stdout, sys.stderr
        from zhiyu_finance import app

        self.assertEqual((sys.stdout, sys.stderr), original)
        with (tempfile.TemporaryDirectory() as tmp, patch.object(app, "ROOT", Path(tmp)),
              patch.object(app, "ChatApp") as mock, patch.dict("os.environ")):
            streams = []

            def simulate_gui():
                streams.append(sys.stderr)
                self.assertIs(sys.stderr, sys.stdout)
                print("后台日志")
                raise RuntimeError("test shutdown")

            mock.return_value.run.side_effect = simulate_gui
            with self.assertRaisesRegex(RuntimeError, "test shutdown"):
                app.run()
            self.assertEqual((sys.stdout, sys.stderr), original)
            self.assertTrue(streams[0].closed)
            self.assertIn("后台日志", (Path(tmp) / "logs/app.log").read_text(encoding="utf-8"))
