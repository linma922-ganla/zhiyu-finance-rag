from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from zhiyu_finance.meta.ballots import Conflict, Denied, Invalid, Store
from zhiyu_finance.meta.contracts import Candidate, fingerprint
from zhiyu_finance.meta.panel import Panel


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "new" / "batch.sqlite"
        self.tasks = [Candidate(case_id=k, question=f"{k}月营业额？", citations=[1],
                                evidence=[dict(ref=1, text=f"{k}月营业额15万元。")],
                                answer=f"{k}月营业额为15万元。") for k in ("3", "4")]
        self.panel = Panel(self.path, self.tasks)
        self.codes = self.panel.issue()
        self.a, self.b, self.reviewer = (self.codes[k] for k in ("a", "b", "reviewer"))
        self.good = {k: dict(verdict="PASS", overall_score=5, answerability="FULL",
                             error_types=[], reason="营业额与原文一致") for k in ("3", "4")}
        self.bad = {**self.good, "4": dict(verdict="FAIL", overall_score=2, answerability="FULL",
                                          error_types=["M03"], reason="数值不符")}
        self.unsure = {**self.good, "4": dict(verdict="UNSURE", overall_score=None, answerability="AMBIGUOUS",
                                             error_types=[], reason="口径需复核")}

    def both(self):
        self.panel.save(self.a, 0, self.good, submit=True)
        self.panel.save(self.b, 0, self.bad, submit=True)

    def test_isolated_once_and_unchanged_legacy(self):
        self.assertEqual(len(set(self.codes.values())), 3)
        other = Store(self.path, self.tasks)
        token = other.issue()
        other.save(token, 0, {"3": {"reason": "旧版草稿"}})
        with self.assertRaises(Denied):
            self.panel.read(token)
        with self.assertRaises(Denied):
            other.read(self.a)
        with self.assertRaises(Conflict):
            self.panel.issue()
        self.assertEqual(other.read(token)["answers"]["3"]["reason"], "旧版草稿")
        for code in self.codes.values():
            self.assertNotIn(code.encode(), self.path.read_bytes())
        reopened = Panel(self.path, self.tasks[::-1])
        self.assertEqual(reopened.read(self.a)["case_order"], ["3", "4"])
        self.assertEqual(reopened.read(self.b)["case_order"], ["4", "3"])
        self.panel.save(self.a, 0, {"3": {"reason": "临时草稿"}})
        self.assertEqual(reopened.read(self.reviewer)["reviews"], [None, None])
        self.assertEqual(reopened.read(self.b)["answers"], {})
        a = self.panel.save(self.a, 1, self.good, submit=True)
        self.assertEqual(self.panel.save(self.a, 1, self.good, submit=True), a)
        self.assertEqual(reopened.read(self.reviewer)["reviews"], [self.good, None])
        self.assertFalse(reopened.read(self.reviewer)["ready"])
        self.assertNotIn("reviews", reopened.read(self.b))
        with self.assertRaises(Conflict):
            self.panel.save(self.reviewer, 0, self.good, submit=True)
        with self.assertRaises(Conflict):
            self.panel.save(self.a, 2, self.bad, submit=True)

    def test_validation_atomicity(self):
        for answers in ({"5": {}}, None, {"3": {"verdict": "invalid"}}):
            with self.assertRaises(Invalid):
                self.panel.save(self.a, 0, answers)
        for answers in ({"3": self.good["3"]}, {**self.good, "4": {}},
                        {**self.bad, "4": {**self.bad["4"], "overall_score": 3}},
                        {**self.good, "4": {**self.good["4"], "verdict": "FAIL"}}):
            with self.assertRaises(Invalid):
                self.panel.save(self.a, 0, answers, submit=True)
        for revision in (False, -1, 0.0):
            with self.assertRaises(Invalid):
                self.panel.save(self.a, revision, self.good)
        self.assertEqual(self.panel.read(self.a)["revision"], 0)
        self.assertEqual(self.panel.read(self.a)["answers"], {})

    def test_partition_guard_ignores_case_ids_and_formatting(self):
        changed = [self.tasks[0].model_copy(update={"case_id": "new", "answer": "未知"})]
        with self.assertRaises(Denied):
            Panel(self.path, changed).read(self.a)
        for item in (changed[0].model_copy(update={"question": "不同问题"}),
                     changed[0].model_copy(update={"question": "３ 月 营业额?", "evidence": []})):
            with self.assertRaises(Conflict):
                Panel(self.path, [item], split="blind").issue()
        independent = changed[0].model_copy(update={"question": "其他月份？", "evidence": []})
        valid = Panel(self.path, [independent], split="selection")
        self.assertEqual(valid.read(valid.issue()["a"])["answers"], {})
        with self.assertRaises(Invalid):
            Panel(self.path, self.tasks * 2)
        with self.assertRaises(Invalid):
            Panel(self.path, self.tasks, split="unknown")

    def test_unresolved_revision_and_frozen_export(self):
        with self.assertRaises(Conflict):
            self.panel.snapshot()
        with self.assertRaises(Denied):
            self.panel.freeze(self.a, 0)
        self.both()
        self.assertTrue(self.panel.read(self.reviewer)["ready"])
        disputed = self.panel.save(self.reviewer, 0, self.unsure, submit=True)
        self.assertTrue(disputed["can_revise"])
        with self.assertRaises(Conflict):
            self.panel.freeze(self.reviewer, 1)
        self.panel.save(self.reviewer, 1, self.good)
        with self.assertRaises(Conflict):
            self.panel.freeze(self.reviewer, 2)
        self.panel.save(self.reviewer, 2, self.good, submit=True)
        with closing(sqlite3.connect(self.path)) as db:
            receipt, answers = db.execute("SELECT receipt, answers FROM panel_v2_disputed").fetchone()
            self.assertEqual(receipt, disputed["receipt"])
            self.assertEqual(json.loads(answers), self.unsure)
        with self.assertRaises(Conflict):
            self.panel.freeze(self.reviewer, 2)
        state = self.panel.freeze(self.reviewer, 3)
        self.assertTrue(state["frozen"])
        self.assertFalse(state["can_revise"])
        with self.assertRaises(Conflict):
            self.panel.freeze(self.reviewer, 3)
        with self.assertRaises(Conflict):
            self.panel.save(self.reviewer, 3, self.bad)
        payload = Panel(self.path, self.tasks).snapshot()
        self.assertEqual(payload["gold"], self.good)
        self.assertEqual(payload["reviews"], [self.good, self.bad])
        self.assertEqual(payload["split"], "dev")
        self.assertEqual(payload["input_hashes"], {t.case_id: fingerprint(t.model_dump()) for t in self.tasks})
        self.assertEqual(payload["digest"], state["digest"])
        self.assertEqual(payload.pop("digest"), fingerprint(payload))
        for token in self.codes.values():
            self.assertNotIn(token, json.dumps(payload))
            self.assertNotIn(hashlib.sha256(token.encode()).hexdigest(), json.dumps(payload))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE panel_v2_snapshot SET payload='{}'")
        with self.assertRaises(Invalid):
            self.panel.snapshot()

    def test_concurrent_writers(self):
        def race(operation):
            start = Barrier(2)

            def run():
                start.wait(timeout=5)
                try:
                    operation()
                except Conflict:
                    return False
                return True

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = [pool.submit(run) for _ in range(2)]
            self.assertCountEqual([f.result() for f in results], [True, False])

        race(lambda: self.panel.save(self.a, 0, self.good))
        self.panel.save(self.a, 1, self.unsure, submit=True)
        self.panel.save(self.b, 0, self.good, submit=True)
        self.panel.save(self.reviewer, 0, self.good, submit=True)
        race(lambda: self.panel.freeze(self.reviewer, 1))
        self.assertEqual(self.panel.snapshot()["reviews"], [self.unsure, self.good])
