"""Codex launch scopes, protected configuration, and native fallback."""
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import ai_assistants
from assistant_data import read_protected, write_protected
from codex_environments import (
    API_ENV_KEY, DEFAULT_API_ID, DEFAULT_OFFICIAL_ID, CodexEnvironmentStore,
    _codex_desktop_running, launch_codex, launch_primary_codex, validate_codex_api,
)


API = {"base_url": "https://gateway.example.test/v1/responses",
       "model": "gateway/coding-model:latest", "api_key": "fixture-direct-key"}
WINDOWS_CODEX = r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App"


class CodexEnvironmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-codex-modes-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.program = self.root / "Codex.exe"
        self.program.write_bytes(b"MZ fixture")
        self.profile = {"program": str(self.program), "cwd": str(self.root), "mode": "inherit",
                        "args": [], "desktop": False}
        process_guard = patch("codex_environments._codex_desktop_running", return_value=False)
        self.desktop_running = process_guard.start()
        self.addCleanup(process_guard.stop)

    def test_api_accepts_responses_base_urls_and_rejects_embedded_credentials(self):
        self.assertEqual(validate_codex_api(API)["base_url"], "https://gateway.example.test/v1")
        self.assertEqual(validate_codex_api({**API, "base_url": "http://192.168.1.10:8020"})["base_url"],
                         "http://192.168.1.10:8020/v1")
        for endpoint in ("https://user:password@gateway.example.test/v1",
                         "https://gateway.example.test/v1?apikey=secret", "https://example.test/v1#fragment",
                         "https://gateway.example.test/v1/fixture-direct-key",
                         r"https://gateway.example.test\evil.test/v1", "ftp://gateway.example.test/v1"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                validate_codex_api({**API, "base_url": endpoint})
        with self.assertRaises(ValueError):
            validate_codex_api({**API, "api_key": "Bearer fixture-key"})
        with self.assertRaises(ValueError):
            validate_codex_api({**API, "model": "spaces not allowed"})

    def test_fresh_account_lists_have_no_implicit_configurations(self):
        store = CodexEnvironmentStore(self.root)
        self.assertFalse(store.path.exists())
        self.assertEqual(store.data["selected"], "official")
        self.assertEqual(store.data["api_profiles"], {})
        self.assertEqual(store.data["official_profiles"], {})
        self.assertEqual(store.data["selected_api"], "")
        self.assertEqual(store.data["selected_official"], "")
        self.assertIsNone(store.resolve_route(f"codex/api/{DEFAULT_API_ID}"))
        self.assertIsNone(store.resolve_route(f"codex/official/{DEFAULT_OFFICIAL_ID}"))

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_saved_gateway_credentials_are_protected(self):
        store = CodexEnvironmentStore(self.root)
        self.assertEqual(store.data["selected"], "official")
        data = {"selected": "api", "api": validate_codex_api(API), "pool_model": "fixture-pool-model"}
        store.save(data)
        reloaded = CodexEnvironmentStore(self.root).data
        self.assertEqual({key: reloaded[key] for key in data}, data)
        self.assertEqual(reloaded["selected_api"], DEFAULT_API_ID)
        self.assertEqual(reloaded["selected_official"], "")
        saved, _ = read_protected(store.path, {})
        self.assertNotIn("api", saved)
        for path in self.root.glob("codex-environments.json*"):
            for value in data["api"].values():
                self.assertNotIn(value.encode(), path.read_bytes())

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_legacy_configuration_migrates_as_an_independent_named_api_profile(self):
        legacy = {"selected": "api", "api": validate_codex_api(API), "pool_model": "legacy-pool"}
        path = self.root / "codex-environments.json"
        write_protected(path, legacy)
        store = CodexEnvironmentStore(self.root)
        self.assertEqual(store.data["selected"], "api")
        self.assertEqual(store.data["api"], legacy["api"])
        self.assertEqual(store.data["official_profiles"], {})
        self.assertEqual(store.data["selected_official"], "")
        second_key = "second-fixture-api-key"
        second = store.add_api_profile("备用线路", {**legacy["api"], "api_key": second_key})
        store.set_favorite(f"codex/api/{second}", True)
        store.set_favorite("assistant/deepseek", True)
        store.set_last_launch(f"codex/api/{second}")
        selected = CodexEnvironmentStore(self.root)
        self.assertEqual(selected.data["selected_api"], second)
        self.assertEqual(selected.data["api"]["api_key"], second_key)
        self.assertEqual(selected.data["api_profiles"][DEFAULT_API_ID]["api_key"], API["api_key"])
        self.assertEqual(selected.resolve_route(f"codex/api/{second}"), {
            "assistant": "codex", "environment": "api", "profile_id": second, "name": "备用线路",
        })
        selected.delete_api_profile(second)
        self.assertEqual(selected.data["selected_api"], DEFAULT_API_ID)
        self.assertEqual(selected.data["favorites"], ["assistant/deepseek"])
        self.assertEqual(selected.data["last_launch"], "")
        self.assertEqual(selected.data["api"], legacy["api"])
        selected.delete_api_profile(DEFAULT_API_ID)
        self.assertEqual(selected.data["selected_api"], "")
        self.assertEqual(selected.data["api"]["api_key"], "")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_blank_legacy_api_stays_empty_but_partial_and_named_drafts_survive(self):
        path = self.root / "codex-environments.json"
        empty = {"base_url": "", "model": " ", "api_key": ""}
        write_protected(path, {"selected": "api", "api": empty, "pool_model": ""})
        store = CodexEnvironmentStore(self.root)
        self.assertEqual(store.data["api_profiles"], {})
        self.assertEqual(store.data["selected_api"], "")
        store.save({"api": {**empty, "base_url": " "}})
        self.assertEqual(store.data["api_profiles"], {})

        partial = {**empty, "api_key": API["api_key"]}
        write_protected(path, {"selected": "api", "api": partial, "pool_model": ""})
        store = CodexEnvironmentStore(self.root)
        self.assertEqual(store.data["selected_api"], DEFAULT_API_ID)
        self.assertEqual(store.data["api"]["api_key"], API["api_key"])
        draft = store.add_api_profile("待填参数")
        self.assertEqual(store.data["selected_api"], draft)
        reloaded = CodexEnvironmentStore(self.root)
        self.assertEqual(reloaded.data["api_profiles"][draft]["api_key"], "")
        self.assertEqual(reloaded.data["api_profiles"][DEFAULT_API_ID]["api_key"], API["api_key"])

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_existing_default_rows_selections_and_favorites_are_preserved(self):
        path = self.root / "codex-environments.json"
        api_id = "api-" + "a" * 32
        api_route = f"codex/api/{api_id}"
        native_route = f"codex/official/{DEFAULT_OFFICIAL_ID}"
        data = {
            "selected": "api", "pool_model": "fixture-pool",
            "api_profiles": {
                DEFAULT_API_ID: {"name": "原有草稿", "base_url": "", "model": "", "api_key": ""},
                api_id: {"name": "已保存线路", **validate_codex_api(API)},
            },
            "official_profiles": {DEFAULT_OFFICIAL_ID: {"name": "原官方账号", "native": True}},
            "selected_api": api_id, "selected_official": DEFAULT_OFFICIAL_ID,
            "favorites": [native_route, api_route], "last_launch": native_route,
        }
        write_protected(path, data)
        store = CodexEnvironmentStore(self.root)
        self.assertEqual({key: store.data[key] for key in data}, data)
        store.save({"selected_api": "", "selected_official": ""})
        reloaded = CodexEnvironmentStore(self.root).data
        self.assertEqual((reloaded["selected_api"], reloaded["selected_official"]), ("", ""))
        self.assertEqual(reloaded["api_profiles"], data["api_profiles"])
        self.assertEqual(reloaded["official_profiles"], data["official_profiles"])
        self.assertEqual(reloaded["favorites"], data["favorites"])

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_preview_names_are_plain_distinct_and_renames_keep_route_id(self):
        store = CodexEnvironmentStore(self.root)
        for invalid in ("", "<b>workspace</b>", "line1\nline2", "text\u202e"):
            with self.subTest(name=invalid), self.assertRaises(ValueError):
                store.add_official_profile(invalid)
        profile_id = store.add_official_profile(" 工作账号 ")
        route_id = f"codex/official/{profile_id}"
        with self.assertRaisesRegex(ValueError, "不同名称"):
            store.add_official_profile("工作账号")
        store.set_favorite(route_id, True)
        store.set_last_launch(route_id)
        store.rename_official_profile(profile_id, "开发账号")
        self.assertEqual(store.resolve_route(route_id)["name"], "开发账号")
        self.assertEqual(store.data["favorites"], [route_id])
        self.assertEqual(store.data["last_launch"], route_id)

    def test_named_api_profiles_share_neither_home_nor_key(self):
        routes = ("api-" + "a" * 32, "api-" + "b" * 32)
        with patch.object(ai_assistants.subprocess, "Popen") as popen:
            for profile_id, key in zip(routes, ("first-fixture-key", "second-fixture-key")):
                launch_codex(self.profile, root=self.root, environment="api", profile_id=profile_id,
                             api={**API, "api_key": key})
        for profile_id, key, request in zip(routes, ("first-fixture-key", "second-fixture-key"), popen.call_args_list):
            environment = request.kwargs["env"]
            home = Path(environment["CODEX_HOME"])
            self.assertEqual(home.parent, self.root / "codex-api" / profile_id)
            self.assertEqual(environment[API_ENV_KEY], key)
            self.assertNotIn(key, (home / "config.toml").read_text(encoding="utf-8"))

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_named_official_profiles_use_keyring_and_keep_native_data_after_removal(self):
        store = CodexEnvironmentStore(self.root)
        first = store.add_official_profile("办公")
        second = store.add_official_profile("个人")
        self.assertNotEqual(first, second)
        with patch.dict(os.environ, {"CODEX_HOME": "ambient", "CODEX_SQLITE_HOME": "ambient-sqlite"}), \
                patch.object(ai_assistants.subprocess, "Popen") as popen, \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(os, "startfile") as activate:
            for profile_id in (first, second, DEFAULT_OFFICIAL_ID):
                launch_codex(self.profile, root=self.root, environment="official", profile_id=profile_id)
        first_environment, second_environment = (call.kwargs["env"] for call in popen.call_args_list)
        for profile_id, environment in ((first, first_environment), (second, second_environment)):
            home = self.root / "codex-official" / profile_id
            self.assertEqual(Path(environment["CODEX_HOME"]), home)
            self.assertNotIn("CODEX_SQLITE_HOME", environment)
            config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(config, {"model_provider": "openai", "cli_auth_credentials_store": "keyring"})
            self.assertFalse((home / "auth.json").exists())
        activate.assert_called_once_with(WINDOWS_CODEX)
        native_settings = self.root / "codex-official" / second / "native-settings.txt"
        native_settings.write_text("existing native state", encoding="utf-8")
        store.set_favorite(f"codex/official/{second}", True)
        store.set_last_launch(f"codex/official/{second}")
        store.delete_official_profile(second)
        self.assertEqual(store.data["selected_official"], first)
        self.assertEqual(store.data["favorites"], [])
        self.assertEqual(store.data["last_launch"], "")
        self.assertEqual(native_settings.read_text(encoding="utf-8"), "existing native state")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_native_account_can_be_explicitly_linked_unlinked_and_linked_again(self):
        store = CodexEnvironmentStore(self.root)
        native_home = self.root / "unmanaged-home" / ".codex"
        native_home.mkdir(parents=True)
        native_config = native_home / "config.toml"
        native_config.write_text("native settings", encoding="utf-8")
        with patch.object(Path, "home", return_value=native_home.parent), \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(os, "startfile") as activate, \
                patch.object(ai_assistants.subprocess, "Popen") as popen:
            profile_id = store.add_official_profile("沿用现有账号", native=True)
            self.assertEqual(profile_id, DEFAULT_OFFICIAL_ID)
            self.assertTrue(store.data["official_profiles"][profile_id]["native"])
            with self.assertRaisesRegex(ValueError, "已有配置沿用"):
                store.add_official_profile("重复原有账号", native=True)
            launch_codex(self.profile, root=self.root, environment="official", profile_id=profile_id)
            activate.assert_called_once_with(WINDOWS_CODEX)
            popen.assert_not_called()
            route_id = f"codex/official/{profile_id}"
            store.set_favorite(route_id, True)
            store.set_last_launch(route_id)
            store.delete_official_profile(profile_id)
            reloaded = CodexEnvironmentStore(self.root)
            self.assertEqual(reloaded.data["official_profiles"], {})
            self.assertEqual(reloaded.data["selected_official"], "")
            self.assertEqual(reloaded.data["favorites"], [])
            self.assertEqual(reloaded.data["last_launch"], "")
            self.assertEqual(native_config.read_text(encoding="utf-8"), "native settings")
            self.assertEqual(reloaded.add_official_profile("重新关联", native=True), profile_id)

    def test_running_native_client_blocks_ambiguous_switch_without_launch_or_files(self):
        self.desktop_running.return_value = True
        with patch.object(ai_assistants.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "先完全退出"):
                launch_codex(self.profile, root=self.root, environment="official", profile_id="official-" + "b" * 32)
            popen.assert_not_called()
        self.assertFalse((self.root / "codex-official").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows Desktop executable recognition")
    def test_windows_guard_identifies_host_and_ignores_package_cli(self):
        package = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_2.0.0_x64__2p2nqsd0c76g0\app")
        backend = str(package / "resources" / "codex.exe")
        app = str(package / "ChatGPT.exe")
        with patch("codex_environments._windows_process_images", return_value=[backend]):
            self.assertFalse(_codex_desktop_running(str(self.program)))
        with patch("codex_environments._windows_process_images", return_value=[backend, app]):
            self.assertTrue(_codex_desktop_running(str(self.program)))

    @unittest.skipUnless(sys.platform == "win32", "Windows Store shell")
    def test_named_official_profile_cannot_fall_back_to_shell(self):
        profile = {**self.profile, "program": WINDOWS_CODEX}
        with patch.object(ai_assistants, "_codex_store_alias", return_value=None), \
                patch.object(ai_assistants.os, "startfile") as activate:
            with self.assertRaises(ValueError):
                launch_codex(profile, root=self.root, environment="official", profile_id="official-" + "a" * 32)
            activate.assert_not_called()
        self.assertFalse((self.root / "codex-official").exists())

    def test_direct_api_uses_responses_toml_and_child_only_key(self):
        inherited_key = os.environ.get(API_ENV_KEY)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "native-fixture-key",
                                     "OMINI_CODEX_POOL_KEY": "other-pool-key",
                                     "CODEX_HOME": str(self.root / "native-home")}), \
                patch.object(ai_assistants.subprocess, "Popen") as popen:
            popen.return_value.pid = 7
            self.assertEqual(launch_codex(self.profile, root=self.root, environment="api", api=API), 7)
            self.assertEqual(os.environ.get(API_ENV_KEY), inherited_key)
        args = popen.call_args.args[0]
        environment = popen.call_args.kwargs["env"]
        home = Path(environment["CODEX_HOME"])
        self.assertEqual(home.parent, self.root / "codex-api")
        self.assertEqual(environment[API_ENV_KEY], API["api_key"])
        self.assertNotIn("OPENAI_API_KEY", environment)
        self.assertNotIn("OMINI_CODEX_POOL_KEY", environment)
        self.assertEqual(args, [str(self.program)])
        config_file = home / "config.toml"
        content = config_file.read_text(encoding="utf-8")
        config = tomllib.loads(content)
        self.assertEqual(config["model"], API["model"])
        self.assertEqual(config["model_provider"], "omini_api")
        provider = config["model_providers"]["omini_api"]
        self.assertEqual((provider["wire_api"], provider["env_key"], provider["requires_openai_auth"]),
                         ("responses", API_ENV_KEY, False))
        self.assertIn(API_ENV_KEY, config["shell_environment_policy"]["exclude"])
        self.assertNotIn(API["api_key"], content)
        self.assertFalse((home / "auth.json").exists())

    def test_new_gateway_keeps_older_process_config_intact(self):
        with patch.object(ai_assistants.subprocess, "Popen") as popen:
            launch_codex(self.profile, root=self.root, environment="api", api=API)
            previous = Path(popen.call_args.kwargs["env"]["CODEX_HOME"])
            previous_config = (previous / "config.toml").read_bytes()
            launch_codex(self.profile, root=self.root, environment="api",
                         api={**API, "base_url": "https://other-gateway.example.test/v1"})
            current = Path(popen.call_args.kwargs["env"]["CODEX_HOME"])
        self.assertNotEqual(current, previous)
        self.assertEqual((previous / "config.toml").read_bytes(), previous_config)

    @unittest.skipUnless(sys.platform == "win32", "Windows main application activation")
    def test_official_leaves_native_account_files_and_activates_main_program(self):
        native_home = self.root / "native-home"
        native_home.mkdir()
        marker = native_home / "auth.json"
        marker.write_text("fixture unchanged", encoding="utf-8")
        dirty = {"CODEX_HOME": str(native_home), API_ENV_KEY: "stale-key", "OMINI_CODEX_POOL_KEY": "stale-pool",
                 "OPENAI_API_KEY": "non-native-auth", "OPENAI_BASE_URL": "https://gateway.example.test",
                 "CODEX_ACCESS_TOKEN": "other-login-mode"}
        with patch.dict(os.environ, dirty), patch.object(ai_assistants.subprocess, "Popen") as popen, \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(os, "startfile") as activate:
            launch_codex(self.profile, root=self.root, environment="official")
            self.assertEqual(os.environ["CODEX_HOME"], str(native_home))
        popen.assert_not_called()
        activate.assert_called_once_with(WINDOWS_CODEX)
        self.assertEqual(marker.read_text(encoding="utf-8"), "fixture unchanged")
        self.assertFalse((self.root / "codex-api").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows main application activation")
    def test_primary_codex_opens_registered_app_even_with_old_proxy_and_program(self):
        self.desktop_running.return_value = True
        stale = {"program": "C:/missing.exe", "mode": "custom", "proxy": "invalid",
                 "args": ["--user-data-dir=unused"], "cwd": "C:/missing"}
        with patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(os, "startfile") as activate, \
                patch.object(ai_assistants.subprocess, "Popen") as popen:
            self.assertIsNone(launch_primary_codex(stale))
            self.assertIsNone(launch_codex(stale, root=self.root, environment="official",
                                           profile_id=DEFAULT_OFFICIAL_ID))
            self.assertEqual(activate.call_count, 2)
            self.assertTrue(all(call.args == (WINDOWS_CODEX,) for call in activate.call_args_list))
            popen.assert_not_called()
            self.desktop_running.assert_not_called()
        self.assertFalse((self.root / "codex-official").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows unpackaged main application")
    def test_primary_codex_uses_normal_launch_for_standalone_installation(self):
        with patch.object(ai_assistants, "_codex_store_alias", return_value=None), \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=""), \
                patch.object(os, "startfile") as activate:
            self.assertIsNone(launch_primary_codex(self.profile))
            activate.assert_called_once_with(str(self.program), cwd=str(self.program.parent))

    def test_pool_uses_existing_home_local_url_and_key(self):
        pool = {"port": 19289, "model": "fixture-pool-model", "api_key": "fixture-pool-key"}
        with patch.dict(os.environ, {API_ENV_KEY: "old-direct-key"}), \
                patch.object(ai_assistants.subprocess, "Popen") as popen:
            launch_codex(self.profile, root=self.root, environment="pool", pool=pool)
        environment = popen.call_args.kwargs["env"]
        home = self.root / "codex-pool"
        config_data = (home / "config.toml").read_text(encoding="utf-8")
        providers = tomllib.loads(config_data)["model_providers"]
        self.assertEqual(Path(environment["CODEX_HOME"]), home)
        self.assertEqual(environment["OMINI_CODEX_POOL_KEY"], pool["api_key"])
        self.assertNotIn(API_ENV_KEY, environment)
        self.assertEqual(providers["omini_pool"]["base_url"], "http://127.0.0.1:19289/v1")
        self.assertNotIn(pool["api_key"], config_data)

    @unittest.skipUnless(sys.platform == "win32", "Windows Store shell")
    def test_start_menu_activates_official_only(self):
        profile = {**self.profile, "program": WINDOWS_CODEX}
        with patch.object(ai_assistants, "_codex_store_alias", return_value=None), \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(ai_assistants.os, "startfile") as activate, \
                patch.object(ai_assistants.subprocess, "Popen") as popen:
            self.assertIsNone(launch_codex(profile, root=self.root, environment="official"))
            activate.assert_called_once_with(WINDOWS_CODEX)
            with self.assertRaisesRegex(ValueError, "开始菜单仅支持官方环境"):
                launch_codex(profile, root=self.root, environment="api", api=API)
            popen.assert_not_called()
        self.assertFalse((self.root / "codex-api").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows Store package")
    def test_store_executable_fallback_preserves_environment_boundaries(self):
        executable = self.root / "OpenAI.Codex_1.2.3.0_x64__2p2nqsd0c76g0" / "app" / "Codex.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"MZ fixture")
        profile = {**self.profile, "program": str(executable)}
        with patch.object(ai_assistants, "_codex_store_alias", return_value=None), \
                patch.object(ai_assistants.subprocess, "Popen", side_effect=PermissionError), \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(ai_assistants.os, "startfile") as activate:
            with self.assertRaisesRegex(ValueError, "Microsoft Store"):
                launch_codex(profile, root=self.root, environment="api", api=API)
            activate.assert_not_called()
            self.assertIsNone(launch_codex(profile, root=self.root, environment="official"))
            activate.assert_called_once_with(WINDOWS_CODEX)


if __name__ == "__main__":
    unittest.main()
