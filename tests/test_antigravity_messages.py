"""Exercise the account bridge only against synthetic, private WebView2 pages."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import antigravity_webview as browser

_LOADER = Path(__file__).resolve().parents[1] / "tools" / "antigravity" / "WebView2Loader.dll"
_STATUS = {"kind": "status", "requestId": str(uuid.uuid4())}
_SWITCH = {"kind": "switch", "requestId": str(uuid.uuid4()),
           "targetIde": "classic", "accountId": str(uuid.uuid4())}


class MessageValidationTests(unittest.TestCase):
    def test_only_exact_account_requests_are_accepted(self):
        self.assertEqual(browser._account_request(json.dumps(_STATUS)), _STATUS)
        for target in ("classic", "ide", "agy", "acp"):
            message = {**_SWITCH, "targetIde": target}
            self.assertEqual(browser._account_request(json.dumps(message)), message)
        for value in (
            None, [], "status", {}, {**_STATUS, "kind": "open"}, {**_STATUS, "requestId": 4},
            {**_STATUS, "accountId": _SWITCH["accountId"]}, {**_SWITCH, "targetIde": ["ide"]},
            {**_SWITCH, "targetIde": "IDE"}, {**_SWITCH, "accountId": "--continue"},
            {**_SWITCH, "accountId": _SWITCH["accountId"] + "\n"}, {**_SWITCH, "path": "client.exe"},
        ):
            with self.subTest(value=value):
                self.assertIsNone(browser._account_request(json.dumps(value)))
        self.assertIsNone(browser._account_request("{"))
        self.assertIsNone(browser._account_request(" " * 600 + json.dumps(_STATUS)))


class _Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.path == "/":
            # Submit before load, then exercise the same hash routing as the manager.
            self.wfile.write(f"""<!doctype html><script>
                const bridge = window.chrome.webview;
                const statusRequest = {json.dumps(_STATUS)};
                const switchRequest = {json.dumps(_SWITCH)};
                bridge.addEventListener('message', ({{data}}) => {{
                    if (data.kind !== 'omini-account-result' || !data.ok) return;
                    if (data.requestId === statusRequest.requestId) {{
                        location.hash = '/accounts';
                        bridge.postMessage({{...switchRequest, command: 'unexpected'}});
                        bridge.postMessage(switchRequest);
                        bridge.postMessage(switchRequest);
                    }} else if (data.requestId === switchRequest.requestId &&
                               data.activeClients.classic_account_id === switchRequest.accountId) {{
                        location.assign('/oauth-callback');
                    }}
                }});
                bridge.postMessage(statusRequest);
            </script>""".encode())
        elif self.path == "/oauth-callback":
            # A different document on the same port must not inherit privileges.
            self.wfile.write(b"""<!doctype html><script>
                const send = () => chrome.webview.postMessage({kind:'status', requestId:crypto.randomUUID()});
                send();
                history.replaceState(null, '', '/');
                send();
                fetch('/finished');
            </script>""")


@unittest.skipUnless(sys.platform == "win32" and _LOADER.is_file(), "requires Windows WebView2")
class NativeMessageTests(unittest.TestCase):
    def test_requests_and_replies_stay_in_manager_document(self):
        app = QApplication.instance() or QApplication([])
        if app.platformName() != "windows":
            self.skipTest("requires native Qt windows")
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
        server.paths = []
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        view = browser.ManagerWebView()
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        requests, errors = [], []

        def reply(message):
            requests.append(message)
            payload = {"kind": "omini-account-result", "ok": True, "requestId": message["requestId"]}
            # An accidental extra field must be rejected without consuming the request.
            view.send_account_result({**payload, "activeClients": {"unexpected": "ignored"}})
            view.send_account_result({**payload, "activeClients": {"classic_account_id": _SWITCH["accountId"]}})

        view.failed.connect(errors.append)
        view.account_requested.connect(reply)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            try:
                view.open(f"http://127.0.0.1:{server.server_port}/", _LOADER, Path(profile), "fixture")
                deadline = time.monotonic() + 12
                while "/finished" not in server.paths and not errors and time.monotonic() < deadline:
                    QTest.qWait(25)
                QTest.qWait(100)
                self.assertEqual(errors, [])
                self.assertEqual(requests, [_STATUS, _SWITCH])
                self.assertIn("/finished", server.paths)
            finally:
                view.shutdown()
                view.close()
                view.deleteLater()
                QTest.qWait(250)
