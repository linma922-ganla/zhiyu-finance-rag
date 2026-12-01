"""Explicit offline acceptance check with real local models on the synthetic news corpus."""

from datetime import date
from pathlib import Path
import tempfile
import unittest

from demo.build_demo_db import build
from zhiyu_finance.finance_rag import FinanceRag, format_answer


class AnswerQualityChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        source = root / "demo.sqlite3"
        build(date(2026, 11, 30), source)
        cls.rag = FinanceRag(source=source, index=root / "index.sqlite3", demo=True)

    def test_wti_quote_uses_wti_evidence(self):
        result = self.rag.answer("WTI 每桶收市报多少美元")
        self.assertEqual(result["route"], "evidence_answer", result["answer"])
        answer = format_answer(result)
        self.assertRegex(answer, r"(?:67\.05\s*美元\s*/\s*桶|每桶\s*67\.05\s*美元)")
        self.assertNotIn("71.20", answer)  # Brent close in the same snapshot.
        self.assertIn(("demo:flash:012", 0), [(s["source_id"], s["part"]) for s in result["sources"]])

    def test_missing_palladium_quote_has_no_attributed_price(self):
        result = self.rag.answer("2026-11-29 钯金收盘价是多少")
        self.assertEqual(result["route"], "refusal", result["answer"])
        self.assertIn("钯金", result["answer"])
        self.assertNotRegex(result["answer"], r"\d+(?:\.\d+)?\s*美元")
        self.assertFalse(result["sources"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
