"""Install, upgrade, launch and uninstall the exact Setup EXE in an isolated folder."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
import winreg

APP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{A139F4E7-AE78-43E0-BB8B-77C93C50FA80}_is1"
VERIFICATION_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{BCEB2684-857A-482B-BB31-BB7F8D19D566}_is1"
PROMPT_FIXTURE = {"title": "升级验证提示词", "body": "升级和卸载后保留这条提示。"}
TOKEN_FIXTURES = {"claude_desktop": 12345, "deepseek": 23456}
# Earlier releases kept these personal files outside the installation directory.
LEGACY_DEVICE_FIXTURES = {
    "folder-sync/syncthing/config.xml": b'<configuration><folder id="fixture-documents" type="sendreceive"/></configuration>',
    "folder-sync/auto-start": b"0\n",
    "remote-desktop.json": json.dumps({
        "id_server": "desk.example.invalid", "relay_server": "desk.example.invalid:21117",
        "public_key": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    }).encode(),
}


def uninstall_entry(app_key=APP_KEY):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, app_key) as key:
            return {name: winreg.QueryValueEx(key, name)[0] for name in
                    ("DisplayName", "DisplayVersion", "InstallLocation", "UninstallString")}
    except FileNotFoundError:
        return None


def run(command, environment=None):
    result = subprocess.run(command, env=environment, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        detail = ""
        if environment and environment.get("OMINI_SELF_TEST_LOG"):
            path = Path(environment["OMINI_SELF_TEST_LOG"])
            if path.exists():
                detail = "\n" + path.read_text(encoding="utf-8")[-3500:]
        raise RuntimeError(f"Verification command exited with {result.returncode}: {command[0]}" + detail)


def installer_version(path):
    match = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)-Setup\.exe$", path.name, flags=re.IGNORECASE)
    if not path.is_file() or not match:
        raise ValueError(f"Expected an existing versioned Windows installer: {path}")
    return match[1]


def seed_desktop_feature_data(data_dir, scratch):
    from extra_token_stats import import_extra_usage
    from prompt_library import PromptLibraryStore

    from assistant_data import encode_protected
    from pro_device import PROFILE, save_codes

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / PROFILE).write_bytes(encode_protected({"device": "installation-fixture"}))
    save_codes(data_dir, {"pair": ["fixture1", "TEST_123456"]})
    PromptLibraryStore(data_dir).update("installer-verification", PROMPT_FIXTURE, expected=None)
    for relative, content in LEGACY_DEVICE_FIXTURES.items():
        path = data_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for client, expected in TOKEN_FIXTURES.items():
        usage = scratch / f"{client}-fixture.json"
        usage.write_text(json.dumps({"client": client, "records": [{
            "timestamp": "2026-11-01T12:34:00+00:00", "model": f"{client}-fixture",
            "input_tokens": expected - 34, "output_tokens": 34,
        }]}), encoding="utf-8")
        assert import_extra_usage(client, usage, workspace_root=data_dir / "ai-assistants") == 1


def verify_desktop_feature_data(data_dir, report, operation):
    from extra_token_stats import scan_extra_usage
    from prompt_library import PromptLibraryStore

    from assistant_data import decode_protected
    from pro_device import PROFILE, load_codes

    report[f"{operation}_preserves_pro_access"] = (
        decode_protected((data_dir / PROFILE).read_bytes()) == {"device": "installation-fixture"}
        and load_codes(data_dir) == {"pair": ["fixture1", "TEST_123456"]}
    )
    prompts = PromptLibraryStore(data_dir).prompts
    report[f"{operation}_preserves_device_settings"] = all(
        (data_dir / relative).read_bytes() == content for relative, content in LEGACY_DEVICE_FIXTURES.items()
    )
    report[f"{operation}_preserves_prompt_library"] = prompts.get("installer-verification") == PROMPT_FIXTURE
    report[f"{operation}_preserves_imported_token_usage"] = all(
        scan_extra_usage(client, workspace_root=data_dir / "ai-assistants")["summary"]["total_tokens"] == expected
        for client, expected in TOKEN_FIXTURES.items()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("--release-dir", type=Path, help="Compare against a release built in a custom directory")
    parser.add_argument("--report-dir", type=Path, help="Write verification reports without replacing earlier ones")
    parser.add_argument("--previous-installer", type=Path,
                        help="Install this older official Setup first and verify an in-place upgrade")
    parser.add_argument("--delta-output", type=Path,
                        help="Build a delta from the measured previous installation to this verified release")
    parser.add_argument("--isolated-registration", action="store_true", required=True,
                        help="Use the installer's separate verification AppId, preserving existing installations")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "src"))
    setup = args.installer.resolve()
    version = installer_version(setup)
    previous = args.previous_installer.resolve() if args.previous_installer else None
    delta_output = args.delta_output.resolve() if args.delta_output else None
    if delta_output and not previous:
        parser.error("--delta-output requires --previous-installer")
    if previous:
        from updater import local_installer, version_tuple

        previous_version = installer_version(previous)
        if version_tuple(previous_version) >= version_tuple(version):
            parser.error("--previous-installer must be older than the candidate")
        local_installer(previous, previous_version)
        local_installer(setup, version)
        if delta_output and delta_output.name != f"Omini-Toolbox-{previous_version}-to-{version}-Delta.zip":
            parser.error("--delta-output must use the release asset filename for this version pair")
    source = (args.release_dir or root / f"artifacts/releases/{version}/Omini工具箱").resolve()
    reports = (args.report_dir or root / "artifacts/verification").resolve()
    reports.mkdir(parents=True, exist_ok=True)
    app_key = VERIFICATION_KEY
    original_installation = uninstall_entry()
    if uninstall_entry(app_key):
        raise RuntimeError("A user installation already exists; verification stopped before changing it.")
    report = {"installer": str(setup)}
    with tempfile.TemporaryDirectory(prefix="omini-installer-verification-") as directory:
        temp_root = Path(directory).resolve()
        # Verify the scope before either the uninstaller or temporary cleanup runs.
        assert temp_root.parent == Path(tempfile.gettempdir()).resolve()
        assert temp_root.name.startswith("omini-installer-verification-")
        target = temp_root / "installed"
        assert target.resolve().parent == temp_root
        group = "Omini-Install-Verification-" + uuid.uuid4().hex[:10]
        shortcut_root = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs" / group
        environment = os.environ.copy()
        environment["APPDATA"] = str(temp_root / "user-appdata")
        environment["QT_QPA_PLATFORM"] = "offscreen"
        environment["OMINI_SELF_TEST_LOG"] = str(temp_root / "app-check.json")
        data = Path(environment["APPDATA"]) / "Omini Duck Pro/sync/settings.json"
        data.parent.mkdir(parents=True)
        data.write_text('{"verification_sentinel":"keep-personal-settings"}', encoding="utf-8")
        synced = temp_root / "my-synced-folder/document.txt"
        synced.parent.mkdir()
        synced.write_text("keep-synced-files", encoding="utf-8")
        user_data = data.parent.parent
        installed = False
        try:
            switches = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/TASKS=",
                        f"/DIR={target}", f"/GROUP={group}", "/OMINIVERIFY=1", "/NOCLOSEAPPLICATIONS"]
            command = [str(setup), *switches, f"/LOG={reports / 'installer-install.log'}"]
            if previous:
                installed = True
                run([str(previous), *switches, f"/LOG={reports / 'installer-previous.log'}"], environment)
                entry = uninstall_entry(app_key)
                assert entry and Path(entry["InstallLocation"]).resolve() == target.resolve()
                assert entry["DisplayVersion"] == previous_version, entry
                assert (target / "Omini工具箱.exe").is_file()
                if delta_output:
                    from delta_package import build_from_inventory, release_inventory, verify_tree
                    previous_inventory = release_inventory(target)
            seed_desktop_feature_data(user_data, temp_root)
            installed = True
            run(command, environment)
            if delta_output:
                delta_candidate = temp_root / delta_output.name
                manifest = build_from_inventory(previous_inventory, source, previous_version, version, delta_candidate)
                verify_tree(target, manifest, "after")
                report["delta_matches_installed_release"] = True
            if previous:
                report["previous_version_upgraded_in_place"] = True
            verify_desktop_feature_data(user_data, report, "upgrade")
            entry = uninstall_entry(app_key)
            assert entry and Path(entry["InstallLocation"]).resolve() == target.resolve()
            report["installed_app_registration"] = entry["DisplayName"] == "Omini Duck Pro" and entry["DisplayVersion"] == version
            app = target / "Omini工具箱.exe"
            report["complete_install"] = all((target / item).is_file() for item in
                ("Omini工具箱.exe", "tools/cli-proxy-api.exe", "tools/media/yt-dlp.exe", "tools/media/ffmpeg.exe", "_internal/python311.dll", "安装版使用说明.txt", "unins000.exe"))
            assert report["complete_install"]
            report["no_browser_or_legacy_ffmpeg"] = not any(
                'webengine' in path.name.lower() or path.name.lower().startswith(('ffmpeg', 'ffprobe', 'ffplay'))
                for path in target.rglob('*') if path != target / 'tools/media/ffmpeg.exe')
            assert report["no_browser_or_legacy_ffmpeg"]
            report["device_services_removed"] = not any(
                path.name.lower().startswith(('syncthing', 'rustdesk'))
                or path.name.lower() in ('device-services.json', 'pairing-ca.pem') for path in target.rglob('*')
            )
            assert report["device_services_removed"]
            retired_download_tools = ('aria2c.exe', 'gallery-dl.exe', 'spotdl.exe', 'yt-dlp.exe', 'yt-dlp-plugins')
            report["download_tools_removed"] = not any((target / "tools" / name).exists() for name in retired_download_tools)
            assert report["download_tools_removed"]
            for name in ("Omini工具箱.exe", "tools/cli-proxy-api.exe", "tools/media/ffmpeg.exe", "tools/media/yt-dlp.exe", "tools/antigravity/antigravity-server.exe",
                         "tools/antigravity/WebView2Loader.dll", "tools/antigravity/dist/index.html"):
                with (source / name).open("rb") as original, (target / name).open("rb") as copied:
                    assert hashlib.file_digest(original, "sha256").digest() == hashlib.file_digest(copied, "sha256").digest()
            report["binary_integrity"] = True
            report["standalone_desktop_install"] = not (target / "_internal/web").exists()
            assert report["standalone_desktop_install"]
            start_shortcut = shortcut_root / "Omini Duck Pro.lnk"
            report["start_menu_shortcut"] = start_shortcut.is_file()
            icon_path = target / "_internal/assets/omini_icon.ico"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, app_key) as key:
                display_icon = winreg.QueryValueEx(key, "DisplayIcon")[0]
            report["installed_windows_icon"] = (
                icon_path.read_bytes() == (root / "assets/omini_icon.ico").read_bytes()
                and Path(display_icon.removesuffix(",0").strip('"')) == icon_path
                and str(icon_path).encode("utf-16le") in start_shortcut.read_bytes()
            )
            assert report["installed_windows_icon"]
            user_file = target / "my-personal-file.txt"
            user_file.write_text("keep-extra-files", encoding="utf-8")
            run([str(app), "--self-test-update"], environment)
            update_report = json.loads((temp_root / "app-check.json").read_text(encoding="utf-8"))
            assert update_report and all(value is True for value in update_report.values())
            report["installed_update_smoke"] = True
            run([str(app), "--self-test-desktop"], environment)
            desktop_report = json.loads((temp_root / "app-check.json").read_text(encoding="utf-8"))
            assert all(desktop_report.get(key) for key in (
                "ok", "single_ai_window", "ai_sidebar_navigation", "version_update_button",
                "theme_toggle_persistence", "legacy_local_data_preserved", "welcome_page", "tray_launch_presets",
            )), desktop_report
            report["installed_desktop_smoke"] = True
            if previous or "app_version" in desktop_report:
                report["installed_program_version_matches_setup"] = desktop_report.get("app_version") == version
            ai_environment = environment.copy()
            ai_environment.pop("QT_QPA_PLATFORM", None)
            ai_environment["OMINI_SELF_TEST_LOG"] = str(temp_root / "ai-check.json")
            ai_environment["OMINI_AI_CAPTURE_DIR"] = str(reports / ("installed-ai-" + version))
            run([str(app), "--self-test-ai-assistants"], ai_environment)
            ai_report = json.loads((temp_root / "ai-check.json").read_text(encoding="utf-8"))
            assert ai_report.get("ok") and ai_report.get("quota_columns_and_batch_query") and ai_report.get("live_balanced_scheduling")
            assert ai_report.get("unified_run_log") and ai_report.get("codex_launch_environments")
            report["unified_ai_run_log"] = True
            assert ai_report.get("rolling_run_log_and_tail_follow")
            report["rolling_ai_run_log"] = True
            assert ai_report.get("named_presets_and_auto_detection")
            report["installed_named_presets_and_auto_detection"] = True
            assert all(ai_report.get(key) for key in ("offline_members_after_restart", "persistent_quotas_and_history",
                                                      "resume_running_service", "manual_stop_preserved"))
            report["installed_ai_quota_scheduling_smoke"] = True
            report["installed_ai_restart_history_smoke"] = True
            # Real encrypted user data lives outside the installation directory.
            from ai_assistants import AssistantStore, atomic_json
            from assistant_data import AssistantState, OperationHistory
            ai_data = user_data / "ai-assistants"
            ai_store = AssistantStore(ai_data); ai_store.save(ai_store.data)
            atomic_json(ai_data / "auths/codex-sentinel.json", {"type": "codex", "email": "fixture@example.com",
                "access_token": "verification-only-access", "refresh_token": "verification-only-refresh"})
            state = AssistantState(ai_data); state.save({**state.data, "ui": {"tab": 4}, "quotas": {}})
            OperationHistory(ai_data).append("upgrade-and-uninstall-action-sentinel", "fixture.action")
            ai_original = {path.relative_to(ai_data): path.read_bytes() for path in ai_data.rglob('*') if path.is_file()}
            from account_client import DesktopSession
            session_store = DesktopSession(user_data / "account-session.bin")
            session_user = {"id": "verification-only", "email": "fixture@example.test"}
            session_store.save("https://fixture.example", "verification-only-session-token", session_user)
            session_original = session_store.path.read_bytes()
            note_file = user_data / "text-notes" / "legacy.ominote"
            note_file.parent.mkdir(parents=True)
            note_original = b"legacy-encrypted-note-sentinel"
            note_file.write_bytes(note_original)
            legacy_cache = user_data / "icloud-notes.json"
            legacy_cache.write_text('legacy-encrypted-cache-sentinel', encoding='utf-8')
            note_key = user_data / "text-notes/.omini-memos.sqlite3.key"
            key_original = b"legacy-memo-key-sentinel"
            note_key.write_bytes(key_original)
            web_data = user_data / "web" / "data-preservation-fixture"
            web_data.parent.mkdir()
            web_data.write_bytes(b"separate-web-data-sentinel")
            obsolete = ["_internal/web/legacy-index.html", "tools/syncthing.exe", "tools/syncthing-release.txt", "文件夹同步使用说明.txt",
                        "tools/rustdesk.exe", "_internal/device-services.json", "_internal/pairing-ca.pem",
                        "_internal/omini_api/runtime.py", "_internal/omini_api_page.py", "_internal/brightdata_page.py", "tools/ffmpeg.exe", "tools/ffprobe.exe", "tools/ffmpeg-release.json",
                        "_internal/PySide6/Qt6WebEngineCore.dll", "_internal/PySide6/QtWebEngineCore.pyd",
                        "_internal/PySide6/QtWebEngineProcess.exe", "_internal/PySide6/resources/icudtl.dat",
                        "_internal/PySide6/translations/qtwebengine_locales/en-US.pak",
                        "_internal/PySide6/Qt6Quick.dll", "_internal/PySide6/Qt6Qml.dll",
                        "_internal/PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll"]
            for runtime in ("_internal/_elementtree.pyd", "_internal/psutil/_psutil_windows.pyd"):
                if not (source / runtime).exists():
                    obsolete.append(runtime)
            obsolete.extend("tools/" + name for name in retired_download_tools if name.endswith(".exe"))
            obsolete.append("tools/yt-dlp-plugins/omini/yt_dlp_plugins/extractor/old_plugin.py")
            for relative in obsolete:
                path = target / relative
                assert not path.exists(), path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'old-version-managed-runtime-fixture')
            run(command, environment)
            report["upgrade_removes_obsolete_runtimes"] = all(not (target / name).exists() for name in obsolete)
            assert not (target / "tools/yt-dlp-plugins").exists()
            assert not (target / "_internal/web").exists()
            assert report["upgrade_removes_obsolete_runtimes"]
            assert user_file.read_text(encoding="utf-8") == "keep-extra-files"
            report["upgrade_preserves_user_files"] = True
            report["upgrade_preserves_login_and_memo_key"] = (session_store.path.read_bytes() == session_original
                and session_store.user("https://fixture.example") == session_user and note_key.read_bytes() == key_original)
            report["upgrade_preserves_ai_members_state_history"] = all((ai_data / path).read_bytes() == content
                                                                       for path, content in ai_original.items())
            uninstaller = target / "unins000.exe"
            assert uninstaller.resolve().parent == target.resolve()
            run([str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                 f"/LOG={reports / 'installer-uninstall.log'}"], environment)
            installed = False
            report["uninstalled_program"] = not app.exists() and not (target / "tools/cli-proxy-api.exe").exists()
            report["uninstall_registration_removed"] = uninstall_entry(app_key) is None
            report["shortcuts_removed"] = not (shortcut_root / "Omini Duck Pro.lnk").exists()
            report["personal_settings_preserved"] = "keep-personal-settings" in data.read_text(encoding="utf-8")
            report["uninstall_preserves_login_and_memo_key"] = (session_store.path.read_bytes() == session_original
                and note_key.read_bytes() == key_original)
            report["separate_web_data_preserved"] = web_data.read_bytes() == b"separate-web-data-sentinel"
            report["synced_files_preserved"] = synced.read_text(encoding="utf-8") == "keep-synced-files"
            report["extra_files_preserved"] = user_file.read_text(encoding="utf-8") == "keep-extra-files"
            report["txt_notes_and_legacy_cache_preserved"] = (note_file.read_bytes() == note_original
                and legacy_cache.read_text(encoding='utf-8') == 'legacy-encrypted-cache-sentinel')
            report["uninstall_preserves_ai_members_state_history"] = all((ai_data / path).read_bytes() == content
                                                                         for path, content in ai_original.items())
            verify_desktop_feature_data(user_data, report, "uninstall")
            (reports / "installer-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            assert all(value is True for key, value in report.items() if key != "installer"), report
        finally:
            if installed and (target / "unins000.exe").exists():
                assert (target / "unins000.exe").resolve().parent == target.resolve()
                run([str(target / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], environment)
        if delta_output:
            assert uninstall_entry() == original_installation
            delta_output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(delta_candidate, delta_output)
            shutil.copyfile(delta_candidate.with_suffix(".zip.sha256"), delta_output.with_suffix(".zip.sha256"))
    report["existing_installation_preserved"] = uninstall_entry() == original_installation
    assert report["existing_installation_preserved"]
    (reports / "installer-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
