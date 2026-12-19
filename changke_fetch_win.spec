# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 6 on Windows. The WebView2 runtime itself is a system component."""
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata
from pathlib import Path
import runpy

release = runpy.run_path(str(Path(SPECPATH) / "scripts/release.py"))

a = Analysis(
    ['gui_app.py'],
    datas=(release["desktop_data"]() + collect_data_files('webview', subdir='lib')
           + collect_data_files('pypdfium2') + collect_data_files('pypdfium2_raw')
           + copy_metadata('pypdfium2')),
    binaries=collect_dynamic_libs('pypdfium2_raw'),
    hiddenimports=['webview.platforms.winforms', 'webview.platforms.edgechromium',
                   'clr', 'pythonnet', 'playwright.sync_api', 'pypdf', 'pypdfium2'],
    excludes=['matplotlib', 'numpy', 'scipy', 'pandas', 'torch', 'PyQt5', 'PyQt6',
              'PySide2', 'PySide6', 'tkinter', 'webview.platforms.qt', 'webview.platforms.gtk'],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name='ChangkeFetch',
    console=False, icon='assets/icon.ico', upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name='ChangkeFetch', upx=False)
