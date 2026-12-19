"""HTTP contract and privacy boundaries. Optional extra: pip install '.[web]'."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

if find_spec("fastapi"):
    from fastapi.testclient import TestClient
    from zhiyu_finance.web import create_app


@unittest.skipUnless(find_spec("fastapi"), "需要可选的 web 依赖")
class WebTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(create_app("demo"), base_url="http://localhost"))

    def ask(self, question):
        resp = self.client.post("/api/ask", json={"question": question})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["cache-control"], "no-store")
        return resp.json()

    def test_offline_assets(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("知域金融", page.text)
        self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
        for file in ["app.js", "ui.js", "answer.js", "mark.svg", "style.css"]:
            self.assertEqual(self.client.get("/assets/" + file).status_code, 200)
        self.assertEqual(self.client.get("/assets/%2E%2E/web.py").status_code, 404)

    def test_demo_is_disposable_and_independent_of_global_source(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        status = self.client.get("/api/status").json()
        self.assertTrue(status["synthetic"])
        self.assertEqual(status["articles"], 13)
        self.assertEqual(len(status["dates"]), 3)
        self.assertIn("/api/ask", self.client.get("/openapi.json").json()["paths"])
        with TestClient(create_app("demo"), base_url="http://localhost") as client:
            path = client.app.state.service.rag.source
            self.assertTrue(path.exists())
        self.assertFalse(path.exists())

    def test_structured_answers_and_sanitized_evidence(self):
        result = self.ask("美油和布油的收盘价与涨跌幅是多少？")
        self.assertEqual(result["status"], "verified")
        self.assertEqual(len(result["facts"]), 4)
        self.assertEqual(len(result["sources"]), 2)
        for f in result["facts"]:
            source = result["sources"][f["ref"] - 1]
            self.assertNotIn("source_url", source)
            self.assertEqual(f["source_id"], source["source_id"])
            self.assertIn(f["quote"], source["text"])

    def test_release_arithmetic_keeps_original_values_and_evidence(self):
        question = "美国11月CPI同比市场预期比前值差多少个基点？"
        result = self.ask(question)
        self.assertEqual((result["route"], result["status"]), ("release", "sourced"))
        self.assertEqual(result["comparisons"], [{
            "left_field": "市场预期", "left_value": "3.20%", "right_field": "前值",
            "right_value": "3.00%", "difference": "20", "unit": "基点", "ref": 1,
        }])
        self.assertEqual(result["sources"][0]["ref"], 1)
        self.assertIn("预期3.20%，前值3.00%", result["sources"][0]["text"])
        refused = self.ask(question + "请采用修正后前值。")
        self.assertEqual(refused["status"], "refused")
        self.assertEqual(refused["comparisons"], [])

    def test_cpi_has_only_observed_endpoints_and_marks_missing_market(self):
        result = self.ask("2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？")
        self.assertEqual(result["status"], "partial")
        gold, dxy, nq = result["review"]["movements"]
        self.assertEqual((gold["before"], gold["after"], gold["change_pct"]), ("4180.00", "4200.90", "+0.50"))
        self.assertEqual(dxy["change_pct"], "-0.30")
        self.assertTrue(nq["missing"])
        self.assertIsNone(nq["change_pct"])
        self.assertEqual(result["sources"][0]["ref"], 1)

    def test_categories(self):
        self.assertEqual(self.ask("布伦特原油最低价是多少？")["status"], "refused")
        self.assertEqual(self.ask("贵金属最近行情怎么样")["status"], "partial")
        self.assertEqual(self.ask("美国11月CPI同比实际值比预期差多少")["status"], "sourced")

    def test_validation_never_echoes_input_or_accepts_server_overrides(self):
        for body in [{"question": " "}, {"question": "x" * 513}, {"question": "private", "source": "/tmp/a"}]:
            resp = self.client.post("/api/ask", json=body)
            self.assertEqual(resp.status_code, 422)
            self.assertNotIn("private", resp.text)
        self.assertEqual(self.client.get("/api/status", headers={"Host": "attacker.invalid"}).status_code, 400)

    def test_stream_protocol_and_backend_error(self):
        body = {"question": "WTI收盘价"}
        resp = self.client.post("/api/ask/stream", json=body)
        self.assertIn("text/event-stream", resp.headers["content-type"])
        progress, result = resp.text.strip().split("\n\n")
        self.assertIn("event: progress", progress)
        self.assertTrue(result.startswith("event: result"))
        self.assertEqual(json.loads(result.split("data: ")[1])["status"], "verified")
        with patch.object(self.client.app.state.service, "ask", side_effect=OSError("/secret")):
            resp = self.client.post("/api/ask/stream", json=body)
            self.assertIn("event: error", resp.text)
            self.assertNotIn("/secret", resp.text)
            self.assertEqual(self.client.post("/api/ask", json=body).status_code, 503)

    def test_missing_database_is_unhealthy_without_path_disclosure(self):
        with TemporaryDirectory() as tmp:
            with TestClient(create_app("snapshot", Path(tmp) / "private.db"), base_url="http://localhost") as client:
                resp = client.get("/healthz")
                self.assertEqual(resp.status_code, 503)
                self.assertNotIn(tmp, resp.text)

@unittest.skipUnless(find_spec("fastapi"), "需要可选的 web 依赖")
class SyncRoutesTests(unittest.TestCase):
    headers = {"origin": "http://127.0.0.1:8000", "x-zhiyu-client": "workbench"}

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "news.sqlite3"
        self.enterContext(patch.dict(os.environ, ZHIYU_WEB_BIND="127.0.0.1", ZHIYU_WEB_SYNC="1",
                                     JIN10_MCP_TOKEN=""))
        self.enterContext(patch("zhiyu_finance.credentials.STATE_DIR", self.path.parent))
        self.enterContext(patch("zhiyu_finance.credentials.has_token", return_value=True))
        self.enterContext(patch("zhiyu_finance.web_sync.WINDOWS", True))

    def client(self, mode="snapshot", host="127.0.0.1"):
        return self.enterContext(TestClient(create_app(mode, self.path),
                                 base_url=self.headers["origin"], client=(host, 55555)))

    def test_download_needs_consent_and_failed_download_keeps_snapshot(self):
        from zhiyu_finance import config, web_setup
        root = self.path.parent
        with patch.multiple(config, ROOT=root, GEN_DIR=root / "models/qwen-05b",
                            EMBED_DIR=root / "models/multilingual-minilm"), patch.object(
                web_setup, "install_defaults", side_effect=web_setup.SetupError("下载失败")) as install:
            client = self.client()
            self.assertEqual(len(client.get("/api/status").json()["missing_models"]), 2)
            def change(**data):
                return client.post("/api/model", headers=self.headers, json=data)
            self.assertEqual(change(mode="local").status_code, 409)
            self.assertEqual(change(mode="local", confirm_download=True).status_code, 422)
            self.assertEqual(change(mode="snapshot", confirm_download="DOWNLOAD").status_code, 409)
            self.assertEqual(change(mode="local", confirm_download="DOWNLOAD", repo="other").status_code, 422)
            install.assert_not_called()
            self.assertEqual(change(mode="local", confirm_download="DOWNLOAD").status_code, 409)
            install.assert_called_once_with(config)
            self.assertEqual(client.get("/api/status").json()["mode"], "snapshot")

    def test_model_switch_is_local_only_and_failure_keeps_snapshot(self):
        client = self.client()
        self.assertTrue(client.get("/api/status").json()["local_option"])
        change = {"mode": "local"}
        self.assertEqual(client.post("/api/model", json=change).status_code, 403)
        self.assertEqual(client.post("/api/model", headers=self.headers,
                                     json=dict(change, path="private")).status_code, 422)
        with patch("zhiyu_finance.doctor.diagnose", return_value=[]), patch(
                "zhiyu_finance.web.Service.probe_model", side_effect=RuntimeError("secret")) as probe:
            failed = client.post("/api/model", headers=self.headers, json=change)
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn("secret", failed.text)
            self.assertEqual(client.get("/api/status").json()["mode"], "snapshot")
            probe.side_effect = None
            self.assertEqual(client.post("/api/model", headers=self.headers, json=change).status_code, 200)
            self.assertEqual(client.get("/api/status").json()["mode"], "local")
            self.assertEqual(client.post("/api/model", headers=self.headers,
                                         json={"mode": "snapshot"}).json()["mode"], "snapshot")

    def test_disabled_in_demo_read_only_and_network_deployments(self):
        demo = self.client("demo")
        with patch.dict(os.environ, ZHIYU_WEB_SYNC="0"):
            readonly = self.client()
        with patch.dict(os.environ, ZHIYU_WEB_BIND="0.0.0.0"):
            public = self.client()
        for client in [demo, readonly, public]:
            self.assertEqual(client.post("/api/model", headers=self.headers, json={"mode": "local"}).status_code, 403)
            self.assertEqual(client.get("/api/sync").json(), {"enabled": False})
            self.assertEqual(client.post("/api/sync", headers=self.headers, json={"days": 1}).status_code, 403)

    def test_reject_remote_and_cross_origin(self):
        client = self.client()
        with patch("zhiyu_finance.web.WebSync.sync") as sync:
            for headers in [{}, {"origin": self.headers["origin"]},
                            dict(self.headers, origin="https://evil.invalid"),
                            dict(self.headers, **{"sec-fetch-site": "cross-site"})]:
                self.assertEqual(client.post("/api/sync", headers=headers, json={"days": 1}).status_code, 403)
            remote = self.client(host="192.0.2.1")
            self.assertEqual(remote.post("/api/sync", headers=self.headers, json={"days": 1}).status_code, 403)
            sync.assert_not_called()

    def test_token_redaction_and_validated_settings(self):
        client = self.client()
        secret = "synthetic-token-1234567890"
        self.assertEqual(client.get("/api/status").json()["dates"], [])
        self.assertTrue(client.get("/api/sync", headers=self.headers).json()["enabled"])
        with patch("zhiyu_finance.credentials.save_token") as save, patch(
                "zhiyu_finance.jin10_ingest.verify_token") as verify:
            for suffix, body in [("/token", {"token": secret, "extra": 1}), ("", {"days": True}),
                                 ("/settings", {"auto": True, "interval": 3})]:
                bad = client.post("/api/sync"+suffix, headers=self.headers, json=body)
                self.assertEqual(bad.status_code, 422)
                self.assertNotIn(secret, bad.text)
            token = client.post("/api/sync/token", headers=self.headers, json={"token": secret})
            self.assertEqual(token.status_code, 200)
            self.assertNotIn(secret, token.text)
            self.assertEqual(token.headers["cache-control"], "no-store")
            verify.assert_called_once_with(secret, direct=True)
            save.assert_called_once_with(secret)
        settings = client.post("/api/sync/settings", headers=self.headers, json={"auto": False, "interval": 30})
        self.assertEqual(settings.json()["interval"], 30)
        called = Event()

        def fake_sync(path, *, days, direct):
            called.set()
            return {"articles": 5, "days_marked": 3}

        with patch("zhiyu_finance.jin10_ingest.sync", side_effect=fake_sync) as run:
            resp = client.post("/api/sync", headers=self.headers, json={"days": 3})
            self.assertEqual(resp.status_code, 202)
            self.assertTrue(resp.json()["running"])
            self.assertTrue(called.wait(3))
            run.assert_called_once_with(self.path.resolve(), days=3, direct=True)

    def test_local_import_and_read_only_coverage(self):
        client = self.client()
        route = "/api/sync/import"
        record = {"published_at": "2026-04-01T18:00:00Z", "text": "合成样例"}
        data = {"format": "jsonl", "content": json.dumps(record)}
        for denied in [self.client("demo"), self.client(host="192.0.2.1")]:
            self.assertEqual(denied.post(route, headers=self.headers, json=data).status_code, 403)
        with patch.dict(os.environ, ZHIYU_WEB_SYNC="0"):
            self.assertEqual(self.client().post(route, headers=self.headers, json=data).status_code, 403)
        self.assertEqual(client.post(route, headers=dict(self.headers, origin="https://evil.invalid"),
                                     json=data).status_code, 403)
        self.assertEqual(client.post(route, headers=self.headers, json=dict(data, path="x")).status_code, 422)
        self.assertFalse(self.path.exists())
        self.assertEqual(client.post(route, headers=self.headers, json=data).json()["articles"], 1)
        csv = {"format": "csv", "content": "published_at,text\n2026-04-02T02:00:00+08:00,合成样例"}
        self.assertEqual(client.post(route, headers=self.headers, json=csv).json()["duplicates"], 1)
        status = client.get("/api/status").json()
        self.assertEqual(status["dates"], ["2026-04-02"])
        day = status["coverage"]["days"]["2026-04-02"]
        self.assertEqual((day["status"], day["imported"], day["intervals"]), ("partial", 1, []))
        bad = client.post(route, headers=self.headers, json=dict(data, content="synthetic-private"))
        self.assertEqual(bad.status_code, 400)
        self.assertNotIn("synthetic-private", bad.text)
