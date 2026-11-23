"""Windows startup settings use a fake registry throughout these tests."""
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import desktop_settings as settings


class MemoryRegistry:
    HKEY_CURRENT_USER = "HKCU"
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self):
        self.values = {"OtherApp": ("other fixture", self.REG_SZ)}
        self.writes = []
        self.fail_writes = False

    def OpenKey(self, root, subkey, reserved, access):
        assert (root, subkey, reserved) == (self.HKEY_CURRENT_USER, settings.STARTUP_KEY, 0)
        assert access in (self.KEY_QUERY_VALUE, self.KEY_SET_VALUE)
        return nullcontext(self.values)

    def CreateKeyEx(self, root, subkey, reserved, access):
        assert access == self.KEY_SET_VALUE
        return self.OpenKey(root, subkey, reserved, access)

    def QueryValueEx(self, key, name):
        if name not in key:
            raise FileNotFoundError(name)
        return key[name]

    def SetValueEx(self, key, name, reserved, kind, value):
        assert reserved == 0
        if self.fail_writes:
            raise PermissionError("fixture write refused")
        key[name] = (value, kind)
        self.writes.append(("set", name))

    def DeleteValue(self, key, name):
        if name not in key:
            raise FileNotFoundError(name)
        del key[name]
        self.writes.append(("delete", name))


class WindowsStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-startup-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source_launcher = self.root / "Omini Duck & 测试" / "app.py"
        self.registry = MemoryRegistry()
        registry_patch = patch.object(settings, "winreg", self.registry)
        registry_patch.start()
        self.addCleanup(registry_patch.stop)

    def page(self, tray_available=True):
        page = settings.DesktopSettingsPage(self.root, source_launcher=self.source_launcher,
                                            tray_available=tray_available)
        self.addCleanup(page.deleteLater)
        return page

    def test_frozen_command_quotes_packaged_executable(self):
        executable = self.root / "Omini Duck" / "Omini工具箱.exe"
        with patch.object(sys, "executable", str(executable)), patch.object(sys, "frozen", True, create=True):
            self.assertEqual(settings.startup_command(self.source_launcher), f'"{executable}" --startup')

    def test_source_startup_quotes_paths_and_prefers_pythonw_in_same_environment(self):
        executable = self.root / "My venv" / "Scripts" / "python.exe"
        executable.parent.mkdir(parents=True)
        windowed = executable.with_name("pythonw.exe")
        with patch.object(sys, "executable", str(executable)), patch.object(sys, "frozen", False, create=True):
            self.assertEqual(settings.startup_command(self.source_launcher),
                             f'"{executable}" "{self.source_launcher}" --startup')
            windowed.touch()
            self.assertEqual(settings.startup_command(self.source_launcher),
                             f'"{windowed}" "{self.source_launcher}" --startup')

    def test_clicks_register_opt_in_and_remember_tray_choice(self):
        page = self.page()
        self.assertTrue(page.autostart_checkbox.isEnabled())
        self.assertFalse(page.autostart_checkbox.isChecked())
        self.assertFalse(page.minimized_checkbox.isEnabled())
        self.assertFalse(settings.startup_minimized(self.root))
        self.assertEqual(self.registry.writes, [])
        self.assertFalse((self.root / "startup-settings.json").exists())

        page.autostart_checkbox.click()
        self.assertTrue(page.autostart_checkbox.isChecked())
        self.assertEqual(self.registry.values[settings.STARTUP_VALUE],
                         (settings.startup_command(self.source_launcher), self.registry.REG_SZ))
        self.assertTrue(page.minimized_checkbox.isEnabled())
        self.assertFalse(settings.startup_minimized(self.root))

        page.minimized_checkbox.click()
        self.assertTrue(settings.startup_minimized(self.root))
        page.autostart_checkbox.click()
        self.assertNotIn(settings.STARTUP_VALUE, self.registry.values)
        self.assertIn("OtherApp", self.registry.values)
        self.assertFalse(page.minimized_checkbox.isEnabled())
        self.assertTrue(settings.startup_minimized(self.root))
        self.assertEqual(self.registry.writes, [("set", settings.STARTUP_VALUE), ("delete", settings.STARTUP_VALUE)])
        restored = self.page()
        self.assertTrue(restored.minimized_checkbox.isChecked())
        restored.autostart_checkbox.click()
        self.assertTrue(restored.minimized_checkbox.isEnabled())

    def test_existing_registration_detects_unavailable_tray_or_other_copy(self):
        self.registry.values[settings.STARTUP_VALUE] = (r'"C:\Other Copy\Omini工具箱.exe" --startup',
                                                        self.registry.REG_SZ)
        page = self.page(tray_available=False)
        self.assertTrue(page.autostart_checkbox.isChecked())
        self.assertFalse(page.minimized_checkbox.isEnabled())
        self.assertIn("其他位置", page.status.text())
        self.assertEqual(self.registry.writes, [])
        self.registry.values.pop(settings.STARTUP_VALUE)
        page.refresh()
        self.assertFalse(page.autostart_checkbox.isChecked())
        self.assertFalse(page.minimized_checkbox.isEnabled())
        self.assertEqual(self.registry.writes, [])

    def test_failed_registration_rolls_back_checkbox_and_long_path_is_rejected(self):
        page = self.page()
        self.registry.fail_writes = True
        page.autostart_checkbox.click()
        self.assertFalse(page.autostart_checkbox.isChecked())
        self.assertIn("保存开机自启设置失败", page.status.text())
        self.registry.fail_writes = False
        with patch.object(settings, "startup_command", return_value="x" * 261):
            page.autostart_checkbox.click()
        self.assertFalse(page.autostart_checkbox.isChecked())
        self.assertIn("路径过长", page.status.text())
        self.assertEqual(self.registry.writes, [])

    def test_invalid_settings_file_does_not_request_tray_startup(self):
        saved = self.root / "startup-settings.json"
        for contents in ("{", "[]", '{"start_minimized": "true"}'):
            with self.subTest(contents=contents):
                saved.write_text(contents, encoding="utf-8")
                self.assertFalse(settings.startup_minimized(self.root))


if __name__ == "__main__":
    unittest.main()
