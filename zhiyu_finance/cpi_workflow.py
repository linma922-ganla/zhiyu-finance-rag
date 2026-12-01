"""Run CPI review steps with bounded, per-instrument retries."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from operator import add
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from .cpi_review import (CpiRelease, MISSING_WINDOW, NewsEvidence, QuoteSeries, ReviewSnapshot,
                         ReviewTask, matching_event, review_failure, summarize,
                         window_prices)


@dataclass(frozen=True)
class PreparedReview:
    event: CpiRelease
    gaps: dict[str, str] = field(default_factory=dict)
    catalog: dict[str, str] = field(default_factory=dict)
    synthetic: bool = False


@dataclass(frozen=True)
class QuoteReply:
    series: QuoteSeries | None = None
    gap: str | None = None
    retryable: bool = False


@dataclass(frozen=True)
class ReviewTools:
    prepare: Callable[[ReviewTask], PreparedReview | str]
    read_quote: Callable[[ReviewTask, PreparedReview, str], QuoteReply]
    read_news: Callable[[ReviewTask, PreparedReview], list[NewsEvidence]]
    retry_missing_window: bool = False


class ReviewState(TypedDict, total=False):
    task: ReviewTask
    prepared: PreparedReview
    failure: str
    news: list[NewsEvidence]
    replies: Annotated[list[tuple[str, QuoteReply]], add]
    retry_codes: list[str]
    result: dict


class QuoteState(TypedDict):
    task: ReviewTask
    prepared: PreparedReview
    code: str


def prepare(state: ReviewState, runtime: Runtime[ReviewTools]) -> dict:
    prepared = runtime.context.prepare(state["task"])
    return {"failure": prepared} if isinstance(prepared, str) else {"prepared": prepared}


def dispatch(state: ReviewState):
    if "failure" in state:
        return "finish"
    common = {"task": state["task"], "prepared": state["prepared"]}
    return [Send("fetch_news", common),
            *(Send("fetch_quote", {**common, "code": code}) for code in state["task"].instruments)]


def fetch_news(state: ReviewState, runtime: Runtime[ReviewTools]) -> dict:
    return {"news": runtime.context.read_news(state["task"], state["prepared"])}


def fetch_quote(state: QuoteState, runtime: Runtime[ReviewTools]) -> dict:
    task, prepared, code = state["task"], state["prepared"], state["code"]
    if code in prepared.gaps:
        return {"replies": [(code, QuoteReply(gap=prepared.gaps[code]))]}
    reply = runtime.context.read_quote(task, prepared, code)
    if reply.series is not None:
        if reply.series.code != code:
            reply = QuoteReply(gap="返回的行情品种与请求不一致")
        else:
            prices = window_prices(task, prepared.event, reply.series)
            if isinstance(prices, str):
                reply = QuoteReply(gap=prices, retryable=(
                    prices == MISSING_WINDOW and runtime.context.retry_missing_window))
    return {"replies": [(code, reply)]}


def inspect(state: ReviewState) -> dict:
    return {"retry_codes": [code for code, reply in state["replies"] if reply.retryable]}


def dispatch_retries(state: ReviewState):
    branches = [Send("retry_quote", {"task": state["task"], "prepared": state["prepared"], "code": code})
                for code in state["retry_codes"]]
    return branches or "finish"


def finish(state: ReviewState) -> dict:
    if "failure" in state:
        return {"result": review_failure(state["failure"])}
    # All initial replies are merged before the retry phase. A retried result takes precedence.
    replies = dict(state["replies"])
    prepared = state["prepared"]
    snapshot = ReviewSnapshot(event=prepared.event, synthetic=prepared.synthetic, news=state["news"],
                              quotes=[reply.series for reply in replies.values() if reply.series is not None])
    gaps = {code: reply.gap for code, reply in replies.items() if reply.gap is not None}
    return {"result": summarize(state["task"], snapshot, gaps=gaps)}


def build_workflow():
    graph = StateGraph(ReviewState, context_schema=ReviewTools)
    graph.add_node("prepare", prepare)
    graph.add_node("fetch_news", fetch_news)
    graph.add_node("fetch_quote", fetch_quote)
    graph.add_node("inspect", inspect)
    graph.add_node("retry_quote", fetch_quote)
    graph.add_node("finish", finish)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", dispatch, ["fetch_quote", "fetch_news", "finish"])
    graph.add_edge(["fetch_quote", "fetch_news"], "inspect")
    graph.add_conditional_edges("inspect", dispatch_retries, ["retry_quote", "finish"])
    graph.add_edge("retry_quote", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


_WORKFLOW = build_workflow()


def run_review(task: ReviewTask, tools: ReviewTools) -> dict:
    return _WORKFLOW.invoke({"task": task}, context=tools)["result"]


def snapshot_review(task: ReviewTask, snapshot: ReviewSnapshot, *, demo: bool = False) -> dict:
    quotes = {series.code: series for series in snapshot.quotes}

    def prepare_snapshot(task: ReviewTask) -> PreparedReview | str:
        if not matching_event(task, snapshot.event):
            return ("当前复盘快照没有所问的美国 CPI 事件。"
                    f"快照所属月份为 {snapshot.event.period:%Y年%m月}。")
        return PreparedReview(snapshot.event, synthetic=demo or snapshot.synthetic)

    tools = ReviewTools(prepare=prepare_snapshot,
                        read_quote=lambda task, prepared, code: QuoteReply(series=quotes.get(code)),
                        read_news=lambda task, prepared: snapshot.news)
    return run_review(task, tools)
