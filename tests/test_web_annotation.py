"""Independent annotation sessions, privacy and offline operator commands."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if find_spec("fastapi"):
    from fastapi.testclient import TestClient
    from zhiyu_finance import web_annotation as web
    from zhiyu_finance.web import create_app


@unittest.skipUnless(find_spec("fastapi"), "需要可选的 web 依赖")
class AnnotationWebTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "votes.sqlite"
        self.tasks = web.exercises()[:2]
        self.app = web.standalone(self.db, self.tasks, host="labels.example")
        self.store = web.Store(self.db, self.tasks)
        self.answers = {"A01": dict(verdict="FAIL", reason="计划与实际不同"),
                        "A02": dict(verdict="PASS", reason="单位换算正确")}

    def client(self, app=None, origin="http://localhost", address="127.0.0.1"):
        # Older Starlette TestClient versions do not take a client address.
        async def local(scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=(address, 1234))
            await (app or self.app)(scope, receive, send)

        return self.enterContext(TestClient(local, base_url=origin, headers={
            "origin": origin, "x-zhiyu-client": "annotation",
        }))

    def post(self, client, action, expected_status=200, **body):
        result = client.post(web.API + "/" + action, json=body)
        self.assertEqual(result.status_code, expected_status)
        return result.json()

    def start(self, client, token):
        result = client.post(web.API + "/start", json={"code": token})
        self.assertEqual(result.status_code, 200)
        self.assertNotIn(token, result.text)
        self.assertIn("HttpOnly", result.headers["set-cookie"])
        self.assertIn("samesite=strict", result.headers["set-cookie"].lower())
        self.assertEqual(result.json()["cases"], [t.model_dump() for t in self.tasks])
        return result.json()["session"]

    def test_independent_progress_lock_and_reopen(self):
        a, b = self.client(), self.client()
        first, second = self.store.issue(), self.store.issue()
        one, two = self.start(a, first), self.start(b, second)
        self.assertNotEqual(one, two)
        draft = {"A01": {"verdict": "FAIL", "reason": ""}}
        saved = self.post(a, "save", session=one, revision=0, answers=draft)["state"]
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.post(b, "load")["state"]["answers"], {})
        self.post(a, "save", 409, session=one, revision=0, answers={})
        self.post(a, "submit", 422, session=one, revision=1, answers=draft)
        self.post(a, "leave")
        self.assertIsNone(self.post(a, "load")["state"])
        self.start(a, first)
        self.assertEqual(self.post(a, "load")["state"], saved)
        payload = dict(session=one, revision=1, answers=self.answers)
        final = self.post(a, "submit", **payload)["state"]
        self.assertTrue(final["receipt"])
        self.assertEqual(self.post(a, "submit", **payload)["state"], final)
        self.post(a, "save", 409, session=one, revision=2, answers={})
        self.assertIsNone(self.post(b, "load")["state"]["receipt"])
        self.start(a, second)
        self.post(a, "save", 409, session=one, revision=0, answers=self.answers)
        self.assertEqual(self.post(a, "load")["state"]["answers"], {})

    def test_private_service_hides_data_and_admin_routes(self):
        client = self.client()
        response = client.post(web.API + "/load", json={})
        self.assertEqual(response.json(), {"private": True, "state": None})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        for action in ("save", "submit"):
            self.post(client, action, 401)
        for path in ("/", "/docs", "/openapi.json", "/api/status", "/api/sync", "/assets/app.js",
                     "/assets/evaluation.json"):
            self.assertEqual(client.get(path).status_code, 404, path)
        self.assertIn(client.get(web.API + "/export").status_code, (404, 405))
        for action in ("issue", "export", "submissions"):
            self.post(client, action, 404)
        for path in ("/api/sync/token", "/api/ask", "/api/model"):
            self.assertEqual(client.post(path, json={}).status_code, 404)

    def test_reject_cross_site_or_invalid_credentials_without_reflecting_input(self):
        client = self.client()
        secret = "sensitive-test-data" + "x" * 24
        response = client.post(web.API + "/start", json={"code": secret})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(secret, response.text)
        token = self.store.issue()
        for headers in ({"origin": "https://elsewhere.example"}, {"sec-fetch-site": "cross-site"},
                        {"x-zhiyu-client": "other"}):
            result = client.post(web.API + "/start", json={"code": token}, headers=headers)
            self.assertEqual(result.status_code, 403)
            self.assertNotIn(token, result.text)
        self.assertEqual(self.client(origin="https://other.example").get("/annotate").status_code, 400)
        secure = self.client(origin="https://labels.example")
        result = secure.post(web.API + "/start", json={"code": token})
        self.assertEqual(result.status_code, 200)
        self.assertIn("Secure", result.headers["set-cookie"])
        self.assertEqual(self.post(secure, "load")["state"]["answers"], {})

    def test_invalid_body_never_echoed(self):
        client = self.client()
        session = self.start(client, self.store.issue())
        secret = "personal-content-not-for-logs"
        for body, status in [(secret, 422), ('{"answers":{}, "answers":{}}', 422),
                             (secret * 20000, 413), ("[]", 422)]:
            result = client.post(web.API + "/save", content=body,
                                 headers={"Content-Type": "application/json"})
            self.assertEqual(result.status_code, status)
            self.assertNotIn(secret, result.text)
        self.assertEqual(client.post(web.API + "/save", content=secret).status_code, 415)
        error = self.post(client, "save", 422, session=session, revision=0,
                          answers={"A01": {"reason": secret * 20}})
        self.assertNotIn(secret, str(error))
        self.assertEqual(self.post(client, "load")["state"]["revision"], 0)

    def test_practice_limited_to_local_workbench(self):
        app = create_app("demo", annotation_db=self.root / "practice.sqlite")
        client = self.client(app)
        self.assertFalse(self.post(client, "load")["private"])
        self.post(client, "start", 422, code="bad")
        start = self.post(client, "start")
        self.assertEqual(len(start["cases"]), 4)
        self.assertEqual(start["state"]["revision"], 0)
        self.assertFalse(start["private"])
        self.post(self.client(create_app("demo", annotation_db=self.root / "other.sqlite"),
                              address="192.0.2.123"), "start", 403)

    def cli(self, *args):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["web_annotation", *map(str, args)]), \
                redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            web.main()
        return stdout.getvalue()

    def test_issue_submit_and_export(self):
        inputs, output = self.root / "tasks.jsonl", self.root / "submitted.jsonl"
        inputs.write_text("".join(t.model_dump_json() + "\n" for t in self.tasks), encoding="utf-8")
        options = ["--inputs", inputs, "--db", self.db]
        links = self.cli(*options, "issue", "--count", "2").splitlines()
        self.assertEqual(len(set(links)), 2)
        for link in links:
            self.assertRegex(link, r"^/annotate#invite=[\w-]{43}$")
        client = self.client()
        session = self.start(client, links[0].split("=")[1])
        final = self.post(client, "submit", revision=0, session=session, answers=self.answers)["state"]
        self.cli(*options, "export", "--out", output)
        body = output.read_text(encoding="utf-8")
        row = json.loads(body)
        self.assertEqual(row["kind"], "private")
        self.assertEqual(row["answers"], self.answers)
        self.assertEqual(row["receipt"], final["receipt"])
        for link in links:
            self.assertNotIn(link.split("=")[1], body)
        with self.assertRaises(SystemExit):
            self.cli(*options, "export", "--out", output)
        self.assertEqual(output.read_text(encoding="utf-8"), body)
        with self.assertRaises(ValueError):
            web.outside_repo(Path(web.__file__).parent / "not-a-real-db.sqlite")
