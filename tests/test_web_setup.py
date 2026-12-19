"""Exercise the first-run path without live services or model weights."""
from importlib.util import find_spec
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from zhiyu_finance import web_setup as setup
from zhiyu_finance.snapshot import temporary_demo


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ZHIYU_WEB_SYNC="0", ZHIYU_ALLOW_REMOTE_MODEL="0",
                                     ZHIYU_CHAT_BASE_URL="https://old.invalid/v1",
                                     ZHIYU_CHAT_API_KEY="old-key"))
        self.enterContext(patch("builtins.print"))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = SimpleNamespace(ROOT=self.root)

    def test_missing_dependency(self):
        with patch.object(setup, "find_spec", return_value=None), self.assertRaisesRegex(
                setup.SetupError, "web,local-models"):
            setup.configure_local(self.config, False)

    @patch.object(setup, "require_modules")
    def test_default_download_requires_consent_and_reuses_files(self, modules):
        def fetch(repo_id, local_dir, token, allow_patterns):
            self.assertFalse(token)
            for file in ("model.safetensors", "config.json", "tokenizer.json"):
                (Path(local_dir) / file).touch()
        hub = SimpleNamespace(snapshot_download=Mock(side_effect=fetch))
        with patch.dict(sys.modules, huggingface_hub=hub), patch("builtins.input", side_effect=["", "DOWNLOAD"]):
            with self.assertRaisesRegex(setup.SetupError, "取消"):
                setup.configure_local(self.config, False)
            self.assertFalse((self.root / "models").exists())
            setup.configure_local(self.config, False)
            setup.configure_local(self.config, False)
        self.assertEqual([c.kwargs["repo_id"] for c in hub.snapshot_download.call_args_list],
                         [row[2] for row in setup.DEFAULTS])

    def test_incomplete_download_does_not_publish_directory(self):
        def fetch(**kwargs):
            (Path(kwargs["local_dir"]) / "model.safetensors").touch()
        with patch.dict(sys.modules, huggingface_hub=SimpleNamespace(snapshot_download=fetch)):
            with self.assertRaises(setup.SetupError):
                setup.download("test", self.root / "incomplete")
        self.assertFalse((self.root / "incomplete").exists())

    def test_api_cancel_and_changed_host(self):
        with patch("builtins.input", side_effect=["https://new.invalid/v1", "chat", "",
                                                 "http://localhost:8080/v1", "chat", "YES"]), patch.object(
                setup.getpass, "getpass", return_value="") as password:
            with self.assertRaises(setup.SetupError):
                setup.configure_api()
            self.assertEqual(os.environ["ZHIYU_ALLOW_REMOTE_MODEL"], "0")
            password.assert_not_called()
            setup.configure_api()
            password.assert_called_once()
            self.assertEqual(os.environ["ZHIYU_CHAT_API_KEY"], "")

    @unittest.skipUnless(find_spec("fastapi"), "web extra")
    def test_api_probe_ask_and_sanitized_failure(self):
        from fastapi.testclient import TestClient
        from zhiyu_finance.web import create_app
        def response(text):
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

        with patch("builtins.input", side_effect=["", "chat", "YES"]):
            setup.configure_api()
        with temporary_demo() as db, patch.object(httpx.HTTPTransport, "handle_request") as send:
            send.side_effect = [response("成功"), response("WTI原油收报 67.05 美元/桶。"),
                                response("PASS"), httpx.Response(401, text="old-key")]
            create_app("compatible", db)
            send.assert_not_called()
            with TestClient(create_app("compatible", db, probe=True), base_url="http://localhost") as client:
                self.assertEqual(send.call_count, 1)
                self.assertNotIn(b"WTI", send.call_args.args[0].content)
                status = client.get("/api/status")
                self.assertEqual(status.json()["model_state"], "checked")
                self.assertTrue(status.json()["remote_model"])
                self.assertNotIn("old-key", status.text)
                body = {"question": "WTI 原油的快讯里提到了什么行情？"}
                answer = client.post("/api/ask", json=body)
                self.assertEqual(answer.json()["route"], "evidence_answer", answer.text)
                failed = client.post("/api/ask", json=body)
                self.assertEqual(failed.status_code, 503)
                self.assertNotIn("old-key", failed.text)
                self.assertEqual(client.get("/api/status").json()["model_state"], "error")

    @unittest.skipUnless(find_spec("fastapi"), "web extra")
    def test_custom_local_probe(self):
        from zhiyu_finance.web import Service
        self.config.GEN_DIR = self.config.EMBED_DIR = self.root
        with patch.object(setup, "require_modules"), patch("builtins.input", side_effect=[str(self.root / "q"), ""]):
            setup.configure_local(self.config, True)
        self.assertEqual(self.config.GEN_DIR, self.root.resolve() / "q")
        self.assertEqual(self.config.EMBED_DIR, self.root.resolve())
        with patch("zhiyu_finance.web.FinanceRag") as rag, patch(
                "zhiyu_finance.generator.generate_local", return_value="成功") as generate:
            service = Service("local", self.root / "empty.db")
            service.probe_model()
            rag.return_value.encoder.encode.assert_called_once()
            generate.assert_called_once()
            self.assertEqual(service.model_state, "checked")
