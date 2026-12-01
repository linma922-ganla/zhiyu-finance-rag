from math import log
import unittest
from unittest.mock import Mock

import numpy as np

from zhiyu_finance.finance_rag import FinanceRag
from zhiyu_finance.retrieval import lexical_scores, ranked_candidates, reciprocal_rank_fusion


class ScoringTests(unittest.TestCase):
    def test_bm25_matches_hand_calculated_frequency_and_length(self):
        coverage, scores = lexical_scores("铜", ["铜 铜", "铜", "油 油 油"], with_bm25=True)
        idf = log(1 + 1.5 / 2.5)
        np.testing.assert_allclose(coverage, [1, 1, 0])
        np.testing.assert_allclose(scores, [idf * 4.4 / 3.2, idf * 2.2 / 1.75, 0])

    def test_rare_term_beats_common_term(self):
        _, scores = lexical_scores("IH IF", ["IF", "IF", "IH"], with_bm25=True)
        self.assertGreater(scores[2], scores[0])

    def test_fullwidth_and_dotted_tickers_match_as_whole_terms(self):
        _, scores = lexical_scores("０１３９８．ＨＫ", ["工行（01398.HK）", "01398.US", "01398"], with_bm25=True)
        self.assertGreater(scores[0], 0)
        np.testing.assert_equal(scores[1:], [0, 0])

    def test_no_terms_or_no_documents(self):
        for query, docs in [("？", ["", "  "]), ("CPI", [])]:
            coverage, scores = lexical_scores(query, docs, with_bm25=True)
            np.testing.assert_equal(coverage, np.zeros(len(docs)))
            np.testing.assert_equal(scores, np.zeros(len(docs)))

    def test_rrf_rewards_agreement_without_fabricating_absent_candidates(self):
        self.assertEqual(reciprocal_rank_fusion([1, 2], [3, 2]), [2, 1, 3])
        self.assertEqual(reciprocal_rank_fusion([], [4, 6]), [4, 6])
        self.assertEqual(reciprocal_rank_fusion([], []), [])

    def test_branch_excludes_ineligible_chunks_before_top_k(self):
        ranked = ranked_candidates(np.array([1, 4, 2, 2]), np.array([True, False, True, True]), 1)
        self.assertEqual(list(ranked), [2])


class RetrievalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.rag = FinanceRag(retrieval_mode="bm25_rrf")
        self.rag.encoder = Mock()
        self.rag.encoder.encode.return_value = np.array([1, 0], dtype="<f4")

    @staticmethod
    def row(source, text, similarity):
        return dict(source_id=source, part=0, title="", text=text,
                    vector=np.array([similarity, 0], dtype="<f4").tobytes(), title_vector=None,
                    event_group=0, event_number=0)

    def test_both_rankings_reach_normal_retrieval_and_disagree_with_baseline(self):
        rows = [self.row("dense", "收盘综述", .99), self.row("both", "IF股指表现", .45),
                self.row("lexical", "IF", .05), self.row("neither", "其他品种", .05)]
        self.assertEqual([r["source_id"] for r in self.rag.retrieve("IF", rows)], ["both", "dense", "lexical"])
        baseline = FinanceRag(retrieval_mode="legacy")
        baseline.encoder = self.rag.encoder
        self.assertEqual(baseline.retrieve("IF", rows)[0]["source_id"], "dense")

    def test_fusion_alone_cannot_qualify_a_chunk(self):
        self.assertEqual(self.rag.retrieve("黄金", [self.row("wrong", "原油", .10)]), [])

    def test_invalid_mode_fails_at_startup(self):
        with self.assertRaisesRegex(ValueError, "ZHIYU_RETRIEVAL_MODE"):
            FinanceRag(retrieval_mode="typo")
