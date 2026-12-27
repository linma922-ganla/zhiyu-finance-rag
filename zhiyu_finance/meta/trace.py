"""Explicit, context-local observation. No filesystem access on the answer path."""
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timezone
import os
import re
from time import perf_counter
from uuid import uuid4

_current = ContextVar("zhiyu_capture", default=None)


@contextmanager
def recording():
    """Scope exactly one observation. Nested or concurrent requests stay separate."""
    trace = dict(trace_id=uuid4().hex, started_at=datetime.now(timezone.utc).isoformat(),
                 events=[], incomplete=False)
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def judge_status(text):
    """Only the two explicit verdicts are semantic decisions."""
    value = text.strip().upper().rstrip(".。")
    return value if value in ("PASS", "FAIL") else "invalid"


def active():
    return _current.get() is not None


def emit(event: str, **fields):
    trace = _current.get()
    if trace is None:
        return
    try:
        if event in ("retrieval", "delivery"):
            fields["sources"] = [
                dict(ref=row["ref"] if "ref" in row.keys() else i, **{k: row[k] for k in (
                    "source_id", "id", "part", "feed", "title", "text", "published_at",
                    "section", "event_group", "event_number") if k in row.keys()})
                for i, row in enumerate(fields["sources"], 1)
            ]
        trace["events"].append(dict(seq=len(trace["events"]), event=event, **fields))
    except Exception:
        trace["incomplete"] = True


def _scrub(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            if isinstance(secret, str) and secret:
                value = value.replace(secret, "[REDACTED]")
        return re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", value)
    if isinstance(value, dict):
        return {k: _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, secrets) for v in value]
    return value


def capture_answer(rag, question, sink, *, case_id, **kwargs):
    """Opt-in wrapper for a single call. A failing observer cannot replace the answer."""
    with recording() as trace:
        start = perf_counter()
        emit("request", question=question)
        try:
            result = rag.answer(question, **kwargs)
        except Exception:
            emit("exception")
            raise
        else:
            emit("delivery", route=result.get("route"), answer=result.get("answer"),
                 sources=result.get("sources", []))
            return result
        finally:
            try:
                trace.update(case_id=case_id, elapsed_ms=(perf_counter() - start) * 1000)
                secrets = (getattr(getattr(rag, "completion", None), "token", None),
                           os.getenv("ZHIYU_CHAT_API_KEY"), os.getenv("JIN10_MCP_TOKEN"))
                sink(_scrub(trace, secrets))
            except Exception:
                # Offline collectors reconcile IDs against the run plan to expose gaps.
                trace["incomplete"] = True
