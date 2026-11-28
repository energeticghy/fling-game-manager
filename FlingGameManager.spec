# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（单目录 + 无控制台）。

关键点：console=False（--windowed）—— 旧版用 --console 再 ShowWindow 隐藏，
在 Windows Terminal 作为默认终端的机器上会先弹出一个黑色终端窗口，这就是用户
反馈的「启动时弹出图片这个框」。2.0 直接用 Windows 子系统，根本不创建控制台。
"""

import os

BASE = os.path.abspath(os.getcwd())

datas = [
    (os.path.join(BASE, "data", "name_zh.json"), "data"),
    (os.path.join(BASE, "data", "background.jpg"), "data"),
    (os.path.join(BASE, "data", "app_icon.png"), "data"),
    (os.path.join(BASE, "data", "app.ico"), "data"),
]

hiddenimports = [
    "bs4",
    "soupsieve",
    "lxml",
    "lxml.etree",
    "lxml._elementpath",
    "PIL.ImageTk",
    "PIL._tkinter_finder",
    "tkinter",
    "tkinter.ttk",
    "tkinter.filedialog",
    "tkinter.messagebox",
    "flingmgr.fling.source",
    "flingmgr.xiaoxing.source",
    "flingmgr.scanners.steam",
    "flingmgr.scanners.epic",
    "flingmgr.scanners.gog",
    "flingmgr.scanners.manual",
    "flingmgr.scanners.all",
    "flingmgr.library",
]

a = Analysis(
    ["main.py"],
    pathex=[BASE],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "numpy",
        "pandas",
        "scipy",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "IPython",
        "pytest",
        "setuptools",
        "pkg_resources",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FlingGameManager",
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
    icon=os.path.join(BASE, "data", "app.ico"),
    version=os.path.join(BASE, "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FlingGameManager",
)
