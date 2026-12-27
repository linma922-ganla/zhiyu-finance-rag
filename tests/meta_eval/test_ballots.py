from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from zhiyu_finance.meta.ballots import Conflict, Denied, Invalid, Store
from zhiyu_finance.meta.contracts import Candidate, fingerprint


class BallotTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "private" / "test.sqlite"
        self.items = [Candidate(case_id=k, question="本期营收？", evidence=[], answer="未提供。", citations=[])
                      for k in ("A", "B")]
        self.store = Store(self.path, self.items)
        self.token = self.store.issue()
        self.answers = {"A": {"verdict": "PASS", "reason": "材料未披露"},
                        "B": {"verdict": "UNSURE", "reason": "本期口径不清"}}

    def test_isolation_and_reopen(self):
        other = self.store.issue()
        state = self.store.save(self.token, 0, {"A": {"verdict": "FAIL"}, "B": {"reason": "口径"}})
        self.assertEqual(state["revision"], 1)
        self.assertEqual(state["answers"]["A"]["reason"], "")
        self.assertIsNone(state["answers"]["B"]["verdict"])
        reopened = Store(self.path, self.items[::-1])
        self.assertEqual(reopened.read(self.token), state)
        self.assertEqual(reopened.read(other), dict(revision=0, answers={}, receipt=None, submitted_at=None))
        self.assertEqual(reopened.submissions(), [])
        self.assertNotIn(self.token.encode(), self.path.read_bytes())
        for bad in [None, 123, "", "x" * 43, self.token + "x"]:
            with self.assertRaises(Denied):
                self.store.read(bad)
            with self.assertRaises(Denied):
                self.store.save(bad, 0, {})

    def test_changed_batch(self):
        self.store.save(self.token, 0, self.answers, submit=True)
        changed = Store(self.path, [self.items[0], self.items[1].model_copy(update={"answer": "新版本"})])
        self.assertNotEqual(changed.batch, self.store.batch)
        with self.assertRaises(Denied):
            changed.read(self.token)
        with self.assertRaises(Denied):
            changed.save(self.token, 1, self.answers, submit=True)
        self.assertEqual(changed.submissions(), [])
        for items in ([], self.items * 2):
            with self.assertRaises(Invalid):
                Store(self.path, items)

    def test_validation_is_atomic(self):
        for invalid in (None, [], {"C": {}}, {"A": False}, {"A": {"verdict": "P"}},
                        {"A": {"reason": "\ud800"}}, {"A": {"reason": "\x00"}},
                        {"A": {"reason": 1}}, {"A": {"reason": "a" * 301}}, {"A": {"gold": 1}}):
            with self.assertRaises(Invalid):
                self.store.save(self.token, 0, invalid)
        for rev in (False, -1, 0.0, "0"):
            with self.assertRaises(Invalid):
                self.store.save(self.token, rev, self.answers)
        for incomplete in ({"A": self.answers["A"]}, {**self.answers, "A": {"reason": "?"}},
                           {**self.answers, "B": {"verdict": "PASS", "reason": " \t\n"}}):
            with self.assertRaises(Invalid):
                self.store.save(self.token, 0, incomplete, submit=True)
        self.assertEqual(self.store.read(self.token)["revision"], 0)

    def test_submission_and_export(self):
        other = self.store.issue()
        self.store.save(other, 0, self.answers)
        final = self.store.save(self.token, 0, self.answers, submit=True)
        self.assertTrue(final["submitted_at"])
        self.assertTrue(final["receipt"])
        self.assertEqual(self.store.save(self.token, 0, self.answers, submit=True), final)
        for submit in (True, False):
            with self.assertRaises(Conflict):
                self.store.save(self.token, 1, {}, submit=submit)
        rows = self.store.submissions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["answers"], self.answers)
        self.assertEqual(rows[0]["receipt"], final["receipt"])
        self.assertEqual(rows[0]["input_hashes"], {c.case_id: fingerprint(c.model_dump()) for c in self.items})
        self.assertEqual(rows, Store(self.path, self.items).submissions())
        self.assertNotIn(self.token, json.dumps(rows))
        self.assertNotIn(hashlib.sha256(self.token.encode()).hexdigest(), json.dumps(rows))
        with self.assertRaises(Denied):
            self.store.read(final["receipt"])
        self.store.save(other, 1, self.answers, submit=True)
        self.assertEqual(len({s["annotator"] for s in self.store.submissions()}), 2)

    def test_concurrent_writes_only_one_wins(self):
        barrier = Barrier(2)

        def write(k):
            barrier.wait(timeout=5)
            try:
                self.store.save(self.token, 0, {k: self.answers[k]})
                return k
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ["A", "B"]))
        self.assertEqual(results.count(None), 1)
        winner = next(k for k in results if k is not None)
        self.assertEqual(self.store.read(self.token)["answers"], {winner: self.answers[winner]})
