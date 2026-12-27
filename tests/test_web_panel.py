"""V2 panel HTTP and CLI integration. All votes and predictions are synthetic."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if find_spec("fastapi"):
    from fastapi.testclient import TestClient
    from zhiyu_finance import web_annotation as web
    from zhiyu_finance.meta import judge_v2
    from zhiyu_finance.meta.panel import Panel
    from zhiyu_finance.web import create_app


@unittest.skipUnless(find_spec("fastapi"), "需要可选 Web 依赖")
class PanelWebTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.folder / "panels.sqlite"
        self.tasks = [t.model_copy(update={
            "question": "模拟评审题 " + t.question,
            "evidence": [e.model_copy(update={"text": "模拟材料 " + e.text}) for e in t.evidence],
        }) for t in web.exercises()[:2]]
        self.app = web.standalone(self.db, self.tasks, split="selection")
        self.panel = Panel(self.db, self.tasks, split="selection")
        self.a = self.client()
        self.b = self.client()
        self.review = self.client()
        self.ratings = {
            "A01": dict(verdict="FAIL", overall_score=2, answerability="NONE",
                        error_types=["M07"], reason="仅提供方案，未披露实际进度"),
            "A02": dict(verdict="PASS", overall_score=5, answerability="FULL",
                        error_types=[], reason="8500 万元等于 0.85 亿元"),
        }
        self.other = {**self.ratings, "A01": dict(verdict="PASS", overall_score=5,
                      answerability="FULL", error_types=[], reason="模拟宽松的第二份判断")}

    def client(self, app=None):
        async def loopback(scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=("127.0.0.1", 10000))
            await (app or self.app)(scope, receive, send)

        return self.enterContext(TestClient(loopback, base_url="http://localhost", headers={
            "origin": "http://localhost", "x-zhiyu-client": "annotation",
        }))

    def post(self, client, action, status=200, **data):
        response = client.post("/api/panel/" + action, json=data)
        self.assertEqual(response.status_code, status)
        return response.json()

    def start(self, tokens):
        sessions = []
        for name, client in (("a", self.a), ("b", self.b), ("reviewer", self.review)):
            result = self.post(client, "start", code=tokens[name])
            self.assertNotIn(tokens[name], json.dumps(result))
            self.assertEqual(result["state"]["role"], name)
            self.assertEqual(result["schema"]["version"], "2.0")
            self.assertEqual(len(result["schema"]["scores"]), 5)
            expected = self.tasks[::-1] if name == "b" else self.tasks
            self.assertEqual(result["cases"], [t.model_dump() for t in expected])
            sessions.append(result["session"])
        return sessions

    def test_blind_until_both_return(self):
        self.assertEqual(self.post(self.a, "load"), {"state": None, "private": True})
        a, b, reviewer = self.start(self.panel.issue())
        self.post(self.a, "submit", session=a, revision=0, answers=self.ratings)
        self.post(self.a, "freeze", 401, session=a, revision=1)
        waiting = self.post(self.review, "load")["state"]
        self.assertEqual(waiting["returned"], 1)
        self.assertFalse(waiting["ready"])
        self.assertNotIn("reviews", waiting)
        self.assertNotIn("quality", waiting)
        self.post(self.review, "submit", 409, session=reviewer, revision=0, answers=self.ratings)
        self.post(self.b, "submit", 409, session=a, revision=0, answers=self.other)
        self.post(self.b, "submit", session=b, revision=0, answers=self.other)
        ready = self.post(self.review, "load")["state"]
        self.assertEqual(ready["reviews"], [self.ratings, self.other])
        self.assertEqual(ready["quality"]["conflicts"], ["A01"])
        stats = ready["quality"]["agreement"]
        self.assertEqual((stats["valid"], stats["agreement"], stats["bias"]), (2, .5, 1.5))
        for client in (self.a, self.b):
            state = self.post(client, "load")["state"]
            self.assertTrue({"quality", "reviews", "returned", "batch", "split"}.isdisjoint(state))

    def test_missing_is_not_a_disagreement_but_different_shared_scores_are(self):
        a, b, _ = self.start(self.panel.issue())
        first = {key: dict(v, dimensions={"factuality": 4}) for key, v in self.ratings.items()}
        second = {**self.ratings, "A02": dict(self.ratings["A02"], dimensions={"factuality": 5})}
        self.post(self.a, "submit", session=a, revision=0, answers=first)
        self.post(self.b, "submit", session=b, revision=0, answers=second)
        quality = self.post(self.review, "load")["state"]["quality"]
        self.assertEqual(quality["conflicts"], ["A02"])
        self.assertEqual(quality["unmatched_optional"], ["A01"])

    def test_unresolved_then_revise_and_freeze(self):
        a, b, reviewer = self.start(self.panel.issue())
        self.post(self.a, "submit", session=a, revision=0, answers=self.ratings)
        self.post(self.b, "submit", session=b, revision=0, answers=self.other)
        disputed = {**self.ratings, "A01": dict(verdict="UNSURE", overall_score=None,
                    answerability="AMBIGUOUS", error_types=[], reason="材料待核")}
        state = self.post(self.review, "submit", session=reviewer, revision=0, answers=disputed)["state"]
        self.assertTrue(state["can_revise"])
        self.assertEqual(state["quality"]["unresolved"], 1)
        self.post(self.review, "freeze", 409, session=reviewer, revision=1)
        state = self.post(self.review, "submit", session=reviewer, revision=1, answers=self.ratings)["state"]
        self.assertEqual(state["quality"]["scores"], [0, 1, 0, 0, 1])
        self.post(self.review, "freeze", 409, session=reviewer, revision=1)
        frozen = self.post(self.review, "freeze", session=reviewer, revision=2)["state"]
        self.assertEqual(self.panel.snapshot()["digest"], frozen["digest"])
        self.assertTrue(frozen["frozen"])
        self.post(self.review, "save", 409, session=reviewer, revision=2, answers=self.other)
        after = self.post(self.b, "load")["state"]
        self.assertEqual(after["answers"], self.other)
        self.assertNotIn("reviews", after)
        self.assertNotIn("quality", after)

    def test_invalid_claim_and_unknown_fields_do_not_leak(self):
        a, _, _ = self.start(self.panel.issue())
        claim = dict(id="c1", text="0.85 亿元", label="S", evidence_refs=[1], quotes=["unknown-source"])
        bad = {**self.ratings, "A02": {**self.ratings["A02"], "claims": [claim]}}
        state = self.post(self.a, "save", revision=0, session=a, answers=bad)["state"]
        self.assertEqual(list(state["issues"]), ["A02"])
        self.assertNotIn("unknown-source", json.dumps(state["issues"]))
        response = self.post(self.a, "submit", 422, revision=1, session=a, answers=bad)
        self.assertNotIn("unknown-source", json.dumps(response))
        self.post(self.a, "submit", 422, session=a, revision=1, answers=self.ratings, role="reviewer")
        self.assertIsNone(self.post(self.a, "load")["state"]["receipt"])

    def test_v1_and_v2_boundaries(self):
        old = web.Store(self.db, self.tasks)
        old_code = old.issue()
        self.post(self.a, "start", 401, code=old_code)
        self.assertEqual(self.a.post(web.API + "/load", json={}).status_code, 404)
        main = self.client(create_app("demo", annotation_db=self.folder / "practice.sqlite"))
        self.assertIn("/assets/annotate.js", main.get("/annotate").text)
        self.assertIn("/assets/panel.js", main.get("/annotate/v2").text)
        self.assertIn("/assets/panel.js", self.a.get("/annotate").text)
        self.assertEqual(self.a.get("/assets/evaluation.json").status_code, 404)
        v1 = main.post(web.API + "/start", json={}).json()
        v2 = self.post(main, "start")
        self.assertNotEqual(v1["session"], v2["session"])
        self.assertFalse(v2["private"])
        self.post(main, "save", revision=0, session=v2["session"], answers=self.ratings)
        self.assertEqual(main.post(web.API + "/load", json={}).json()["state"]["answers"], {})
        self.post(main, "freeze", 404, revision=1, session=v2["session"])
        self.post(main, "leave")
        self.assertIsNone(self.post(main, "load")["state"])
        self.assertEqual(main.post(web.API + "/load", json={}).json()["session"], v1["session"])

    def test_cli_blocks_public_tasks_in_selection_and_blind_even_in_empty_db(self):
        inputs = self.folder / "renamed.jsonl"
        public = web.exercises()[0].model_copy(update={"case_id": "new-id"})
        inputs.write_text(public.model_dump_json() + "\n", encoding="utf-8")
        for split in ("selection", "blind"):
            argv = ["web_annotation", "--panel", split, "--db", str(self.db),
                    "--inputs", str(inputs), "issue"]
            with patch.object(sys, "argv", argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                web.main()

    def test_cli_to_frozen_snapshot_to_model_comparison(self):
        inputs = self.folder / "inputs.jsonl"
        inputs.write_text("".join(t.model_dump_json() + "\n" for t in self.tasks), encoding="utf-8")
        snapshot = self.folder / "gold.json"

        def cli(*args):
            argv = ["web_annotation", "--panel", "selection", "--db", str(self.db),
                    "--inputs", str(inputs), *map(str, args)]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as log, \
                    redirect_stderr(io.StringIO()):
                web.main()
                return log.getvalue()

        for args in (("issue", "--count", 1), ("export", "--out", snapshot)):
            with self.assertRaises(SystemExit):
                cli(*args)
        self.assertFalse(snapshot.exists())
        links = dict(line.split("\t") for line in cli("issue").splitlines())
        self.assertEqual(set(links), {"a", "b", "reviewer"})
        tokens = {k: v.removeprefix("/annotate#invite=") for k, v in links.items()}
        self.assertEqual(len(set(tokens.values())), 3)
        with self.assertRaises(SystemExit):
            cli("issue")
        a, b, reviewer = self.start(tokens)
        self.post(self.a, "submit", session=a, revision=0, answers=self.ratings)
        self.post(self.b, "submit", session=b, revision=0, answers=self.other)
        self.post(self.review, "submit", session=reviewer, revision=0, answers=self.ratings)
        state = self.post(self.review, "freeze", session=reviewer, revision=1)["state"]
        self.assertIn(state["digest"], cli("export", "--out", snapshot))
        body = snapshot.read_text(encoding="utf-8")
        for token in tokens.values():
            self.assertNotIn(token, body)
        with self.assertRaises(SystemExit):
            cli("export", "--out", snapshot)
        self.assertEqual(snapshot.read_text(encoding="utf-8"), body)
        predictions = self.folder / "simulated.jsonl"
        with predictions.open("x", encoding="utf-8") as out:
            for key, digest in json.loads(body)["input_hashes"].items():
                out.write(json.dumps(dict(case_id=key, input_hash=digest, model_id="synthetic",
                          rubric_version="2.0", simulated=True, evaluation=self.other[key])) + "\n")
        report = judge_v2.compare(inputs, snapshot, predictions)
        self.assertTrue(report["simulated"])
        self.assertEqual(report["snapshot_digest"], state["digest"])
        self.assertEqual(report["summary"]["bias"], 1.5)
        self.assertEqual(report["before_adjudication"], state["quality"]["agreement"])
