"""Format detection (by signature) and safe unpacking of demo files into app_dir()/demos."""
from __future__ import annotations

import bz2
import gzip
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MAX_UNPACKED_BYTES = 2 * 1024**3  # 2 GiB total per ensure_dem call
MAX_DEPTH = 4
_CHUNK = 1024 * 1024

SIGNATURES: list[tuple[bytes, str]] = [
    (b"PBDEMS2", "dem"),
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x1f\x8b", "gzip"),
    (b"BZh", "bzip2"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
]
_STRIP_SUFFIXES = {".zst", ".gz", ".bz2", ".zip", ".rar", ".7z", ".dem"}


class UnpackError(Exception):
    """Base class for unpacking errors (messages are user-facing, Russian)."""


class UnsupportedFormat(UnpackError):
    pass


class UnsafeArchive(UnpackError):
    pass


class ArchiveTooLarge(UnpackError):
    pass


class MissingDependency(UnpackError):
    pass


def app_dir() -> Path:
    from cs2coach.paths import app_dir as _app_dir  # called lazily on purpose

    return Path(_app_dir())


def demos_dir() -> Path:
    d = app_dir() / "demos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sniff(path: Path) -> str:
    """Return 'dem', 'zstd', 'gzip', 'bzip2', 'zip', 'rar', '7z' or 'unknown' by file signature."""
    with open(path, "rb") as f:
        head = f.read(16)
    for sig, name in SIGNATURES:
        if head.startswith(sig):
            return name
    return "unknown"


class _Budget:
    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def add(self, n: int) -> None:
        self.used += n
        if self.used > self.limit:
            raise ArchiveTooLarge(
                f"Распакованные данные превышают лимит {self.limit // 1024**2} МБ "
                "(возможна архивная бомба)."
            )


def _check_member_name(name: str) -> None:
    norm = name.replace("\\", "/")
    p = PurePosixPath(norm)
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in p.parts or "\x00" in name:
        raise UnsafeArchive(f"Небезопасный путь в архиве: {name!r}")


def _safe_base(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[^\w.\-]", "_", base, flags=re.UNICODE).strip(".") or "demo"
    return base


def _dem_name(name: str) -> str:
    base = _safe_base(name)
    while True:
        p = Path(base)
        if p.suffix.lower() in _STRIP_SUFFIXES:
            base = p.stem
        else:
            break
    return (base or "demo") + ".dem"


def _copy_limited(src, dst, budget: _Budget) -> None:
    while True:
        chunk = src.read(_CHUNK)
        if not chunk:
            return
        budget.add(len(chunk))
        dst.write(chunk)


def _tmp_in(scratch: Path) -> Path:
    fd, name = tempfile.mkstemp(dir=scratch, prefix="part-")
    os.close(fd)
    return Path(name)


def _finish_dem(tmp: Path, out_dir: Path, name: str) -> Path:
    target = out_dir / _dem_name(name)
    os.replace(tmp, target)
    return target


def _handle_file(src: Path, display_name: str, out_dir: Path, scratch: Path, depth: int,
                 budget: _Budget, first_only: bool) -> list[Path]:
    """Process an (untrusted) file already on disk in scratch; returns resulting .dem paths."""
    if depth > MAX_DEPTH:
        raise UnsafeArchive("Слишком глубокая вложенность архивов.")
    fmt = sniff(src)
    if fmt == "dem":
        return [_finish_dem(src, out_dir, display_name)]
    if fmt in ("zstd", "gzip", "bzip2"):
        tmp = _tmp_in(scratch)
        try:
            with open(tmp, "wb") as dst:
                if fmt == "gzip":
                    with gzip.open(src, "rb") as s:
                        _copy_limited(s, dst, budget)
                elif fmt == "bzip2":
                    with bz2.open(src, "rb") as s:
                        _copy_limited(s, dst, budget)
                else:
                    try:
                        import zstandard
                    except ImportError as e:
                        raise MissingDependency(
                            "Для .zst нужен пакет 'zstandard' (pip install zstandard)."
                        ) from e
                    with open(src, "rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as s:
                        _copy_limited(s, dst, budget)
        except UnpackError:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as e:  # corrupt stream: OSError/EOFError/ZstdError/...
            tmp.unlink(missing_ok=True)
            raise UnpackError(f"Не удалось распаковать файл ({fmt}): {e}") from e
        return _handle_file(tmp, display_name, out_dir, scratch, depth + 1, budget, first_only)
    if fmt == "zip":
        return _handle_zip(src, out_dir, scratch, depth, budget, first_only)
    if fmt == "7z":
        return _handle_7z(src, out_dir, scratch, depth, budget, first_only)
    if fmt == "rar":
        return _handle_rar(src, out_dir, scratch, depth, budget, first_only)
    raise UnsupportedFormat(
        "Файл не похож на демо CS2 (ожидается PBDEMS2) или поддерживаемый архив "
        "(.zst/.gz/.bz2/.zip/.rar/.7z)."
    )


def _handle_zip(src, out_dir, scratch, depth, budget, first_only):
    results: list[Path] = []
    try:
        zf = zipfile.ZipFile(src)
    except zipfile.BadZipFile as e:
        raise UnpackError(f"Повреждённый zip-архив: {e}") from e
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        for i in infos:
            _check_member_name(i.filename)
        if sum(i.file_size for i in infos) > budget.limit:
            raise ArchiveTooLarge("Архив распаковывается в слишком большой объём (лимит превышен).")
        for info in infos:
            if info.flag_bits & 0x1:
                raise UnpackError("Архив защищён паролем.")
            tmp = _tmp_in(scratch)
            try:
                with zf.open(info) as s, open(tmp, "wb") as dst:
                    _copy_limited(s, dst, budget)
                try:
                    found = _handle_file(tmp, info.filename, out_dir, scratch, depth + 1, budget, first_only)
                except UnsupportedFormat:
                    tmp.unlink(missing_ok=True)  # unrelated member (e.g. readme.txt)
                    continue
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            results.extend(found)
            if first_only and results:
                break
    return results


def _walk_files(root: Path):
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for fn in files:
            p = Path(dirpath) / fn
            if p.is_symlink():
                continue
            yield p


def _handle_extracted_dir(root: Path, out_dir, scratch, depth, budget, first_only):
    results: list[Path] = []
    for p in sorted(_walk_files(root)):
        rel = p.relative_to(root).as_posix()
        budget.add(p.stat().st_size)
        try:
            results.extend(_handle_file(p, rel, out_dir, scratch, depth + 1, budget, first_only))
        except UnsupportedFormat:
            continue
        if first_only and results:
            break
    return results


def _handle_7z(src, out_dir, scratch, depth, budget, first_only):
    try:
        import py7zr
    except ImportError as e:
        raise MissingDependency("Для .7z нужен пакет 'py7zr' (pip install py7zr).") from e
    work = Path(tempfile.mkdtemp(dir=scratch, prefix="7z-"))
    try:
        with py7zr.SevenZipFile(src) as z:
            if z.needs_password():
                raise UnpackError("Архив защищён паролем.")
            names = [i.filename for i in z.list()]
            for n in names:
                _check_member_name(n)
            total = sum((i.uncompressed or 0) for i in z.list())
            if total > budget.limit:
                raise ArchiveTooLarge("Архив распаковывается в слишком большой объём (лимит превышен).")
            z.extractall(path=work)
        return _handle_extracted_dir(work, out_dir, scratch, depth, budget, first_only)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _handle_rar(src, out_dir, scratch, depth, budget, first_only):
    try:
        import rarfile
    except ImportError as e:
        raise MissingDependency("Для .rar нужен пакет 'rarfile' и утилита unrar/7z.") from e
    results: list[Path] = []
    try:
        rf = rarfile.RarFile(src)
    except Exception as e:
        raise UnpackError(f"Не удалось открыть rar-архив: {e}") from e
    with rf:
        infos = [i for i in rf.infolist() if not i.is_dir()]
        for i in infos:
            _check_member_name(i.filename)
        if sum(i.file_size for i in infos) > budget.limit:
            raise ArchiveTooLarge("Архив распаковывается в слишком большой объём (лимит превышен).")
        for info in infos:
            tmp = _tmp_in(scratch)
            try:
                with rf.open(info) as s, open(tmp, "wb") as dst:
                    _copy_limited(s, dst, budget)
                try:
                    found = _handle_file(tmp, info.filename, out_dir, scratch, depth + 1, budget, first_only)
                except UnsupportedFormat:
                    tmp.unlink(missing_ok=True)
                    continue
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            results.extend(found)
            if first_only and results:
                break
    return results


def ensure_dems(path: Path, max_bytes: int = MAX_UNPACKED_BYTES) -> list[Path]:
    """Return all .dem files obtained from `path` (plain .dem is returned as is)."""
    path = Path(path)
    if not path.is_file():
        raise UnpackError(f"Файл не найден: {path}")
    if sniff(path) == "dem":
        return [path]
    return _run(path, max_bytes, first_only=False)


def ensure_dem(path: Path, max_bytes: int = MAX_UNPACKED_BYTES) -> Path:
    """Return a .dem path for any supported input. A plain .dem is returned unchanged;
    otherwise the demo is unpacked into app_dir()/demos (format detected by signature)."""
    path = Path(path)
    if not path.is_file():
        raise UnpackError(f"Файл не найден: {path}")
    if sniff(path) == "dem":
        return path
    found = _run(path, max_bytes, first_only=True)
    return found[0]


def _run(path: Path, max_bytes: int, first_only: bool) -> list[Path]:
    out_dir = demos_dir()
    scratch = Path(tempfile.mkdtemp(dir=out_dir, prefix=".unpack-"))
    budget = _Budget(max_bytes)
    try:
        # work on a private copy of the source name only; source itself is read-only
        link = scratch / "input"
        try:
            os.symlink(path.resolve(), link)
            src = link
        except OSError:
            src = path
        res = _handle_file_src(src, path.name, out_dir, scratch, budget, first_only)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if not res:
        raise UnpackError("В архиве не найдено ни одной демки (.dem).")
    return res


def _handle_file_src(src, name, out_dir, scratch, budget, first_only):
    # _handle_file moves a plain dem with os.replace, which must never consume the user's source file;
    # sources that are plain .dem are short-circuited by the callers, so only archives get here.
    return _handle_file(src, name, out_dir, scratch, 0, budget, first_only)
