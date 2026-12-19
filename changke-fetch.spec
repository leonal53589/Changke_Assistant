# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import runpy

release = runpy.run_path(str(Path(SPECPATH) / "scripts/release.py"))


a = Analysis(
    ['gui_app.py'],
    pathex=[],
    binaries=[],
    datas=release["desktop_data"](),
    hiddenimports=['webview.platforms.gtk', 'playwright.sync_api', 'gi.repository.Gtk'],
    hookspath=[],
    hooksconfig={'gi': {'icons': [], 'themes': [], 'languages': ['zh_CN'], 'module-versions': {'Gtk': '3.0'}}},
    runtime_hooks=[],
    excludes=['matplotlib', 'numpy', 'pandas', 'scipy', 'torch', 'PyQt5', 'PyQt6',
              'PySide2', 'PySide6', 'tkinter', 'webview.platforms.qt', 'webview.platforms.winforms'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='changke-fetch',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='changke-fetch',
)
