"""Loopback and in-memory streams only. No upstream calls."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import unittest
from unittest.mock import patch

import httpx

from zhiyu_finance import jin10_ingest as ingest


class TransportTests(unittest.TestCase):
    def test_sse_normal_eof_reuses_http11_connection(self):
        peers = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                peers.append(self.client_address)
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                data = json.dumps({"id": payload["id"], "result": {"ok": True}})
                body = f': ready\r\ndata: {{"id": -1}}\r\n\r\ndata: {data}\r\n\r\n: end\r\n\r\n'.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, args=(.02,), daemon=True)
            worker.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                with patch.object(ingest, "ENDPOINT", url), httpx.Client(trust_env=False) as client:
                    jin = ingest.Jin10("synthetic", client)
                    for _ in range(2):
                        self.assertEqual(jin.request("tools/list", {}), {"ok": True})
                self.assertEqual(len(peers), 2)
                self.assertEqual(peers[0], peers[1])
            finally:
                server.shutdown()
                worker.join(2)

    def test_sse_bounds_wait_for_reply_and_for_eof(self):
        for has_reply in (True, False):
            closed, waited_out = Event(), Event()

            class Hanging(httpx.SyncByteStream):
                def __iter__(self):
                    if has_reply:
                        yield b'data: {"id": 1, "result": {}}\n\n'
                    yield b": ping\n\n"
                    if not closed.wait(2):
                        waited_out.set()

                def close(self):
                    closed.set()

            def respond(request):
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Hanging())

            with patch.object(ingest, "SSE_DRAIN_SECONDS", .03), patch.object(ingest, "SSE_REPLY_SECONDS", .15), \
                    httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
                jin = ingest.Jin10("synthetic", client)
                if has_reply:
                    self.assertEqual(jin.request("tools/list", {}), {})
                else:
                    with self.assertRaises(ingest.Jin10ReadTimeout):
                        jin.request("tools/list", {})
                self.assertTrue(closed.is_set())
                self.assertFalse(waited_out.is_set())

    def test_429_does_not_echo_cursor_or_retry(self):
        calls = []

        def respond(request):
            calls.append(1)
            return httpx.Response(429, text="sensitive-synthetic")

        with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
            jin = ingest.Jin10("synthetic", client)
            with self.assertRaises(ingest.Jin10RateLimitError) as err:
                jin.request("tools/list", {"cursor": "sensitive-synthetic"})
            self.assertNotIn("sensitive", str(err.exception))
            self.assertEqual(calls, [1])
