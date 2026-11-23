"""Normal Windows launch paths for the desktop assistant profiles."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ai_assistants as core


class DesktopLauncherTests(unittest.TestCase):
    def test_desktop_profiles_preserve_cli_data_keys(self):
        self.assertEqual(tuple(core.DESKTOP_ASSISTANTS), ("codex", "antigravity", "claude_desktop", "deepseek"))
        self.assertIn("gemini", core.default_settings()["profiles"])
        self.assertIn("claude", core.default_settings()["profiles"])

    def test_standard_deepseek_executable_precedes_start_menu_entry(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "_windows_query") as query:
            local = Path(folder)
            executable = local / "Programs/DeepSeek Harness/DeepSeek Harness.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": str(local / "program-files")}):
                self.assertEqual(core.detect_program("deepseek"), str(executable.resolve()))
            query.assert_not_called()

    def test_legacy_claude_chooses_latest_executable_version_numerically(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "_windows_query") as query:
            local = Path(folder)
            old = local / "AnthropicClaude/app-1.9.0/Claude.exe"
            newest = local / "AnthropicClaude/app-1.10.0/Claude.exe"
            for executable in (old, newest):
                executable.parent.mkdir(parents=True)
                executable.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": str(local / "program-files")}):
                self.assertEqual(core.detect_program("claude_desktop"), str(newest.resolve()))
            query.assert_not_called()

    def test_start_menu_targets_match_known_installations_only(self):
        registered = ["electron.app.Claude", "CLAUDE_PZS8SXRJXFJJC!CLAUDE", "com.deepseek.dsh",
                      "com.deepseek.unofficial", "Codex++"]
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "_windows_query", return_value=registered):
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": folder}):
                claude = core.detect_program("claude_desktop")
                deepseek = core.detect_program("deepseek")
        self.assertEqual(claude, r"shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude")
        self.assertEqual(deepseek, r"shell:AppsFolder\com.deepseek.dsh")
        self.assertTrue(core.is_shell_program("claude_desktop", claude))
        self.assertTrue(core.is_shell_program("deepseek", deepseek))
        self.assertFalse(core.is_shell_program("deepseek", claude))
        self.assertFalse(core.is_shell_program("deepseek", deepseek + " --flag"))

    @unittest.skipUnless(sys.platform == "win32", "Windows Shell activation")
    def test_registered_launch_uses_windows_shell_without_process_overrides(self):
        for name, program in (
            ("claude_desktop", r"shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude"),
            ("deepseek", r"shell:AppsFolder\com.deepseek.dsh"),
        ):
            profile = {"program": program, "mode": "custom", "proxy": "", "args": ["--example"], "cwd": "missing"}
            with self.subTest(name=name), patch.object(core.os, "startfile") as activation, \
                    patch.object(core.subprocess, "Popen") as launch:
                self.assertIsNone(core.launch_assistant(name, profile, root=Path(".")))
                activation.assert_called_once_with(program)
                launch.assert_not_called()

    def test_direct_executable_keeps_working_directory_and_process_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executable = root / "Application with spaces.exe"
            executable.touch()
            for name in ("claude_desktop", "deepseek"):
                profile = core.default_settings()["profiles"][name]
                profile.update(program=str(executable), cwd=folder, args=['a&b "literal"'])
                with self.subTest(name=name), patch.object(core.subprocess, "Popen") as launch:
                    launch.return_value.pid = 123
                    self.assertEqual(core.launch_assistant(name, profile, root=root), 123)
                command, = launch.call_args.args
                self.assertEqual(command[:2], [str(executable), 'a&b "literal"'])
                self.assertEqual(launch.call_args.kwargs["cwd"], folder)
                self.assertEqual(launch.call_args.kwargs["env"]["HTTPS_PROXY"], profile["proxy"])
                self.assertIn("--proxy-server=" + profile["proxy"], command)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_legacy_codex_program_and_arguments_survive_desktop_profile_save(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = core.AssistantStore(root)
            legacy = {"desktop": False, "program": "codex.cmd", "args": ["--legacy"]}
            store.data["profiles"]["codex"].update(legacy)
            store.save(store.data)
            migrated = core.AssistantStore(root)
            self.assertEqual(migrated.data["profiles"]["codex_cli"], migrated.data["profiles"]["codex"])
            migrated.data["profiles"]["codex"].update(desktop=True, program="Codex.exe", args=[])
            migrated.save(migrated.data)
            reloaded = core.AssistantStore(root).data["profiles"]
            self.assertEqual(reloaded["codex"]["program"], "Codex.exe")
            for key, value in legacy.items():
                self.assertEqual(reloaded["codex_cli"][key], value)
