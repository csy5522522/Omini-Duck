"""Codex launch scopes, protected configuration, and native fallback."""
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import ai_assistants
from codex_environments import API_ENV_KEY, CodexEnvironmentStore, launch_codex, validate_codex_api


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

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_saved_gateway_credentials_are_protected(self):
        store = CodexEnvironmentStore(self.root)
        self.assertEqual(store.data["selected"], "official")
        data = {"selected": "api", "api": validate_codex_api(API), "pool_model": "fixture-pool-model"}
        store.save(data)
        self.assertEqual(CodexEnvironmentStore(self.root).data, data)
        for path in self.root.glob("codex-environments.json*"):
            for value in data["api"].values():
                self.assertNotIn(value.encode(), path.read_bytes())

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

    def test_official_leaves_native_account_files_and_starts_without_custom_values(self):
        native_home = self.root / "native-home"
        native_home.mkdir()
        marker = native_home / "auth.json"
        marker.write_text("fixture unchanged", encoding="utf-8")
        dirty = {"CODEX_HOME": str(native_home), API_ENV_KEY: "stale-key", "OMINI_CODEX_POOL_KEY": "stale-pool",
                 "OPENAI_API_KEY": "non-native-auth", "OPENAI_BASE_URL": "https://gateway.example.test",
                 "CODEX_ACCESS_TOKEN": "other-login-mode"}
        with patch.dict(os.environ, dirty), patch.object(ai_assistants.subprocess, "Popen") as popen:
            launch_codex(self.profile, root=self.root, environment="official")
            self.assertEqual(os.environ["CODEX_HOME"], str(native_home))
        self.assertTrue(set(dirty).isdisjoint(popen.call_args.kwargs["env"]))
        self.assertEqual(marker.read_text(encoding="utf-8"), "fixture unchanged")
        self.assertFalse((self.root / "codex-api").exists())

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
        with patch.object(ai_assistants.os, "startfile") as activate, \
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
        with patch.object(ai_assistants.subprocess, "Popen", side_effect=PermissionError), \
                patch.object(ai_assistants, "_registered_desktop_program", return_value=WINDOWS_CODEX), \
                patch.object(ai_assistants.os, "startfile") as activate:
            with self.assertRaisesRegex(ValueError, "Microsoft Store"):
                launch_codex(profile, root=self.root, environment="api", api=API)
            activate.assert_not_called()
            self.assertIsNone(launch_codex(profile, root=self.root, environment="official"))
            activate.assert_called_once_with(WINDOWS_CODEX)


if __name__ == "__main__":
    unittest.main()
