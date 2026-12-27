from unittest import TestCase

from zhiyu_finance.meta.contracts import Candidate
from zhiyu_finance.meta.rubric import validate_answer


class RubricTests(TestCase):
    def setUp(self):
        self.case = Candidate(case_id="x", question="营收？", answer="营收 6 亿元",
                              citations=[1], evidence=[dict(ref=1, text="营收 6 亿元。")])
        self.good = dict(answerability="FULL", overall_score=5, verdict="PASS",
                         reason="与材料相符", error_types=[])

    def test_all_anchors_and_unknowns(self):
        for n in range(1, 6):
            rating = dict(self.good, overall_score=n, verdict="FAIL" if n < 4 else "PASS",
                          error_types=["OTHER"] if n < 4 else [])
            self.assertEqual(validate_answer(rating, self.case), rating)
        unsure = dict(self.good, verdict="UNSURE", overall_score=None, answerability="AMBIGUOUS")
        self.assertIsNone(validate_answer(unsure, self.case)["overall_score"])
        self.assertEqual(validate_answer({"reason": ""}, self.case, draft=True), {"reason": ""})
        self.assertNotIn("dimensions", validate_answer(self.good, self.case))

    def test_reject_inconsistent_cases_and_extraneous_fields(self):
        for change in [dict(overall_score=True), dict(overall_score=2), dict(verdict="UNSURE"),
                       dict(error_types=["M01"]), dict(reason="  "), dict(answerability="AMBIGUOUS"),
                       dict(overall_score=3, verdict="FAIL", error_types=["M03"]),
                       dict(overall_score=2, verdict="FAIL", error_types=[]),
                       dict(annotator="forged"), dict(dimensions=dict(citation_quality="wrong")),
                       dict(dimensions=dict(faithfulness=3)), dict(dimensions=dict(refusal_correct=False))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_answer(dict(self.good, **change), self.case)
        with self.assertRaises(ValueError):
            validate_answer(self.good, self.case.model_copy(update={"citations": [2]}))

    def test_claims_cannot_invent_text_or_citations(self):
        claim = dict(id="c1", text="营收 6 亿元", label="S", quotes=["6 亿元"], evidence_refs=[1])
        validate_answer(dict(self.good, claims=[claim]), self.case)
        for change in [dict(label="U"), dict(text="不存在"), dict(quotes=["无"]),
                       dict(quotes=[]), dict(evidence_refs=[2])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_answer(dict(self.good, claims=[dict(claim, **change)]), self.case)
