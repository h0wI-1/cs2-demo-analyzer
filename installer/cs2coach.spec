# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller installer/cs2coach.spec --noconfirm   (из корня репозитория)
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
PKG = ROOT / "src" / "cs2coach"

datas, binaries, hiddenimports = [], [], []

# Статический UI и бандлируемые бинарники (llama.cpp, csgove.exe).
if (PKG / "web").exists():
    datas.append((str(PKG / "web"), "cs2coach/web"))
if (PKG / "resources" / "bin").exists():
    datas.append((str(PKG / "resources" / "bin"), "cs2coach/resources/bin"))
if (PKG / "resources").exists():
    for sub in (PKG / "resources").iterdir():
        if sub.is_dir() and sub.name != "bin":
            datas.append((str(sub), f"cs2coach/resources/{sub.name}"))

for pkg in ("demoparser2", "polars", "pyarrow", "webview", "py7zr", "pynvml", "zstandard"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:  # пакет может отсутствовать на сборочной машине
        print(f"WARNING: collect_all({pkg}) failed: {exc}")

hiddenimports += collect_submodules("cs2coach")
hiddenimports += collect_submodules("uvicorn") + ["h11", "anyio", "httpx", "rarfile"]

a = Analysis(
    [str(PKG / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CS2Coach",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # windowed
    icon=str(ROOT / "installer" / "assets" / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="CS2Coach",  # -> dist/CS2Coach/CS2Coach.exe
)
