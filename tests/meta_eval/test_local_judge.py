"""Isolated local-judge protocol tests. No model, network, index or user data."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from zhiyu_finance import generator
from zhiyu_finance.finance_rag import review_prompt
from zhiyu_finance.meta import local_judge
from zhiyu_finance.meta.replay import simulate

DEV = Path(__file__).parent / "fixtures" / "dev"


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class LocalJudgeTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.folder / "local.jsonl"
        self.enterContext(patch.object(generator, "GEN_DIR", self.folder / "fake-model"))
        # Exercise the real wrapper and event stream. Only tensor generation is stubbed.
        self.generate = self.enterContext(patch.object(generator, "_generate",
                                                       return_value=("  pass。\n", [1, 2], 36)))

    def test_run_only_needs_inputs_and_replay_never_calls_model(self):
        (self.folder / "inputs.jsonl").write_bytes((DEV / "inputs.jsonl").read_bytes())
        out = self.folder / "report.json"
        with redirect_stdout(io.StringIO()):
            code = local_judge.main(["run", "--data", str(self.folder), "--log", str(self.log)])
        self.assertEqual(code, 0)
        plan, *attempts = read(self.log)
        self.assertFalse(plan["simulated"])
        self.assertEqual(self.generate.call_count, len(attempts))
        self.assertEqual(len(attempts), 24)
        for item, row, call in zip(attempts, read(DEV / "inputs.jsonl"), self.generate.call_args_list):
            self.assertEqual(call.args[1], 12)
            self.assertEqual(item["raw"], "  pass。\n")
            self.assertEqual(item["messages"], call.args[0])
            prompt = item["messages"][1]["content"]
            self.assertNotIn(row["case_id"], prompt)
            answer = row["answer"] + "".join(f" [{n}]" for n in row["citations"])
            evidence = "\n".join(f"[{e['ref']}] {e['text']}" for e in row["evidence"])
            self.assertEqual(prompt, review_prompt(row["question"], answer, evidence))
        with patch.dict(sys.modules, {"zhiyu_finance.generator": None, "zhiyu_finance.finance_rag": None}):
            report = local_judge.replay(DEV, self.log)
            with redirect_stdout(io.StringIO()):
                code = local_judge.main(["replay", "--data", str(DEV), "--log", str(self.log),
                                         "--out", str(out), "--include-provisional"])
        self.assertEqual(code, 0)
        self.assertEqual(report["summary"]["eligible"], 0)
        self.assertEqual(report["summary"]["status_counts"]["ok"], 24)
        self.assertEqual(report["summary"]["resources"]["input_tokens"], 24 * 36)
        trial = json.loads(out.read_text(encoding="utf-8"))
        self.assertTrue(trial["include_provisional"])
        self.assertEqual(trial["summary"]["valid"], 24)
        self.assertEqual(trial["summary"]["claims"]["tasks"], 0)
        self.assertEqual(self.generate.call_count, 24)

    def test_errors_missing_and_invalid_are_not_fail_verdicts(self):
        self.generate.side_effect = [
            ("FAIL", [1], 10), ("FAIL because ...", [1], 10), generator.PromptTooLong(),
            TimeoutError("PRIVATE"), RuntimeError("PRIVATE"), generator.LocalModelError("PRIVATE"),
        ]
        result = local_judge.run(DEV, self.log)
        self.assertEqual(result["responses"], 2)
        self.assertNotIn("PRIVATE", self.log.read_text(encoding="utf-8"))
        report = local_judge.replay(DEV, self.log, include_provisional=True)
        self.assertEqual(report["summary"]["status_counts"],
                         dict(ok=1, invalid=1, error=2, skipped=1, timeout=1, missing=18, stale=0))
        self.assertEqual([r["predicted"] for r in report["cases"] if r["predicted"]], ["FAIL"])
        self.assertEqual(len(report["diagnostics"]["by_outcome"]["unavailable"]), 23)

    def test_mock_duplicate_and_changed_inputs(self):
        mock = self.folder / "mock.jsonl"
        simulate(DEV / "inputs.jsonl", mock)
        with self.assertRaises(ValueError):
            local_judge.replay(DEV, mock)
        local_judge.run(DEV, self.log)
        plan, first, *rest = read(self.log)
        changed = self.folder / "changed.jsonl"
        bad_hash = "0" * 64
        plan["inputs"][first["case_id"]] = first["input_hash"] = bad_hash
        with changed.open("x", encoding="utf-8") as out:
            for item in [plan, first, *rest]:
                print(json.dumps(item), file=out)
        report = local_judge.replay(DEV, changed, include_provisional=True)
        self.assertEqual(report["summary"]["status_counts"]["stale"], 1)
        self.assertEqual(report["summary"]["eligible"], 23)
        with changed.open("a", encoding="utf-8") as out:
            print(json.dumps(first), file=out)
        with self.assertRaises(ValueError):
            local_judge.replay(DEV, changed)

    def test_never_overwrite_or_write_in_repo(self):
        self.log.write_text("KEEP", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            local_judge.run(DEV, self.log)
        with self.assertRaises(ValueError):
            local_judge.run(DEV, DEV / "forbidden.jsonl")
        self.assertEqual(self.log.read_text(encoding="utf-8"), "KEEP")
        self.generate.assert_not_called()

    def test_cli_all_invalid_is_nonzero_and_diagnostics_survive(self):
        self.generate.return_value = ("", [1], 15)
        args = ["--data", str(DEV), "--log", str(self.log)]
        out = self.folder / "report.json"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(local_judge.main(["run", *args]), 1)
            self.assertEqual(local_judge.main(["replay", *args, "--out", str(out)]), 1)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["status_counts"]["invalid"], 24)
