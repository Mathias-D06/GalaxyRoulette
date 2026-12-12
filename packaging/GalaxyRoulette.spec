# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for dist\GalaxyRoulette\ (folder bundle, no console).
# packaging\build.ps1 runs this and packages the result with Inno Setup (GalaxyRoulette.iss).
import os

ROOT = os.path.dirname(SPECPATH)  # noqa: F821 (PyInstaller defines it)

# PySide6-Essentials still ships modules a small widgets app never touches; leave them out.
UNUSED = ("PySide6/qml/", "Qt6Quick", "Qt6Qml", "Qt6Pdf", "Qt6Designer", "Qt6Help",
          "Qt6Sql", "Qt6Test", "Qt6VirtualKeyboard", "Qt6ShaderTools", "/translations/")


def needed(dest: str) -> bool:
    path = dest.replace("\\", "/")
    return not any(part in path for part in UNUSED)


a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"],
    noarchive=False,
    optimize=0,
)
a.binaries = [b for b in a.binaries if needed(b[0])]
a.datas = [d for d in a.datas if needed(d[0])]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GalaxyRoulette",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=os.path.join(ROOT, "packaging", "version_info.txt"),
    icon=[os.path.join(ROOT, "assets", "icon.ico")],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GalaxyRoulette",
)
