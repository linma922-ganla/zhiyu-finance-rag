"""Explicit opt-in adapter for an OpenAI-compatible chat completions server."""
from dataclasses import dataclass, field
import ipaddress
import os

import httpx

from .generator import LocalModelError, PromptTooLong, SYSTEM_PROMPT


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
        if len(prompt) > 16000:
            raise PromptTooLong("问题和证据过长，请缩小提问范围。")
        headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        body = {"model": self.name, "temperature": 0, "stream": False, "max_tokens": max_new_tokens,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": prompt}]}
        try:
            # No proxy inheritance, implicit retries or redirects carrying model credentials.
            timeout = httpx.Timeout(60, connect=5)
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                response = client.post(self.url, headers=headers, json=body)
                response.raise_for_status()
                choice = response.json()["choices"][0]
                content = choice["message"]["content"]
                if (choice.get("finish_reason") not in (None, "stop") or not isinstance(content, str)
                        or not content.strip() or len(content) > 8192):
                    raise ValueError
                return content.strip()
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
            # Provider errors may echo authorization headers, prompts or private text.
            raise LocalModelError("模型服务不可用或回答不完整，请检查服务端和模型配置。") from None
