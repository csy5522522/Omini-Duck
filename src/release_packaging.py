"""Package native Widgets and the AI account pool engine."""
from pathlib import Path
import shutil
from project_paths import PROJECT_ROOT


EXCLUDED_QT_FRONTENDS = ['PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtOpenGL',
                         'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
                         'PySide6.QtWebEngineQuick', 'PySide6.QtWebChannel',
                         'icloud_notes_page', 'xuanwu_ai_page',
                         'omini_api', 'omini_api_page', 'omini_api_runner', 'omini_api_self_test',
                         'brightdata', 'brightdata_page', 'brightdata_self_test',
                         'folder_sync', 'folder_sync_page', 'tailscale_sync', 'sync_self_test',
                         'campus_page', 'timetable_page', 'text_notes_page',
                         'account_panel', 'account_sync', 'component_installer',
                         'download_self_test', 'timetable_self_test', 'notes_self_test']
QT_LOCALES = ('_en.qm', '_en_US.qm', '_en_GB.qm', '_zh_CN.qm', '_zh_TW.qm')
RETIRED_TOOL_NAMES = {'aria2c.exe', 'gallery-dl.exe', 'spotdl.exe', 'yt-dlp.exe', 'yt-dlp-plugins'}


def keep_resource(destination: str) -> bool:
    name = destination.replace('\\', '/')
    if 'webengine' in name.lower() or name.startswith('PySide6/resources/'):
        return False
    # These Addons plugins drag in Qt Quick/PDF despite a Widgets-only UI.
    # Windows native IME and bitmap image plugins remain available.
    if name in {'PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll',
                'PySide6/plugins/imageformats/qpdf.dll'}:
        return False
    if name.startswith(('PySide6/Qt6Quick', 'PySide6/Qt6Qml', 'PySide6/Qt6Pdf',
                        'PySide6/Qt6VirtualKeyboard', 'PySide6/Qt6OpenGL')):
        return False
    if name.startswith('PySide6/qml/') or name.startswith('PySide6/plugins/qmltooling/'):
        return False
    if name.startswith('PySide6/translations/') and name.endswith('.qm'):
        return name.endswith(QT_LOCALES)
    return True


def external_tool_file(name: str) -> bool:
    name = name.lower()
    return name in RETIRED_TOOL_NAMES or name.startswith(('ffmpeg', 'ffprobe', 'ffplay', 'syncthing', 'rustdesk'))


def copy_release_tools(source: Path, destination: Path) -> None:
    """Copy supported tools and remove retired files from an existing release."""
    source, destination = source.resolve(), destination.resolve()
    if source == destination:
        raise ValueError('Build destination must differ from source tools')
    destination.mkdir(parents=True, exist_ok=True)
    for existing in destination.iterdir():
        if not external_tool_file(existing.name):
            continue
        if existing.is_file() or existing.is_symlink():
            existing.unlink()
        elif existing.name.lower() == 'yt-dlp-plugins' and existing.resolve().parent == destination:
            shutil.rmtree(existing)
    for item in source.iterdir():
        if external_tool_file(item.name) or item.name == '__pycache__':
            continue
        if item.is_dir():
            shutil.copytree(item, destination / item.name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            shutil.copy2(item, destination / item.name)


def copy_device_services(source: Path, destination: Path) -> None:
    """Ship only the operator's public client settings and optional trust certificate."""
    from dataclasses import asdict
    import json
    import ssl
    import re

    from device_services import read_profile
    from remote_desktop import RemoteDesktopSettings

    value = read_profile(source)
    public = {"pairing_url": value["pairing_url"].rstrip("/"),
              "remote_desktop": asdict(RemoteDesktopSettings.from_mapping(value.get("remote_desktop")))}
    if value.get("pairing_ca"):
        pem = source.with_name("pairing-ca.pem").read_text(encoding="ascii")
        certs = re.findall(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----", pem)
        if not certs or "".join("".join(certs).split()) != "".join(pem.split()):
            raise ValueError("配对服务的信任文件应只包含公开证书。")
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
        (destination / "pairing-ca.pem").write_text(pem, encoding="ascii")
        public["pairing_ca"] = "pairing-ca.pem"
    (destination / "device-services.json").write_text(json.dumps(public, indent=2), encoding="utf-8")


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--copy-tools', type=Path, required=True)
    parser.add_argument('--device-services', type=Path)
    args = parser.parse_args()
    copy_release_tools(PROJECT_ROOT / 'tools', args.copy_tools)
    if args.device_services:
        copy_device_services(args.device_services, args.copy_tools.parent / "_internal")
