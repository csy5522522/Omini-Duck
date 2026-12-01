"""Run-log scrolling and expiry behavior in the desktop UI."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget

from ai_assistants_page import AiAssistantsPage


class RunLogUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.page = AiAssistantsPage(Path(workspace.name))
        self.stack = QStackedWidget()
        self.home = QWidget()
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.page)
        self.stack.resize(900, 640)
        self.log_tab = self.page.history_view.parentWidget()

    def tearDown(self):
        self.page.stop()
        if self.page.worker is not None:
            self.page.worker.wait(15000)
        self.stack.close()
        self.stack.deleteLater()
        self.qt.processEvents()

    def test_log_follows_new_entries_only_at_bottom_and_reenters_at_bottom(self):
        page = self.page
        for index in range(75):
            page.report(f"fixture line {index}", "engine")
        self.stack.show()
        self.stack.setCurrentWidget(page)
        page.tabs.setCurrentWidget(self.log_tab)
        QTest.qWait(30)
        bar = page.history_view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 2)
        self.assertEqual(bar.value(), bar.maximum())

        bottom = bar.value()
        with patch.object(page.history, "records", wraps=page.history.records) as read:
            page.report("fixture line at bottom", "engine")
        read.assert_not_called()
        self.assertGreater(bar.value(), bottom)
        self.assertEqual(bar.value(), bar.maximum())

        reading = bar.maximum() // 2
        bar.setValue(reading)
        page.report("fixture line while reading older logs", "engine")
        self.assertEqual(bar.value(), reading)

        page.tabs.setCurrentIndex(0)
        page.tabs.setCurrentWidget(self.log_tab)
        QTest.qWait(30)
        self.assertEqual(bar.value(), bar.maximum())

        bar.setValue(0)
        self.stack.setCurrentWidget(self.home)
        self.stack.setCurrentWidget(page)
        QTest.qWait(30)
        self.assertEqual(bar.value(), bar.maximum())

    def test_idle_maintenance_reloads_only_when_a_visible_record_expires(self):
        page = self.page
        page.report("fixture log now expiring", "engine")
        with patch.object(page.history, "prune") as prune, patch.object(page.history, "records") as read:
            page.maintain_history(prune_disk=True)
        prune.assert_called_once_with()
        read.assert_not_called()

        now = datetime.now(timezone.utc)
        retained = {"time": (now + timedelta(hours=1)).isoformat(), "event": "engine", "message": "retained line"}
        with patch("ai_assistants_page.history_cutoff", return_value=now), \
                patch.object(page.history, "records", return_value=[retained]) as read:
            page.maintain_history(prune_disk=True)
        read.assert_called_once_with(include_engine=True)
        self.assertIn("retained line", page.history_view.toPlainText())
        self.assertNotIn("fixture log now expiring", page.history_view.toPlainText())
