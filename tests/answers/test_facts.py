"""Adversarial fact binding, including previously observed failure modes."""
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch

from demo.build_demo_db import build
from tests.finance_zh.run import ANCHOR, NEWS
from zhiyu_finance.facts import extract, match_facts, supported_claims
from zhiyu_finance.finance_rag import FinanceRag


class FactTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "synthetic.db"
        build(ANCHOR, db, NEWS)
        self.rag = FinanceRag(db, demo=True)
        with closing(sqlite3.connect(db)) as conn:
            self.rag.days = [r[0] for r in conn.execute("SELECT market_date FROM sync_days ORDER BY 1")]
        # Exercise the production router without requiring model weights.
        self.rag.refresh = lambda: None
        self.rag.scoped_chunks = lambda days: []
        self.rag.answer_open = lambda *args: self.fail("unexpected model fallback")

    def test_distinct_subjects_with_same_unit(self):
        result = self.rag.answer("2026-11-17 美油和布油收盘分别报多少美元/桶？")
        self.assertEqual(result["route"], "verified_facts")
        self.assertEqual([(f["entity"], f["value"]) for f in result["facts"]],
                         [("WTI原油", "69.43"), ("布伦特原油", "74.22")])
        for f in result["facts"]:
            source = result["sources"][f["ref"] - 1]
            self.assertEqual(source["source_id"], f["source_id"])
            self.assertIn(f["quote"], source["text"])

    def test_wrong_premise_is_not_evidence(self):
        result = self.rag.answer("2026-11-17 74.22 是美油的收盘价吗？请只给出美油正确的收盘价和单位。")
        self.assertNotIn("74.22", result["answer"])
        self.assertIn("69.43", result["answer"])

    def test_daily_quotes_keep_both_original_currencies_and_references(self):
        result = self.rag.answer("2026-11-16 沪铜主力和伦铜当日分别报多少？请保留各自币种和单位。")
        self.assertEqual(result["route"], "verified_facts")
        self.assertEqual([(f["entity"], f["metric"], f["unit"], f["value"]) for f in result["facts"]],
                         [("沪铜主力", "收盘价", "元/吨", "74520"), ("伦铜", "收盘价", "美元/吨", "9420")])
        for fact in result["facts"]:
            self.assertIn(fact["quote"], result["sources"][fact["ref"] - 1]["text"])
        incompatible = self.rag.answer("2026-11-16 沪铜主力和伦铜分别报多少美元/吨？")
        self.assertEqual(incompatible["route"], "refusal")
        self.assertFalse(incompatible["sources"])

    def test_unspecified_quote_requires_one_shared_session(self):
        def quote(*texts):
            rows = [dict(id=str(i), market_date="2031-06-02", text=t) for i, t in enumerate(texts)]
            return match_facts("现货白银与现货黄金分别报多少？", rows, [])

        silver = "现货白银早盘报26美元/盎司。"
        gold = "现货黄金早盘报2010美元/盎司。"
        later = "现货黄金收于2010美元/盎司。"
        result = quote(gold, silver)
        self.assertEqual([f["metric"] for f in result["facts"]], ["早盘报价"] * 2)
        self.assertIn("早盘报价", result["answer"])
        for texts in [(silver,), (silver, later), (gold, silver, later),
                      (silver, gold, "现货黄金早盘报2011美元/盎司。"),
                      (silver, "现货黄金日内最低价2000美元/盎司。")]:
            with self.subTest(texts=texts):
                self.assertEqual(quote(*texts)["route"], "refusal")
        self.assertIsNone(match_facts("美油报多少，为什么上涨？", [], []))
        self.assertIsNone(match_facts("美油和未知品种分别报多少？", [], []))

    def test_quarterly_correction_uses_the_issuer_and_period_from_evidence(self):
        result = self.rag.answer("2026-11-16 有人说青谷季度营收是31亿元，请根据公告更正为准确金额。")
        self.assertEqual(result["route"], "verified_facts")
        self.assertNotIn("31", result["answer"])
        fact, = result["facts"]
        self.assertEqual((fact["entity"], fact["period"], fact["metric"], fact["value"], fact["unit"]),
                         ("青谷矿业", "第三季度", "营业收入", "8.6", "亿元"))
        self.assertIn(fact["quote"], result["sources"][0]["text"])

    def test_short_name_uniqueness_precedes_filtering_on_metric_or_amount(self):
        def lookup(query, *other):
            texts = ["北川科技第二季度净利润为2.30亿元。", *other]
            rows = [dict(id=str(i), market_date="2030-09-20", text=t) for i, t in enumerate(texts)]
            return match_facts(query, rows, [])

        question = "听说北川季度净利润为9亿元，请核实。"
        self.assertEqual(lookup(question)["facts"][0]["value"], "2.30")
        result = lookup("北川季度净利润多少亿元？", "北川科技全年净利润为9亿元。")
        self.assertEqual(result["facts"][0]["period"], "第二季度")
        result = lookup("有人说北川科技第二季度净利润为32亿元吗？", "北川银行第二季度净利润为32亿元。")
        self.assertEqual(result["facts"][0]["value"], "2.30")
        for distractor in ("北川股份上月销量为200台。", "北川银行预计全年营收为30亿元。",
                           "北川科技第一季度净利润为9亿元。", "北川科技第二季度净利润为9亿元。"):
            with self.subTest(distractor=distractor):
                result = lookup(question, distractor)
                self.assertEqual(result["route"], "refusal")
                self.assertFalse(result["sources"])
        for query in ("北川季度净利润多少美元？", "北川季度营收多少亿元？", "北川第二季度营收是多少？",
                      "北川第一季度净利润多少亿元？", "北川新季度净利润多少亿元？"):
            self.assertEqual(lookup(query)["route"], "refusal", query)
        self.assertIsNone(lookup("北川季度净利润多少，为什么下滑？"))

    def test_report_period_is_not_inferred_from_the_latest_publication(self):
        rows = [dict(id="a", market_date="2030-09-10", text="晨曦电子第二季度营业收入为3.1亿元。"),
                dict(id="b", market_date="2030-09-12", text="晨曦电子第一季度营业收入为1亿元。")]
        result = match_facts("晨曦季度营收是多少？", rows, [])
        self.assertEqual(result["route"], "refusal")
        self.assertIn("报告期", result["answer"])
        result = match_facts("晨曦二季度营收是1亿元，请按财报更正为正确数字。", rows, [])
        self.assertEqual(result["facts"][0]["source_id"], "a")
        rows[1]["title"] = "晨曦集团业务动态"
        self.assertEqual(match_facts("晨曦二季度营收多少？", rows, [])["route"], "refusal")

    def test_relative_quarter_questions_from_the_evaluation(self):
        for question, source, value in [
            ("2026-11-20 远帆科技本年第三季度净利润多少亿元？", "demo:flash:050", "5.8"),
            ("2026-11-20 星桥电子披露的本季营业收入是多少亿元？", "demo:flash:054", "52.7"),
            ("2026-11-20 远帆科技本季净利润真有6.1亿元吗？请只列远帆实际净利润。", "demo:flash:050", "5.8"),
        ]:
            with self.subTest(question=question):
                result = self.rag.answer(question)
                self.assertEqual(result["route"], "verified_facts")
                fact, = result["facts"]
                self.assertEqual((fact["source_id"], fact["value"], fact["unit"], fact["report_period"]),
                                 (source, value, "亿元", "2026年第三季度"))
                self.assertIn("原文写作「第三季度」", result["answer"])
                self.assertNotIn("6.1", result["answer"])

    def test_this_year_needs_a_source_published_after_the_quarter_in_that_year(self):
        def lookup(question, text, published, days):
            rows = [dict(id="a", market_date=published, text=text)]
            return match_facts(question, rows, days)

        question = "远帆科技本年第三季度净利润多少亿元？"
        result = lookup(question, "远帆科技第三季度净利润为5.8亿元。", "2030-11-20", ["2030-11-20"])
        self.assertEqual(result["facts"][0]["report_period"], "2030年第三季度")
        for text, published, days in [
            # No asked date, so 本年 has no year.
            ("远帆科技第三季度净利润为5.8亿元。", "2030-11-20", []),
            # Published before the quarter ended, so the text may mean another year.
            ("远帆科技第三季度净利润为5.8亿元。", "2030-09-20", ["2030-09-20"]),
            # A year written in the source wins over the publication date.
            ("远帆科技2029年第三季度净利润为5.8亿元。", "2030-11-20", ["2030-11-20"]),
            # Across a year boundary a yearless 第四季度 stays open.
            ("远帆科技第四季度净利润为5.8亿元。", "2031-01-15", ["2031-01-15"]),
        ]:
            with self.subTest(text=text, published=published):
                result = lookup(question.replace("第三", "第四") if "第四" in text else question,
                                text, published, days)
                self.assertEqual(result["route"], "refusal")
                self.assertFalse(result["sources"])

    def test_written_year_accepts_a_yearless_source_from_that_year_only(self):
        question = "远帆科技2030年第三季度净利润多少亿元？"
        rows = [dict(id="a", market_date="2030-11-20", text="远帆科技第三季度净利润为5.8亿元。")]
        self.assertEqual(match_facts(question, rows, [])["facts"][0]["source_id"], "a")
        rows.append(dict(id="b", market_date="2030-11-20", text="远帆科技2030年第三季度净利润为5.8亿元。"))
        self.assertEqual(match_facts(question, rows, [])["route"], "verified_facts")
        rows.append(dict(id="c", market_date="2030-11-20", text="远帆科技2030年第三季度净利润为6.0亿元。"))
        self.assertIn("冲突", match_facts(question, rows, [])["answer"])
        for text, published in [("远帆科技第三季度净利润为5.8亿元。", "2031-11-20"),
                                ("远帆科技2029年第三季度净利润为5.8亿元。", "2030-11-20")]:
            with self.subTest(text=text, published=published):
                rows = [dict(id="a", market_date=published, text=text)]
                self.assertEqual(match_facts(question, rows, [])["route"], "refusal")

    def test_this_quarter_is_the_reported_quarter_not_the_calendar_quarter(self):
        texts = ["远帆科技第三季度净利润为5.8亿元。", "远帆科技去年同期净利润为4.6亿元。",
                 "星桥电子第三季度净利润为6.1亿元。"]
        rows = [dict(id=str(i), market_date="2030-11-20", text=t) for i, t in enumerate(texts)]
        result = match_facts("远帆科技本季净利润多少亿元？", rows, ["2030-11-20"])
        self.assertEqual([(f["source_id"], f["value"]) for f in result["facts"]], [("0", "5.8")])
        result = match_facts("远帆科技本季净利润真有6.1亿元吗？请只列远帆实际净利润。", rows, ["2030-11-20"])
        self.assertEqual(result["facts"][0]["value"], "5.8")
        self.assertNotIn("6.1", result["answer"])
        rows.append(dict(id="q2", market_date="2030-11-20", text="远帆科技第二季度净利润为5.1亿元。"))
        result = match_facts("远帆科技本季净利润多少亿元？", rows, ["2030-11-20"])
        self.assertIn("报告期", result["answer"])
        self.assertFalse(result["sources"])
        # Another issuer or metric in the restated request is not the same question.
        for question in ("远帆科技本季净利润真有6.1亿元吗？请只列星桥实际净利润。",
                         "远帆科技本季净利润真有6.1亿元吗？请只列远帆实际营收。"):
            self.assertIsNone(match_facts(question, rows[:3], ["2030-11-20"]), question)

    def test_written_report_year_does_not_prove_the_quarter_has_ended(self):
        for published in ("2025-11-20", "2026-04-10", "2026-09-30", "2026-10-32"):
            row = dict(id="early", market_date=published, text="远帆科技2026年第三季度净利润为5.8亿元。")
            for period in ("本季", "本年第三季度", "2026年第三季度", "季度"):
                with self.subTest(published=published, period=period):
                    result = match_facts(f"远帆科技{period}净利润多少亿元？", [row], [published])
                    self.assertEqual(result["route"], "refusal")
                    self.assertFalse(result["sources"])
        row = dict(id="closed", market_date="2026-10-01", text="远帆科技2026年第三季度净利润为5.8亿元。")
        result = match_facts("远帆科技本年第三季度净利润多少亿元？", [row], ["2026-10-01"])
        self.assertEqual(result["facts"][0]["source_id"], "closed")

    def test_this_quarter_accepts_a_unique_explicit_prior_year_disclosure(self):
        row = dict(id="annual", market_date="2027-02-20", text="远帆科技2026年第四季度净利润为5.8亿元。")
        for days in ([], ["2027-02-20"]):
            with self.subTest(days=days):
                result = match_facts("远帆科技本季净利润多少亿元？", [row], days)
                self.assertEqual(result["route"], "verified_facts")
                self.assertIn("2026年第四季度", result["answer"])
                self.assertNotIn("年份按发布日期", result["answer"])
                self.assertEqual([s["source_id"] for s in result["sources"]], ["annual"])
        for question, text in [
            ("远帆科技本年第四季度净利润多少亿元？", row["text"]),
            ("远帆科技本季净利润多少亿元？", "远帆科技第四季度净利润为5.8亿元。"),
        ]:
            result = match_facts(question, [dict(row, text=text)], ["2027-02-20"])
            self.assertEqual(result["route"], "refusal")
            self.assertFalse(result["sources"])

    def test_this_quarter_does_not_discard_ambiguous_periods(self):
        first = dict(id="current", market_date="2026-11-20", text="远帆科技第三季度净利润为5.8亿元。")
        for other in ("2025年第三季度", "第四季度"):
            with self.subTest(other=other):
                second = dict(first, id="other", text=f"远帆科技{other}净利润为4.6亿元。")
                result = match_facts("远帆科技本季净利润多少亿元？", [first, second], ["2026-11-20"])
                self.assertEqual(result["route"], "refusal")
                self.assertFalse(result["sources"])

    def test_numeric_quarter_keeps_the_written_year_as_evidence(self):
        row = dict(id="q3", market_date="2026-11-20", text="远帆科技2026年第3季度净利润为5.8亿元。")
        result = match_facts("远帆科技本季净利润多少亿元？", [row], ["2026-11-20"])
        self.assertIn("2026年第三季度", result["answer"])
        self.assertNotIn("年份按发布日期", result["answer"])

    def test_source_itself_must_use_an_appropriate_unit(self):
        samples = [
            ("明华季度净利润多少？", "明华科技第三季度净利润为34%。"),
            ("明华季度营收多少？", "明华集团第三季度营业收入为28万吨。"),
            ("明华季度营收多少？", "明华集团第三季度营业收入为1元/股。"),
            ("沪铜主力当日报多少？", "沪铜主力合约收于73300吨。"),
            ("沪指的收盘价是多少？", "沪指收于3000元。"),
        ]
        for question, claim in samples:
            with self.subTest(claim=claim):
                rows = [dict(id="s", published_at="2031-03-03", market_date="2031-03-03", text=claim)]
                result = match_facts(question, rows, [])
                self.assertEqual(result["route"], "refusal")
                self.assertIn("原文单位", result["answer"])
                self.assertFalse(supported_claims(claim, rows))

    def test_publication_date_and_intraday_are_distinct(self):
        result = self.rag.answer("2026-11-17 至 2026-11-18，按日期分别列出两天 WTI 收盘价。")
        self.assertEqual([(f["date"], f["value"]) for f in result["facts"]],
                         [("2026-11-17", "69.43"), ("2026-11-18", "70.26")])
        result = self.rag.answer("2026-11-17 WTI盘中一度报多少美元/桶？")
        self.assertEqual(result["facts"][0]["value"], "68.35")

    def test_unsupported_metrics_units_periods_or_scope_are_refused(self):
        for question in ("2026-11-17 布伦特原油日内最低价是多少？", "2026-11-17 WTI收盘多少元/吨？",
                         "2026-11-20 远帆科技10月在海外售出了多少台？", "2026-11-20 远帆科技9月销量多少台？",
                         "2026-11-20 美油和布油的收盘价是多少？"):
            with self.subTest(question):
                result = self.rag.answer(question)
                self.assertEqual(result["route"], "refusal")
                self.assertFalse(result["sources"])

    def test_conflict_and_decimal_equivalence(self):
        def answer(value):
            rows = [dict(id=i, market_date="2025-02-03", text=f"现货白银收报 {n} 美元/盎司。")
                    for i, n in enumerate(["30.10", value])]
            return match_facts("现货白银收盘多少美元/盎司", rows, [])
        self.assertEqual(answer("30.1")["route"], "verified_facts")
        self.assertEqual(answer("31.10")["route"], "refusal")

    def test_changes_decrease_and_do_not_cross_sentences(self):
        facts = extract("现货铂金收报 1,678.00 美元/盎司，跌0.04%。美油收于72美元/桶。涨1%。")
        self.assertEqual([f.value for f in facts], ["1678.00", "-0.04", "72"])
        self.assertEqual(facts[1].entity, "现货铂金")
        self.assertFalse(extract("预计明日美油收于72美元/桶。"))
        self.assertFalse(extract("机构预计，WTI收于72美元/桶。"))
        self.assertFalse(extract("WTI原油或将收于72美元/桶。"))

    def test_scope_is_required_in_both_directions(self):
        rows = [dict(id="a", market_date="2026-02-03", text="明远汽车1月海外销量为6800辆。")]
        self.assertEqual(match_facts("明远汽车1月销量多少辆", rows, [])["route"], "refusal")
        self.assertEqual(match_facts("明远汽车1月海外销量多少辆", rows, [])["facts"][0]["value"], "6800")
        self.assertIsNone(match_facts("美油收盘价是多少，为什么上涨？", rows, []))
        self.assertIsNone(match_facts("WTI和未知资产的收盘价是多少", rows, []))

    def test_per_clause_validation_even_if_model_passes(self):
        rows = self.rag.articles_in_scope(["2026-11-17"])
        evidence = [dict(row, source_id=row["id"]) for row in rows if "原油收报" in row["text"]]
        self.assertTrue(supported_claims("美油收报69.43美元/桶，布油收报74.22美元/桶", evidence))
        self.assertFalse(supported_claims("2026-11-18 美油收报69.43美元/桶", evidence))
        self.assertFalse(supported_claims("WTI 74.22美元/桶", evidence))
        self.assertFalse(supported_claims("布油最低价74.22美元/桶", evidence))
        with patch.object(self.rag, "retrieve_spellings", return_value=evidence), \
             patch("zhiyu_finance.generator.generate_local",
                   side_effect=["美油收报74.22美元/桶，布油收报69.43美元/桶 [1,2]", "PASS"]) as model:
            result = FinanceRag.answer_open(self.rag, "复述原文", "复述原文", [], "", None)
        self.assertEqual(result["route"], "refusal")
        self.assertEqual(model.call_count, 1)

    def test_inventory_product_direction_period_and_level(self):
        day = "2028-06-07"
        row = dict(id="stock-a", market_date=day, published_at=day + "T09:00:00+08:00",
                   text="美国本周汽油库存下降 73 万桶。美国上周馏分油库存增加 25 万桶。")
        self.assertEqual(match_facts("美国本周汽油库存减少了多少万桶", [row], [])["facts"][0]["value"], "73")
        for question in ["美国本周馏分油库存减少多少万桶", "美国上周汽油库存减少了多少万桶",
                         "美国本周汽油库存降至多少万桶", "美国上周馏分油库存减少多少万桶"]:
            with self.subTest(question=question):
                self.assertEqual(match_facts(question, [row], [])["route"], "refusal")
        self.assertFalse(supported_claims("美国上周馏分油库存减少 73 万桶。", [row]))
        self.assertFalse(supported_claims("美国本周汽油库存增加 73 万桶。", [row]))
        self.assertTrue(supported_claims("美国本周汽油库存下降 73 万桶。", [row]))

    def test_bond_tenors_and_fx_on_the_same_day(self):
        rows = [dict(id="b1", market_date="2028-01-06",
                     text="美国两年期国债收益率收报 3.45%。美国十年期国债收益率收报 3.94%。"),
                dict(id="fx", market_date="2028-01-06",
                     text="在岸人民币兑美元收于 7.004 元。离岸人民币兑美元收于 7.107 元。")]
        pairs = [("2年期和10年期美国国债的收盘收益率分别是多少", ["3.45", "3.94"]),
                 ("离岸人民币和在岸人民币兑美元各自收在哪里", ["7.107", "7.004"])]
        for query, values in pairs:
            result = match_facts(query, rows, [])
            self.assertEqual([f["value"] for f in result["facts"]], values)
            self.assertEqual(len(result["sources"]), 1)

    def test_traditional_question_keeps_session_and_currency(self):
        row = dict(id="hk", market_date="2029-01-19",
                   text="恒生指数午间收报 24000 点。恒生指数全日收报 23920 点。")
        self.assertEqual(match_facts("恆指全日收市報幾多點", [row], [])["facts"][0]["value"], "23920")
        self.assertEqual(match_facts("恒指午间点位是多少", [row], [])["facts"][0]["value"], "24000")
        self.assertEqual(match_facts("恆指全日收市報幾多元", [row], [])["route"], "refusal")

    def test_production_questions_keep_sales_separate(self):
        for question, metric, value, source in [
            ("我只查远帆科技10月生产出来的数量，产量为多少台？", "产量", "32500", "demo:flash:052"),
            ("远帆科技10月生产了多少台？", "产量", "32500", "demo:flash:052"),
            ("远帆科技10月销量是多少台？", "销量", "31200", "demo:flash:053"),
        ]:
            with self.subTest(question=question):
                result = self.rag.answer("2026-11-20 " + question)
                self.assertEqual(result["route"], "verified_facts")
                fact, = result["facts"]
                self.assertEqual((fact["metric"], fact["value"], fact["unit"]), (metric, value, "台"))
                self.assertEqual([s["source_id"] for s in result["sources"]], [source])

    def test_production_and_sales_require_both_sources(self):
        question = "远帆科技10月生产了多少台，卖了多少台？"
        result = self.rag.answer("2026-11-20 " + question)
        self.assertEqual(result["route"], "verified_facts")
        self.assertEqual([(f["metric"], f["value"], f["unit"], f["ref"]) for f in result["facts"]],
                         [("产量", "32500", "台", 1), ("销量", "31200", "台", 2)])
        self.assertEqual([s["source_id"] for s in result["sources"]], ["demo:flash:052", "demo:flash:053"])
        self.assertIsNone(match_facts("远帆科技10月生产了多少台，卖了多少钱？", [], []))
        for source in result["sources"]:
            row = dict(id=source["source_id"], market_date="2026-11-20", text=source["text"])
            partial = match_facts(question, [row], [])
            self.assertEqual(partial["route"], "refusal")
            self.assertFalse(partial["sources"])

    def test_production_and_sales_reject_conflicting_units(self):
        result = self.rag.answer("2026-11-20 远帆科技10月生产了多少台，销量为多少吨？")
        self.assertEqual(result["route"], "refusal")
        self.assertIn("单位", result["answer"])
        self.assertFalse(result["sources"])

    def test_volume_units_outside_the_question_word_are_checked(self):
        for question in (
            "远帆科技10月生产了多少台，销量按吨是多少？",
            "远帆科技10月生产了多少台，销量为多少，单位是吨？",
            "远帆科技10月生产了多少台，销量是31200吨吗？",
            "远帆科技10月销量按吨是多少？",
        ):
            with self.subTest(question=question):
                result = self.rag.answer("2026-11-20 " + question)
                self.assertEqual(result["route"], "refusal")
                self.assertIn("单位", result["answer"])
                self.assertFalse(result["sources"])
        ok = self.rag.answer("2026-11-20 远帆科技10月生产了多少台，销量按台是多少？")
        self.assertEqual([f["value"] for f in ok["facts"]], ["32500", "31200"])

    def test_production_and_sales_check_source_units_without_a_requested_unit(self):
        rows = [dict(id="p", market_date="2030-04-02", text="瑞川汽车3月产量为750辆。"),
                dict(id="s", market_date="2030-04-02", text="瑞川汽车3月销量为700吨。")]
        for question in ("瑞川汽车3月生产了多少，卖了多少？", "瑞川汽车3月销量和产量各是多少？"):
            with self.subTest(question=question):
                result = match_facts(question, rows, [])
                self.assertEqual(result["route"], "refusal")
                self.assertIn("单位", result["answer"])
                self.assertFalse(result["sources"])
        # A different metric must not prevent a single verified lookup.
        single = match_facts("瑞川汽车3月产量是多少？", rows, [])
        self.assertEqual([f["source_id"] for f in single["facts"]], ["p"])
        rows[1]["text"] = "瑞川汽车3月销量为700辆。"
        pair = match_facts("瑞川汽车3月生产了多少，卖了多少？", rows, [])
        self.assertEqual([f["value"] for f in pair["facts"]], ["750", "700"])

    def test_production_requires_actual_output_for_the_requested_month(self):
        question = "瑞川汽车3月生产了多少辆？"
        rows = [dict(id=str(i), market_date="2030-04-02", text=text) for i, text in enumerate([
            "瑞川汽车3月产能为900辆。", "瑞川汽车3月计划生产800辆。", "瑞川汽车3月销量为700辆。",
            "瑞川汽车2月产量为600辆。", "华城股份3月产量为500辆。",
        ])]
        result = match_facts(question, rows, [])
        self.assertEqual(result["route"], "refusal")
        self.assertFalse(result["sources"])
        rows.append(dict(id="output", market_date="2030-04-02", text="瑞川汽车3月产量为750辆。"))
        result = match_facts(question, rows, [])
        self.assertEqual(result["facts"][0]["value"], "750")
        self.assertEqual([s["source_id"] for s in result["sources"]], ["output"])

    def test_specific_output_scope_is_not_company_total(self):
        row = dict(id="m1", market_date="2028-11-12", text="青海矿业上月铜产量为 680 吨。")
        result = match_facts("青海矿业上月铜产量多少吨", [row], [])
        self.assertEqual(result["facts"][0]["scope"], "铜")
        self.assertEqual(match_facts("青海矿业上月黄金产量多少吨", [row], [])["route"], "refusal")
        self.assertEqual(match_facts("青海矿业上月产量多少吨", [row], [])["route"], "refusal")

    def test_standalone_quantity_restores_a_unique_cited_statement(self):
        evidence = [dict(text="华城股份1月产量为 823 辆。", title="", published_at="2030-02-01", source_id="a"),
                    dict(text="瑞川汽车1月销量为 823 辆。", title="", published_at="2030-02-01", source_id="b")]
        with patch.object(self.rag, "retrieve_spellings", return_value=evidence), \
             patch("zhiyu_finance.generator.generate_local", side_effect=["823辆", "PASS"]):
            result = FinanceRag.answer_open(self.rag, "哪家公司产量达到目标", "哪家公司产量达到目标",
                                            [], "", None)
            self.assertIn("华城股份1月产量为 823 辆", result["answer"])
            self.assertEqual([s["source_id"] for s in result["sources"]], ["a"])

    def test_ambiguous_quantity_does_not_choose_by_retrieval_order(self):
        evidence = [dict(text=f"{name}产量为823辆。", title="", published_at="2030-02-01", source_id=name)
                    for name in ("华城股份", "瑞川汽车")]
        for bare in ("823辆", "823", "823台"):
            with patch.object(self.rag, "retrieve_spellings", return_value=evidence), \
                 patch("zhiyu_finance.generator.generate_local", return_value=bare) as model:
                result = FinanceRag.answer_open(self.rag, "哪家产量达标", "哪家产量达标", [], "", None)
                self.assertEqual(result["route"], "refusal")
                model.assert_called_once()
