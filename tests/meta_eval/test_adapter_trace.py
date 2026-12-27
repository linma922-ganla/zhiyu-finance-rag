"""Offline checks of opt-in events at the two inference boundaries."""
from contextlib import nullcontext
import json
import os
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import httpx

from zhiyu_finance import compatible, generator


class AdapterTraceTests(TestCase):
    def setUp(self):
        self.events = []
        self.enterContext(patch.dict(os.environ, JIN10_MCP_TOKEN="private-news",
                                     ZHIYU_CHAT_API_KEY="private-chat"))

    def observe(self, adapter):
        self.enterContext(patch.object(adapter, "active", return_value=True))
        self.enterContext(patch.object(adapter, "emit",
                                       lambda name, **data: self.events.append((name, data))))

    def local(self, tokens, text):
        self.enterContext(patch.dict(sys.modules, torch=SimpleNamespace(inference_mode=nullcontext)))
        model, tokenizer, output = Mock(), Mock(), MagicMock()
        model.generation_config.eos_token_id = [90, 99]
        model.config.max_position_embeddings = 128
        encoded = MagicMock()
        tokenizer.apply_chat_template.return_value = encoded
        encoded.input_ids.shape = [1, 7]
        encoded.to.return_value = encoded
        encoded.keys.return_value = []
        model.generate.return_value = output
        output.__getitem__.return_value = tokens
        tokenizer.decode.return_value = text
        self.enterContext(patch.multiple(generator, _model=model, _tokenizer=tokenizer, _device="cpu"))
        return model

    def test_local_trace_no_change_to_decoding(self):
        model = self.local([87, 99], " PASS。\n")
        with patch.object(generator, "emit") as emit:
            self.assertEqual(generator.generate_local("测试", max_new_tokens=2), "PASS。")
            emit.assert_not_called()
        self.observe(generator)
        self.assertEqual(generator.generate_local("测试", max_new_tokens=2), "PASS。")
        self.assertEqual(model.generate.call_args_list[0], model.generate.call_args_list[1])
        self.assertEqual([name for name, _ in self.events], ["model_input", "model_output"])
        request, result = (data for _, data in self.events)
        self.assertEqual(request["messages"], generator._tokenizer.apply_chat_template.call_args.args[0])
        self.assertEqual((result["input_tokens"], result["output_tokens"]), (7, 2))
        self.assertEqual((result["raw"], result["finish_reason"]), (" PASS。\n", "stop"))
        self.assertGreaterEqual(result["latency_ms"], 0)

    def test_local_truncation_and_errors_are_not_verdicts(self):
        self.observe(generator)
        model = self.local([7], " private-news ")
        self.assertEqual(generator.generate_local("private-chat", max_new_tokens=1), "private-news")
        self.assertEqual(self.events[-1][1]["finish_reason"], "length")
        with self.assertRaises(generator.PromptTooLong):
            generator.generate_local("test", max_new_tokens=125)
        self.assertEqual(self.events[-1][1]["failure_kind"], "context_limit")
        model.generate.side_effect = RuntimeError("private-engine")
        with self.assertRaisesRegex(RuntimeError, "private-engine"):
            generator.generate_local("test", max_new_tokens=1)
        self.assertEqual(self.events[-1][1]["failure_kind"], "generation_error")
        self.assertNotIn("private-", str(self.events))

    def api(self):
        self.observe(compatible)
        self.transport = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        return compatible.ChatEndpoint(httpx.URL("https://private-host.invalid/v1/chat/completions"),
                                       "private-model", True, "private-token")

    def test_api_only_records_response_allowlist_and_valid_usage(self):
        endpoint = self.api()
        content = " PASS private-token private-news\n"
        self.transport.return_value = httpx.Response(200, json={
            "choices": [{"message": {"content": content, "other": "private-extra"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": "private-injected"},
        })
        self.assertEqual(endpoint("private-token", max_new_tokens=12), content.strip())
        req = self.transport.call_args.args[0]
        self.assertEqual(json.loads(req.content)["messages"][1]["content"], "private-token")
        self.assertEqual(req.headers["authorization"], "Bearer private-token")
        self.assertNotIn("private-", str(self.events))
        data = self.events[-1][1]
        self.assertEqual(data["raw"], " PASS [REDACTED] [REDACTED]\n")
        self.assertEqual(data["input_tokens"], 11)
        self.assertIsNone(data["output_tokens"])

    def test_api_failure_never_records_provider_body_or_transport_error(self):
        endpoint = self.api()
        for reason, response in [
            ("http_error", httpx.Response(401, text="private-key")),
            ("timeout", httpx.ReadTimeout("private-timeout")),
            ("invalid_response", httpx.Response(200, json={"choices": []})),
            ("truncated", httpx.Response(200, json={"choices": [
                {"message": {"content": "private-partial"}, "finish_reason": "length"}]})),
        ]:
            with self.subTest(reason=reason):
                self.transport.side_effect = [response]
                with self.assertRaises(generator.LocalModelError):
                    endpoint("短问题", max_new_tokens=12)
                self.assertEqual(self.events[-1][0], "model_error")
                self.assertEqual(self.events[-1][1]["failure_kind"], reason)
        self.assertNotIn("private-", str(self.events))
