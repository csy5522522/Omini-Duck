"""Window resizing, readable daily selections and table overflow in Token statistics."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton, QScrollArea

from desktop_theme import apply_desktop_theme
from token_stats_panel import TokenStatsPanel


class TokenStatsLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        data = tempfile.TemporaryDirectory()
        self.root = Path(data.name)
        self.addCleanup(data.cleanup)
        self.window = QMainWindow()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.today = datetime.now().astimezone().date().isoformat()
        self.record = {"total": 125_000, "cache": 40_000, "input": 80_000, "output": 5_000, "calls": 146}

    def _panel(self, mode, dark=False):
        panel = TokenStatsPanel(mode, workspace_root=self.root)
        panel._loaded_once = True  # Render only the test report, without reading local client data.
        self.window.setCentralWidget(panel)
        apply_desktop_theme(self.window, dark)
        panel.sync_appearance(dark=dark)
        panel._on_report({
            "period": "30d",
            "source_filter": panel.scope_combo.currentData(),
            "summary": {
                "total_tokens": self.record["total"], "input_tokens": self.record["input"],
                "cache_tokens": self.record["cache"], "output_tokens": self.record["output"],
                "cache_hit_rate": 33.3, "sessions": 8, "calls": 146, "active_days": 1,
            },
            "models": [dict(self.record, model="test-model-with-a-long-name")],
            "heatmap": {self.today: self.record},
        })
        panel._set_scanning(False)
        self.window.show()
        return panel

    def _resize(self, width):
        self.window.resize(width, 500)
        QTest.qWait(30)
        scroll = self.window.findChild(QScrollArea)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(scroll.widget().width(), scroll.viewport().width())
        return scroll

    def test_card_reflow_preserves_metrics_and_scrollable_table(self):
        panel = self._panel("codex")
        cards = (panel.card_total, panel.card_input, panel.card_output, panel.card_cost)
        for width, columns in ((1100, 4), (590, 2), (360, 1), (1100, 4)):
            with self.subTest(width=width):
                self._resize(width)
                self.assertEqual(len({card.x() for card in cards}), columns)
                self.assertEqual(len({card.y() for card in cards}), 4 // columns)
                for card in cards:
                    self.assertTrue(card.parentWidget().rect().contains(card.geometry()))
                    for label in (card.title_label, card.value_label, card.detail_label):
                        self.assertTrue(card.rect().contains(label.geometry()))
                table = panel.models_table
                self.assertGreaterEqual(table.columnWidth(0), 140)
                self.assertEqual(table.item(0, 0).toolTip(), "test-model-with-a-long-name")
                if width == 360:
                    self.assertGreater(table.horizontalScrollBar().maximum(), 0)
        self.assertEqual(panel.card_input.value_label.text(), "80.0K")
        self.assertIn("40.0K", panel.card_input.detail_label.text())
        self.assertIn("33.3%", panel.card_input.detail_label.text())

    def test_heatmap_fills_width_and_daily_selection_wraps_clear_of_legend(self):
        panel = self._panel("antigravity", dark=True)
        for width in (1050, 500, 360):
            with self.subTest(width=width):
                self._resize(width)
                chart = panel.heatmap
                self.assertEqual(len({rect.x() for rect, *_ in chart._cells}), 20)
                self.assertTrue(all(chart.rect().contains(rect) for rect, *_ in chart._cells))
                rect, key, _, level = chart._cells[-1]
                self.assertLess(chart.width() - rect.right(), 5)
                self.assertEqual((key, level), (self.today, 4))
                QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=rect.center())
                self._resize(width)
                details = panel.heatmap_detail
                self.assertIn(self.today, details.text())
                self.assertIn("125.0K", details.text())
                self.assertGreaterEqual(details.height(), details.heightForWidth(details.width()))
                for swatch in panel._legend_swatches:
                    self.assertFalse(swatch.geometry().intersects(details.geometry()))
                    self.assertTrue(swatch.parentWidget().rect().contains(swatch.geometry()))
        panel.details_button.click()
        self._resize(360)
        self.assertTrue(panel.export_json_button.isVisible())
        panel._on_report({"heatmap": {}})
        self.assertNotIn(self.today, panel.heatmap_detail.text())

    def test_import_and_export_actions_remain_reachable_in_both_themes(self):
        for mode, dark in (("claude_desktop", False), ("deepseek", True)):
            with self.subTest(mode=mode):
                panel = self._panel(mode, dark)
                content = self._resize(390).widget()
                controls = [panel.period_combo, *panel.findChildren(QPushButton)]
                bounds = [QRect(widget.mapTo(content, widget.rect().topLeft()), widget.size())
                          for widget in controls if widget.isVisible()]
                self.assertGreaterEqual(len(bounds), 6)
                for index, rect in enumerate(bounds):
                    self.assertTrue(content.rect().contains(rect))
                    self.assertLess(rect.bottom(), panel.status_label.y())
                    self.assertFalse(any(rect.intersects(other) for other in bounds[:index]))
                old = panel.heatmap._colors
                panel.palette_combo.setCurrentIndex(panel.palette_combo.findData("ocean"))
                self.assertNotEqual(panel.heatmap._colors, old)
                for swatch, color in zip(panel._legend_swatches, panel.heatmap._colors):
                    self.assertIn(color, swatch.styleSheet())
