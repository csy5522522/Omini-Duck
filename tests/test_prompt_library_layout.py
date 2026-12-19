"""Prompt library layout and empty states, isolated from the user's prompts."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from desktop_theme import apply_desktop_theme
from prompt_library import PromptLibraryPage


class PromptLibraryLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.window = QMainWindow()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.page = PromptLibraryPage(Path(data.name))
        self.window.setCentralWidget(self.page)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.window.resize(540, 480)
        apply_desktop_theme(self.window, False)
        self.window.show()
        self.qt.processEvents()

    def test_empty_library_and_empty_search_give_distinct_guidance(self):
        page = self.page
        self.assertTrue(page.empty_state.isVisible())
        self.assertIn(page.add_button.text(), page.empty_hint.text())
        self.assertFalse(page.result_count.isVisible())
        page._store.prompts["test"] = {"title": "周报", "body": "整理本周进展"}
        page.search.setText("无匹配")
        self.assertTrue(page.empty_state.isVisible())
        self.assertIn("清空搜索框", page.empty_hint.text())
        page.search.clear()
        self.assertFalse(page.empty_state.isVisible())
        self.assertIn("1", page.result_count.text())
        page.search.returnPressed.emit()
        self.assertTrue(page.editor_actions.isVisible())
        self.assertEqual(page.body.toPlainText(), "整理本周进展")
        self.qt.processEvents()
        self.assertLess(page.status.geometry().right(), page.editor_actions.x())
        page.back_button.click()
        self.assertFalse(page.editor_actions.isVisible())
        self.assertTrue(page.prompt_list.isVisible())

    def test_square_cards_reflow_when_window_changes_width(self):
        page = self.page
        page._store.prompts = {str(i): {"title": str(i), "body": "测试正文"} for i in range(18)}
        page._refresh_list()
        cards = page.prompt_list
        for width, dark in ((676, False), (1000, True), (540, True)):
            with self.subTest(width=width):
                apply_desktop_theme(self.window, dark)
                self.window.resize(width, 480)
                QTest.qWait(30)
                bounds = [cards.visualItemRect(cards.item(i)) for i in range(cards.count())]
                self.assertGreaterEqual(len({rect.x() for rect in bounds}), width // 230)
                self.assertGreater(cards.verticalScrollBar().maximum(), 0)
                for index, rect in enumerate(bounds):
                    self.assertGreater(rect.width(), 0)
                    self.assertEqual(rect.width(), rect.height())
                    self.assertLess(rect.right(), cards.viewport().width())
                    self.assertFalse(any(rect.intersects(other) for other in bounds[:index]))
