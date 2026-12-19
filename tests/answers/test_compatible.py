"""No network access. Exercise the client through its HTTP transport boundary."""
import json
import os
import unittest
from unittest.mock import patch

import httpx

from zhiyu_finance.compatible import ChatEndpoint
from zhiyu_finance.generator import LocalModelError, PromptTooLong
from zhiyu_finance.snapshot import SnapshotRag, temporary_demo


class EndpointTests(unittest.TestCase):
    def setUp(self):
        settings = {"ZHIYU_CHAT_BASE_URL": "http://127.0.0.1:11434/v1/",
                    "ZHIYU_CHAT_API_KEY": "private-test-key", "ZHIYU_CHAT_MODEL": "local-small"}
        # On Windows the HTTP transport imports libraries that require PATH.
        self.enterContext(patch.dict(os.environ, {**settings, "ZHIYU_ALLOW_REMOTE_MODEL": "0"}))
        self.endpoint = ChatEndpoint.configured()
        self.transport = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))

    def test_require_explicit_opt_in_and_tls_outside_loopback(self):
        os.environ["ZHIYU_CHAT_BASE_URL"] = "https://private.example.invalid/v1"
        with self.assertRaises(LocalModelError):
            ChatEndpoint.configured()
        os.environ["ZHIYU_ALLOW_REMOTE_MODEL"] = "1"
        self.assertTrue(ChatEndpoint.configured().remote)
        for address in ("", "http://public.example.invalid/v1", "https://user:key@example.invalid/v1",
                        "http://127.0.0.1:11434/v1?secret=1", "file:///bad"):
            with self.subTest(address=address), self.assertRaises(LocalModelError):
                os.environ["ZHIYU_CHAT_BASE_URL"] = address
                ChatEndpoint.configured()
        self.transport.assert_not_called()

    def test_unavailable_malformed_and_redirects_do_not_leak_content(self):
        for response in [
            httpx.Response(301, headers={"Location": "https://other.invalid/"}),
            httpx.Response(401, text="private-test-key"),
            httpx.Response(200, json={"choices": []}),
            httpx.Response(200, json={"choices": [{"message": {"content": "text"}, "finish_reason": "length"}]}),
        ]:
            self.transport.reset_mock()
            self.transport.return_value = response
            with self.assertRaises(LocalModelError) as exc:
                self.endpoint("sensitive", max_new_tokens=20)
            self.assertNotIn("private-test-key", repr(self.endpoint))
            self.assertNotIn("private-test-key", str(exc.exception))
            self.assertNotIn("sensitive", str(exc.exception))
            self.transport.assert_called_once()

    def test_context_limit_applies_before_any_http_calls(self):
        with self.assertRaises(PromptTooLong):
            self.endpoint("文" * 16001, max_new_tokens=20)
        self.transport.assert_not_called()

    def test_structured_questions_and_default_demo_stay_offline(self):
        with temporary_demo() as source:
            result = SnapshotRag(source, demo=True, completion=self.endpoint).answer("美油收盘价")
            self.assertEqual(result["route"], "verified_facts")
            self.assertEqual(SnapshotRag(source, demo=True).answer("明天沪指会涨吗")["route"], "refusal")
        self.transport.assert_not_called()

    def test_generation_and_review_share_endpoint_and_local_guards(self):
        def response(content):
            return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

        self.transport.side_effect = [response("WTI原油收报 67.05 美元/桶。"), response("PASS"),
                                      response("WTI原油收报 9999 美元/桶。")]
        with temporary_demo() as source:
            rag = SnapshotRag(source, demo=True, completion=self.endpoint)
            q = "WTI 原油的快讯里提到了什么行情？"
            first = rag.answer(q)
            self.assertEqual(first["route"], "evidence_answer", first)
            self.assertEqual(first["sources"][0]["source_id"], "demo:flash:012")
            self.assertEqual(rag.answer(q)["route"], "refusal")
        self.assertEqual(self.transport.call_count, 3)
        for call, limit in zip(self.transport.call_args_list, (280, 12, 280)):
            req = call.args[0]
            self.assertEqual(str(req.url), "http://127.0.0.1:11434/v1/chat/completions")
            self.assertEqual(req.headers["Authorization"], "Bearer private-test-key")
            body = json.loads(req.content)
            self.assertEqual(body["max_tokens"], limit)
            self.assertEqual(body["temperature"], 0)
            self.assertIn("67.05", body["messages"][1]["content"])
