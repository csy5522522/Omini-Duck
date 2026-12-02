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

    def test_compact_forms_scroll_over_focused_fields_in_both_themes(self):
        with tempfile.TemporaryDirectory() as directory:
            window = QMainWindow()
            page = AiAssistantsPage(Path(directory))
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
