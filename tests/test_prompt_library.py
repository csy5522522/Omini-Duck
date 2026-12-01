"""Prompt editor actions and Windows-user storage regressions."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from prompt_library import PromptLibraryPage, PromptLibraryStore


@unittest.skipUnless(sys.platform == "win32", "Prompt storage uses Windows DPAPI.")
class PromptLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-prompts-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.page = self.create_page()

    def create_page(self):
        page = PromptLibraryPage(self.root)
        self.addCleanup(page.deleteLater)
        return page

    def add_prompt(self, title, body, *, save=True):
        self.page.add_button.click()
        self.page.title.setText(title)
        self.page.body.setPlainText(body)
        if save:
            self.page.save_button.click()

    def test_create_select_search_copy_and_reload(self):
        secret_title = "周报提示词"
        secret_body = "Review the changes.\n\n输出三条\u00a0摘要。"
        self.add_prompt(secret_title, secret_body)
        self.add_prompt("第二篇", "另一段提示词", save=False)
        self.page.prompt_list.setCurrentRow(0)
        self.assertEqual(self.page.title.text(), secret_title)
        self.assertEqual(self.page.body.toPlainText(), secret_body.replace("\u00a0", " "))
        self.assertEqual(self.page.prompt_list.count(), 2)

        self.page.search.setText("REVIEW the changes")
        self.assertEqual(self.page.prompt_list.count(), 1)
        self.assertEqual(self.page.prompt_list.item(0).text(), secret_title)
        self.page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), secret_body)
        self.qt.clipboard().clear()

        reopened = self.create_page()
        self.assertEqual(reopened.prompt_list.count(), 2)
        reopened.prompt_list.setCurrentRow(1)
        reopened.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), secret_body)
        self.qt.clipboard().clear()
        for path in self.root.glob("prompt-library.json*"):
            for sensitive in (secret_title, secret_body, "Review the changes."):
                self.assertNotIn(sensitive.encode(), path.read_bytes())

    def test_failed_switch_save_keeps_current_draft(self):
        self.add_prompt("一", "初稿")
        self.add_prompt("二", "第二篇")
        self.page.body.setPlainText("尚未写入")
        with patch("prompt_library.write_protected", side_effect=PermissionError("raw diagnostic")):
            self.page.prompt_list.setCurrentRow(1)
            self.assertFalse(self.page.flush())
        self.assertEqual(self.page.title.text(), "二")
        self.assertEqual(self.page.body.toPlainText(), "尚未写入")
        self.assertEqual(self.page.prompt_list.currentItem().text(), "二")
        self.assertIn("保存失败", self.page.status.text())
        self.assertNotIn("raw diagnostic", self.page.status.text())

        self.assertTrue(self.page.flush())
        reopened = self.create_page()
        self.assertEqual(reopened.body.toPlainText(), "尚未写入")

    def test_delete_requires_confirmation(self):
        self.add_prompt("保留", "第一篇")
        self.add_prompt("删除", "第二篇")
        self.page.body.setPlainText("删除前的更改")
        with patch("prompt_library.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.page.delete_button.click()
        self.assertEqual(self.page.body.toPlainText(), "删除前的更改")
        self.assertEqual(self.page.prompt_list.count(), 2)

        with patch("prompt_library.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.page.delete_button.click()
        self.assertEqual(self.page.title.text(), "保留")
        reopened = self.create_page()
        self.assertEqual(reopened.prompt_list.count(), 1)
        self.assertEqual(reopened.title.text(), "保留")

    def test_two_store_instances_preserve_other_records(self):
        first = PromptLibraryStore(self.root)
        second = PromptLibraryStore(self.root)
        first.update("one", {"title": "甲", "body": ""})
        second.update("two", {"title": "乙", "body": ""})
        first.update("one", None)
        self.assertEqual(PromptLibraryStore(self.root).prompts, {"two": {"title": "乙", "body": ""}})
