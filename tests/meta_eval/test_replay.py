"""Integration tests against public synthetic inputs only."""
import io
import json
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from zhiyu_finance.meta.__main__ import main
from zhiyu_finance.meta.contracts import fingerprint, load_dataset
from zhiyu_finance.meta.replay import replay, simulate, stability
from .audit_legacy import audit

DEV = Path(__file__).parent / "fixtures" / "dev"


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


class ReplayTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.data = self.tmp / "dev"
        shutil.copytree(DEV, self.data)
        self.inputs = self.data / "inputs.jsonl"
        self.labels = self.data / "annotations.jsonl"
        self.manifest = self.data / "manifest.jsonl"
        self.log = self.tmp / "sim.jsonl"
        simulate(self.inputs, self.log, repeats=3)

    def demo(self):
        return replay(self.data, self.log, include_provisional=True)

    def test_replay_and_simulation_are_offline_and_deterministic(self):
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            first = self.demo()
            self.assertEqual(first, self.demo())
            self.assertTrue(first["simulated"])
            self.assertEqual(first["summary"]["total"], 24)
            self.assertEqual(first["summary"]["valid"], 20)
            self.assertEqual(len(first["repetitions"]), 3)
            self.assertEqual(first["summary"]["pairs"]["eligible"], 12)
            self.assertEqual(len(first["by_category"]), 12)
            self.assertEqual(len(first["cases"]), 24)
            self.assertEqual(first["summary"]["invalid_output_rate"], 1 / 21)
            self.assertEqual(first["summary"]["call_failure_rate"], 2 / 23)
            self.assertTrue(all(r["simulated"] for r in read(self.log)))
            self.assertIsNone(first["summary"]["resources"]["cost_usd"])
            json.dumps(first, allow_nan=False)
            independent = self.tmp / "only_inputs.jsonl"
            shutil.copyfile(self.inputs, independent)
            second = self.tmp / "second.jsonl"
            simulate(independent, second)
            self.assertEqual(second.read_bytes(), self.log.read_bytes())
            with self.assertRaises(FileExistsError):
                simulate(independent, second)

    def test_unadjudicated_golds_excluded_by_default(self):
        report = replay(self.data, self.log)
        self.assertEqual(report["summary"]["pending"], 24)
        self.assertIsNone(report["summary"]["accuracy"])
        self.assertIsNone(report["summary"]["claims"]["agreement"])
        self.assertTrue(all(r["gold"] is None for r in report["cases"]))
        labels = read(self.labels)
        labels[0].update(status="adjudicated", annotator="fixture-reviewer")
        labels[1].update(status="disputed", verdict=None)
        write(self.labels, labels)
        self.assertEqual(replay(self.data, self.log)["summary"]["eligible"], 1)
        self.assertEqual(self.demo()["summary"]["eligible"], 23)

    def test_diagnostics_reconcile_and_no_errors_are_assigned_to_missing_judgments(self):
        report = self.demo()
        summary, diagnostics = report["summary"], report["diagnostics"]
        groups = diagnostics["by_outcome"]
        self.assertEqual(len(groups["false_accept"]), summary["confusion"]["fp"])
        self.assertEqual(len(groups["false_reject"]), summary["confusion"]["fn"])
        self.assertEqual(len(groups["unavailable"]), 4)
        for key in ("false_support", "false_rejection", "missed", "extra"):
            self.assertEqual(len(diagnostics["claim_errors"].get(key, [])), summary["claims"][key])
        self.assertEqual(sum(p["result"] == "correct" for p in diagnostics["pairs"].values()),
                         summary["pairs"]["correct"])

    def test_historical_probe_only_substitutes_candidate_text(self):
        results = audit()["cases"]
        self.assertEqual(len(results), 4)
        self.assertEqual({r["question_id"] for r in results}, {"F092", "F098"})
        self.assertTrue(all(r["source"] == "synthetic_answer_edit" for r in results))
        # No release gate on whether an old or improved grader catches the mutations.
        self.assertTrue(all(type(r["correct"]) is bool for r in results))
        self.assertEqual(sum(r["expected"] == "FAIL" for r in results), 2)

    def test_input_change_requires_new_annotation_and_invalidates_old_attempt(self):
        # Change the response only for a pair in which the answer is the intervention.
        manifest = read(self.manifest)
        key = next(m["case_id"] for m in manifest if m["intervention"] == "answer")
        cases = read(self.inputs)
        edited = next(c for c in cases if c["case_id"] == key)
        edited["answer"] += "。"
        write(self.inputs, cases)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.demo()
        for path in (self.manifest, self.labels):
            rows = read(path)
            next(r for r in rows if r["case_id"] == key)["input_hash"] = fingerprint(edited)
            write(path, rows)
        summary = self.demo()["summary"]
        self.assertEqual(summary["status_counts"]["stale"], 1)
        self.assertEqual(summary["eligible"], 23)
        self.assertEqual(summary["pairs"]["singletons"], 1)

    def test_missing_and_corrupt_envelopes(self):
        rows = read(self.log)
        write(self.log, rows[:1])
        report = self.demo()
        self.assertEqual(report["summary"]["status_counts"]["missing"], 24)
        self.assertEqual(report["summary"]["coverage"], 0)
        self.assertIsNone(report["stability"]["agreement"])
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertEqual(main(["replay", "--data", str(self.data), "--log", str(self.log)]), 1)
        for bad in (rows + [rows[1]], [rows[0], dict(rows[1], case_id="unknown")],
                    [rows[0], dict(rows[1], simulated=False)], [dict(rows[0], simulated=False)],
                    [rows[0], dict(rows[1], replicate=4)], [rows[0], {"invalid": True}]):
            write(self.log, bad)
            with self.assertRaises(ValueError):
                self.demo()

    def test_invalid_payloads_and_claim_abstention(self):
        rows = read(self.log)
        payloads = ['{"verdict":"PASS","verdict":"FAIL"}', '{"verdict":"MAYBE"}',
                    '{"verdict":"PASS","claims":{"c1":"unsupported"}}', 'not JSON',
                    '{"verdict":"FAIL"}', '{"verdict":"PASS","claims":{}}']
        for row, raw in zip(rows[1:], payloads):
            row.update(outcome="response", raw=raw)
        write(self.log, rows)
        cases = {r["case_id"]: r for r in self.demo()["cases"]}
        selected = [cases[r["case_id"]] for r in rows[1:7]]
        self.assertEqual([r["failure_kind"] for r in selected[:4]],
                         ["invalid_json", "invalid_schema", "invalid_schema", "invalid_json"])
        self.assertNotIn("claim_errors", selected[4])
        self.assertEqual(selected[5]["predicted_claims"], {})
        self.assertEqual(selected[5]["claim_errors"]["missed"], sorted(selected[5]["gold_claims"]))

    def test_no_label_fields_in_input_and_no_quote_fabrication(self):
        for path, change in ((self.inputs, {"verdict": "PASS"}), (self.manifest, {"split": "blind"})):
            original = read(path)
            write(path, [dict(original[0], **change), *original[1:]])
            with self.assertRaises(ValueError):
                load_dataset(self.data)
            write(path, original)
        labels = read(self.labels)
        claim = next(c for a in labels for c in a["claims"] if c["quotes"])
        claim["quotes"][0] = "imaginary quote"
        write(self.labels, labels)
        with self.assertRaisesRegex(ValueError, "unlocatable"):
            load_dataset(self.data)

    def test_stability_ignores_failed_calls_and_counts_unique_inputs(self):
        def trial(a, b):
            return [dict(case_id=i, predicted=x, status="ok" if x else "timeout")
                    for i, x in enumerate((a, b))]
        stats = stability([trial("PASS", None), trial("PASS", None), trial("FAIL", "PASS")])
        self.assertEqual(stats["eligible"], 1)
        self.assertAlmostEqual(stats["agreement"], 1 / 3)

    def test_template_contains_no_prior_labels_and_does_not_replace_files(self):
        out = self.tmp / "blank.jsonl"
        args = ["template", "--data", str(self.data), "--out", str(out)]
        self.assertEqual(main(args), 0)
        original = out.read_bytes()
        self.assertTrue(all(r["verdict"] is None and not r["reason"] and not r["claims"] for r in read(out)))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 2)
        self.assertEqual(original, out.read_bytes())
