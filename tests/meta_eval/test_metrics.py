"""Hand-counted unit tests. No model calls or public benchmark targets."""

import json
import unittest

from zhiyu_finance.meta.metrics import summarize


def row(case, gold="PASS", prediction="PASS", status="ok", pair=None, **fields):
    return dict(case_id=str(case), event_group_id=pair or str(case), pair_id=pair,
                gold=gold, predicted=prediction, status=status,
                gold_claims={}, predicted_claims=None) | fields


class MetaMetricsTests(unittest.TestCase):
    def test_positive_class_means_accept_even_for_a_correct_refusal(self):
        rows = [row(1), row(2), row(3, prediction="FAIL"), row(4, "FAIL"),
                row(5, "FAIL", "FAIL"), row(6, "FAIL", "FAIL"), row(7, "FAIL", "FAIL")]
        result = summarize(rows)
        self.assertEqual(result["confusion"], dict(tp=2, tn=3, fp=1, fn=1, unknown_pass=0, unknown_fail=0))
        self.assertEqual(result["accuracy"], 5/7)
        self.assertEqual(result["precision"], 2/3)
        self.assertEqual(result["recall"], 2/3)
        self.assertEqual(result["far"], 1/4)
        self.assertEqual(result["frr"], 1/3)
        self.assertEqual(result["accepted_error_rate"], 1/3)
        self.assertAlmostEqual(result["macro_f1"], (4/6 + 6/8) / 2)
        self.assertAlmostEqual(result["balanced_accuracy"], (2/3 + 3/4) / 2)
        self.assertEqual(result["always_pass_accuracy"], 3/7)
        self.assertEqual(result["always_fail_accuracy"], 4/7)
        self.assertEqual(result, summarize(rows[::-1]))

    def test_failed_attempts_are_not_semantic_errors(self):
        rows = [
            row(1), row(2, "FAIL", "FAIL"),
            row(3, "PASS", None, "timeout"), row(4, "FAIL", None, "invalid"),
            row(5, "FAIL", None, "error"), row(6, "PASS", None, "skipped"),
            row(7, "FAIL", None, "missing"), row(8, "PASS", None, "stale"),
            row(9, None, "FAIL"),
        ]
        m = summarize(rows)
        self.assertEqual((m["total"], m["eligible"], m["valid"], m["pending"]), (9, 7, 2, 1))
        self.assertEqual(m["coverage"], 2/7)
        self.assertEqual(m["pass_coverage"], 1/3)
        self.assertEqual(m["fail_coverage"], 1/4)
        self.assertEqual(m["confusion"], dict(tp=1, tn=1, fp=0, fn=0, unknown_pass=2, unknown_fail=3))
        self.assertEqual(m["accuracy_bounds"], [2/7, 1])
        self.assertEqual(m["accuracy"], 1)
        self.assertEqual(m["resources"]["calls"], 6)
        self.assertEqual(m["invalid_output_rate"], 1/4)
        self.assertEqual(m["call_failure_rate"], 2/6)
        self.assertEqual(m["timeout_rate"], 1/6)
        self.assertEqual(sum(m["status_counts"].values()), 9)

    def test_flip_in_wrong_direction_and_constant_wrong_predictions(self):
        rows = [
            row(1, pair="a"), row(2, "FAIL", "FAIL", pair="a"),
            row(3, "FAIL", pair="b"), row(4, prediction="FAIL", pair="b"),
            row(5, "FAIL", pair="c"), row(6, "FAIL", pair="c"),
            row(7, pair="d"), row(8, "PASS", None, "invalid", pair="d"),
            row(9, pair="e"), row(10, None, pair="e"),
        ]
        result = summarize(rows)
        self.assertIsNone(result["wilson95"]["accuracy"])
        pairs = result["pairs"]
        self.assertEqual((pairs["eligible"], pairs["valid"], pairs["correct"], pairs["singletons"]), (4, 3, 1, 1))
        self.assertEqual(pairs["coverage"], 3/4)
        self.assertEqual(pairs["accuracy"], 1/3)
        self.assertEqual(pairs["end_to_end_accuracy"], 1/4)
        self.assertEqual(pairs["flip"]["flip_rate"], 1)
        self.assertEqual(pairs["flip"]["accuracy"], 1/2)
        self.assertEqual(pairs["stable"]["unchanged_rate"], 1)
        self.assertEqual(pairs["stable"]["accuracy"], 0)

    def test_claim_alignment_is_per_case_and_unmatched_do_not_disagree(self):
        rows = [
            row(1, gold_claims={"a": "S", "b": "U", "c": "C", "d": "U"},
                predicted_claims={"a": "S", "b": "S", "c": "U", "x": "C"}),
            row(2, gold_claims={"a": "S"}, predicted_claims={"a": "C"}),
            row(3, gold_claims={"x": "C"}, predicted_claims={}),
            row(4, predicted_claims={}), row(5, predicted_claims={"z": "S"}),
            row(6, gold_claims={"a": "S"}),  # verdict-only, not a missed claim
        ]
        c = summarize(rows)["claims"]
        self.assertEqual((c["tasks"], c["gold"], c["predicted"], c["matched"]), (5, 6, 6, 4))
        self.assertEqual((c["missed"], c["extra"], c["missed_non_support"]), (2, 2, 2))
        self.assertEqual(c["matrix"]["C"]["U"], 1)
        self.assertEqual(c["agreement"], 1/4)
        self.assertEqual(c["correct_coverage"], 1/6)
        self.assertEqual(c["false_support_rate"], 1/2)
        self.assertEqual(c["false_support_u_rate"], 1)
        self.assertEqual(c["false_support_c_rate"], 0)
        self.assertEqual(c["false_rejection_rate"], 1/2)
        self.assertEqual(c["empty_recall"], 1/2)
        self.assertEqual(c["all_missed"], 1)
        self.assertEqual(c["gold_faithfulness"]["micro"], 2/6)
        self.assertAlmostEqual(c["gold_faithfulness"]["macro"], (1/4 + 1 + 0) / 3)
        self.assertEqual(c["faithfulness_mae"], (1/4 + 1) / 2)
        self.assertEqual(c["comparable"], 2)

    def test_empty_and_absent_claim_tasks(self):
        c = summarize([row(1, predicted_claims={}), row(2)])["claims"]
        self.assertEqual(c["empty_recall"], 1)
        self.assertIsNone(c["agreement"])
        self.assertIsNone(c["predicted_faithfulness"]["macro"])
        self.assertIsNone(c["gold_faithfulness"]["micro"])
        self.assertIsNone(c["faithfulness_mae"])

    def test_zero_denominators_and_missing_classes(self):
        m = summarize([])
        self.assertIsNone(m["accuracy"])
        self.assertIsNone(m["coverage"])
        self.assertIsNone(m["pairs"]["accuracy"])
        self.assertIsNone(m["invalid_output_rate"])
        json.dumps(m, allow_nan=False)
        m = summarize([row(1, prediction="FAIL")])
        self.assertEqual(m["f1_pass"], 0)
        for metric in ("macro_f1", "balanced_accuracy", "far", "precision", "accepted_error_rate"):
            self.assertIsNone(m[metric])
        low, high = m["wilson95"]["accuracy"]
        self.assertAlmostEqual(low, 0)
        self.assertAlmostEqual(high, 0.79345671, places=7)

    def test_nearest_rank_timing_and_missing_cost(self):
        rows = [row(i, latency_ms=i, input_tokens=1, cost_usd=0, peak_vram_mib=i) for i in range(1, 21)]
        self.assertEqual(summarize(rows)["resources"]["cost_usd"], 0)
        rows.append(row(21, "FAIL", None, "timeout", latency_ms=1000, input_tokens=2))
        usage = summarize(rows)["resources"]
        self.assertEqual(usage["latency_ms"], dict(n=20, p50=10, p95=19))
        self.assertEqual(usage["failed_latency_ms"], dict(n=1, p50=1000, p95=1000))
        self.assertEqual(usage["peak_vram_mib"], 20)
        self.assertEqual(usage["input_tokens"], 22)
        self.assertIsNone(usage["cost_usd"])
        self.assertEqual(usage["cost_usd_observations"], 20)
        self.assertIsNone(usage["output_tokens"])

    def test_ambiguous_inputs_fail_before_counting(self):
        for rows in ([row(1), row(1)], [row(1, prediction=None)], [row(1, status="unknown")],
                     [row(i, pair="a") for i in range(3)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                summarize(rows)
