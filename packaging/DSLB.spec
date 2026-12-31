# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-dir 打包配置（Windows 测试分发用）。"""
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"

# 只收集运行期非 .py 资源：vendor/mpv、vendor/7zip、位图资源与 Fluent 图标字体。
datas = []
for pkg in ("dslb", "dslb_downloader"):
    base = SRC / pkg
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix in (".py", ".pyc", ".pyo"):
            continue
        rel = path.relative_to(SRC)
        datas.append((str(path), str(rel.parent)))

a = Analysis(
    [str(ROOT / "packaging" / "dslb_entry.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "mpv",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "PyInstaller", "tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DSLB",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "packaging" / "dslb.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DSLB",
)
