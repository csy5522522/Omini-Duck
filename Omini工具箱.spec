# -*- mode: python ; coding: utf-8 -*-

import sys
from pathlib import Path

sys.path.insert(0, str(Path(SPECPATH)))
sys.path.insert(0, str(Path(SPECPATH) / 'src'))
from release_packaging import EXCLUDED_QT_FRONTENDS, keep_resource

a = Analysis(
    ['src/app.py'],
    pathex=[str(Path(SPECPATH)), str(Path(SPECPATH) / 'src')],
    binaries=[],
    datas=[
        ('assets/checkbox-tick.svg', 'assets'),
        ('assets/combo-chevron.svg', 'assets'),
        ('assets/desktop-welcome-duck.png', 'assets'),
        ('assets/omini_icon.ico', 'assets'),
    ],
    hiddenimports=['socks'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['src/runtime_hook.py'],
    excludes=EXCLUDED_QT_FRONTENDS,
    noarchive=False,
    optimize=0,
)
a.datas = [entry for entry in a.datas if keep_resource(entry[0])]
a.binaries = [entry for entry in a.binaries if keep_resource(entry[0])]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Omini工具箱',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/omini_icon.ico'],
)
# A separate one-file executable can recover the desktop even while its Qt or
# Python runtime is being replaced. It only imports the updater's standard library.
update_analysis = Analysis(['src/delta_apply.py'], pathex=[str(Path(SPECPATH) / 'src')])
update_helper = EXE(
    PYZ(update_analysis.pure),
    update_analysis.scripts,
    update_analysis.binaries,
    update_analysis.datas,
    [],
    name='OminiUpdate',
    console=False,
    upx=False,
    icon=['assets/omini_icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    [('OminiUpdate.exe', update_helper.name, 'EXECUTABLE')],
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Omini工具箱',
)
