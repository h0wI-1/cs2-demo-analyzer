"""Voice extraction via bundled csgove (akiver, MIT). Returns None if unavailable."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional


def _bin_dir() -> Path:
    # PyInstaller: sys._MEIPASS/cs2coach/resources/bin ; dev: package dir
    return Path(__file__).resolve().parent / "resources" / "bin"


def csgove_path() -> Optional[Path]:
    p = _bin_dir() / ("csgove.exe" if sys.platform == "win32" else "csgove")
    return p if p.exists() else None


def _out_dir(dem: Path) -> Path:
    try:
        from . import paths  # type: ignore
        base = Path(paths.app_dir()) / "cache" / "voice"
    except Exception:
        base = Path(tempfile.gettempdir()) / "cs2coach_voice"
    out = base / re.sub(r"[^\w.-]", "_", dem.stem)
    out.mkdir(parents=True, exist_ok=True)
    return out


def collect_wavs(out: Path) -> dict[str, Path]:
    res: dict[str, Path] = {}
    for f in sorted(out.rglob("*.wav")):
        m = re.search(r"(7656\d{13})", f.name) or re.search(r"(\d{17})", f.name)
        if m:
            res[m.group(1)] = f
    return res


def extract_voice(dem: Path, timeout: float = 300) -> Optional[dict[str, Path]]:
    exe = csgove_path()
    dem = Path(dem)
    if exe is None or not dem.exists():
        return None
    out = _out_dir(dem)
    try:
        subprocess.run([str(exe), "-mode=split_compact", f"-output={out}", str(dem)],
                       capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    wavs = collect_wavs(out)
    return wavs or None
