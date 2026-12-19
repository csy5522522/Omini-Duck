"""Test the real WebView2 control with isolated loopback pages and synthetic data."""

from __future__ import annotations

import secrets
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget

import antigravity_webview as browser

_LOADER = Path(__file__).resolve().parents[1] / "tools" / "antigravity" / "WebView2Loader.dll"


class LoopbackOriginTests(unittest.TestCase):
    def test_console_requires_exact_http_loopback_and_explicit_port(self):
        url = "http://127.0.0.1:8045"
        self.assertEqual(browser._origin(url + "/accounts"), url)
        for invalid in (
            "http://localhost:8045", "http://127.0.0.1", "http://127.0.0.1:0",
            "http://127.0.0.1:65536", "http://127.0.0.1.example.org:8045/",
            "file:///C:/page.html", url + "@example.org/", url + "\\example.org", url + "/\n",
        ):
            with self.subTest(url=invalid), self.assertRaises(ValueError):
                browser._origin(invalid)


class _Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.path == "/":
            self.wfile.write(self.server.page)


@unittest.skipUnless(sys.platform == "win32" and _LOADER.is_file(), "requires the Windows WebView2 loader")
class NativeConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "windows":
            raise unittest.SkipTest("requires native Qt windows")

    def serve(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
        server.paths = []
        server.page = b""
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def wait_until(self, check):
        deadline = time.monotonic() + 12
        while not check() and time.monotonic() < deadline:
            self.assertFalse(self.errors)
            QTest.qWait(25)
        self.assertTrue(check(), self.errors)

    def test_first_show_uses_the_real_tab_size(self):
        target = self.serve()
        target.page = b"""<!DOCTYPE html><script>
            function measure() { fetch('/size-' + innerWidth); }
            addEventListener('resize', measure);
            addEventListener('load', measure);
        </script>"""
        self.errors = []
        host = QStackedWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        host.resize(910, 570)
        host.addWidget(QWidget())
        host.show()
        view = browser.ManagerWebView()
        host.addWidget(view)
        view.failed.connect(self.errors.append)
        view.ready.connect(lambda: host.setCurrentWidget(view))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            try:
                view.open(f"http://127.0.0.1:{target.server_port}/", _LOADER, Path(directory), "test")
                self.wait_until(lambda: host.currentWidget() is view)
                self.wait_until(lambda: any(
                    name.startswith('/size-') and abs(int(name[6:]) - view.width()) < 3 for name in target.paths
                ))
            finally:
                view.shutdown()
                host.close()
                host.deleteLater()
                QTest.qWait(250)

    def test_private_session_is_scoped_to_one_view_and_reopens(self):
        target, other = self.serve(), self.serve()
        url = f"http://127.0.0.1:{target.server_port}/"
        forbidden = f"http://127.0.0.1:{other.server_port}/"
        target.page = f"""<!DOCTYPE html><script>
            const key = sessionStorage.getItem('abv_admin_api_key') || '';
            const local = localStorage.getItem('abv_admin_api_key');
            fetch('/boot-' + key.length + '-' + sessionStorage.omini_theme + '-' + (local === null));
            window.addEventListener('omini-theme', () => {{
                fetch('/theme-' + sessionStorage.omini_theme);
                if (sessionStorage.omini_theme === 'dark') {{
                    window.open('{forbidden}popup');
                    location.assign('{forbidden}navigate');
                    setTimeout(() => fetch('/still-here'), 100);
                }}
            }});
        </script>""".encode()
        self.errors = []
        loaded, external = [], []
        view = browser.ManagerWebView()
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        view.failed.connect(self.errors.append)
        view.ready.connect(lambda: loaded.append(True))
        view.external_requested.connect(external.append)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            data = Path(directory)
            try:
                # Closing before the first completion callback must not resurrect a stale view.
                view.open(url, _LOADER, data, secrets.token_hex(8))
                view.shutdown()
                view.open(url, _LOADER, data, secrets.token_hex(12))
                self.wait_until(lambda: loaded and "/boot-24-light-true" in target.paths)
                view.show()
                view.resize(651, 469)
                view.set_theme(True)
                self.wait_until(lambda: "/still-here" in target.paths)
                self.assertIn("/theme-dark", target.paths)
                self.assertEqual(browser._text(view._web, 4), url)
                self.assertEqual(other.paths, [])
                self.assertEqual(external, [])
                view.hide()
                view.shutdown()
                view.set_theme(False)
                view.open(url, _LOADER, data, secrets.token_hex(16))
                self.wait_until(lambda: len(loaded) == 2 and "/boot-32-light-true" in target.paths)
                self.assertEqual(target.paths.count("/"), 2)
                self.assertEqual(self.errors, [])
            finally:
                view.shutdown()
                view.close()
                view.deleteLater()
                QTest.qWait(250)
