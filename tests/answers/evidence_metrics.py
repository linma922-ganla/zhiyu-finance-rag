"""Score numeric claims, citations and multi-evidence retrieval on the fixed demo corpus."""

import argparse
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from demo.build_demo_db import build
from zhiyu_finance.finance_news import collection_lookups
from zhiyu_finance.finance_query import find_lookups
from zhiyu_finance.finance_rag import FinanceRag


@dataclass(frozen=True)
class Claim:
    subject: str
    predicate: str
    value: str
    unit: str
    source: str
    part: int


METALS = [
    Claim(s, p, v, u, f"demo:flash:{i:03d}", 0)
    for s, i, close, change, direction in [
        ("黄金", 7, "4182.60", "0.35", "涨"), ("白银", 8, "53.21", "1.10", "涨"),
        ("铂金", 9, "1658.00", "0.20", "跌")]
    for p, v, u in [("收报", close, "美元/盎司"), (direction, change, "%")]
]
CASES = [
    ("贵金属最近行情怎么样", METALS),
    ("公司公告汇总里中国石油和中国石化各自有什么消息", [
        Claim("中国石油", "拟回购不超过", "10", "亿元", "demo:news:001", 0),
        Claim("中国石化", "前三季度净利润同比增长", "8.50", "%", "demo:news:001", 1)]),
    ("重要财经数据一览第 1、2、3 条是什么", [
        Claim(s, "同比增长", v, "%", "demo:news:003", i)
        for i, (s, v) in enumerate([("规模以上工业增加值", "5.20"), ("社会消费品零售总额", "4.80"),
                                    ("固定资产投资", "3.10")])]),
]
# Limit the audit to numerical financial assertions. Dates and ordinal labels are metadata.
AMOUNT = re.compile(r"([-+−]?\d+(?:\.\d+)?)\s*(美元/盎司|美元/桶|亿元|美元|元|点|%|个百分点)")
REF = re.compile(r"\[([\d,，、\s]+)\]")


def assess(result, gold):
    by_ref = {r["ref"]: (r["source_id"], r.get("part", 0)) for r in result["sources"]}
    covered, audit = set(), []
    item = 0
    for line in result["answer"].splitlines():
        if line.startswith("新闻发布时间范围"):
            continue
        refs = [int(n) for group in REF.findall(line) for n in re.findall(r"\d+", group)]
        if result["route"] == "glossary_brief" and line.startswith("•"):
            item += 1
            refs = [item]  # brief_result attaches sources in bullet order
        text = REF.sub("", line)
        mentions = sorted((m.start(), m.end(), subject) for subject in {c.subject for c in gold}
                          for m in re.finditer(re.escape(subject), text))
        for match in AMOUNT.finditer(text):
            value = Decimal(match[1].replace("−", "-"))
            _, end, subject = next((m for m in reversed(mentions) if m[1] <= match.start()), (0, 0, None))
            clause = re.split("[，。；]", text[end:match.start()])[-1]
            acceptable = {c for c in gold if c.subject == subject and c.predicate in clause
                          and Decimal(c.value) == value and c.unit == match[2]}
            good = [r for r in refs if any((c.source, c.part) == by_ref.get(r) for c in acceptable)]
            covered.update(c for c in acceptable if (c.source, c.part) in [by_ref.get(r) for r in good])
            audit.append(dict(claim=text.strip(), quantity=match[0], refs=refs, supported=bool(good),
                              correct_citations=len(good)))
    return dict(required=len(gold), covered=len(covered), emitted=len(audit),
                supported=sum(a["supported"] for a in audit), citations=sum(len(a["refs"]) for a in audit),
                correct_citations=sum(a["correct_citations"] for a in audit),
                complete=(len(covered) == len(gold)
                          and all(a["supported"] and a["correct_citations"] == len(a["refs"]) for a in audit)),
                audit=audit)


def ranking_metrics(keys, needed):
    counts = {str(k): len(set(keys[:k]) & needed) for k in (1, 3, 6)}
    return {"recall": {k: n / len(needed) for k, n in counts.items()},
            "hit": {k: int(n > 0) for k, n in counts.items()},
            "reciprocal_rank_at_6": next((1 / i for i, key in enumerate(keys[:6], 1) if key in needed), 0.0)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("legacy", "bm25_rrf"), default="legacy")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        source = Path(tmp) / "news.db"
        build(date(2026, 11, 30), source)
        rag = FinanceRag(source, Path(tmp) / "index.db", demo=True, retrieval_mode=args.mode)
        rag.refresh()
        rows = rag.scoped_chunks(rag.days)
        cases = []
        for question, gold in CASES:
            result = rag.answer(question)
            score = assess(result, gold)
            # Separate retriever diagnostic: the normal answers above can take deterministic routes.
            ranked = rag.retrieve_spellings(question, rows, collection_lookups(question) or find_lookups(question))
            needed = {(c.source, c.part) for c in gold}
            keys = [(r["source_id"], r["part"]) for r in ranked]
            cases.append(dict(question=question, route=result["route"], **ranking_metrics(keys, needed), **score))
    totals = {key: sum(c[key] for c in cases) for key in
              ("required", "covered", "emitted", "supported", "citations", "correct_citations", "complete")}
    ranking = {metric: {k: sum(c[metric][k] for c in cases) / len(cases) for k in ("1", "3", "6")}
               for metric in ("recall", "hit")}
    ranking["mrr_at_6"] = sum(c["reciprocal_rank_at_6"] for c in cases) / len(cases)
    print(json.dumps(dict(mode=args.mode, totals=totals, ranking=ranking, cases=cases), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
