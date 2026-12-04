"""Normal Windows launch paths for the desktop assistant profiles."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import ai_assistants as core


class DesktopLauncherTests(unittest.TestCase):
    CODEX_ID = "OpenAI.Codex_2p2nqsd0c76g0!App"
    CLAUDE_ID = "Claude_pzs8sxrjxfjjc!Claude"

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

    def test_antigravity_finds_standard_per_user_and_machine_installations(self):
        for location in ("local/Programs/Antigravity/Antigravity.exe",
                         "local/Google/Antigravity/Antigravity.exe",
                         "machine/Google/Antigravity/Antigravity.exe",
                         "local/Programs/Antigravity IDE/Antigravity IDE.exe"):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                executable = root / location
                executable.parent.mkdir(parents=True)
                executable.touch()
                environment = {"LOCALAPPDATA": str(root / "local"), "ProgramFiles": str(root / "machine"),
                               "ProgramFiles(x86)": "", "ProgramW6432": "", "PATH": ""}
                with patch.dict(os.environ, environment), patch.object(core, "_windows_query") as query:
                    self.assertEqual(core.detect_program("antigravity", desktop=True), str(executable.resolve()))
                    self.assertTrue(core.valid_desktop_program("antigravity", str(executable)))
                query.assert_not_called()

    def test_antigravity_reads_uninstall_display_icon_and_install_location(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            installation = root / "Custom apps, managed" / "App"
            installation.mkdir(parents=True)
            executable = installation / "Antigravity.exe"
            executable.touch()
            updater = installation / "Update.exe"
            updater.touch()
            environment = {"LOCALAPPDATA": str(root / "local"), "ProgramFiles": str(root / "machine"),
                           "ProgramFiles(x86)": "", "ProgramW6432": "", "PATH": ""}
            for record in (f'icon\t"{executable}", -32', f"icon\t{executable},0", f"location\t{installation}"):
                with self.subTest(record=record), patch.dict(os.environ, environment), \
                        patch.object(core, "_windows_query", return_value=[f"icon\t{updater},0", record]) as query:
                    self.assertEqual(core.detect_program("antigravity", desktop=True), str(executable.resolve()))
                    self.assertIn("CurrentVersion\\Uninstall", query.call_args.args[0])

    def test_antigravity_path_selects_gui_with_resources_and_skips_cli_and_updater(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cli = root / "agy" / "bin"
            updater = root / "Updater"
            desktop = root / "Desktop App"
            for directory in (cli, updater, desktop):
                directory.mkdir(parents=True)
            (cli / "Antigravity.exe").touch()
            (cli / "agy.exe").touch()
            (updater / "Update.exe").touch()
            executable = desktop / "Antigravity.exe"
            executable.touch()
            (desktop / "resources").mkdir()
            (desktop / "resources/app.asar").touch()
            environment = {"LOCALAPPDATA": folder, "ProgramFiles": folder, "ProgramFiles(x86)": "", "ProgramW6432": "",
                           "PATH": os.pathsep.join(map(str, (cli, updater, desktop)))}
            with patch.dict(os.environ, environment), patch.object(core, "_windows_query", return_value=[]):
                self.assertEqual(core.detect_program("antigravity", desktop=True), str(executable.resolve()))
                executable.unlink()
                self.assertEqual(core.detect_program("antigravity", desktop=True), "")
                manual = root / "手动选定.exe"
                manual.touch()
                self.assertTrue(core.valid_desktop_program("antigravity", str(manual)))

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

    def test_store_manifest_selects_codex_and_claude_graphical_executables(self):
        for name, filename, app_id in (("codex", "ChatGPT.exe", self.CODEX_ID),
                                        ("claude_desktop", "Claude.exe", self.CLAUDE_ID)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                local = Path(folder)
                executable = local / "Store Application/app" / filename
                executable.parent.mkdir(parents=True)
                executable.touch()
                with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": folder}), \
                        patch.object(core, "_windows_query", return_value=[app_id, str(executable)]) as query:
                    self.assertEqual(core.detect_program(name, desktop=True), str(executable.resolve()))
                command, = query.call_args.args
                self.assertIn("Get-AppxPackageManifest", command)
                self.assertIn(app_id.split("!")[0], command)

    def test_codex_path_skips_cli_executables_and_windows_aliases(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder)
            aliases = local / "Microsoft/WindowsApps"
            bundled_cli = local / "Store Application/app/resources"
            plain_cli = local / "standalone-cli"
            desktop = local / "desktop"
            for directory in (aliases, bundled_cli, plain_cli, desktop):
                directory.mkdir(parents=True)
                (directory / "Codex.exe").touch()
            resources = desktop / "resources"
            resources.mkdir()
            (resources / "app.asar").touch()
            windows = {"LOCALAPPDATA": folder, "ProgramFiles": folder,
                       "PATH": os.pathsep.join(map(str, (aliases, bundled_cli, plain_cli, desktop)))}
            with patch.dict(os.environ, windows), patch.object(core, "_windows_query", return_value=[]):
                self.assertEqual(core.detect_program("codex", desktop=True), str((desktop / "Codex.exe").resolve()))
                self.assertFalse(core.valid_desktop_program("codex", str(aliases / "Codex.exe")))
                self.assertFalse(core.valid_desktop_program("codex", str(bundled_cli / "Codex.exe")))

    @unittest.skipUnless(sys.platform == "win32", "Windows app execution alias")
    def test_codex_store_alias_replaces_saved_store_targets_in_all_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            family = self.CODEX_ID.split("!")[0]
            alias = root / "Microsoft/WindowsApps" / family / "chatgpt-desktop.exe"
            alias.parent.mkdir(parents=True)
            alias.touch()
            stale_program = root / f"OpenAI.Codex_1.0.0.0_x64__{family.split('_')[-1]}" / "app/ChatGPT.exe"
            shell = "shell:AppsFolder\\" + self.CODEX_ID
            profile = {**core.default_settings()["profiles"]["codex"], "desktop": True, "cwd": folder}
            api = {"api_key": "api-fixture-key", "base_url": "https://example.test/v1", "model": "test-model"}
            pool = {"api_key": "pool-fixture-key", "port": 12345, "model": "test-model"}
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": folder}), \
                    patch.object(core, "_codex_store_alias", return_value=alias), \
                    patch.object(core.subprocess, "Popen") as launch, \
                    patch.object(core.os, "startfile") as activate:
                self.assertEqual(core.detect_program("codex", desktop=True), str(alias))
                self.assertTrue(core.valid_desktop_program("codex", str(stale_program), registered=True))
                self.assertTrue(core.valid_desktop_program("codex", shell, registered=True))
                for program, mode, home, options in (
                    (shell, "official", "codex-official", {"codex_profile_id": "official-" + "a" * 32}),
                    (str(stale_program), "api", "codex-api", {"codex_api": api}),
                    (str(alias), "pool", "codex-pool", {"pool": pool}),
                ):
                    with self.subTest(mode=mode):
                        core.launch_assistant("codex", {**profile, "program": program}, root=root,
                                              codex_mode=mode, **options)
                        self.assertEqual(launch.call_args.args[0][0], str(alias))
                        environment = launch.call_args.kwargs["env"]
                        self.assertEqual(Path(environment["CODEX_HOME"]).relative_to(root).parts[0], home)
                        self.assertEqual(environment["HTTPS_PROXY"], profile["proxy"])
                        self.assertEqual(launch.call_args.kwargs["cwd"], folder)
                        if mode == "api":
                            self.assertEqual(environment["OMINI_CODEX_API_KEY"], api["api_key"])
                        if mode == "pool":
                            self.assertEqual(environment["OMINI_CODEX_POOL_KEY"], pool["api_key"])
                activate.assert_not_called()

    def test_saved_manual_path_and_registered_store_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder)
            executable = local / "用户选择的桌面客户端.EXE"
            executable.touch()
            shell = "shell:AppsFolder\\" + self.CODEX_ID
            windows = {"LOCALAPPDATA": folder, "ProgramFiles": folder, "PATH": ""}
            with patch.dict(os.environ, windows), patch.object(core, "_windows_query", return_value=[]) as query:
                self.assertTrue(core.valid_desktop_program("codex", str(executable), registered=True))
                self.assertFalse(core.valid_desktop_program("codex", str(local / "uninstalled.exe")))
                self.assertTrue(core.valid_desktop_program("codex", shell))
                self.assertFalse(core.valid_desktop_program("claude_desktop", shell))
                query.assert_not_called()
                self.assertFalse(core.valid_desktop_program("codex", shell, registered=True))
                query.side_effect = lambda command: [self.CODEX_ID] if "Get-AppxPackageManifest" in command else []
                self.assertTrue(core.valid_desktop_program("codex", shell, registered=True))
                self.assertEqual(core.detect_program("codex", desktop=True), shell)

    def test_start_menu_targets_match_known_installations_only(self):
        registered = ["electron.app.Claude", "CLAUDE_PZS8SXRJXFJJC!CLAUDE", "com.deepseek.dsh",
                      "com.deepseek.unofficial", "Codex++"]
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "_windows_query", return_value=registered):
            with patch.dict(os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": folder, "PATH": ""}):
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

    @unittest.skipUnless(sys.platform == "win32", "Windows Store launch")
    def test_named_official_launch_keeps_isolated_environment_on_store_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executable = root / "OpenAI.Codex_1.0.0.0_x64__2p2nqsd0c76g0/app/ChatGPT.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            shell = "shell:AppsFolder\\" + self.CODEX_ID
            profile = core.default_settings()["profiles"]["codex"]
            profile.update(program=str(executable), desktop=True, cwd=folder)
            profile_id = "official-" + "a" * 32
            with patch.object(core, "_codex_store_alias", return_value=None), \
                    patch("codex_environments.codex_child_environment", return_value={}) as child, \
                    patch.object(core.subprocess, "Popen", side_effect=PermissionError), \
                    patch.object(core, "_registered_desktop_program", return_value=shell), \
                    patch.object(core.os, "startfile") as activate:
                with self.assertRaisesRegex(ValueError, "Microsoft Store"):
                    core.launch_assistant("codex", profile, root=root, codex_mode="official", codex_profile_id=profile_id)
                self.assertEqual(child.call_args.kwargs, {"profile_id": profile_id})
                with self.assertRaisesRegex(ValueError, "官方环境的默认配置"):
                    core.launch_assistant("codex", {**profile, "program": shell}, root=root,
                                          codex_mode="official", codex_profile_id=profile_id)
                activate.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows Store launch")
    def test_claude_store_fallback_preserves_requested_proxy_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executable = root / "Claude_1.0.0.0_x64__pzs8sxrjxfjjc/app/Claude.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            shell = "shell:AppsFolder\\" + self.CLAUDE_ID
            profile = core.default_settings()["profiles"]["claude_desktop"]
            profile.update(program=str(executable), cwd=folder)
            with patch.object(core.subprocess, "Popen", side_effect=PermissionError), \
                    patch.object(core, "_registered_desktop_program", return_value=shell), \
                    patch.object(core.os, "startfile") as activate:
                with self.assertRaisesRegex(ValueError, "继承工具箱启动环境"):
                    core.launch_assistant("claude_desktop", profile, root=root)
                activate.assert_not_called()
                self.assertIsNone(core.launch_assistant("claude_desktop", {**profile, "mode": "inherit"}, root=root))
                activate.assert_called_once_with(shell)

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


    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_antigravity_detection_keeps_a_program_chosen_while_waiting(self):
        from PySide6.QtWidgets import QApplication, QFileDialog

        from ai_assistants_page import AiAssistantsPage

        qt = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            detected = str(root / "detected" / "Antigravity.exe")
            chosen = str(root / "chosen" / "Antigravity.exe")
            page = AiAssistantsPage(root)
            try:
                profile = page.profiles["antigravity"]
                with patch.object(page, "run_action") as schedule, \
                        patch("ai_assistants_page.detect_program", return_value=detected), \
                        patch.object(QFileDialog, "getOpenFileName", return_value=(chosen, "*.exe")):
                    profile.detect_button.click()
                    detect, completed = schedule.call_args.args
                    profile.choose_program()
                    status = profile.status.text()
                    completed(detect(None))
                    self.assertEqual(profile.program.text(), chosen)
                    self.assertEqual(profile.status.text(), status)

                    profile.detect_button.click()
                    detect, completed = schedule.call_args.args
                    completed(detect(None))
                    self.assertEqual(profile.program.text(), detected)
            finally:
                page.stop()
                page.close()
                page.deleteLater()
                qt.processEvents()

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_antigravity_tray_applies_plain_restore_policy_to_saved_profile(self):
        from PySide6.QtWidgets import QApplication

        from ai_assistants_page import AiAssistantsPage

        qt = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executable = root / "Antigravity.exe"
            executable.touch()
            page = AiAssistantsPage(root)
            try:
                route = page.launch_route("antigravity")
                page.codex_store.data["last_launch"] = route
                page.store.data["profiles"]["antigravity"].update(
                    program=str(executable), cwd=folder, args=["--saved"]
                )
                page.profiles["antigravity"].args.setPlainText("--draft")
                for enabled, clean, should_restore in (
                    (True, False, True), (True, True, False), (False, False, False)
                ):
                    settings = page.antigravity_plugin_store.data
                    settings["restore_clean_on_plain_launch"] = enabled
                    with self.subTest(enabled=enabled, clean=clean), \
                            patch("ai_assistants_page.inspect_antigravity_host_integrity",
                                  return_value={"found": True, "clean": clean}) as inspect, \
                            patch("ai_assistants_page.restore_antigravity_plugin") as restore, \
                            patch.object(page.antigravity_plugin_controls, "refresh_status"), \
                            patch.object(page, "run_action", return_value=True) as schedule, \
                            patch.object(page, "start_launch", return_value=True) as launch:
                        self.assertTrue(page.launch_from_tray(route))
                        if enabled:
                            inspect.assert_called_once_with(str(executable))
                        else:
                            inspect.assert_not_called()
                        if should_restore:
                            launch.assert_not_called()
                            schedule.assert_called_once()
                            restore_step, restored = schedule.call_args.args
                            worker = Mock()
                            result = restore_step(worker)
                            restore.assert_called_once_with(
                                root, str(executable), settings=settings, restore_all=True,
                                progress=worker.progress.emit,
                            )
                            restored(result)
                        else:
                            schedule.assert_not_called()
                            restore.assert_not_called()
                        launch.assert_called_once()
                        actual_route, target, profile = launch.call_args.args
                        self.assertEqual(actual_route, route)
                        self.assertEqual(target["assistant"], "antigravity")
                        self.assertEqual(profile["program"], str(executable))
                        self.assertEqual(profile["args"], ["--saved"])
            finally:
                page.stop()
                page.close()
                page.deleteLater()
                qt.processEvents()
