"""Fixture HTTP tests for the Codex catalog and model inference probe."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest.mock import patch

import requests

import codex_environments
from codex_environments import discover_codex_models, probe_codex_api, validate_codex_api


KEY = "fixture-catalog-key"
DIRECT = {"mode": "direct"}


class CatalogHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.respond()

    def do_POST(self):
        self.server.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.respond()

    def respond(self):
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization")))
        self.send_response(self.server.status)
        self.send_header("Content-Type", self.server.content_type)
        self.send_header("Content-Length", str(len(self.server.payload)))
        if self.server.location:
            self.send_header("Location", self.server.location)
        self.end_headers()
        self.server.ready.wait(2)
        try:
            self.wfile.write(self.server.payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


class CodexCatalogTests(unittest.TestCase):
    def server(self, data=None):
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), CatalogHandler)
        fixture.daemon_threads = True
        fixture.ready = threading.Event()
        fixture.ready.set()
        fixture.seen = []
        fixture.requests = []
        fixture.status = 200
        fixture.location = ""
        fixture.content_type = "application/json"
        fixture.payload = json.dumps(data if data is not None else {"data": []}).encode("utf-8")
        fixture.url = f"http://127.0.0.1:{fixture.server_port}"
        thread = threading.Thread(target=fixture.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        def cleanup():
            fixture.ready.set()
            fixture.shutdown()
            fixture.server_close()
            thread.join(timeout=2)

        self.addCleanup(cleanup)
        return fixture

    def access(self, server):
        return {"base_url": server.url + "/v1/responses", "api_key": KEY}

    def test_catalog_before_model_selection_and_reflected_key_filter(self):
        server = self.server({"data": [
            {"id": "provider/second"}, {"id": "provider/first"}, {"id": "provider/second"}, {"id": ""},
            {"id": 12}, {"id": "with spaces"}, {"id": "with\0control"}, {"id": KEY},
            {"id": "echo-" + KEY}, None,
        ]})
        result = discover_codex_models(self.access(server), DIRECT)
        self.assertEqual(server.seen, [("GET", "/v1/models", "Bearer " + KEY)])
        self.assertEqual(result["models"], ["provider/first", "provider/second"])
        self.assertTrue(result["ok"] and result["reachable"])
        self.assertEqual(result["status"], 200)
        self.assertGreaterEqual(result["elapsed_ms"], 0)

    def test_whole_credentials_cannot_be_pasted_as_part_of_model_or_url(self):
        for value in (
            {"base_url": f"https://gateway.example.test/{KEY}-copied", "model": "gpt-model", "api_key": KEY},
            {"base_url": "https://gateway.example.test/v1", "model": f"provider/{KEY}", "api_key": KEY},
        ):
            with self.subTest(field=list(value)), self.assertRaises(ValueError) as error:
                validate_codex_api(value)
            self.assertNotIn(KEY, str(error.exception))

    def test_http_reachability_is_separate_from_catalog_status(self):
        server = self.server({"error": KEY})
        for status, note in ((401, "鉴权失败"), (403, "权限不足"), (404, "手动填写"), (405, "手动填写"),
                             (429, "请求受限"), (200, "手动填写")):
            server.status = status
            with self.subTest(status=status):
                result = discover_codex_models(self.access(server), DIRECT)
                self.assertTrue(result["reachable"])
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], status)
                self.assertEqual(result["models"], [])
                self.assertIn(note, result["message"])
                self.assertNotIn(KEY, result["message"])

    def test_redirect_is_not_followed_or_read(self):
        target = self.server()
        source = self.server({"error": KEY})
        source.status = 302
        source.location = target.url + "/redirected"
        source.ready.clear()
        result = discover_codex_models(self.access(source), DIRECT, timeout=0.5)
        self.assertEqual(result["status"], 302)
        self.assertFalse(result["ok"])
        self.assertIn("跳转", result["message"])
        self.assertEqual(target.seen, [])

    def test_response_size_and_body_timeout(self):
        server = self.server({"data": [{"id": "real-model"}]})
        with patch.object(codex_environments, "_MAX_CATALOG_BYTES", 5):
            result = discover_codex_models(self.access(server), DIRECT)
        self.assertFalse(result["ok"])
        self.assertIn("上限", result["message"])
        server.ready.clear()
        with self.assertRaisesRegex(ValueError, "超时"):
            discover_codex_models(self.access(server), DIRECT, timeout=0.3)

    def test_proxy_modes_follow_configuration_and_do_not_replace_bearer(self):
        proxy = self.server({"data": [{"id": "proxy-model"}]})
        gateway = self.server({"data": [{"id": "direct-model"}]})
        remote = {"base_url": "http://gateway.fixture.invalid/v1", "api_key": KEY}
        custom = {"mode": "custom", "proxy": proxy.url, "no_proxy": ""}
        with patch.dict(os.environ, {"HTTP_PROXY": proxy.url, "http_proxy": proxy.url,
                                     "NO_PROXY": "", "no_proxy": ""}), \
                patch("requests.sessions.get_netrc_auth", return_value=("user", "password")) as netrc:
            self.assertEqual(discover_codex_models(remote, {"mode": "inherit"})["models"], ["proxy-model"])
            self.assertEqual(discover_codex_models(remote, custom)["models"], ["proxy-model"])
            self.assertEqual(discover_codex_models(self.access(gateway), DIRECT)["models"], ["direct-model"])
            self.assertEqual(discover_codex_models(self.access(gateway), custom)["models"], ["direct-model"])
            netrc.assert_not_called()
        self.assertEqual(proxy.seen, [("GET", remote["base_url"] + "/models", "Bearer " + KEY)] * 2)
        self.assertEqual(gateway.seen, [("GET", "/v1/models", "Bearer " + KEY)] * 2)

    def test_tls_verification_and_generic_transport_errors(self):
        with patch("requests.adapters.HTTPAdapter.send",
                   side_effect=requests.exceptions.SSLError("injected secret " + KEY)) as send:
            with self.assertRaises(ValueError) as error:
                probe_codex_api({"base_url": "https://gateway.example.test", "api_key": KEY, "model": "fixture"}, DIRECT)
            self.assertTrue(send.call_args.kwargs["verify"])
            self.assertIn("证书", str(error.exception))
            self.assertNotIn(KEY, str(error.exception))

    def test_probe_sends_hi_once_and_accepts_streamed_completion(self):
        server = self.server()
        server.content_type = "text/event-stream; charset=utf-8"
        server.payload = (
            b': stream keepalive\r\n\r\n'
            b'data: {"type":"response.created"}\r\n\r\n'
            b'event: response.completed\r\n'
            b'data: {"type":"response.completed",\r\n'
            b'data: "response":{"status":"completed","output":[{"type":"message"}]}}\r\n\r\n'
        )
        api = {**self.access(server), "model": "provider/selected"}
        result = probe_codex_api(api, DIRECT)
        self.assertEqual(server.seen, [("POST", "/v1/responses", "Bearer " + KEY)])
        self.assertEqual(server.requests[0]["model"], "provider/selected")
        self.assertEqual(server.requests[0]["input"][0]["content"][0]["text"], "Hi")
        self.assertTrue(server.requests[0]["stream"])
        self.assertFalse(server.requests[0]["store"])
        self.assertTrue(result["ok"])
        self.assertIn("模型调用成功", result["message"])

    def test_probe_requires_model_and_valid_result(self):
        server = self.server({"error": KEY})
        with self.assertRaisesRegex(ValueError, "模型 ID"):
            probe_codex_api(self.access(server), DIRECT)
        self.assertEqual(server.seen, [])
        api = {**self.access(server), "model": "fixture"}
        result = probe_codex_api(api, DIRECT)
        self.assertFalse(result["ok"])
        self.assertNotIn(KEY, result["message"])
        self.assertIn("HTTP 200", result["message"])

        server.payload = b'{"status":"completed","output":[{"type":"message"}]}'
        self.assertTrue(probe_codex_api(api, DIRECT)["ok"])

        server.content_type = "text/event-stream"
        server.payload = b'data: {"type":"response.incomplete"}\n\n'
        self.assertFalse(probe_codex_api(api, DIRECT)["ok"])
        server.payload = b'data: {"type":"response.created"}\n\n'
        self.assertFalse(probe_codex_api(api, DIRECT)["ok"])

    def test_probe_does_not_retry_redirect_or_read_error_body(self):
        target = self.server()
        source = self.server({"error": KEY})
        source.status = 307
        source.location = target.url + "/redirected"
        source.ready.clear()
        result = probe_codex_api({**self.access(source), "model": "fixture"}, DIRECT, timeout=0.5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 307)
        self.assertEqual(source.seen, [("POST", "/v1/responses", "Bearer " + KEY)])
        self.assertEqual(target.seen, [])


if __name__ == "__main__":
    unittest.main()
