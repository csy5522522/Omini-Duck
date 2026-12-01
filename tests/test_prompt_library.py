"""Prompt editor actions and Windows-user storage regressions."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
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
        self.add_prompt("删除 <b>标题</b>", "第二篇")
        self.page._save_timer.setInterval(100)
        self.page.body.setPlainText("删除前的更改")
        confirmation = []

        def cancel(dialog):
            QTest.qWait(160)
            stored = next(reversed(PromptLibraryStore(self.root).prompts.values()))
            confirmation.append((dialog.text(), dialog.textFormat(), stored["body"]))
            return QMessageBox.StandardButton.No

        with patch.object(QMessageBox, "exec", cancel):
            self.page.delete_button.click()
        self.assertEqual(confirmation, [("确定删除「删除 <b>标题</b>」吗？", Qt.TextFormat.PlainText, "第二篇")])
        self.assertEqual(self.page.body.toPlainText(), "删除前的更改")
        self.assertEqual(self.page.prompt_list.count(), 2)

        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            self.page.delete_button.click()
        self.assertEqual(self.page.title.text(), "保留")
        reopened = self.create_page()
        self.assertEqual(reopened.prompt_list.count(), 1)
        self.assertEqual(reopened.title.text(), "保留")

    def test_two_store_instances_preserve_other_records(self):
        first = PromptLibraryStore(self.root)
        second = PromptLibraryStore(self.root)
        first.update("one", {"title": "甲", "body": ""}, expected=None)
        second.update("two", {"title": "乙", "body": ""}, expected=None)
        first.update("one", None, expected=first.prompts["one"])
        self.assertEqual(PromptLibraryStore(self.root).prompts, {"two": {"title": "乙", "body": ""}})

    def test_edits_are_saved_after_the_user_stops_typing(self):
        self.page._save_timer.setInterval(100)
        self.add_prompt("", "尚在输入", save=False)
        self.assertFalse((self.root / "prompt-library.json").exists())
        self.page.body.setPlainText("完成的正文\n第二行")
        QTest.qWait(210)
        reopened = self.create_page()
        self.assertEqual(reopened.title.text(), "未命名提示词")
        self.assertEqual(reopened.body.toPlainText(), "完成的正文\n第二行")
        self.assertEqual(self.page.title.text(), "")
        self.assertFalse(self.page.save_button.isEnabled())

    def test_concurrent_edit_preserves_both_versions(self):
        self.add_prompt("共用提示词", "初稿")
        other_page = self.create_page()
        self.page.body.setPlainText("第一个窗口的更新")
        self.assertTrue(self.page.flush())
        other_page.body.setPlainText("第二个窗口的更新")
        self.assertTrue(other_page.flush())
        self.assertIn("另存为冲突副本", other_page.status.text())
        self.assertEqual(other_page.title.text(), "共用提示词（冲突副本）")
        versions = {value["title"]: value["body"] for value in PromptLibraryStore(self.root).prompts.values()}
        self.assertEqual(versions, {
            "共用提示词": "第一个窗口的更新",
            "共用提示词（冲突副本）": "第二个窗口的更新",
        })

    def test_stale_edit_after_external_delete_does_not_resurrect_original(self):
        self.add_prompt("即将删除", "原始正文")
        other_page = self.create_page()
        original_id = next(iter(PromptLibraryStore(self.root).prompts))
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            self.page.delete_button.click()
        other_page.body.setPlainText("仍需保留的编辑")
        self.assertTrue(other_page.flush())
        prompts = PromptLibraryStore(self.root).prompts
        self.assertNotIn(original_id, prompts)
        self.assertEqual(list(prompts.values()), [{"title": "即将删除（冲突副本）", "body": "仍需保留的编辑"}])

    def test_delete_from_stale_window_preserves_latest_version_and_local_draft(self):
        self.add_prompt("共用提示词", "初稿")
        other_page = self.create_page()
        self.page.body.setPlainText("外部更新")
        self.assertTrue(self.page.flush())
        other_page.body.setPlainText("本地草稿")
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            other_page.delete_button.click()
        self.assertEqual(other_page.body.toPlainText(), "外部更新")
        self.assertIn("冲突副本", other_page.status.text())
        versions = {row["title"]: row["body"] for row in PromptLibraryStore(self.root).prompts.values()}
        self.assertEqual(versions, {"共用提示词": "外部更新", "共用提示词（冲突副本）": "本地草稿"})

    def test_filtered_editor_explains_mismatch_and_enter_opens_match(self):
        self.add_prompt("目标提示词", "关键字")
        self.add_prompt("当前提示词", "其他内容")
        self.page.body.setPlainText("本地改动")
        self.page.search.setText("关键字")
        self.assertFalse(self.page.filter_notice.isHidden())
        self.assertEqual(self.page.title.text(), "当前提示词")
        self.page.search.returnPressed.emit()
        self.assertEqual(self.page.title.text(), "目标提示词")
        self.assertTrue(self.page.filter_notice.isHidden())
        prompts = {row["title"]: row["body"] for row in PromptLibraryStore(self.root).prompts.values()}
        self.assertEqual(prompts["当前提示词"], "本地改动")
