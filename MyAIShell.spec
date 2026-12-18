# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：生成单文件 MyAIShell.exe。

打包命令（在本目录）：
    .venv\\Scripts\\pyinstaller.exe --noconfirm --clean MyAIShell.spec
产物：dist\\MyAIShell.exe
"""
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("paramiko")
hidden += collect_submodules("pyte")        # 终端模拟器（交互式全屏程序原地刷新）
hidden += collect_submodules("wcwidth")     # pyte 的宽字符依赖
hidden += collect_submodules("myaishell")   # 含函数内延迟导入的模块（hostkey_ui 等）

excludes = [
    "tkinter", "unittest", "pydoc_data", "test", "lib2to3",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuick3D", "PySide6.QtQuickWidgets",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.Qt3DCore",
    "PySide6.Qt3DRender", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSql", "PySide6.QtTest",
    "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtSerialPort",
    "matplotlib", "numpy", "pandas", "scipy", "PIL",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("assets/myaishell.ico", "assets"),
        ("assets/check.png", "assets"),
        ("assets/close.png", "assets"),
        ("assets/close-hover.png", "assets"),
        ("assets/sponsor-wechat.jpg", "assets"),
        ("assets/sponsor-alipay.jpg", "assets"),
    ],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MyAIShell",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/myaishell.ico",
    version="assets/version_info.txt",
)
