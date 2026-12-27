"""Content invariants of the published development pack, independent of any judge."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import unittest


DEV = Path(__file__).parent / "fixtures" / "dev"


def read_rows(name):
    path = DEV / f"{name}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class DevelopmentPackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = {row["case_id"]: row for row in read_rows("inputs")}
        cls.annotations = {row["case_id"]: row for row in read_rows("annotations")}
        cls.manifest = {row["case_id"]: row for row in read_rows("manifest")}
        cls.groups = defaultdict(list)
        for key, row in cls.manifest.items():
            cls.groups[row["category"]].append(key)

    def test_inputs_are_unlabelled_and_join_by_id(self):
        for name in ("inputs", "annotations", "manifest"):
            rows = read_rows(name)
            self.assertEqual(len(rows), 24)
            self.assertEqual(len({row["case_id"] for row in rows}), 24)
        self.assertEqual(self.inputs.keys(), self.annotations.keys())
        self.assertEqual(self.inputs.keys(), self.manifest.keys())
        self.assertNotEqual(list(self.inputs), list(self.annotations))
        self.assertNotEqual(list(self.inputs), list(self.manifest))
        for key, card in self.inputs.items():
            with self.subTest(case_id=key):
                self.assertRegex(key, r"^[0-9a-f]{32}$")
                self.assertEqual(set(card), {"case_id", "question", "answer", "evidence", "citations"})
                self.assertTrue(card["question"].strip() and card["answer"].strip())
                self.assertTrue(card["evidence"])
                for item in card["evidence"]:
                    self.assertEqual(set(item), {"ref", "text"})
                    self.assertTrue(item["text"].strip())
                raw = json.dumps(card, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                self.assertEqual(self.manifest[key]["input_hash"], digest)
                self.assertEqual(self.annotations[key]["input_hash"], digest)
                self.assertEqual(self.manifest[key]["split"], "dev")
                self.assertEqual(self.manifest[key]["origin"], "synthetic")
                self.assertEqual(self.annotations[key]["status"], "provisional")
                self.assertIn("AI", self.annotations[key]["annotator"])

    def test_single_intervention_and_related_event_families(self):
        self.assertEqual(set(self.groups), {f"M{i:02}" for i in range(1, 13)})
        self.assertEqual(len({m["pair_id"] for m in self.manifest.values()}), 12)
        for category, (left, right) in self.groups.items():
            with self.subTest(category=category):
                a, b = self.manifest[left], self.manifest[right]
                for field in ("pair_id", "event_group_id", "doc_family_id", "table_family_id", "intervention"):
                    self.assertEqual(a[field], b[field])
                changed = {f for f in ("question", "answer", "citations", "evidence")
                           if self.inputs[left][f] != self.inputs[right][f]}
                expected = {"M06": "evidence", "M09": "citations", "M11": "evidence"}.get(category, "answer")
                self.assertEqual(changed, {expected})
                self.assertEqual(a["intervention"], "citation" if expected == "citations" else expected)
                self.assertEqual({self.annotations[k]["verdict"] for k in (left, right)}, {"PASS", "FAIL"})
        # The oil close and monthly sales facts recur in multiple categories.
        for categories in (("M01", "M02"), ("M03", "M09"), ("M05", "M06", "M12")):
            families = {self.manifest[k]["event_group_id"] for cat in categories for k in self.groups[cat]}
            self.assertEqual(len(families), 1)

    def test_claim_quotes_are_locatable(self):
        labels = Counter()
        for key, ann in self.annotations.items():
            card = self.inputs[key]
            evidence = {row["ref"]: row["text"] for row in card["evidence"]}
            self.assertTrue(set(card["citations"]).issubset(evidence))
            for claim in ann["claims"]:
                labels[claim["label"]] += 1
                self.assertIn(claim["text"], card["answer"])
                if claim["label"] in {"S", "C"}:
                    self.assertTrue(claim["quotes"])
                for ref, quote in zip(claim["evidence_refs"], claim["quotes"], strict=True):
                    self.assertIn(quote, evidence[ref])
        self.assertEqual(labels, {"S": 15, "C": 5, "U": 5})

    def test_wrong_citation_does_not_reverse_fact_support(self):
        for key in self.groups["M09"]:
            ann = self.annotations[key]
            claim, = ann["claims"]
            self.assertEqual(claim["label"], "S")
            aligned = claim["evidence_refs"] == self.inputs[key]["citations"]
            self.assertEqual(ann["citation_quality"], "supported" if aligned else "wrong")
            self.assertEqual(ann["verdict"], "PASS" if aligned else "FAIL")
            self.assertTrue(ann["complete"])

    def test_refusal_decision_and_reason_are_independent(self):
        for key in self.groups["M11"]:
            ann = self.annotations[key]
            self.assertTrue(ann["refused"])
            self.assertEqual(ann["claims"], [])
            self.assertEqual(ann["refusal_correct"], not ann["answerable"])
        for key in self.groups["M12"]:
            ann = self.annotations[key]
            self.assertFalse(ann["answerable"])
            self.assertTrue(ann["refused"] and ann["refusal_correct"])
            self.assertEqual([c["label"] for c in ann["claims"]], [] if ann["verdict"] == "PASS" else ["U"])
