"""Prompt cards, autosave, and Windows-user storage regressions."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QLockFile, QTimer, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from prompt_library import CARD_NAME_ROLE, PromptLibraryPage, PromptLibraryStore, _PromptCardDelegate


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
        page.resize(820, 560)
        page.show()
        page.activateWindow()
        self.qt.processEvents()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        return page

    def add_prompt(self, body, *, return_to_library=True):
        self.page.add_button.click()
        self.assertTrue(self.page.editor_view.isVisible())
        self.page.body.setPlainText(body)
        if return_to_library:
            self.page.back_button.click()
            self.assertTrue(self.page.library_view.isVisible())

    def open_card(self, row=0, *, page=None, mouse=False):
        page = page or self.page
        item = page.prompt_list.item(row)
        self.assertIsNotNone(item)
        if mouse:
            page.prompt_list.scrollToItem(item)
            self.qt.processEvents()
            rect = page.prompt_list.visualItemRect(item)
            self.assertGreater(rect.width(), 0)
            self.assertEqual(rect.width(), rect.height())
            QTest.mouseClick(page.prompt_list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        else:
            page.prompt_list.itemClicked.emit(item)
        self.assertTrue(page.editor_view.isVisible())

    def test_square_card_opens_body_in_one_click_copy_and_reload(self):
        secret_body = "Review the changes.\n\n输出三条\u00a0摘要。"
        self.assertTrue(self.page.library_view.isVisible())
        self.assertFalse(self.page.editor_view.isVisible())
        self.add_prompt(secret_body)
        self.add_prompt("Review the changes.\n另一段提示词")
        self.assertEqual(self.page.prompt_list.count(), 2)
        for row in range(self.page.prompt_list.count()):
            self.assertEqual(self.page.prompt_list.item(row).data(CARD_NAME_ROLE), "Review the changes.")
        self.open_card(1, mouse=True)
        self.assertTrue(self.page.body.hasFocus())
        self.assertFalse(hasattr(self.page, "title"))
        self.assertFalse(hasattr(self.page, "save_button"))
        self.assertEqual(self.page.body.toPlainText(), secret_body.replace("\u00a0", " "))
        self.page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), secret_body)
        self.qt.clipboard().clear()

        reopened = self.create_page()
        self.assertTrue(reopened.library_view.isVisible())
        self.assertFalse(reopened.editor_view.isVisible())
        self.assertEqual(reopened.prompt_list.count(), 2)
        self.open_card(0, page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "Review the changes.\n另一段提示词")
        for path in self.root.glob("prompt-library.json*"):
            self.assertNotIn(secret_body.encode(), path.read_bytes())
            self.assertNotIn(b"Review the changes.", path.read_bytes())

    def test_card_context_menu_edits_renames_and_confirms_deletion(self):
        self.add_prompt("卡片正文")
        cards = self.page.prompt_list

        def choose_card_action(label):
            self.qt.processEvents()
            point = cards.visualItemRect(cards.item(0)).center()
            screen_point = cards.viewport().mapToGlobal(point)
            event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, screen_point)
            shown = []

            def choose():
                menu = self.qt.activePopupWidget()
                if isinstance(menu, QMenu):
                    shown.extend(action.text() for action in menu.actions())
                    for action in menu.actions():
                        if action.text() == label:
                            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
                            break
                    else:
                        menu.close()

            def close_menu():
                for menu in cards.findChildren(QMenu):
                    menu.close()

            watchdog = QTimer()
            watchdog.setSingleShot(True)
            watchdog.timeout.connect(close_menu)
            watchdog.start(1000)
            QTimer.singleShot(0, choose)
            self.qt.sendEvent(cards.viewport(), event)
            watchdog.stop()
            self.assertEqual(shown, ["编辑", "重命名", "删除"])

        choose_card_action("编辑")
        self.assertTrue(self.page.editor_view.isVisible())
        self.assertEqual(self.page.body.toPlainText(), "卡片正文")
        self.page.back_button.click()

        with patch.object(QInputDialog, "getText", return_value=("右键改名", True)):
            choose_card_action("重命名")
        self.assertTrue(self.page.library_view.isVisible())
        self.assertEqual(cards.item(0).data(CARD_NAME_ROLE), "右键改名")

        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No) as confirmation:
            choose_card_action("删除")
        confirmation.assert_called_once()
        self.assertTrue(self.page.library_view.isVisible())
        self.assertEqual(cards.count(), 1)

        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            choose_card_action("删除")
        self.assertTrue(self.page.library_view.isVisible())
        self.assertEqual(cards.count(), 0)
        self.assertEqual(PromptLibraryStore(self.root).prompts, {})

    def test_failed_return_save_keeps_current_draft(self):
        self.add_prompt("初稿")
        self.open_card()
        self.page.body.setPlainText("尚未写入")
        with patch("prompt_library.write_protected", side_effect=PermissionError("raw diagnostic")):
            self.page.back_button.click()
            self.assertFalse(self.page.flush())
        self.assertTrue(self.page.editor_view.isVisible())
        self.assertEqual(self.page.body.toPlainText(), "尚未写入")
        self.assertIn("保存失败", self.page.status.text())
        self.assertNotIn("raw diagnostic", self.page.status.text())

        self.page.back_button.click()
        self.assertTrue(self.page.library_view.isVisible())
        reopened = self.create_page()
        self.open_card(page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "尚未写入")

    def test_rename_retries_after_another_writer_releases_the_lock(self):
        self.add_prompt("发布前检查正文")
        self.open_card()
        store = PromptLibraryStore(self.root)
        lock = QLockFile(str(store.path.with_suffix(".lock")))
        self.assertTrue(lock.tryLock(0))
        try:
            with patch.object(QInputDialog, "getText", return_value=("发布前检查名称", True)):
                self.page.rename_button.click()
            self.assertTrue(self.page.save_retry_button.isVisible())
            self.assertIn("保存失败", self.page.status.text())
            self.assertEqual(PromptLibraryStore(self.root).prompts, store.prompts)
            self.assertEqual(self.page.body.toPlainText(), "发布前检查正文")
        finally:
            lock.unlock()

        self.page.save_retry_button.click()
        self.assertFalse(self.page.save_retry_button.isVisible())
        self.page.back_button.click()
        self.assertEqual(self.page.prompt_list.item(0).data(CARD_NAME_ROLE), "发布前检查名称")
        prompt = next(iter(PromptLibraryStore(self.root).prompts.values()))
        self.assertEqual(prompt["card_name"], "发布前检查名称")
        self.assertEqual(prompt["body"], "发布前检查正文")

    def test_card_can_be_named_and_reset_without_changing_its_body(self):
        body = "第一行自动标题\n第二行正文"
        self.add_prompt(body)
        card = self.page.prompt_list.item(0)
        self.assertEqual(card.data(CARD_NAME_ROLE), "第一行自动标题")
        self.assertIn("第二行正文", card.text())
        self.open_card()
        with patch.object(QInputDialog, "getText", return_value=("发布前检查", True)):
            self.page.rename_button.click()
        self.assertEqual(self.page.body.toPlainText(), body)
        self.page.back_button.click()

        reopened = self.create_page()
        reopened.search.setText("发布前检查")
        self.assertEqual(reopened.prompt_list.count(), 1)
        card = reopened.prompt_list.item(0)
        self.assertEqual(card.data(CARD_NAME_ROLE), "发布前检查")
        self.assertIn("第二行正文", card.text())
        self.assertNotIn("发布前检查", card.text())
        prompt = next(iter(PromptLibraryStore(self.root).prompts.values()))
        self.assertEqual(prompt["card_name"], "发布前检查")
        self.assertEqual(prompt["body"], body)
        reopened.search.clear()

        self.open_card(page=reopened)
        with patch.object(QInputDialog, "getText", return_value=("名称取消", False)):
            reopened.rename_button.click()
        reopened.body.setPlainText("改过的第一行\n第二行正文")
        reopened.back_button.click()
        self.assertEqual(reopened.prompt_list.item(0).data(CARD_NAME_ROLE), "发布前检查")

        self.open_card(page=reopened)
        with patch.object(QInputDialog, "getText", return_value=("", True)):
            reopened.rename_button.click()
        reopened.back_button.click()
        self.assertEqual(reopened.prompt_list.item(0).data(CARD_NAME_ROLE), "改过的第一行")
        prompt = next(iter(PromptLibraryStore(self.root).prompts.values()))
        self.assertEqual(prompt["card_name"], "")
        self.assertEqual(prompt["body"], "改过的第一行\n第二行正文")

    def test_card_renders_its_title_separately_from_the_body_preview(self):
        self.add_prompt("Original\nBody preview")
        cards = self.page.prompt_list
        item = cards.item(0)
        self.qt.processEvents()
        rectangle = cards.visualItemRect(item)
        before = cards.viewport().grab(rectangle).toImage()
        preview = item.text()
        item.setData(CARD_NAME_ROLE, "A visibly different heading")
        after = cards.viewport().grab(rectangle).toImage()
        self.assertEqual(item.text(), preview)
        self.assertNotEqual(after, before)

    def test_card_shows_a_preview_when_a_long_single_line_heading_is_elided(self):
        body = "Review the proposal, verify the evidence, check each date and include the final source."
        self.add_prompt(body)
        cards = self.page.prompt_list
        self.qt.processEvents()
        rect = cards.visualItemRect(cards.item(0))
        with patch.object(_PromptCardDelegate, "_draw_preview", wraps=_PromptCardDelegate._draw_preview) as render:
            cards.viewport().grab(rect)
        self.assertTrue(any(call.args[2] == body for call in render.call_args_list))

    def test_delete_pauses_autosave_and_requires_plain_text_confirmation(self):
        self.add_prompt("第一篇")
        self.add_prompt("删除 <b>内容</b>\n第二篇")
        self.open_card()
        self.page._save_timer.setInterval(100)
        self.page.body.setPlainText("删除前的更改")
        confirmation = []

        def cancel(dialog):
            QTest.qWait(160)
            stored = next(reversed(PromptLibraryStore(self.root).prompts.values()))
            confirmation.append((dialog.textFormat(), stored["body"]))
            return QMessageBox.StandardButton.No

        with patch.object(QMessageBox, "exec", cancel):
            self.page.delete_button.click()
        self.assertEqual(confirmation, [(Qt.TextFormat.PlainText, "删除 <b>内容</b>\n第二篇")])
        self.assertEqual(self.page.body.toPlainText(), "删除前的更改")
        self.assertTrue(self.page._save_timer.isActive())

        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            self.page.delete_button.click()
        reopened = self.create_page()
        self.assertEqual(reopened.prompt_list.count(), 1)
        self.open_card(page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "第一篇")

    def test_two_store_instances_preserve_other_records(self):
        first = PromptLibraryStore(self.root)
        second = PromptLibraryStore(self.root)
        first.update("one", {"title": "甲", "body": ""}, expected=None)
        second.update("two", {"title": "乙", "body": ""}, expected=None)
        first.update("one", None, expected=first.prompts["one"])
        self.assertEqual(PromptLibraryStore(self.root).prompts, {"two": {"title": "乙", "body": ""}})

    def test_autosave_uses_only_body_and_opening_empty_draft_creates_no_card(self):
        self.add_prompt("")
        self.assertEqual(self.page.prompt_list.count(), 0)
        snapshot = self.root / "prompt-library.json"
        self.assertFalse(snapshot.exists())
        self.page._save_timer.setInterval(100)
        self.add_prompt("尚在输入", return_to_library=False)
        self.assertFalse(snapshot.exists())
        self.page.body.setPlainText("完成的正文\n第二行")
        QTest.qWait(250)
        self.assertEqual(list(PromptLibraryStore(self.root).prompts.values()), [{
            "title": "未命名提示词", "body": "完成的正文\n第二行", "body_only": True,
        }])
        self.assertTrue(self.page.editor_view.isVisible())
        reopened = self.create_page()
        self.open_card(page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "完成的正文\n第二行")

    def test_legacy_title_only_can_be_edited_or_cleared_without_resurrecting_title(self):
        store = PromptLibraryStore(self.root)
        store.update("legacy", {"title": "旧版只有标题", "body": ""}, expected=None)
        store.update("both", {"title": "旧标题", "body": "实际正文\n第二行"}, expected=None)
        before = store.path.read_bytes()
        page = self.create_page()
        self.assertEqual(page.prompt_list.item(0).data(CARD_NAME_ROLE), "旧标题")
        self.assertEqual(page.prompt_list.item(1).data(CARD_NAME_ROLE), "旧版只有标题")
        self.open_card(0, page=page)
        self.assertEqual(page.body.toPlainText(), "实际正文\n第二行")
        page.back_button.click()
        self.open_card(1, page=page)
        self.assertEqual(page.body.toPlainText(), "旧版只有标题")
        QTest.qWait(700)
        page.back_button.click()
        self.assertEqual(store.path.read_bytes(), before)

        self.open_card(1, page=page)
        page.body.clear()
        page.back_button.click()
        updated = PromptLibraryStore(self.root).prompts
        self.assertEqual(updated["legacy"], {"title": "旧版只有标题", "body": "", "body_only": True})
        self.assertEqual(updated["both"], {"title": "旧标题", "body": "实际正文\n第二行"})
        reopened = self.create_page()
        empty = [i for i in range(reopened.prompt_list.count()) if reopened.prompt_list.item(i).data(Qt.ItemDataRole.UserRole) == "legacy"]
        self.assertEqual(len(empty), 1)
        self.open_card(empty[0], page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "")

    def test_renaming_legacy_title_only_preserves_its_actual_prompt(self):
        store = PromptLibraryStore(self.root)
        store.update("legacy", {"title": "旧提示词实际内容", "body": ""}, expected=None)
        page = self.create_page()
        self.open_card(page=page)
        with patch.object(QInputDialog, "getText", return_value=("新的卡片名称", True)):
            page.rename_button.click()
        page.back_button.click()

        reopened = self.create_page()
        self.assertEqual(reopened.prompt_list.item(0).data(CARD_NAME_ROLE), "新的卡片名称")
        self.open_card(page=reopened)
        self.assertEqual(reopened.body.toPlainText(), "旧提示词实际内容")
        reopened.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "旧提示词实际内容")
        self.qt.clipboard().clear()

    def test_concurrent_rename_preserves_other_windows_body_draft(self):
        self.add_prompt("原始正文")
        self.open_card()
        other_page = self.create_page()
        self.open_card(page=other_page)
        original_id = next(iter(PromptLibraryStore(self.root).prompts))

        other_page.body.setPlainText("另一个窗口的新正文")
        with patch.object(QInputDialog, "getText", return_value=("新卡片名称", True)):
            self.page.rename_button.click()
        self.assertTrue(self.page.flush())
        self.assertTrue(other_page.flush())
        prompts = PromptLibraryStore(self.root).prompts
        self.assertEqual(prompts[original_id]["card_name"], "新卡片名称")
        self.assertEqual(prompts[original_id]["body"], "原始正文")
        self.assertIn("冲突副本", other_page.status.text())
        self.assertEqual([row["body"] for key, row in prompts.items() if key != original_id], ["另一个窗口的新正文"])

    def test_concurrent_edit_preserves_both_versions(self):
        self.add_prompt("初稿")
        self.open_card()
        other_page = self.create_page()
        self.open_card(page=other_page)
        original_id = next(iter(PromptLibraryStore(self.root).prompts))
        self.page.body.setPlainText("第一个窗口的更新")
        self.assertTrue(self.page.flush())
        other_page.body.setPlainText("第二个窗口的更新")
        self.assertTrue(other_page.flush())
        self.assertIn("另存为冲突副本", other_page.status.text())
        self.assertEqual(other_page.body.toPlainText(), "第二个窗口的更新")
        prompts = PromptLibraryStore(self.root).prompts
        self.assertEqual(prompts[original_id]["body"], "第一个窗口的更新")
        self.assertEqual({value["body"] for value in prompts.values()}, {"第一个窗口的更新", "第二个窗口的更新"})

    def test_stale_edit_after_external_delete_does_not_resurrect_original(self):
        self.add_prompt("原始正文")
        self.open_card()
        other_page = self.create_page()
        self.open_card(page=other_page)
        original_id = next(iter(PromptLibraryStore(self.root).prompts))
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            self.page.delete_button.click()
        other_page.body.setPlainText("仍需保留的编辑")
        self.assertTrue(other_page.flush())
        prompts = PromptLibraryStore(self.root).prompts
        self.assertNotIn(original_id, prompts)
        self.assertEqual([row["body"] for row in prompts.values()], ["仍需保留的编辑"])

    def test_delete_from_stale_window_preserves_latest_version_and_local_draft(self):
        self.add_prompt("初稿")
        self.open_card()
        other_page = self.create_page()
        self.open_card(page=other_page)
        self.page.body.setPlainText("外部更新")
        self.assertTrue(self.page.flush())
        other_page.body.setPlainText("本地草稿")
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            other_page.delete_button.click()
        self.assertIn("冲突副本", other_page.status.text())
        self.assertEqual({row["body"] for row in PromptLibraryStore(self.root).prompts.values()}, {"外部更新", "本地草稿"})

    def test_search_retains_focus_until_opening_and_query_survives_edits(self):
        self.add_prompt("可搜索的正文中有 Needle 字样")
        self.add_prompt("其他正文")
        self.page.search.setFocus()
        QTest.keyClicks(self.page.search, "NEEDLE")
        self.assertTrue(self.page.search.hasFocus())
        self.assertTrue(self.page.library_view.isVisible())
        self.assertEqual(self.page.prompt_list.count(), 1)
        QTest.keyClick(self.page.search, Qt.Key.Key_Return)
        self.assertTrue(self.page.editor_view.isVisible())
        self.assertTrue(self.page.body.hasFocus())
        self.assertEqual(self.page.body.toPlainText(), "可搜索的正文中有 Needle 字样")
        self.page.body.setPlainText("更新但仍包含 Needle")
        self.page.back_button.click()
        self.assertEqual(self.page.search.text(), "NEEDLE")
        self.assertEqual(self.page.prompt_list.count(), 1)
        self.page.prompt_list.itemActivated.emit(self.page.prompt_list.item(0))
        self.assertTrue(self.page.body.hasFocus())
        self.assertEqual(self.page.body.toPlainText(), "更新但仍包含 Needle")
