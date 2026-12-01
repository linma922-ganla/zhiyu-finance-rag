import unittest

from tests.answers.evidence_metrics import Claim, assess, ranking_metrics


class EvidenceMetricsTest(unittest.TestCase):
    def test_wrong_source_and_wrong_direction_do_not_support_claims(self):
        gold = [Claim("黄金", "涨", "0.35", "%", "gold", 0),
                Claim("白银", "涨", "0.35", "%", "silver", 0)]
        result = dict(route="evidence_answer", answer="黄金涨 0.35% [2]\n白银跌 0.35% [2]", sources=[
            dict(ref=1, source_id="gold", part=0), dict(ref=2, source_id="silver", part=0)])
        score = assess(result, gold)
        self.assertEqual((score["emitted"], score["supported"], score["covered"]), (2, 0, 0))
        self.assertFalse(score["complete"])

    def test_cited_claim_with_extra_wrong_reference_is_incomplete(self):
        gold = [Claim("黄金", "涨", "0.35", "%", "gold", 0)]
        result = dict(route="evidence_answer", answer="黄金涨 0.35% [1,2]", sources=[
            dict(ref=1, source_id="gold", part=0), dict(ref=2, source_id="gold", part=1)])
        score = assess(result, gold)
        self.assertEqual((score["supported"], score["covered"]), (1, 1))
        self.assertEqual((score["correct_citations"], score["citations"]), (1, 2))
        self.assertFalse(score["complete"])

    def test_hit_and_recall_count_different_things(self):
        keys = [("noise", 0), ("report", 1), ("report", 1)]
        score = ranking_metrics(keys, {("report", 1), ("report", 2)})
        self.assertEqual(score["hit"], {"1": 0, "3": 1, "6": 1})
        self.assertEqual(score["recall"], {"1": 0.0, "3": 0.5, "6": 0.5})
        self.assertEqual(score["reciprocal_rank_at_6"], 0.5)
