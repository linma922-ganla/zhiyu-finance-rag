import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from zhiyu_finance.generator import PromptTooLong
from zhiyu_finance.meta.live import QUESTIONS, capture, outcome, rejudge, replay, write_row
from zhiyu_finance.meta.trace import active, capture_answer, emit, recording
from zhiyu_finance.snapshot import SnapshotRag, temporary_demo


class TraceTests(unittest.TestCase):
    def setUp(self):
        db = self.enterContext(temporary_demo())
        self.model = Mock(token="secret-example")
        self.rag = SnapshotRag(db, demo=True, completion=self.model)
        self.log = []

    def ask(self, *outputs, question=QUESTIONS[3]):
        self.model.side_effect = outputs
        return capture_answer(self.rag, question, self.log.append, case_id="demo-1")

    def test_review_equivalence(self):
        draft = "WTI原油收报 67.05 美元/桶。"
        for verdict, expected in (("pass。", "review_pass"), ("FAIL", "review_reject"),
                                  ("PASS because", "review_invalid"), ("", "review_invalid")):
            with self.subTest(verdict=verdict):
                self.model.reset_mock()
                self.model.side_effect = [draft, verdict]
                original = self.rag.answer(QUESTIONS[3])
                calls = self.model.call_args_list[:]
                self.model.reset_mock()
                self.assertEqual(original, self.ask(draft, verdict))
                self.assertEqual(calls, self.model.call_args_list)
                self.assertEqual(outcome(self.log[-1]), expected)
                events = {e["event"]: e for e in self.log[-1]["events"]}
                self.assertEqual(events["draft"]["text"], draft)
                self.assertEqual(events["review_request"]["prompt"], calls[-1].args[0])
                self.assertIn("67.05", events["review_request"]["evidence"])
                self.assertEqual(events["review_request"]["refs"], events["binding"]["refs"])
                self.assertEqual(events["review_response"]["text"], verdict)
                self.assertNotIn("source_url", events["retrieval"]["sources"][0])

    def test_revision_preserves_original(self):
        self.ask("67.05 美元/桶", "PASS")
        events = {e["event"]: e for e in self.log[0]["events"]}
        self.assertEqual(events["draft"]["text"], "67.05 美元/桶")
        self.assertEqual(events["revision"]["reason"], "restore_sentence")
        self.assertEqual(events["binding"]["method"], "restored")
        self.assertNotEqual(events["candidate"]["text"], events["draft"]["text"])
        self.assertIn(events["candidate"]["text"], events["review_request"]["prompt"])

    def test_refusals(self):
        for outputs, expected in [
                (["证据不足"], "model_refusal"), ([""], "generation_invalid"),
                (["WTI原油收报 9999 美元/桶。"], "rule_refusal"),
                ([PromptTooLong("too long")], "generation_context_limit"),
                (["WTI原油收报 67.05 美元/桶。", PromptTooLong("too long")], "review_context_limit")]:
            self.assertEqual(self.ask(*outputs)["route"], "refusal")
            self.assertEqual(outcome(self.log[-1]), expected)
        self.ask(question=QUESTIONS[1])
        self.assertEqual(outcome(self.log[-1]), "rule_refusal")

    def test_exception_and_redaction(self):
        error = TimeoutError("sensitive error")
        with self.assertRaises(TimeoutError) as ctx:
            self.ask("WTI原油收报 67.05 美元/桶。", error)
        self.assertIs(ctx.exception, error)
        self.assertEqual(outcome(self.log[-1]), "review_error")
        self.ask("证据不足 secret-example Bearer private-test")
        for value in ("sensitive error", "secret-example", "private-test"):
            self.assertNotIn(value, json.dumps(self.log))
        self.assertFalse(active())

    def test_nested_and_sink_failure(self):
        with recording() as outer:
            emit("before")
            self.assertEqual(capture_answer(self.rag, QUESTIONS[0], Mock(side_effect=OSError()),
                                            case_id="x"), self.rag.answer(QUESTIONS[0]))
            emit("after")
        self.assertEqual([e["event"] for e in outer["events"]], ["before", "scope", "after"])
        self.assertFalse(active())

    @patch("zhiyu_finance.meta.live._model_hash", return_value="hash")
    @patch("zhiyu_finance.finance_rag.FinanceRag")
    def test_resume_prefix(self, factory, model_hash):
        folder = Path(self.enterContext(TemporaryDirectory()))
        first, resumed = folder / "first", folder / "second"
        rag = factory.return_value
        rag.answer.side_effect = [{"route": "refusal", "answer": "x"}] * len(QUESTIONS)
        capture(first, False)
        prefix = folder / "prefix"
        prefix.write_bytes(b"".join(first.read_bytes().splitlines(True)[:4]))
        rag.answer.reset_mock()
        rag.answer.side_effect = None
        rag.answer.return_value = {"route": "refusal", "answer": "x"}
        self.assertEqual(capture(resumed, False, prefix)["recorded"], len(QUESTIONS))
        self.assertEqual(rag.answer.call_count, len(QUESTIONS)-3)
        self.assertTrue(resumed.read_bytes().endswith(b"\n"))
        model_hash.return_value = "different"
        with self.assertRaises(ValueError):
            capture(folder / "wrong", False, prefix)

    @patch("zhiyu_finance.meta.live._model_hash", return_value="hash")
    @patch("zhiyu_finance.generator.generate_local", return_value="PASS")
    def test_repeat_uses_snapshot(self, generate, _hash):
        from zhiyu_finance.generator import SYSTEM_PROMPT
        folder = Path(self.enterContext(TemporaryDirectory()))
        with recording() as trace:
            emit("request", question=QUESTIONS[0])
            emit("review_request", prompt="saved", max_new_tokens=12)
            emit("model_input", backend="local", messages=[
                dict(role="system", content=SYSTEM_PROMPT), dict(role="user", content="saved")])
            emit("review_response", text="FAIL", decision="FAIL")
            emit("delivery", route="refusal", sources=[])
        trace["case_id"] = "demo-1"
        with (folder / "log").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(version="demo-v1", simulated=False, origin="synthetic_demo",
                         model="test", model_hash="hash", questions=QUESTIONS, verify=False)) + "\n")
            write_row(stream, trace, None)
        result = rejudge(folder / "log", folder / "repeat")
        generate.assert_called_once_with("saved", max_new_tokens=12)
        self.assertEqual((result["matches"], result["reviews"]), (0, 1))

    def test_partial_and_corrupt(self):
        self.ask(question=QUESTIONS[0])
        stream = io.StringIO()
        plan = dict(version="demo-v1", simulated=False, origin="synthetic_demo",
                    model="test", model_hash=None, questions=QUESTIONS, verify=True)
        stream.write(json.dumps(plan) + "\n")
        write_row(stream, self.log[0], True)
        path = Path(self.enterContext(TemporaryDirectory())) / "test.jsonl"
        path.write_text(stream.getvalue(), encoding="utf-8")
        report = replay(path)
        self.assertEqual((report["recorded"], report["planned"]), (1, len(QUESTIONS)))
        for text in (stream.getvalue().replace("verified_facts", "changed"),
                     stream.getvalue() + stream.getvalue().splitlines()[1]):
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                replay(path)
