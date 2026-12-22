"""Verify the single-window Windows release, AI configuration center, and updates."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def run(command, *, env=None, timeout=60):
    result = subprocess.run([str(item) for item in command], env=env, capture_output=True,
                            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(f'{Path(command[0]).name} exited with {result.returncode}: '
                           + (result.stdout + result.stderr).decode('utf-8', 'replace')[-2200:])
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('release', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--skip-ui', action='store_true', help='Only check packaged files after a separate UI run')
    parser.add_argument('--expected-version', help='Check the version reported by the packaged application')
    args = parser.parse_args()
    if args.skip_ui and args.expected_version:
        parser.error('--expected-version needs the packaged desktop self-test')
    release = args.release.resolve()
    executable = release / 'Omini工具箱.exe'
    assert (release / 'OminiUpdate.exe').is_file(), 'Missing independent Windows updater'
    report = {'ok': False, 'release': str(release)}
    with tempfile.TemporaryDirectory(prefix='omini compact verification ') as temporary:
        root = Path(temporary)
        env = os.environ.copy()
        env['APPDATA'] = str(root / 'appdata')
        env.pop('QT_QPA_PLATFORM', None)
        env.pop('OMINI_AI_CAPTURE_DIR', None)
        env['NO_PROXY'] = env['no_proxy'] = 'localhost,127.0.0.1,::1'
        assert not (release / '_internal/web').exists()
        assert not (release / '_internal/device-services.json').exists()
        assert not (release / '_internal/pairing-ca.pem').exists()
        assert not list(release.rglob("antigravity-tools.exe"))
        assert (release / "tools/antigravity/antigravity-server.exe").is_file()
        assert (release / "tools/antigravity/WebView2Loader.dll").is_file()
        assert (release / "tools/antigravity/dist/index.html").is_file()
        assert not (release / '_internal/PySide6/qml').exists()
        assert not (release / '_internal/PySide6/Qt6Quick.dll').exists()
        assert not (release / '_internal/PySide6/Qt6Qml.dll').exists()
        forbidden = [p for p in release.rglob('*') if 'webengine' in p.name.lower()
                     or p.name.lower().startswith(('ffmpeg', 'ffprobe', 'ffplay', 'syncthing', 'rustdesk',
                                                   'yt-dlp', 'aria2c', 'gallery-dl', 'spotdl'))]
        from pro_media import HASHES, verified
        expected = {release / "tools/media" / name for name in HASHES}
        assert set(forbidden) == expected and all(verified(p) for p in expected), forbidden
        from PyInstaller.archive.readers import CArchiveReader
        modules = CArchiveReader(str(executable)).open_embedded_archive('PYZ.pyz').toc
        assert not any(name == 'omini_api' or name.startswith(('omini_api.', 'omini_api_', 'brightdata')) for name in modules)
        assert not {'folder_sync', 'folder_sync_page', 'tailscale_sync', 'sync_self_test',
                    'device_invites', 'device_pages', 'device_services', 'folder_pairing',
                    'remote_desktop', 'remote_desktop_window', 'remote_devices',
                    'web_server', 'server_common', 'account_panel', 'account_sync', 'campus_network',
                    'component_installer', 'campus_page', 'timetable_page', 'text_notes_page', 'notes_self_test',
                    'timetable_self_test', 'download_self_test'} & modules.keys()
        checks = {'standalone_desktop_package': True, 'standalone_delta_helper': True, 'no_webengine_and_verified_pro_media': True,
                  'embedded_antigravity_bundle': True,
                  'retired_modules_removed': True}
        for name in (() if args.skip_ui else ('desktop', 'ai-assistants', 'update')):
            target = root / f'{name}.json'
            env['OMINI_SELF_TEST_LOG'] = str(target)
            run([executable, '--self-test-' + name], env=env)
            data = json.loads(target.read_text(encoding='utf-8'))
            if name == 'update':
                assert data and all(value is True for value in data.values()), data
            else:
                assert data.get('ok'), data
            if name == 'desktop':
                assert all(data.get(key) for key in ('single_ai_window', 'ai_sidebar_navigation', 'version_update_button',
                                                    'theme_toggle_persistence', 'legacy_local_data_preserved',
                                                    'welcome_page', 'tray_launch_presets', 'desktop_settings',
                                                    'antigravity_manager')), data
                if args.expected_version:
                    assert data.get('app_version') == args.expected_version, data
                    checks['packaged_app_version'] = True
                    report['app_version'] = data['app_version']
            if name == 'ai-assistants':
                assert data.get('unified_run_log') and data.get('codex_launch_environments'), data
                assert data.get('rolling_run_log_and_tail_follow'), data
                assert data.get('named_presets_and_auto_detection'), data
            checks[name] = True
            print('PASS', name, flush=True)
        report.update(ok=True, checks=checks,
                      unpacked_bytes=sum(p.stat().st_size for p in release.rglob('*') if p.is_file()))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
