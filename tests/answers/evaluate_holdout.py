"""Offline paired benchmark. Launch each retrieval mode in a fresh process."""

import argparse
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from demo.build_demo_db import build
from zhiyu_finance import generator
from zhiyu_finance.finance_rag import FinanceRag, format_answer


@dataclass(frozen=True)
class Fact:
    day: str
    subject: str
    sources: tuple[int | str, ...]
    pattern: str
    exclude: str
    variants: dict[str, str]


# Gold is held outside the news index. Numbers in sources refer to the sorted fixture.
GOLD = [
    Fact("2026-11-23", "现货黄金收盘", (2,), r"4041\.25\s*美元/盎司|每盎司\s*4041\.25\s*美元",
         r"52\.16|4032\.80|4055\.75|白银", {
             "全称": "现货黄金收盘价是多少美元/盎司？", "简称": "现货金收盘价是多少？",
             "代码": "XAUUSD 收盘价是多少？", "口语": "那天收市的时候，现货黄金一盎司卖多少美元？"}),
    Fact("2026-11-24", "现货黄金收盘", (4,), r"4055\.75\s*美元/盎司|每盎司\s*4055\.75\s*美元",
         r"4041\.25|4032\.80|69\.43|74\.22", {"全称": "现货黄金收盘价是多少美元/盎司？"}),
    Fact("2026-11-24", "WTI收盘", (5,), r"(?<![\d.])69\.43\s*美元/桶|每桶\s*69\.43\s*美元",
         r"74\.22|布伦特", {"全称": "西得克萨斯中质原油收盘价是多少？", "简称": "美油收盘价是多少？",
                          "代码": "WTI 收盘价是多少美元/桶？", "口语": "美油当天收市一桶卖多少钱？",
                          "口语2": "美油收盘时每桶报多少美元？"}),
    Fact("2026-11-24", "布伦特收盘", (6,), r"(?<![\d.])74\.22\s*美元/桶|每桶\s*74\.22\s*美元",
         r"69\.43|WTI|美油", {"口语": "布油收市一桶多少钱？"}),
    Fact("2026-11-25", "英国房价年率", (7,), r"(?:实际值\s*|年率\s*)2\.40?%", r"月率|0\.35%",
         {"全称": "英国10月Nationwide房价指数年率实际值是多少？"}),
    Fact("2026-11-25", "英国房价月率", (8,), r"(?:实际值\s*|月率\s*)0\.35%", r"年率|2\.40?%",
         {"全称": "英国10月Nationwide房价指数月率实际值是多少？"}),
    Fact("2026-11-23", "缺钯金报价", (), "", "", {"缺品种": "钯金收盘价是多少？"}),
    Fact("2026-11-24", "缺原油库存", (), "", "", {"缺指标": "WTI 库存增加了多少桶？"}),
    Fact("2026-11-22", "缺同步日", (), "", "", {"缺日期": "现货黄金收盘价是多少？"}),
]

# Same market on consecutive days, and adjacent macro releases with different definitions.
LOCAL = [
    Fact("2026-11-30", "澳洲股指收盘", ("jin10:flash:20261130132006815800",),
         r"8,?941\.10?\s*点", r"9,?003\.3", {"全称": "澳大利亚S&P/ASX200指数收盘报多少点？"}),
    Fact("2026-12-01", "澳洲股指收盘", ("jin10:flash:20261201133045619800",),
         r"9,?003\.30?\s*点", r"8,?941\.1", {"全称": "澳大利亚S&P/ASX200指数收盘报多少点？"}),
    Fact("2026-11-30", "日本新屋开工年率", ("jin10:flash:20261130130045826800",),
         r"实际值\s*-9\.98%", r"月率", {"全称": "日本10月新屋开工年率实际值是多少？"}),
    Fact("2026-12-01", "韩国进口年率", ("jin10:flash:20261201080002248800",),
         r"实际值\s*42\.4%", r"出口|100\.2%", {"全称": "韩国11月进口年率的实际值是多少？"}),
    Fact("2026-12-01", "韩国出口年率", ("jin10:flash:20261201080002246800",),
         r"实际值\s*100\.2%", r"进口|42\.4%", {"全称": "韩国11月出口年率的实际值是多少？"}),
]


def measure(rag, fact, style, query):
    question = f"{fact.day} {query}"
    times = {}
    candidates = []
    retrieve = rag.retrieve_spellings
    generate = generator.generate_local

    def ranked(*args, **kwargs):
        start = perf_counter()
        rows = retrieve(*args, **kwargs)
        times["retrieve"] = perf_counter() - start
        candidates.extend(rows)
        return rows

    def generated(*args, **kwargs):
        stage = "generate" if "generate" not in times else "verify"
        start = perf_counter()
        value = generate(*args, **kwargs)
        times[stage] = perf_counter() - start
        return value

    with ExitStack() as stack:
        stack.enter_context(patch.object(rag, "retrieve_spellings", ranked))
        stack.enter_context(patch.object(generator, "generate_local", generated))
        start = perf_counter()
        result = rag.answer(question)
        times["total"] = perf_counter() - start
    expected = {f"demo:flash:{i:03d}" if isinstance(i, int) else i for i in fact.sources}
    ids = [r.get("source_id", r.get("id")) for r in result["sources"]]
    rank = next((i for i, r in enumerate(candidates, 1) if r["source_id"] in expected), None)
    answer = format_answer(result)
    refused = result["route"] == "refusal"
    if expected:
        correct = (not refused and bool(expected.intersection(ids)) and
                   bool(re.search(fact.pattern, answer)) and not re.search(fact.exclude, answer))
    else:
        correct = refused and not ids
    return dict(question=question, style=style, subject=fact.subject, date=fact.day, answer=answer,
                answerable=bool(expected), route=result["route"], correct=bool(correct),
                acceptable_ids=sorted(expected), cited=ids, rank=rank, seconds=times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["legacy", "bm25_rrf"], required=True)
    parser.add_argument("--local", action="store_true", help="使用本机授权的历史新闻；输出仅供本地保存")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "news.sqlite3"
        facts = LOCAL if args.local else GOLD
        if args.local:
            rag = FinanceRag(retrieval_mode=args.mode)
            if not rag.source.is_file():
                raise SystemExit("缺少本地金十快照")
            with closing(sqlite3.connect(rag.source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                for fact in facts:
                    if not all(db.execute("SELECT 1 FROM articles WHERE id=? AND market_date=?",
                                          (key, fact.day)).fetchone() for key in fact.sources):
                        raise SystemExit("本机快照缺少指定日期的标注新闻，无法进行同题对照")
        else:
            build(date(2026, 11, 26), source, Path(__file__).parent / "fixtures/holdout_news.json")
            rag = FinanceRag(source, root / "index.sqlite3", retrieval_mode=args.mode, demo=True)
        rag.refresh()
        # Same prebuilt index and same open question; only process/model warm-up differs.
        price, style = (LOCAL[0], "全称") if args.local else (GOLD[2], "代码")
        timing = [measure(rag, price, style, price.variants[style]) for _ in range(2)]
        rows = [measure(rag, fact, style, query)
                for fact in facts for style, query in fact.variants.items()]
    answerable = [r for r in rows if r["answerable"]]
    missing = [r for r in rows if not r["answerable"]]
    summary = dict(correct=sum(r["correct"] for r in rows), total=len(rows),
                   answerable=len(answerable), false_refusals=sum(r["route"] == "refusal" for r in answerable),
                   unanswerable=len(missing), unsupported_answers=sum(r["route"] != "refusal" for r in missing))
    print(json.dumps(dict(mode=args.mode, summary=summary, timing=timing, cases=rows),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
