"""Capture the normal Jin10 CPI review or replay a snapshot against independent price arithmetic."""

import argparse
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from unittest.mock import patch

from zhiyu_finance import jin10_market
from zhiyu_finance.cpi_review import INSTRUMENTS, ReviewSnapshot, parse_task
from zhiyu_finance.finance_rag import FinanceRag


def endpoint_prices(task, snapshot):
    series = {q.code: q.klines for q in snapshot.quotes}
    start = snapshot.event.published_at - timedelta(minutes=1)
    end = start + timedelta(minutes=task.minutes)
    closes = {code: tuple({bar.close for bar in series.get(code, []) if bar.time == stamp}
                          for stamp in (start, end)) for code in task.instruments}
    return start, end, closes


def endpoint_coverage(task, snapshot):
    _, _, closes = endpoint_prices(task, snapshot)
    per_instrument = {code: dict(start=len(values[0]) == 1, end=len(values[1]) == 1)
                      for code, values in closes.items()}
    return dict(expected_endpoints=2 * len(closes),
                covered_endpoints=sum(sum(ends.values()) for ends in per_instrument.values()),
                expected_instruments=len(closes),
                covered_instruments=sum(all(ends.values()) for ends in per_instrument.values()),
                instruments=per_instrument)


def check_prices(task, snapshot, result):
    """Compare reported per-symbol endpoints and signed change to the individual bars."""
    if result["route"] != "cpi_review":
        raise ValueError(result["answer"])
    event = snapshot.event
    if ((task.period and task.period != event.period)
            or (task.release_day and task.release_day != event.published_at.date())):
        raise ValueError("快照日期或所属月份与问题不符")
    if f"公布时点 {event.published_at:%Y-%m-%d %H:%M}" not in result["answer"]:
        raise ValueError("复盘回答中的公布时点与日历不符")
    start, end, closes = endpoint_prices(task, snapshot)
    checked = []
    for code in task.instruments:
        label, unit, _ = INSTRUMENTS[code]
        prefix = f"• {label}（{code}）"
        lines = [line for line in result["answer"].splitlines() if line.startswith(prefix)]
        if len(lines) != 1:
            raise ValueError(f"{code} 输出缺失或重复")
        endpoints = closes[code]
        if any(len(prices) != 1 for prices in endpoints):
            if not lines[0].startswith(prefix + "证据不足"):
                raise ValueError(f"{code} 缺少可核验端点却给出了价格")
            continue
        first, last = [prices.pop() for prices in endpoints]
        # Compute from captured closes independently of the product's summarize/window_prices.
        pct = ((last - first) * Decimal(100) / first).quantize(Decimal("0.01"))
        expected = f"{prefix}{pct:+.2f}%，{start:%H:%M} 的 {first:f} → {end:%H:%M} 的 {last:f} {unit}（"
        if not lines[0].startswith(expected):
            raise ValueError(f"{code} 的端点时间、收盘价、单位或涨跌幅不符")
        checked.append(code)
    return checked


def capture(question):
    observed = {}
    quotes = {}
    lock = Lock()
    run_graph = jin10_market.run_review

    def observe(task, tools):
        def prepare(task):
            value = tools.prepare(task)
            if not isinstance(value, str):
                observed["event"] = value.event
            return value

        def quote(task, prepared, code):
            reply = tools.read_quote(task, prepared, code)
            with lock:
                quotes.pop(code, None)
                if reply.series is not None and reply.series.code == code:
                    quotes[code] = reply.series
            return reply

        def news(task, prepared):
            observed["news"] = tools.read_news(task, prepared)
            return observed["news"]

        return run_graph(task, replace(tools, prepare=prepare, read_quote=quote, read_news=news))

    with patch.dict(os.environ, {"ZHIYU_CPI_LIVE": "1", "ZHIYU_CPI_SNAPSHOT": ""}), \
         patch.object(jin10_market, "run_review", observe):
        result = FinanceRag().answer(question)
    if "event" not in observed:
        return None, result
    snapshot = ReviewSnapshot(**observed, quotes=list(quotes.values()))
    return snapshot, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", help="包含所属年月或公布日、窗口及品种的美国 CPI 问题")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--replay", type=Path)
    args = parser.parse_args()
    task = parse_task(args.question)
    path = args.replay
    if args.capture:
        snapshot, live = capture(args.question)
        if snapshot is None:
            if not any(reason in live["answer"] for reason in ("日历未找到", "缺少金十授权")):
                raise RuntimeError(live["answer"])
            print("SKIP · 无可重放事件。", live["answer"])
            return 2
        folder = Path(__file__).parent / "artifacts"
        folder.mkdir(exist_ok=True)
        with NamedTemporaryFile("w", dir=folder, prefix="event-", suffix=".json", delete=False,
                                encoding="utf-8") as handle:
            handle.write(snapshot.model_dump_json(indent=2))
            path = Path(handle.name)
        print("快照", path)
        check_prices(task, snapshot, live)
    snapshot = ReviewSnapshot.model_validate_json(path.read_bytes())
    with patch.dict(os.environ, {"ZHIYU_CPI_LIVE": "0", "ZHIYU_CPI_SNAPSHOT": str(path.resolve())}):
        result = FinanceRag().answer(args.question)
    codes = check_prices(task, snapshot, result)
    print("合成快照" if snapshot.synthetic else "外部行情快照", f"核对 {len(codes)}/{len(task.instruments)} 个品种", *codes)
    coverage = endpoint_coverage(task, snapshot)
    print(f"有效分钟线端点 {coverage['covered_endpoints']}/{coverage['expected_endpoints']}",
          coverage["instruments"])
    if not codes:
        print("SKIP · 所有品种都缺少可验证价格。")
        return 2
    print("PASS · 已核对可用端点和各项缺口。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
