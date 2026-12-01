"""A bounded U.S. CPI event review with explicit price and evidence gaps."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import re
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator

from .config import MARKET_TZ, ROOT
from .finance_query import entities, word_key


PositivePrice = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Percentage = Annotated[Decimal, Field(allow_inf_nan=False)]
INSTRUMENTS = {
    "XAUUSD": ("现货黄金", "美元/盎司", ("现货黄金", "现货金")),
    "XAGUSD": ("现货白银", "美元/盎司", ("现货白银", "现货银")),
    "NQ": ("纳指期货", "点", ("纳指期货", "纳指100期货", "纳斯达克100指数期货", "纳斯达克100期货")),
    "DXY": ("美元指数", "点", ("美元指数", "美指")),
}
CPI_RE = re.compile(r"(?<![a-z])CPI(?![a-z])", re.I)
WINDOW_START = r"(?:公布|发布|CPI)\s*后"
WINDOW_RE = re.compile(rf"{WINDOW_START}\s*(?:(\d{{1,3}})\s*分钟|半小时|[一1]\s*小时)", re.I)
DATE_RE = re.compile(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)|"
                     r"(?<!\d)(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})[日号]")
PERIOD_RE = re.compile(r"(?<!\d)(20\d{2})年\s*(\d{1,2})月")


class ReviewTask(BaseModel):
    period: date | None = None
    release_day: date | None = None
    minutes: Annotated[int, Field(strict=True, ge=1, le=60)]
    instruments: Annotated[list[str], Field(min_length=1, max_length=4)]

    @field_validator("instruments")
    @classmethod
    def validate_instruments(cls, codes: list[str]) -> list[str]:
        if any(code not in INSTRUMENTS for code in codes):
            raise ValueError("未知品种代码")
        return codes


class CpiRelease(BaseModel):
    indicator: Literal["us_headline_cpi_yoy"]
    period: date
    published_at: AwareDatetime
    actual: Percentage
    consensus: Percentage | None = None
    previous: Percentage | None = None
    source: Annotated[str, Field(min_length=1)]

    @field_validator("period")
    @classmethod
    def validate_period(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("所属月份用当月第一天表示")
        return value

    @field_validator("published_at")
    @classmethod
    def validate_release_minute(cls, value: datetime) -> datetime:
        if value.second or value.microsecond:
            raise ValueError("公布时间必须对齐到分钟")
        return value.astimezone(MARKET_TZ)


class MinuteBar(BaseModel):
    time: AwareDatetime
    close: PositivePrice

    @field_validator("time", mode="before")
    @classmethod
    def parse_timestamp(cls, value):
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            value = int(value)
        if isinstance(value, (bool, float)):
            raise ValueError("K 线时间须为 Unix 秒或带时区时间")
        if isinstance(value, int) and not 946684800 <= value < 4102444800:
            raise ValueError("K 线整数时间须以 Unix 秒表示")
        return value

    @field_validator("time")
    @classmethod
    def validate_minute(cls, value: datetime) -> datetime:
        if value.second or value.microsecond:
            raise ValueError("K 线时间必须对齐到分钟")
        return value


class QuoteSeries(BaseModel):
    code: str
    source: Annotated[str, Field(min_length=1)]
    klines: list[MinuteBar]


class NewsEvidence(BaseModel):
    published_at: AwareDatetime
    text: Annotated[str, Field(min_length=1)]
    title: str = ""
    source_url: str = ""


class ReviewSnapshot(BaseModel):
    event: CpiRelease
    synthetic: bool = False
    quotes: list[QuoteSeries] = Field(default_factory=list)
    news: list[NewsEvidence] = Field(default_factory=list)

    @field_validator("quotes")
    @classmethod
    def validate_series(cls, series: list[QuoteSeries]) -> list[QuoteSeries]:
        if len({item.code for item in series}) != len(series):
            raise ValueError("快照中每个品种只接受一组行情")
        return series


def instrument_code(name: str) -> str | None:
    key = word_key(name)
    for code, (_, _, aliases) in INSTRUMENTS.items():
        if key in {word_key(code), *(word_key(alias) for alias in aliases)}:
            return code
    entity = entities()[0].get(key)
    if entity:
        return next((code for code, (label, _, _) in INSTRUMENTS.items()
                     if word_key(entity.name) == word_key(label)), None)
    return None


def parse_task(question: str) -> ReviewTask:
    if "美国" not in question or re.search(r"核心\s*CPI|CPI\s*核心|月率|环比", question, re.I):
        raise ValueError("请指定美国整体 CPI 同比。当前复盘支持这一数据口径。")
    try:
        dates = {date(*map(int, match.group(1, 2, 3) if match[1] else match.group(4, 5, 6)))
                 for match in DATE_RE.finditer(question)}
        periods = {date(int(year), int(month), 1)
                   for year, month in PERIOD_RE.findall(DATE_RE.sub("", question))}
    except ValueError:
        raise ValueError("请输入有效的 CPI 所属年月或公布日期。") from None
    if not dates and not periods:
        raise ValueError("请提供 CPI 所属年月（如 2026年11月）或公布日期（如 2026-11-29）。")
    if len(dates) > 1 or len(periods) > 1:
        raise ValueError("一次复盘只接受一个 CPI 事件，请明确所属月份或公布日期。")
    window = WINDOW_RE.search(question)
    if not window:
        raise ValueError("请指定公布后的时间窗口，例如「公布后30分钟」。")
    tail = question[window.end():].lstrip(" ,，:：")
    asset_text = re.split(r"怎么走|涨跌|涨了|跌了|走势|表现|行情|[?？。；;]", tail, maxsplit=1)[0]
    if not asset_text.strip():
        raise ValueError("请在时间窗口后列出待查品种，例如「现货黄金和纳指期货」。")
    assets = [part.strip() for part in re.split(r"[、,，+&]|以及|和|与|及", asset_text)
              if part.strip()]
    codes = [instrument_code(asset) for asset in assets]
    missing = [asset for asset, code in zip(assets, codes) if code is None]
    if missing:
        raise ValueError(f"请确认这些品种的行情口径：{'、'.join(missing)}。"
                         "当前支持现货黄金、现货白银、纳指期货和美元指数。")
    minutes = int(window[1]) if window[1] else (30 if window[0].endswith("半小时") else 60)
    if not 1 <= minutes <= 60:
        raise ValueError("复盘窗口须为 1 至 60 分钟。")
    return ReviewTask(period=next(iter(periods), None), release_day=next(iter(dates), None),
                      minutes=minutes, instruments=list(dict.fromkeys(codes)))


def matching_event(task: ReviewTask, event: CpiRelease) -> bool:
    return (task.period in (None, event.period)
            and task.release_day in (None, event.published_at.date()))


def window_labels(task: ReviewTask, event: CpiRelease) -> tuple[datetime, datetime]:
    first = event.published_at - timedelta(minutes=1)
    return first, first + timedelta(minutes=task.minutes)


MISSING_WINDOW = "两端所需分钟 K 线不齐"


def window_prices(task: ReviewTask, event: CpiRelease, quote: QuoteSeries) -> tuple[Decimal, Decimal] | str:
    start, end = window_labels(task, event)
    bars = {bar.time: bar.close for bar in quote.klines}
    if any(bar.time in (start, end) and bar.close != bars[bar.time] for bar in quote.klines):
        return "同一时间戳出现冲突价格"
    if start not in bars or end not in bars:
        return MISSING_WINDOW
    return bars[start], bars[end]


def summarize(task: ReviewTask, snapshot: ReviewSnapshot, *, demo: bool = False,
              gaps: dict[str, str] | None = None) -> dict:
    event = snapshot.event
    start, end = window_labels(task, event)
    lines = ["CPI 事件复盘（合成演示数据）" if demo or snapshot.synthetic else "CPI 事件复盘",
             f"美国 {event.period:%Y年%m月}整体 CPI 同比，公布时点 "
             f"{event.published_at:%Y-%m-%d %H:%M}（UTC+8，{event.source}）。",
             f"实际值 {event.actual:f}%。"]
    if event.consensus is not None:
        diff = event.actual - event.consensus
        lines[-1] = f"实际值 {event.actual:f}%，预期 {event.consensus:f}%，差值 {diff:+f} 个百分点。"
    if event.previous is not None:
        lines[-1] += f"前值 {event.previous:f}%。"
    lines.append(f"公布后 {task.minutes} 分钟，比较两端边界前一分钟标签的 K 线收盘价。")
    series = {item.code: item for item in snapshot.quotes}
    for code in task.instruments:
        label, unit, _ = INSTRUMENTS[code]
        quote = series.get(code)
        if quote is None:
            prices = (gaps or {}).get(code, "数据源缺少该品种行情")
        else:
            prices = window_prices(task, event, quote)
        if isinstance(prices, str):
            lines.append(f"• {label}（{code}）证据不足。{prices}。")
            continue
        before, after = prices
        change = (after - before) / before * 100
        lines.append(f"• {label}（{code}）{change:+.2f}%，{start:%H:%M} 的 {before:f} "
                     f"→ {end:%H:%M} 的 {after:f} {unit}（{quote.source}）。")
    window_end = event.published_at + timedelta(minutes=task.minutes)
    news = [item for item in snapshot.news if event.published_at <= item.published_at < window_end]
    if news:
        lines.append("事件窗口内的快讯原文")
        lines.extend(f"• {item.published_at.astimezone(MARKET_TZ):%H:%M} {item.text}"
                     for item in news[:4])
    else:
        lines.append("快讯证据不足。复盘窗口内暂无可用的相关快讯。")
    return {"answer": "\n".join(lines), "sources": [item.model_dump(mode="json") for item in news[:4]],
            "route": "cpi_review"}


def review_failure(message: str) -> dict:
    return {"answer": message, "sources": [], "route": "refusal"}


def answer_cpi_review(question: str, source: Path, *, demo: bool = False) -> dict | None:
    question = normalize("NFKC", question).strip()
    if not CPI_RE.search(question) or not ("复盘" in question or WINDOW_RE.search(question)):
        return None
    try:
        task = parse_task(question)
    except ValidationError:
        return review_failure("复盘任务参数不完整，请提供一个美国 CPI 事件、时间窗口和品种。")
    except ValueError as exc:
        return review_failure(str(exc))

    configured = os.getenv("ZHIYU_CPI_SNAPSHOT", "").strip()
    if demo or configured:
        path = ROOT / "demo" / "fixtures" / "cpi_review.json" if demo else Path(configured)
        try:
            snapshot = ReviewSnapshot.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            return review_failure("无法读取 CPI 复盘快照，请检查路径、字段、价格和带时区的时间。")
        from .cpi_workflow import snapshot_review

        return snapshot_review(task, snapshot, demo=demo)
    if os.getenv("ZHIYU_CPI_LIVE", "").strip() != "1":
        return review_failure("正式复盘需要一份 CPI 快照。可设置 ZHIYU_CPI_SNAPSHOT，"
                              "或启用 ZHIYU_CPI_LIVE=1 查询已授权的金十日历和行情。")
    from .jin10_market import live_review

    return live_review(task, source)
