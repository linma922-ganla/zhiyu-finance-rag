"""Run explicit live checks and log results locally. No network calls during unittest discovery."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import StringIO
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from zhiyu_finance.config import MARKET_TZ, SOURCE_DB
from zhiyu_finance.cpi_review import MinuteBar, QuoteSeries
from zhiyu_finance.credentials import load_token
from zhiyu_finance.finance_news import match_news_brief
from zhiyu_finance.finance_rag import FinanceRag, format_answer
from zhiyu_finance.jin10_ingest import Jin10, SyncError
from zhiyu_finance.jin10_market import HEADLINE_CPI, calendar_percentage


ERRORS = (SyncError, httpx.HTTPError, ValueError, KeyError, TypeError)
DEMO_QUESTION = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"


@dataclass
class Check:
    title: str
    status: str
    detail: str
    question: str = ""
    answer: str = ""


def offline_tests() -> Check:
    suite = unittest.defaultTestLoader.loadTestsFromName("tests.jin10_pydantic.test_cpi_review")
    output = StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    return Check("Pydantic 与复盘回归用例", "PASS" if result.wasSuccessful() else "FAIL",
                 f"运行 {result.testsRun} 项，失败 {len(result.failures)} 项，错误 {len(result.errors)} 项。",
                 answer=output.getvalue())


def ask(rag: FinanceRag, title: str, question: str, expected: tuple[str, ...],
        *, route: str | None = None) -> Check:
    try:
        result = rag.answer(question)
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        return Check(title, "FAIL", f"问答执行异常（{type(exc).__name__}）。", question)
    answer = format_answer(result)
    ok = all(fragment in answer for fragment in expected) and (route is None or result["route"] == route)
    detail = f"路由为 {result['route']}，返回 {len(result['sources'])} 条内部证据。"
    return Check(title, "PASS" if ok else "FAIL", detail, question, answer)


def check_live_inputs(now: datetime) -> tuple[list[Check], str]:
    checks = []
    cpi_reference = (now.date().replace(day=1) - timedelta(days=1)).strftime("%Y年%m月")
    token = load_token()
    if not token:
        return [Check("金十接口", "SKIP", "本机未取得现有授权。")], cpi_reference

    try:
        with httpx.Client(timeout=httpx.Timeout(18, connect=6)) as client:
            jin = Jin10(token, client)
            jin.connect()
            try:
                rows = jin.tool_data("list_calendar", {})
                if not isinstance(rows, list):
                    raise SyncError("日历未返回条目列表。")
                eligible = [row for row in rows if isinstance(row, dict)
                            and HEADLINE_CPI.fullmatch(str(row.get("title", "")))
                            and calendar_percentage(row.get("actual")) is not None]
                if eligible:
                    cpi_reference = str(eligible[-1]["pub_time"])[:10]
                checks.append(Check("真实金十日历", "PASS",
                                    f"读到 {len(rows)} 条日历记录，其中已含实际值的美国整体 CPI 同比记录 {len(eligible)} 条。"))
            except ERRORS as exc:
                checks.append(Check("真实金十日历", "SKIP", f"接口未提供可检查的日历数据（{type(exc).__name__}）。"))

            try:
                data = jin.tool_data("get_kline", {"code": "XAUUSD", "count": 3})
                series = QuoteSeries.model_validate({**data, "source": "金十分钟 K 线"})
                if series.code != "XAUUSD" or not series.klines:
                    raise SyncError("未取得有效的 XAUUSD 分钟线。")
            except ValidationError as exc:
                checks.append(Check("真实分钟 K 线通过 Pydantic 校验", "FAIL",
                                    f"收到真实响应，字段校验报出 {exc.error_count()} 处错误。"))
                return checks, cpi_reference
            except ERRORS as exc:
                checks.append(Check("真实分钟 K 线通过 Pydantic 校验", "SKIP",
                                    f"接口未提供可检查的 XAUUSD 行情（{type(exc).__name__}）。"))
                return checks, cpi_reference
    except ERRORS as exc:
        checks.append(Check("金十接口", "SKIP", f"未完成本次 MCP 握手（{type(exc).__name__}）。"))
        return checks, cpi_reference

    sample = max(series.klines, key=lambda bar: bar.time)
    timestamp = sample.time.astimezone(MARKET_TZ)
    checks.append(Check("真实分钟 K 线通过 Pydantic 校验", "PASS",
                        f"{series.code} 的 {len(series.klines)} 根分钟线通过校验。"
                        f"最近样本标签 {timestamp:%Y-%m-%d %H:%M}（UTC+8），收盘价 {sample.close:f}。"))
    mutations = {
        "去掉时间的时区": {"time": sample.time.replace(tzinfo=None).isoformat()},
        "把 Unix 秒改成毫秒": {"time": int(sample.time.timestamp() * 1000)},
        "将收盘价改为零": {"close": "0"},
        "将收盘价改为 NaN": {"close": "NaN"},
    }
    for title, override in mutations.items():
        try:
            MinuteBar.model_validate({**sample.model_dump(), **override})
        except ValidationError as exc:
            field = ".".join(map(str, exc.errors()[0]["loc"]))
            checks.append(Check(title, "PASS", f"对真实样本做受控变异后，校验拒绝字段 {field}。"))
        else:
            checks.append(Check(title, "FAIL", "无效样本通过了校验。"))
    return checks, cpi_reference


def news_questions(rag: FinanceRag, now: datetime) -> list[Check]:
    if not rag.source.is_file():
        return [Check("同步后的新闻问答", "SKIP", "本地源库不存在。")]
    try:
        with closing(sqlite3.connect(rag.source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            dates = [row[0] for row in db.execute(
                "SELECT market_date FROM sync_days ORDER BY market_date DESC LIMIT 3")]
            if not dates:
                return [Check("同步后的新闻问答", "SKIP", "本地源库没有已同步日期。")]
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM articles WHERE market_date = ? ORDER BY published_at DESC, id", (dates[0],))]
    except sqlite3.Error as exc:
        return [Check("同步后的新闻问答", "FAIL", f"读取本地源库失败（{type(exc).__name__}）。")]

    counts = {feed: sum(row["feed"] == feed for row in rows) for feed in ("flash", "news")}
    status = "PASS" if rows else "SKIP"
    checks = [Check("本地新闻库", status, f"最近同步日 {dates[0]}，"
                    f"本地保存 {counts['flash']} 条快讯和 {counts['news']} 条资讯。")]
    if not rows:
        return checks

    for prompt in ("A股市场表现怎么样", "现货黄金最近有什么消息", "日元最近有什么消息",
                   "贵金属最近行情怎么样", "中东局势最近怎么样", "美元指数最近有什么消息"):
        reference = match_news_brief(prompt, rows)
        if not reference or not reference["sources"]:
            continue
        question = f"{dates[0]} {prompt}"
        detail = ask(rag, "实际提问 · 已同步新闻", question, ("新闻发布时间范围",),
                     route=reference["route"])
        checks.append(detail)
        if len(checks) == 3:
            break

    if len(checks) == 1:
        checks.append(Check("实际提问 · 已同步新闻", "SKIP", "最近同步日未找到匹配的简报题。"))
    missing_day = (now.date() - timedelta(days=3650)).isoformat()
    checks.append(ask(rag, "实际提问 · 已同步新闻的日期边界",
                      f"{missing_day} 沪指收盘报多少点", ("没有已同步的新闻",), route="refusal"))
    return checks


def write_report(now: datetime, checks: list[Check]) -> Path:
    folder = Path(__file__).resolve().parent / "artifacts"
    folder.mkdir(exist_ok=True)
    path = folder / f"jin10-pydantic-{now:%Y%m%d-%H%M%S-%f}.md"
    counts = " · ".join(f"{status} {sum(check.status == status for check in checks)}"
                        for status in ("PASS", "FAIL", "SKIP"))
    lines = ["# 金十数据与 Pydantic 实测", "", f"运行时间 {now:%Y-%m-%d %H:%M:%S}（UTC+8）", "",
             counts, "", "新闻问答样例按已同步数据选取，用于检查入口、结果和拒答。"
             "金融行情中标记为合成演示的项目使用随仓库分发的快照。"]
    for check in checks:
        lines.extend(["", f"## {check.status} · {check.title}", "", check.detail])
        if check.question:
            lines.extend(["", f"> {check.question}"])
        if check.answer:
            lines.extend(["", "~~~text", check.answer.rstrip(), "~~~"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Local report: {path}")
    print(counts)
    return path


def main() -> int:
    now = datetime.now(MARKET_TZ)
    checks = [offline_tests(),
              ask(FinanceRag(demo=True), "实际提问 · 合成快照中的分项缺口", DEMO_QUESTION,
                  ("合成演示数据", "XAUUSD）+0.50%", "DXY）-0.30%", "NQ）证据不足"), route="cpi_review")]
    inputs, reference = check_live_inputs(now)
    checks.extend(inputs)
    rag = FinanceRag(source=SOURCE_DB)
    with patch.dict(os.environ, {"ZHIYU_CPI_LIVE": "1", "ZHIYU_CPI_SNAPSHOT": ""}):
        checks.append(ask(rag, "实际提问 · 缺少 CPI 所属年月",
                          "美国CPI公布后30分钟，现货黄金怎么走？", ("请提供 CPI 所属年月",),
                          route="refusal"))
        checks.append(ask(rag, "实际提问 · 品种口径不明确",
                          f"{reference}美国CPI公布后30分钟，黄金和纳指期货怎么走？",
                          ("请确认这些品种的行情口径",), route="refusal"))
        live_question = f"{reference}美国CPI公布后30分钟，现货黄金和纳指期货怎么走？"
        live = ask(rag, "实际提问 · 金十在线 CPI 复盘", live_question, ())
        if not live.answer.startswith("CPI 事件复盘"):
            live.status = "SKIP" if live.answer.startswith(("金十当前日历", "无法确认 CPI", "缺少金十授权")) else "FAIL"
            live.detail += " 最终答复已记录，完整复盘需要目标事件和行情同时可用。"
        elif "证据不足" in live.answer:
            live.detail += " 返回了分项缺口。"
        checks.append(live)
    checks.extend(news_questions(rag, now))
    write_report(now, checks)
    return int(any(check.status == "FAIL" for check in checks))


if __name__ == "__main__":
    raise SystemExit(main())
