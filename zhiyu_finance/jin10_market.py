"""Read the Jin10 calendar and minute bars for a single CPI review."""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3

import httpx
from pydantic import TypeAdapter, ValidationError

from .config import MARKET_TZ
from .cpi_review import (CpiRelease, NewsEvidence, Percentage, QuoteSeries, ReviewTask,
                         instrument_code, matching_event, review_failure, window_labels)
from .cpi_workflow import PreparedReview, QuoteReply, ReviewTools, run_review
from .credentials import load_token
from .finance_query import word_key
from .jin10_ingest import Jin10, Jin10ReadTimeout, SyncError


HEADLINE_CPI = re.compile(r"^美国\s*(\d{1,2})月\s*(?:未季调)?\s*CPI\s*(?:年率|同比)$", re.I)
TOOL_ERRORS = (SyncError, httpx.HTTPError, ValueError, KeyError, TypeError)
CALENDAR_PERCENTAGE = TypeAdapter(Percentage)


def calendar_percentage(value):
    if isinstance(value, str):
        value = value.strip().replace("−", "-").removesuffix("%")
    try:
        return CALENDAR_PERCENTAGE.validate_python(value)
    except ValidationError:
        return None


def find_release(rows: list, task: ReviewTask, now: datetime) -> CpiRelease | None:
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = HEADLINE_CPI.fullmatch(str(row.get("title")).strip())
        if not title:
            continue
        actual = calendar_percentage(row.get("actual"))
        if actual is None:
            continue
        try:
            stamp = datetime.fromisoformat(row["pub_time"])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=MARKET_TZ)
            stamp = stamp.astimezone(MARKET_TZ)
            month = int(title[1])
            period = date(stamp.year - (month > stamp.month), month, 1)
            event = CpiRelease(indicator="us_headline_cpi_yoy", period=period, published_at=stamp,
                               actual=actual, consensus=calendar_percentage(row.get("consensus")),
                               previous=calendar_percentage(row.get("previous")), source="金十财经日历")
        except (TypeError, ValueError, KeyError):
            continue
        if stamp <= now and matching_event(task, event) and event not in matches:
            matches.append(event)
    if len(matches) > 1:
        raise SyncError("日历有多条不同的 CPI 记录，请同时指定数据所属年月和公布日期。")
    return matches[0] if matches else None


def quote_catalog(jin: Jin10) -> dict:
    result = jin.request("resources/read", {"uri": "quote://codes"})
    payload = json.loads(result["contents"][0]["text"])
    rows = payload["data"]
    if not isinstance(rows, list):
        raise SyncError("金十品种目录格式无法核对。")
    return {row["code"]: row["name"] for row in rows if isinstance(row, dict)
            and isinstance(row.get("code"), str) and isinstance(row.get("name"), str)}


def local_news(source: Path, event: CpiRelease, minutes: int) -> list[NewsEvidence]:
    if not source.is_file():
        return []
    start = event.published_at
    end = start + timedelta(minutes=minutes)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT published_at, title, text, source_url FROM articles "
                "WHERE market_date BETWEEN ? AND ? "
                "AND instr(title || ' ' || text, '美国') > 0 "
                "AND instr(upper(title || ' ' || text), 'CPI') > 0 ORDER BY published_at",
                (start.date().isoformat(), end.date().isoformat()),
            ).fetchall()
    except sqlite3.Error:
        return []
    news = []
    for stamp, title, text, url in rows:
        try:
            posted = NewsEvidence(published_at=stamp, title=title, text=text, source_url=url)
        except ValidationError:
            continue
        if start <= posted.published_at < end:
            news.append(posted)
        if len(news) == 4:
            break
    return news


def live_review(task: ReviewTask, source: Path) -> dict:
    token = load_token()
    if not token:
        return review_failure("缺少金十授权。请在界面配置凭证，或使用本地 CPI 复盘快照。")
    now = datetime.now(MARKET_TZ)

    with httpx.Client(timeout=httpx.Timeout(15, connect=5)) as client:
        def prepare_live(task: ReviewTask) -> PreparedReview | str:
            jin = Jin10(token, client)
            try:
                jin.connect()
                rows = jin.tool_data("list_calendar", {})
                if not isinstance(rows, list):
                    raise SyncError("金十日历返回了无法核对的数据。")
                event = find_release(rows, task, now)
            except TOOL_ERRORS as exc:
                detail = str(exc) if isinstance(exc, SyncError) else "接口数据格式或连接异常。"
                return f"无法确认 CPI 公布事件。{detail}"
            if event is None:
                return ("金十当前日历未找到所问的已公布美国整体 CPI 同比记录。"
                        "较早事件可使用本地复盘快照。")

            start, end = window_labels(task, event)
            if start < now - timedelta(hours=24):
                gaps = dict.fromkeys(task.instruments, "目标窗口早于金十分钟行情的 24 小时回溯范围")
                return PreparedReview(event, gaps)
            if end + timedelta(minutes=1) > now:
                gaps = dict.fromkeys(task.instruments, "公布后的完整时间窗口尚未结束")
                return PreparedReview(event, gaps)
            try:
                catalog = quote_catalog(jin)
            except (SyncError, httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                gaps = dict.fromkeys(task.instruments, "无法从金十目录确认行情品种")
                return PreparedReview(event, gaps)

            gaps = {}
            for code in task.instruments:
                if code not in catalog:
                    gaps[code] = "金十当前品种目录未提供该代码"
                elif instrument_code(catalog[code]) != code:
                    gaps[code] = "金十品种目录的名称与所问口径无法确认"
            return PreparedReview(event, gaps, catalog=catalog)

        def read_quote(task: ReviewTask, prepared: PreparedReview, code: str) -> QuoteReply:
            _, end = window_labels(task, prepared.event)
            # Each branch owns its MCP session and request IDs. The HTTP pool is thread-safe.
            jin = Jin10(token, client)
            try:
                jin.connect()
                data = jin.tool_data("get_kline", {"code": code, "time": int(end.timestamp()),
                                                   "count": task.minutes + 1})
                if (not isinstance(data, dict) or data.get("code") != code
                        or word_key(str(data.get("name"))) != word_key(prepared.catalog[code])):
                    return QuoteReply(gap="返回的行情品种与请求不一致")
                return QuoteReply(series=QuoteSeries.model_validate({**data, "source": "金十分钟 K 线"}))
            except (Jin10ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError):
                return QuoteReply(gap="金十分钟行情响应中断或超时", retryable=True)
            except TOOL_ERRORS as exc:
                detail = (str(exc).rstrip("。") if isinstance(exc, SyncError)
                          else "金十分钟行情连接失败或返回格式有误")
                return QuoteReply(gap=detail)

        def read_news(task: ReviewTask, prepared: PreparedReview) -> list[NewsEvidence]:
            return local_news(source, prepared.event, task.minutes)

        return run_review(task, ReviewTools(prepare_live, read_quote, read_news, retry_missing_window=True))
