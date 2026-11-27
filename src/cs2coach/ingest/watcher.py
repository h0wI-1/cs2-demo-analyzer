"""Polling folder watcher (no external dependencies)."""
from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger(__name__)

WATCH_EXTS = {".dem", ".zst", ".gz", ".zip", ".rar", ".7z", ".bz2"}
_MB = 1024 * 1024


def fingerprint(path: Path) -> str:
    """sha1 over size + first and last MB (cheap even for huge demos)."""
    size = path.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(_MB))
        if size > _MB:
            f.seek(max(size - _MB, _MB))
            h.update(f.read(_MB))
    return h.hexdigest()


class FolderWatcher:
    def __init__(self, dirs: Iterable[str | Path], on_new: Callable[[Path], None], *,
                 interval: float = 3.0, stable_checks: int = 2, process_existing: bool = False,
                 exts: Iterable[str] = WATCH_EXTS):
        self.dirs = [Path(d) for d in dirs]
        self.on_new = on_new
        self.interval = interval
        self.stable_checks = stable_checks
        self.exts = {e.lower() for e in exts}
        self._pending: dict[Path, tuple[int, int]] = {}  # path -> (size, stable count)
        self._seen_fp: set[str] = set()
        self._skip: set[Path] = set()  # pre-existing files when process_existing=False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if not process_existing:
            self._skip = set(self._list_files())

    def _list_files(self) -> list[Path]:
        out = []
        for d in self.dirs:
            try:
                for p in d.iterdir():
                    if p.suffix.lower() in self.exts and p.is_file():
                        out.append(p)
            except OSError:
                continue
        return out

    def scan_once(self) -> list[Path]:
        """One polling step; returns files passed to on_new in this step."""
        fired: list[Path] = []
        current = set(self._list_files())
        for gone in [p for p in self._pending if p not in current]:
            del self._pending[gone]
        for p in current:
            if p in self._skip:
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            prev = self._pending.get(p)
            if size == 0:
                self._pending[p] = (size, 0)
                continue
            count = prev[1] + 1 if prev and prev[0] == size else 0
            self._pending[p] = (size, count)
            if count < self.stable_checks - 1:  # need `stable_checks` equal consecutive sizes
                continue
            try:
                fp = fingerprint(p)
            except OSError:
                continue
            del self._pending[p]
            self._skip.add(p)
            if fp in self._seen_fp:
                continue
            self._seen_fp.add(fp)
            try:
                self.on_new(p)
            except Exception:
                log.exception("on_new failed for %s", p)
            fired.append(p)
        return fired

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception:
                log.exception("watcher scan failed")
            self._stop.wait(self.interval)

    def start(self) -> "FolderWatcher":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="folder-watcher", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.interval + 2)
            self._thread = None
