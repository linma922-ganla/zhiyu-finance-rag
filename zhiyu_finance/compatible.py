"""Explicit opt-in adapter for an OpenAI-compatible chat completions server."""
from dataclasses import dataclass, field
import ipaddress
import os
from time import perf_counter

import httpx

from .generator import LocalModelError, PromptTooLong, SYSTEM_PROMPT, _trace_text
from .meta.trace import active, emit


def _usage_count(usage, field):
    value = usage.get(field) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class ChatEndpoint:
    url: httpx.URL
    name: str
    remote: bool
    token: str = field(repr=False)

    @staticmethod
    def validate_address(base, name):
        try:
            url = httpx.URL(base.strip().rstrip("/"))
        except httpx.InvalidURL:
            raise LocalModelError("模型服务地址格式无效。") from None
        if (not name or not url.host or url.scheme not in ("https", "http")
                or url.userinfo or url.query or url.fragment):
            raise LocalModelError("请设置 ZHIYU_CHAT_MODEL 和不含凭据、参数的 ZHIYU_CHAT_BASE_URL。")
        try:
            local = ipaddress.ip_address(url.host).is_loopback
        except ValueError:
            local = url.host == "localhost"
        if not local and url.scheme != "https":
            raise LocalModelError("外部模型必须使用 HTTPS。")
        return url, not local

    @classmethod
    def configured(cls):
        name = os.getenv("ZHIYU_CHAT_MODEL", "").strip()
        url, remote = cls.validate_address(os.getenv("ZHIYU_CHAT_BASE_URL", ""), name)
        if remote and os.getenv("ZHIYU_ALLOW_REMOTE_MODEL") != "1":
            raise LocalModelError("外部模型会接收问题及新闻证据，需要 HTTPS 和明确设置 ZHIYU_ALLOW_REMOTE_MODEL=1。")
        return cls(url.copy_with(path=url.path.rstrip("/") + "/chat/completions"),
                   name, remote, os.getenv("ZHIYU_CHAT_API_KEY", "").strip())

    def __call__(self, prompt: str, *, max_new_tokens: int) -> str:
        tracing = active()
        if len(prompt) > 16000:
            if tracing:
                emit("model_error", backend="compatible", failure_kind="context_limit", latency_ms=0.0)
            raise PromptTooLong("问题和证据过长，请缩小提问范围。")
        headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        body = {"model": self.name, "temperature": 0, "stream": False, "max_tokens": max_new_tokens,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": prompt}]}
        if tracing:
            failure = "invalid_response"
            emit("model_input", backend="compatible", model="compatible", max_new_tokens=max_new_tokens,
                 messages=[{"role": m["role"], "content": _trace_text(m["content"], self.token)}
                           for m in body["messages"]])
            start = perf_counter()
        try:
            # No proxy inheritance, implicit retries or redirects carrying model credentials.
            timeout = httpx.Timeout(60, connect=5)
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                response = client.post(self.url, headers=headers, json=body)
                response.raise_for_status()
                payload = response.json()
                choice = payload["choices"][0]
                content = choice["message"]["content"]
                finish = choice.get("finish_reason")
                if (finish not in (None, "stop") or not isinstance(content, str)
                        or not content.strip() or len(content) > 8192):
                    if tracing:
                        failure = "truncated" if finish == "length" else "invalid_response"
                    raise ValueError
                if tracing:
                    usage = payload.get("usage")
                    emit("model_output", backend="compatible", model="compatible",
                         raw=_trace_text(content, self.token), finish_reason=finish or "unknown",
                         input_tokens=_usage_count(usage, "prompt_tokens"),
                         output_tokens=_usage_count(usage, "completion_tokens"),
                         latency_ms=(perf_counter() - start) * 1000)
                return content.strip()
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as exc:
            # Provider errors may echo authorization headers, prompts or private text.
            if tracing:
                if isinstance(exc, httpx.TimeoutException):
                    failure = "timeout"
                elif isinstance(exc, httpx.HTTPError):
                    failure = "http_error"
                emit("model_error", backend="compatible", failure_kind=failure,
                     latency_ms=(perf_counter() - start) * 1000)
            raise LocalModelError("模型服务不可用或回答不完整，请检查服务端和模型配置。") from None
