"""Paired ranking check: python -m tests.retrieval.compare [--local] [--raw]."""

import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from demo.build_demo_db import build
from zhiyu_finance.config import INDEX_DB
from zhiyu_finance.finance_news import collection_lookups
from zhiyu_finance.finance_query import find_lookups
from zhiyu_finance.finance_rag import FinanceRag, TOP_K


# One manually identified supporting chunk per query, down to the event part.
DEMO_CASES = [
    ("沪铜主力一吨多少钱", "demo:flash:002", 0),
    ("上证综指那条快讯里的单市场成交额是多少", "demo:flash:006", 0),
    ("现货白银每盎司的收盘报价", "demo:flash:008", 0),
    ("哪种贵金属收盘下跌了", "demo:flash:009", 0),
    ("WTI 每桶收市报多少美元", "demo:flash:012", 0),
    ("美国11月消费者价格同比涨幅与市场估计", "demo:flash:013", 0),
    ("中国石油计划用多少钱买回股份", "demo:news:001", 0),
    ("中国石化头三个季度的净利增速", "demo:news:001", 1),
    ("10月社零总额增速", "demo:news:003", 1),
    ("十月份固定资产投资增速", "demo:news:003", 2),
    ("哪条海峡的航行没有中断", "demo:news:005", 0),
    ("中东有哪些交通服务已经部分恢复", "demo:news:005", 2),
]

# Only question paraphrases and identifiers are stored for the local snapshot.
LOCAL_CASES = [
    ("512100尾盘最后一刻钟成交额超过多少", "jin10:flash:20261201150347844800", 0),
    ("IM和IH主力合约分别跌了几个点（百分比）", "jin10:flash:20261201150125410800", 0),
    ("Nationwide统计的英国11月房价月率前值修正到了多少", "jin10:flash:20261201150006550800", 0),
    ("英国11月Nationwide房价年率实际与预期各为多少", "jin10:flash:20261201150006552800", 0),
    ("摩根大通给网易的港股和美股分别定了什么目标价", "jin10:flash:20261201143750249800", 2),
    ("摩根大通对01398.HK未来两年净息差预测下调了多少", "jin10:flash:20261201144612534800", 0),
    ("Rystad估计明年每天石油供应过剩量的上限是多少", "jin10:flash:20261201145632544800", 1),
    ("越南屋顶太阳能方案里河内和胡志明市各分到多少容量", "jin10:flash:20261201145637721800", 2),
    ("CBAM要向哪些进口品收取碳费", "jin10:flash:20261201145526500800", 0),
    ("深市今日成交额和上个交易日各是多少", "jin10:flash:20261201150158215800", 1),
    ("全天成交额排名里新易盛和长鑫科技分别成交多少", "jin10:flash:20261201150158215800", 2),
    ("韩国KOSPI收市上涨了多少点", "jin10:flash:20261201143153794800", 0),
]


def compare(rag, days, cases, raw):
    rows = rag.scoped_chunks(days)
    available = {(row["source_id"], row["part"]) for row in rows}
    if any((source, part) not in available for _, source, part in cases):
        raise SystemExit("索引缺少本题集预标注的证据切片，请检查快照和索引版本。")
    modes = ("legacy", "bm25_rrf")
    ranks = {mode: [] for mode in modes}
    print(f"{len(rows)} 个候选切片，目标为人工指定的单个证据切片；超出前 {TOP_K} 名记为未命中。")
    print("旧排序 / BM25+RRF    问题")
    for query, source, part in cases:
        lookups = [] if raw else collection_lookups(query) or find_lookups(query)
        for mode in modes:
            rag.retrieval_mode = mode
            result = rag.retrieve_spellings(query, rows, lookups)
            rank = next((i for i, row in enumerate(result, 1)
                         if (row["source_id"], row["part"]) == (source, part)), None)
            ranks[mode].append(rank)
        print(f"{ranks['legacy'][-1] or '-':>4} / {ranks['bm25_rrf'][-1] or '-':<4}    {query}")
    for mode, positions in ranks.items():
        n = len(positions)
        mrr = sum(1 / rank for rank in positions if rank) / n
        print(f"{mode}: 首位 {positions.count(1)}/{n}, 前3 {sum(1 for r in positions if r and r <= 3)}/{n}, "
              f"前{TOP_K} {n - positions.count(None)}/{n}, MRR@{TOP_K} {mrr:.4f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", action="store_true", help="仅对比分块排序，跳过词典多路检索")
    parser.add_argument("--local", action="store_true", help="读取本机 2026-12-01 的金十索引快照")
    args = parser.parse_args()
    if args.local:
        if not INDEX_DB.is_file():
            raise SystemExit("本机缺少金十索引。去掉 --local 可运行合成题。")
        compare(FinanceRag(index=INDEX_DB), ["2026-12-01"], LOCAL_CASES, args.raw)
        return
    with TemporaryDirectory() as temp:
        source = Path(temp) / "demo.sqlite3"
        build(date(2026, 11, 30), source)
        rag = FinanceRag(source, Path(temp) / "index.sqlite3")
        rag.refresh()
        compare(rag, rag.days, DEMO_CASES, args.raw)


if __name__ == "__main__":
    main()
