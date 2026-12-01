"""Benchmark a prebuilt synthetic index. Run once per mode in a fresh process."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import date
import json
import math
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from time import perf_counter, process_time
import traceback
from unittest.mock import patch

import torch

from demo.build_demo_db import build
from zhiyu_finance import generator
from zhiyu_finance.config import EMBED_DIR, GEN_DIR
from zhiyu_finance.finance_rag import FinanceRag, format_answer


CASES = {
    "open": ("WTI 每桶收市报多少美元", "evidence_answer", "67.05"),
    "rule": ("美国11月CPI同比实际值比预期差多少", "release", "0.1 个百分点"),
    "refusal": ("2026-11-27 沪指收盘报多少点", "refusal", "没有已同步的新闻"),
}
stages = ContextVar("stages")


def percentiles(values):
    if not values:
        return None
    ordered = sorted(values)
    return {f"p{p}": round(ordered[math.ceil(p * len(values) / 100) - 1], 4) for p in (50, 95)}


def request(rag, name):
    question, route, expected = CASES[name]
    parts = {}
    token = stages.set(parts)
    start = perf_counter()
    try:
        result = rag.answer(question)
        answer = format_answer(result)
        ok = result["route"] == route and expected in answer
        detail = result["route"]
    except Exception as error:
        traceback.print_exc()
        ok, detail = False, type(error).__name__
    finally:
        stages.reset(token)
    return dict(ok=ok, outcome=detail, seconds=perf_counter() - start, stages=parts)


def batch(rag, name, samples, concurrency):
    start, cpu = perf_counter(), process_time()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        runs = list(pool.map(lambda _: request(rag, name), range(samples)))
    span = perf_counter() - start
    successful = [r for r in runs if r["ok"]]
    return dict(workload=name, concurrency=concurrency, requests=samples, passed=len(successful),
                successful_qps=round(len(successful) / span, 3),
                cpu_seconds_per_request=round((process_time() - cpu) / samples, 4),
                seconds=percentiles([r["seconds"] for r in runs]),
                stages_seconds={s: percentiles([r["stages"][s] for r in runs if s in r["stages"]])
                                for s in ("retrieve", "generate", "verify")}, runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--mode", choices=("legacy", "bm25_rrf"), default="legacy")
    args = parser.parse_args()
    if args.samples < 1 or not 1 <= args.concurrency <= args.samples:
        parser.error("要求 1 ≤ concurrency ≤ samples")
    with TemporaryDirectory() as tmp:
        source, index = Path(tmp) / "news.db", Path(tmp) / "index.db"
        build(date(2026, 11, 30), source)
        stats = FinanceRag(source, index).refresh()
        rag = FinanceRag(source, index, demo=True, retrieval_mode=args.mode)
        retrieve, generate = rag.retrieve_spellings, generator.generate_local

        def timed_retrieve(*a, **kw):
            start = perf_counter()
            try:
                return retrieve(*a, **kw)
            finally:
                stages.get()["retrieve"] = perf_counter() - start

        def timed_generate(*a, **kw):
            stage = "verify" if "generate" in stages.get() else "generate"
            start = perf_counter()
            try:
                return generate(*a, **kw)
            finally:
                stages.get()[stage] = perf_counter() - start

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        with patch.object(rag, "retrieve_spellings", timed_retrieve), patch.object(generator, "generate_local", timed_generate):
            cold = request(rag, "open")
            for name in ("rule", "refusal"):
                request(rag, name)
            batches = [batch(rag, name, args.samples, workers)
                       for workers in sorted({1, args.concurrency}) for name in CASES]
        report = dict(mode=args.mode, fixture_articles=stats["articles"], platform=platform.system(),
                      processor=platform.processor(), torch=str(torch.__version__), threads=torch.get_num_threads(),
                      embedding=EMBED_DIR.name, generation=GEN_DIR.name, generation_device=generator._device,
                      gpu=torch.cuda.get_device_name() if torch.cuda.is_available() else None,
                      peak_torch_gpu_mib=torch.cuda.max_memory_allocated() / 2**20 if torch.cuda.is_available() else None,
                      first_open=cold, warm=batches)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not cold["ok"] or any(b["passed"] != args.samples for b in batches))


if __name__ == "__main__":
    raise SystemExit(main())
