"""OminiDesk device bookmarks and selection in the connection form."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QLineEdit

from device_pages import OminiDeskPage
from remote_devices import RemoteDevices


class RemoteDevicesTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.store = RemoteDevices(self.root)

    def test_device_ids_and_names_persist_without_other_fields(self):
        self.assertEqual(self.store.load(), {})
        self.store.update(" 0012 345678901234 ", "  家里电脑  ")
        self.store.update("Office-PC", "")
        reopened = RemoteDevices(self.root)
        self.assertEqual(reopened.load(), {"0012345678901234": "家里电脑", "Office-PC": ""})
        self.assertEqual(json.loads(self.store.path.read_text(encoding="utf-8")), reopened.load())
        reopened.update("Office-PC", "办公电脑")
        reopened.update("0012345678901234", None)
        self.assertEqual(self.store.load(), {"Office-PC": "办公电脑"})

    def test_invalid_input_and_unreadable_file_leave_existing_data_untouched(self):
        self.store.update("123456789", "第一台")
        original = self.store.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.update("rustdesk://not-an-id", "")
        with self.assertRaises(ValueError):
            self.store.update("123456789", "换\n行")
        self.assertEqual(self.store.path.read_bytes(), original)

        damaged = b'{broken'
        self.store.path.write_bytes(damaged)
        with self.assertRaisesRegex(ValueError, "原文件已保留"):
            self.store.update("123456789", "第二台")
        self.assertEqual(self.store.path.read_bytes(), damaged)


class RemoteDevicesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_add_select_rename_and_remove_update_the_local_device_list(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            backend = Mock()
            with patch("device_pages.RemoteDesktop", return_value=backend):
                page = OminiDeskPage(path)
            try:
                self.assertEqual(page.saved_device_list.count(), 0)
                self.assertTrue(page.add_device_button.isEnabled())
                self.assertFalse(page.rename_device_button.isEnabled())

                def submit(dialog):
                    device_id, name = dialog.findChildren(QLineEdit)
                    device_id.setText("1234567890123456")
                    name.setText("家里电脑")
                    return QDialog.DialogCode.Accepted

                with patch.object(QDialog, "exec", new=submit):
                    page.add_device_button.click()
                self.assertEqual(page.saved_device_list.count(), 1)
                self.assertEqual(page.peer_id.text(), "1234567890123456")

                page.peer_id.clear()
                page.saved_device_list.setCurrentRow(-1)
                page.saved_device_list.setCurrentRow(0)
                self.assertEqual(page.peer_id.text(), "1234567890123456")
                backend.session_request.assert_not_called()

                with patch.object(QInputDialog, "getText", return_value=("办公电脑", True)):
                    page.rename_device_button.click()
                self.assertEqual(RemoteDevices(path).load(), {"1234567890123456": "办公电脑"})
                page.remove_device_button.click()
                self.assertEqual(RemoteDevices(path).load(), {})
                self.assertFalse(page.remove_device_button.isEnabled())
            finally:
                page.stop()
                page.deleteLater()
                self.qt.processEvents()


if __name__ == "__main__":
    unittest.main()
