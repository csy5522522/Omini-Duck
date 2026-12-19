"""Wheel navigation and reachability in compact desktop assistant forms."""

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from ai_assistants_page import AiAssistantsPage
from desktop_theme import apply_desktop_theme


def wheel_down(widget):
    position = widget.rect().center()
    event = QWheelEvent(
        QPointF(position), QPointF(widget.mapToGlobal(position)), QPoint(), QPoint(0, -120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(widget, event)


class DesktopFormScrollingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_launch_controls_fit_and_advanced_fields_remain_reachable(self):
        with tempfile.TemporaryDirectory() as directory:
            window = QMainWindow()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            page = AiAssistantsPage(Path(directory))
            page._auto_detection_attempted.update(page.profiles)
            page.antigravity_context._ag_dir = Path(directory)
            page.tabs.tabBar().hide()
            window.setCentralWidget(page)
            window.resize(682, 640)
            window.show()
            try:
                tabs = {"codex": page.codex_tabs, "antigravity": page.antigravity_tabs, **page.extra_stats_tabs}
                for dark in (False, True):
                    apply_desktop_theme(window, dark)
                    page.sync_theme(dark)
                    for name, subpage in tabs.items():
                        with self.subTest(name=name, dark=dark):
                            profile = page.profiles[name]
                            page.tabs.setCurrentWidget(subpage)
                            subpage.setCurrentIndex(1 if name == "antigravity" else 0)
                            scroll = subpage.currentWidget()
                            scroll.verticalScrollBar().setValue(0)
                            QTest.qWait(30)
                            viewport = scroll.viewport()
                            self.assertTrue(profile.advanced_options.isHidden())
                            self.assertFalse(profile.launch_button.icon().isNull())
                            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                            self.assertGreater(profile.program.width(), 200)
                            fields = (profile.program, profile.mode, profile.proxy)
                            self.assertEqual(len({f.mapTo(profile, QPoint()).x() for f in fields}), 1)
                            for button in (profile.launch_button, profile.configured_launch_button):
                                if button is not None:
                                    self.assertTrue(viewport.rect().contains(
                                        button.mapTo(viewport, button.rect().bottomRight())
                                    ))
                            scroll.ensureWidgetVisible(profile.advanced_toggle, 0, 0)
                            profile.advanced_toggle.click()
                            QTest.qWait(40)
                            self.assertTrue(viewport.rect().contains(
                                profile.no_proxy.mapTo(viewport, profile.no_proxy.rect().bottomRight())
                            ))
                            for field in (profile.cwd, profile.args, profile.copy_button, profile.browse_cwd):
                                self.assertTrue(field.isVisible())
                            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                            profile.args.setPlainText("--fixture\nA path with spaces")
                            profile.advanced_toggle.click()
                            self.assertTrue(profile.advanced_options.isHidden())
                            self.assertEqual(profile.raw_value()["args"], ["--fixture", "A path with spaces"])
            finally:
                page.stop()
                if page.worker is not None:
                    page.worker.wait(15000)
                window.close()
                window.deleteLater()
                self.qt.processEvents()

    def test_compact_forms_scroll_over_focused_fields_in_both_themes(self):
        with tempfile.TemporaryDirectory() as directory:
            window = QMainWindow()
            page = AiAssistantsPage(Path(directory))
            # A background scan for installed apps temporarily disables pool inputs.
            # Keep this wheel test independent of the machine's installed clients.
            page._auto_detection_attempted.update(page.profiles)
            page.tabs.tabBar().hide()
            window.setCentralWidget(page)
            window.resize(682, 640)
            window.show()
            try:
                for dark in (False, True):
                    with self.subTest(dark=dark):
                        apply_desktop_theme(window, dark)
                        page.codex_tabs.setCurrentIndex(0)
                        QTest.qWait(40)
                        profile = page.profiles["codex"]
                        scroll = page.codex_tabs.currentWidget()
                        mode = profile.mode.currentIndex()
                        profile.mode.setFocus()
                        scroll.verticalScrollBar().setValue(0)
                        wheel_down(profile.mode)
                        self.assertTrue(scroll.verticalScrollBar().isVisible())
                        self.assertGreater(scroll.verticalScrollBar().value(), 0)
                        self.assertEqual(profile.mode.currentIndex(), mode)
                        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                        scroll.ensureWidgetVisible(profile.launch_button)
                        button_bottom = profile.launch_button.mapTo(
                            scroll.viewport(), profile.launch_button.rect().bottomRight(),
                        ).y()
                        self.assertLess(button_bottom, scroll.viewport().height())

                        page.codex_tabs.setCurrentWidget(page.pool_scroll)
                        page.pool_settings_toggle.setChecked(True)
                        page.pool_member_tools_toggle.setChecked(True)
                        QTest.qWait(40)
                        port = page.port.value()
                        self.assertTrue(page.port.isEnabled())
                        page.port.setFocus()
                        page.pool_scroll.verticalScrollBar().setValue(0)
                        wheel_down(page.port)
                        self.assertGreater(page.pool_scroll.verticalScrollBar().value(), 0)
                        self.assertEqual(page.port.value(), port)
                        self.assertEqual(page.pool_scroll.horizontalScrollBar().maximum(), 0)
                        self.assertIs(page.codex_tabs.currentWidget(), page.pool_scroll)
            finally:
                page.stop()
                if page.worker is not None:
                    page.worker.wait(15000)
                window.close()
                window.deleteLater()
                self.qt.processEvents()
