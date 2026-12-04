"""Fixed RustDesk viewport configuration and zoom."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tomllib
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from device_pages import OminiDeskPage
from remote_desktop import RemoteDesktopRequest
from remote_desktop_window import (
    RemoteDesktopViewport,
    _fixed_view_config,
    _prepare_fixed_view,
)


class RemoteDesktopViewSettingsTests(unittest.TestCase):
    def test_rewrites_only_the_peer_display_options(self):
        original = (b"\xef\xbb\xbfview_style = 'original'\r\nscroll_style = 'scrollauto'\r\n"
                    b"follow_remote_cursor = true\r\nfollow_remote_window = true\r\n"
                    b"[options]\r\nallow-other = 'Y'\r\nview_style = 'keep nested entry'\r\n")
        expected = {**tomllib.loads(original.decode("utf-8-sig")), "view_style": "adaptive",
                    "scroll_style": "scrollbar", "follow_remote_cursor": False, "follow_remote_window": False}
        data = _fixed_view_config(original)
        self.assertEqual(tomllib.loads(data.decode("utf-8-sig")), expected)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", data)
        self.assertEqual(data, _fixed_view_config(data))
        with self.assertRaises(ValueError):
            _fixed_view_config(b"unsupported = [")

    def test_prepares_a_new_peer_without_changing_global_configuration(self):
        request = RemoteDesktopRequest(Path("rustdesk.exe"), (), "123456789", "relay.example:21116", "")
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            config = profile / "config"
            config.mkdir()
            global_settings = config / "RustDesk2.toml"
            global_settings.write_bytes(b"# original global settings\n")
            with patch("remote_desktop_window._native_profile", return_value=profile):
                _prepare_fixed_view(request)
            encoded = base64.b64encode(b"123456789@relay.example:21116").decode()
            peer = config / "peers" / f"base64_{encoded}.toml"
            self.assertEqual(tomllib.loads(peer.read_text()), {
                "view_style": "adaptive", "scroll_style": "scrollbar",
                "follow_remote_cursor": False, "follow_remote_window": False,
            })
            self.assertEqual(global_settings.read_bytes(), b"# original global settings\n")


class RemoteDesktopViewportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_zoom_uses_scrollbars_and_fit_restores_one_to_one_viewport(self):
        host = QWidget()
        viewport = RemoteDesktopViewport(host)
        self.addCleanup(viewport.close)
        viewport.resize(700, 400)
        viewport.show()
        self.app.processEvents()
        self.assertEqual(host.size(), viewport.viewport().size())

        viewport.zoom_in()
        self.app.processEvents()
        self.assertEqual(viewport.zoom, 125)
        self.assertGreater(host.width(), viewport.viewport().width())
        self.assertGreater(viewport.horizontalScrollBar().maximum(), 0)
        self.assertGreater(viewport.horizontalScrollBar().value(), 0)

        viewport.fit()
        self.app.processEvents()
        self.assertEqual(host.size(), viewport.viewport().size())
        self.assertEqual(viewport.horizontalScrollBar().maximum(), 0)
        viewport.zoom_out()
        self.app.processEvents()
        self.assertEqual(viewport.zoom, 75)
        self.assertLess(host.width(), viewport.viewport().width())
        self.assertGreater(host.x(), 0)

    def test_toolbar_shortcuts_adjust_scale_and_reset_after_session_ends(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(OminiDeskPage, "_refresh_visible"):
            page = OminiDeskPage(Path(directory))
            self.addCleanup(page.close)
            page._session_changed(True)
            page.host.view_ready.emit(True)
            page.show()
            page.fit_button.setFocus()
            self.app.processEvents()
            modifiers = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
            for key, expected in ((Qt.Key.Key_Equal, 125), (Qt.Key.Key_Minus, 100),
                                  (Qt.Key.Key_Minus, 75), (Qt.Key.Key_0, 100)):
                QTest.keyClick(page.fit_button, key, modifiers)
                self.assertEqual(page.viewport.zoom, expected)
            page.viewport.zoom_in()
            page.host.view_ready.emit(False)
            self.assertEqual(page.viewport.zoom, 100)
            self.assertFalse(page.zoom_in_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
