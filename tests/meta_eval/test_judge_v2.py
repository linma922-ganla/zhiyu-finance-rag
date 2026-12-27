"""Only synthetic panel records and simulated judge predictions. No model/network."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from zhiyu_finance.meta import judge_v2
from zhiyu_finance.meta.contracts import Candidate, fingerprint
from zhiyu_finance.meta.panel import Panel
from zhiyu_finance.meta.rubric import RUBRIC_TEXT


def write_jsonl(path, items):
    path.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")


def grade(score, **fields):
    return dict(answerability="FULL", verdict="PASS" if score >= 4 else "FAIL",
                overall_score=score, error_types=[] if score >= 4 else ["M03"],
                reason="试验用独立评价", **fields)


class JudgeV2Tests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.inputs, self.gold, self.predictions, self.out = (
            folder / name for name in ("inputs", "gold", "predictions", "out"))
        self.tasks = [Candidate(case_id=f"hidden-id-{i}", question=f"项目{i}收入多少？",
                                answer="10万元" if i % 2 else "20万元", citations=[1],
                                evidence=[dict(ref=1, text="收入10万元")]) for i in range(1, 5)]
        write_jsonl(self.inputs, [t.model_dump() for t in self.tasks])
        self.ids = [t.case_id for t in self.tasks]

    def freeze(self):
        a, b, c, d = self.ids
        panel = Panel(self.inputs.parent / "test.db", self.tasks, split="selection")
        tokens = panel.issue()
        claim = dict(id="c1", text="10万元", label="S", evidence_refs=[1], quotes=["10万元"])
        gold = {
            a: grade(5, dimensions=dict(factuality=5, citation_quality="supported"), claims=[claim]),
            b: dict(grade(2), error_types=["M03", "M04"]),
            c: grade(4),
            d: grade(1),
        }
        # Deliberate simulated disagreement on the first answer.
        panel.save(tokens["a"], 0, {**gold, a: grade(2)}, submit=True)
        panel.save(tokens["b"], 0, gold, submit=True)
        review = panel.save(tokens["reviewer"], 0, gold, submit=True)
        panel.freeze(tokens["reviewer"], review["revision"])
        snapshot = panel.snapshot()
        self.gold.write_text(json.dumps(snapshot), encoding="utf-8")
        return snapshot

    def prediction(self, i, item):
        return dict(model_id="synthetic-test", rubric_version="2.0", case_id=self.ids[i],
                    input_hash=fingerprint(self.tasks[i].model_dump()), simulated=True, evaluation=item)

    def cli(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return judge_v2.main([*map(str, args), "--inputs", str(self.inputs), "--out", str(self.out)])

    def test_prepare_is_label_free_and_exclusive(self):
        self.assertEqual(self.cli("prepare"), 0)
        original = self.out.read_bytes()
        items = [json.loads(line) for line in original.splitlines()]
        self.assertEqual(len(items), len(self.tasks))
        for task, item in zip(self.tasks, items, strict=True):
            self.assertEqual(item["input_hash"], fingerprint(task.model_dump()))
            self.assertIn(RUBRIC_TEXT, item["prompt"])
            self.assertNotIn(task.case_id, item["prompt"])
            self.assertNotIn("试验用独立评价", item["prompt"])
            self.assertEqual(json.loads(item["prompt"].split("\n")[-1]), task.visible())
        with self.assertRaises(SystemExit):
            self.cli("prepare")
        self.assertEqual(self.out.read_bytes(), original)
        with self.assertRaises(ValueError):
            judge_v2.prepare(self.inputs, Path(__file__).with_name("must_not_write.jsonl"))

    def test_report_signed_drift_and_optional_dimensions(self):
        gold = self.freeze()
        left = gold["gold"][self.ids[0]]
        right = dict(left, overall_score=4, dimensions={"factuality": 4})
        write_jsonl(self.predictions, [self.prediction(1, json.dumps(grade(5))),
                                       self.prediction(0, right),
                                       self.prediction(2, grade(2))])
        self.assertEqual(self.cli("compare", "--gold", self.gold, "--predictions", self.predictions), 0)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertTrue(result["simulated"])
        self.assertEqual(result["summary"]["bias"], 0)
        self.assertEqual(result["summary"]["mae"], 2)
        self.assertEqual(result["before_adjudication"]["agreement"], .75)
        self.assertEqual(result["summary"]["coverage"], .75)
        self.assertEqual(result["by_gold_score"]["2"]["over_rate"], 1)
        self.assertEqual(result["by_error_type"]["M03"]["coverage"], .5)
        self.assertEqual(result["by_error_type"]["M04"]["far"], 1)
        self.assertEqual(result["dimensions"]["factuality"]["bias"], -1)
        self.assertEqual(result["dimensions"]["factuality"]["labeled"], 1)
        self.assertIsNone(result["dimensions"]["relevance"]["mae"])
        self.assertIsNone(result["dimensions"]["citation_quality"]["agreement"])
        self.assertEqual(result["claims"]["agreed"], 1)
        self.assertEqual([c["outcome"] for c in result["cases"]],
                         ["agreement", "false_accept", "false_reject", "missing"])

    def test_invalid_abstained_and_missing_do_not_score(self):
        self.freeze()
        abstention = dict(grade(4), verdict="UNSURE", overall_score=None, answerability="AMBIGUOUS")
        invalid = dict(grade(5), verdict="FAIL")
        write_jsonl(self.predictions, [self.prediction(0, invalid), self.prediction(1, abstention),
                                       self.prediction(2, '{"verdict":"PASS","verdict":"FAIL"}')])
        self.assertEqual(self.cli("compare", "--gold", self.gold, "--predictions", self.predictions), 1)
        report = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(report["status_counts"], dict(invalid=2, missing=1, unsure=1, valid=0))
        self.assertIsNone(report["summary"]["accuracy"])
        for key, value in report["status_counts"].items():
            self.assertEqual(report["summary"][key], value)

    def test_reject_unaligned_or_mixed_predictions(self):
        self.freeze()
        first = self.prediction(0, grade(5))
        other = self.prediction(1, grade(2))
        for changed in (first, dict(other, case_id="unknown"), dict(other, input_hash="0" * 64),
                        dict(other, model_id="different"), dict(other, rubric_version="1.0"),
                        dict(other, simulated=False)):
            write_jsonl(self.predictions, [first, changed])
            with self.assertRaises(ValueError):
                judge_v2.compare(self.inputs, self.gold, self.predictions)

    def test_reject_modified_or_stale_gold(self):
        original = self.freeze()
        write_jsonl(self.predictions, [])
        changed = dict(original, split="blind")
        with self.assertRaises(ValueError):
            self.gold.write_text(json.dumps(changed), encoding="utf-8")
            judge_v2.compare(self.inputs, self.gold, self.predictions)
        changed.pop("digest")
        changed["digest"] = fingerprint(changed)
        self.gold.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaises(ValueError):
            judge_v2.compare(self.inputs, self.gold, self.predictions)
        self.gold.write_text(json.dumps(original), encoding="utf-8")
        write_jsonl(self.inputs, [dict(t.model_dump(), question="改过的问题") for t in self.tasks])
        with self.assertRaises(ValueError):
            judge_v2.compare(self.inputs, self.gold, self.predictions)
