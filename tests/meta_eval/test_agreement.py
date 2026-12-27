"""Hand-counted comparisons, including direction and abstention boundaries."""
import json
from math import sqrt
import unittest

from zhiyu_finance.meta.agreement import compare
from zhiyu_finance.meta.metrics import summarize


def ratings(*values):
    return [dict(verdict="PASS" if n >= 4 else "FAIL", overall_score=n) for n in values]


class AgreementTests(unittest.TestCase):
    def test_hand_counted_nominal_and_ordinal(self):
        # Matrix cells (1,1), (1,4), (4,4), (5,5) each occur once.
        # Pooled score counts are 3,3,2 giving rank gaps 3,5.5,2.5.
        result = compare(ratings(1, 1, 4, 5), ratings(1, 4, 4, 5))
        self.assertEqual(result["valid"], 4)
        self.assertEqual(result["confusion"], dict(tp=2, tn=1, fp=1, fn=0))
        self.assertEqual(result["score_matrix"][0], [1, 0, 0, 1, 0])
        self.assertEqual(result["score_matrix"][3], [0, 0, 0, 1, 0])
        self.assertEqual(result["agreement"], 3/4)
        self.assertEqual(result["kappa"], 1/2)
        self.assertAlmostEqual(result["alpha"], 8/15)
        self.assertAlmostEqual(result["weighted_kappa"], 5/8)
        self.assertAlmostEqual(result["alpha_ordinal"], 1 - 126/600)
        self.assertAlmostEqual(result["spearman"], 5/6)
        self.assertAlmostEqual(result["macro_f1"], (4/5 + 2/3)/2)
        self.assertEqual(result["bias"], 3/4)
        self.assertEqual(result["mae"], 3/4)
        self.assertEqual(result["rmse"], 1.5)
        self.assertEqual(result["far"], 1/2)
        self.assertEqual(result["frr"], 0)
        self.assertEqual(result["balanced_bias"], 1/2)
        self.assertEqual(result["pass_delta"], 1/4)

    def test_direction_and_row_order(self):
        left, right = ratings(1, 2, 3, 4, 5), ratings(1, 4, 4, 4, 3)
        fwd, rev = compare(left, right), compare(right, left)
        self.assertEqual(fwd, compare(left[::-1], right[::-1]))
        for field in ("bias", "pass_delta"):
            self.assertGreater(fwd[field], 0)
            self.assertEqual(fwd[field], -rev[field])
        for field in ("kappa", "weighted_kappa", "alpha", "alpha_ordinal", "mae", "rmse", "spearman"):
            self.assertAlmostEqual(fwd[field], rev[field])
        self.assertEqual(fwd["over_rate"], rev["under_rate"])
        self.assertEqual(fwd["under_rate"], rev["over_rate"])
        self.assertEqual(fwd["confusion"]["fp"], rev["confusion"]["fn"])
        self.assertEqual(fwd["score_matrix"], list(map(list, zip(*rev["score_matrix"]))))

    def test_errors_cancel_but_all_scores_are_wrong(self):
        result = compare(ratings(1, 5, 1, 5), ratings(5, 1, 5, 1))
        self.assertEqual(result["bias"], 0)
        self.assertEqual(result["mae"], 4)
        self.assertEqual(result["rmse"], 4)
        self.assertEqual(result["balanced_bias"], 0)
        self.assertEqual(result["over_rate"], 1/2)
        self.assertEqual(result["under_rate"], 1/2)
        self.assertEqual(result["agreement"], 0)
        self.assertEqual(result["kappa"], -1)
        self.assertEqual(result["weighted_kappa"], -1)
        self.assertAlmostEqual(result["spearman"], -1)

    def test_empty_or_unpaired_data(self):
        for left, right, expected in [([], [], None), ([None], ratings(4), 0)]:
            result = compare(left, right)
            self.assertEqual(result["total"], len(left))
            self.assertEqual(result["valid"], 0)
            self.assertEqual(result["coverage"], expected)
            for key in ("kappa", "alpha", "alpha_ordinal", "weighted_kappa", "accuracy", "macro_f1",
                        "far", "frr", "balanced_bias", "bias", "mae", "rmse", "spearman"):
                self.assertIsNone(result[key], key)
            json.dumps(result, allow_nan=False)
        with self.assertRaises(ValueError):
            compare(ratings(4, 5), ratings(4))

    def test_constant_distributions(self):
        result = compare(ratings(4, 4), ratings(4, 4))
        self.assertEqual(result["accuracy"], 1)
        self.assertEqual(result["score_agreement"], 1)
        self.assertEqual(result["frr"], 0)
        for key in ("kappa", "alpha", "weighted_kappa", "alpha_ordinal", "spearman",
                    "macro_f1", "far", "balanced_bias"):
            self.assertIsNone(result[key], key)
        varied = compare(ratings(4, 5), ratings(4, 5))
        self.assertEqual(varied["weighted_kappa"], 1)
        self.assertEqual(varied["alpha_ordinal"], 1)
        same_class = compare(ratings(4, 4), ratings(5, 5))
        self.assertEqual(same_class["accuracy"], 1)
        self.assertEqual(same_class["score_agreement"], 0)
        self.assertEqual(same_class["bias"], 1)
        self.assertEqual(same_class["weighted_kappa"], 0)

    def test_strict_invalid_unsure_and_missing(self):
        bad = [dict(verdict="FAIL", overall_score=v) for v in (False, True, 0, -1, 4, 6, 2.0, "1")]
        bad += [dict(verdict="PASS", overall_score=3), dict(verdict="UNSURE", overall_score=1),
                dict(verdict="pass", overall_score=4), {}, 2]
        unsure = dict(verdict="UNSURE", overall_score=None)
        right = bad + [None, dict(verdict="FAIL", overall_score=None), unsure] + ratings(4)
        result = compare(ratings(*([4] * len(right))), right)
        self.assertEqual(result["invalid"], len(bad))
        self.assertEqual(result["unsure"], 1)
        self.assertEqual(result["missing"], 2)
        self.assertEqual(result["coverage"], 1/len(right))
        self.assertEqual(result["agreement"], 1)
        self.assertEqual(sum(map(sum, result["score_matrix"])), 1)
        self.assertEqual(compare([unsure], [None])["unsure"], 1)
        self.assertEqual(compare([unsure], [bad[0]])["invalid"], 1)

    def test_matches_v1_binary_summary_on_full_pairs(self):
        left, right = ratings(1, 1, 2, 3, 4, 4, 5), ratings(1, 2, 4, 5, 2, 5, 5)
        expected = summarize([
            dict(case_id=i, event_group_id=i, gold=a["verdict"], predicted=b["verdict"],
                 status="ok", predicted_claims=None)
            for i, (a, b) in enumerate(zip(left, right))
        ])
        result = compare(left, right)
        for key in ("valid", "accuracy", "macro_f1", "far", "frr"):
            self.assertAlmostEqual(result[key], expected[key])
        self.assertAlmostEqual(result["rmse"], sqrt(14/7))
