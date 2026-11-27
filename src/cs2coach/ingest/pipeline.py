"""Job queue: download -> unpack -> parse -> analyze -> report. Persistent in SQLite (jobs.db)."""
from __future__ import annotations

import importlib
import json
import logging
import queue
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import unpack
from .faceit import DownloadsNotAvailable, FaceitClient, FaceitError
from .watcher import FolderWatcher

log = logging.getLogger(__name__)

STATUSES = ("queued", "downloading", "unpacking", "parsing", "analyzing", "reporting", "done", "error")
FINAL = ("done", "error")
KINDS = ("faceit", "file", "watch")
# progress ranges (0-100) per stage
_RANGES = {"downloading": (3, 30), "unpacking": (30, 40), "parsing": (40, 70),
           "analyzing": (70, 85), "reporting": (85, 99)}

_CORE_FUNCS = {  # name -> module in cs2coach
    "parse_demo": "parser", "extract_duels": "duels", "aggregate": "metrics",
    "rank_priorities": "priorities", "build_report": "report",
}


@dataclass
class Job:
    kind: str  # 'faceit' | 'file' | 'watch'
    steamid: int | None = None
    path: str | None = None            # file
    paths: list[str] | None = None     # file: several demos analysed together (path = first)
    player: str | None = None          # faceit: profile link or nickname
    demo_count: int | None = None      # faceit (default from config)
    watch_dirs: list[str] | None = None  # watch (default from config)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "queued"
    progress: int = 0
    message: str = ""
    error: str | None = None
    result: dict | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)


def _app_dir() -> Path:
    return unpack.app_dir()


def _cfg_get(cfg: Any, key: str, default=None):
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    return getattr(cfg, key, default)


def _load_cfg():
    from cs2coach.config import load_config

    return load_config()


class JobQueue:
    def __init__(self, db_path: Path | None = None, workers: int = 2, *,
                 core: dict[str, Callable] | None = None,
                 faceit_factory: Callable[[str, str | None], FaceitClient] | None = None,
                 watch_interval: float = 3.0):
        self.db_path = Path(db_path) if db_path else _app_dir() / "jobs.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._core = dict(core or {})
        self._faceit_factory = faceit_factory or (lambda key, tok: FaceitClient(key, tok))
        self._watch_interval = watch_interval
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, status TEXT, progress INTEGER, "
            "message TEXT, error TEXT, payload TEXT, result TEXT, created_at REAL, updated_at REAL)")
        self._db.commit()
        # jobs interrupted by a previous shutdown can never finish
        with self._lock:
            self._db.execute(
                "UPDATE jobs SET status='error', error='Прервано перезапуском приложения', updated_at=? "
                "WHERE status NOT IN ('done','error')", (time.time(),))
            self._db.commit()
        self._q: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._watchers: dict[str, FolderWatcher] = {}
        self._threads = [threading.Thread(target=self._worker, name=f"job-worker-{i}", daemon=True)
                         for i in range(max(1, workers))]
        for t in self._threads:
            t.start()

    # ---- persistence -----------------------------------------------------
    _PAYLOAD_KEYS = ("steamid", "path", "paths", "player", "demo_count", "watch_dirs")

    def _insert(self, job: Job) -> None:
        payload = {k: getattr(job, k) for k in self._PAYLOAD_KEYS}
        with self._lock:
            self._db.execute(
                "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
                (job.id, job.kind, job.status, job.progress, job.message, job.error,
                 json.dumps(payload), None, job.created_at, job.updated_at))
            self._db.commit()

    def _update(self, job_id: str, **fields) -> None:
        if "progress" in fields:
            fields["progress"] = max(0, min(100, int(fields["progress"])))
        if "result" in fields:
            fields["result"] = json.dumps(fields["result"], ensure_ascii=False) if fields["result"] is not None else None
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
            self._db.commit()

    def _row(self, row) -> dict:
        (id_, kind, status, progress, message, error, payload, result, created, updated) = row
        d = {"id": id_, "kind": kind, "status": status, "progress": progress, "message": message or "",
             "error": error, "result": json.loads(result) if result else None,
             "created_at": created, "updated_at": updated}
        d.update(json.loads(payload or "{}"))
        return d

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list_jobs(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def wait(self, job_id: str, timeout: float = 60.0) -> dict:
        end = time.time() + timeout
        while True:
            j = self.get(job_id)
            if j is None:
                raise KeyError(job_id)
            if j["status"] in FINAL or time.time() > end:
                return j
            time.sleep(0.02)

    # ---- API -------------------------------------------------------------
    def submit(self, job: Job) -> str:
        if job.kind not in KINDS:
            raise ValueError(f"Неизвестный тип задания: {job.kind}")
        if job.kind == "file" and not job.path:
            raise ValueError("Для задания 'file' нужен path.")
        if job.kind == "faceit" and not job.player:
            raise ValueError("Для задания 'faceit' нужен player (ник или ссылка на профиль).")
        job.status, job.progress = "queued", 0
        self._insert(job)
        if job.kind == "watch":
            self._start_watch(job)
        else:
            self._q.put(job.id)
        return job.id

    def stop_watch(self, job_id: str) -> None:
        w = self._watchers.pop(job_id, None)
        if w:
            w.stop()
        j = self.get(job_id)
        if j and j["status"] not in FINAL:
            self._update(job_id, status="done", progress=100, message="Наблюдение остановлено")

    def shutdown(self) -> None:
        self._stop.set()
        for jid in list(self._watchers):
            self.stop_watch(jid)
        for _ in self._threads:
            self._q.put(None)
        for t in self._threads:
            t.join(timeout=5)
        with self._lock:
            self._db.close()

    # ---- watch -----------------------------------------------------------
    def _start_watch(self, job: Job) -> None:
        try:
            dirs = job.watch_dirs or list(_cfg_get(_load_cfg(), "watch_dirs", []) or [])
            if not dirs:
                raise FaceitError("Не заданы папки для наблюдения (watch_dirs).")

            def on_new(p: Path) -> None:
                self.submit(Job(kind="file", path=str(p), steamid=job.steamid))

            w = FolderWatcher(dirs, on_new, interval=self._watch_interval)
            self._watchers[job.id] = w
            w.start()
            # statuses are fixed by the contract; a watch job stays 'queued' while it is active
            self._update(job.id, message="Наблюдение за папками: " + ", ".join(map(str, dirs)))
        except Exception as e:
            self._update(job.id, status="error", error=str(e))

    # ---- worker ----------------------------------------------------------
    def _worker(self) -> None:
        while not self._stop.is_set():
            jid = self._q.get()
            if jid is None:
                return
            self._run(jid)

    def _run(self, jid: str) -> None:
        j = self.get(jid)
        if not j:
            return
        try:
            if j["kind"] == "file":
                files = [Path(p) for p in (j.get("paths") or [j["path"]])]
                demos = self._stage_unpack(jid, files)
                steamid = j.get("steamid")
                if steamid is None:  # folder mode: fall back to the saved "my SteamID64"
                    steamid = _saved_steamid()
            else:
                demos, steamid = self._faceit_fetch(jid, j)
            self._finish(jid, demos, steamid)
        except Exception as e:
            if isinstance(e, (unpack.UnpackError, FaceitError, ValueError)):
                msg = str(e)
            else:
                log.exception("job %s failed", jid)
                msg = f"Внутренняя ошибка: {type(e).__name__}: {e}"
            self._update(jid, status="error", error=msg, message=msg)

    def _prog(self, jid: str, status: str, i: int, n: int, message: str = "") -> None:
        lo, hi = _RANGES[status]
        self._update(jid, status=status, progress=lo + (hi - lo) * i / max(n, 1), message=message)

    def _fn(self, name: str) -> Callable:
        if name in self._core:
            return self._core[name]
        try:
            return getattr(importlib.import_module(f"cs2coach.{_CORE_FUNCS[name]}"), name)
        except (ImportError, AttributeError):
            log.warning("core.%s is not available yet, using stub", name)
            return lambda *a, **k: None

    def _stage_unpack(self, jid: str, files: list[Path]) -> list[Path]:
        out: list[Path] = []
        for i, f in enumerate(files):
            self._prog(jid, "unpacking", i, len(files), f"Распаковка: {f.name}")
            out.append(unpack.ensure_dem(f))
        self._prog(jid, "unpacking", len(files), len(files))
        return out

    def _faceit_fetch(self, jid: str, j: dict) -> tuple[list[Path], int | None]:
        cfg = _load_cfg()
        token = _cfg_get(cfg, "downloads_token")
        if not token:
            raise DownloadsNotAvailable()
        client = self._faceit_factory(_cfg_get(cfg, "faceit_api_key", ""), token)
        try:
            self._prog(jid, "downloading", 0, 1, "Поиск игрока на Faceit")
            player = client.resolve_player(j["player"])
            n = int(j.get("demo_count") or _cfg_get(cfg, "demo_count", 30) or 30)
            matches = [m for m in client.recent_matches(player["player_id"], n) if m.demo_urls]
            if not matches:
                raise FaceitError("У игрока нет недавних матчей CS2 с доступными демками.")
            demos: list[Path] = []
            errors: list[str] = []
            for i, m in enumerate(matches):
                self._prog(jid, "downloading", i, len(matches), f"Скачивание демки {i + 1}/{len(matches)}")
                try:
                    raw = client.download_demo(m)
                    try:
                        demos.append(unpack.ensure_dem(raw))
                    finally:
                        if raw.exists() and sniff_not_dem(raw):
                            raw.unlink(missing_ok=True)
                except DownloadsNotAvailable:
                    raise
                except (FaceitError, unpack.UnpackError) as e:
                    errors.append(f"{m.match_id}: {e}")
            if not demos:
                raise FaceitError("Не удалось получить ни одной демки. " + "; ".join(errors[:3]))
            return demos, j.get("steamid") or player["steamid64"]
        finally:
            close = getattr(client, "close", None)
            if close:
                close()

    def _finish(self, jid: str, demos: list[Path], steamid: int | None) -> None:
        n = len(demos)
        parse, extract, aggregate = self._fn("parse_demo"), self._fn("extract_duels"), self._fn("aggregate")
        rank, build = self._fn("rank_priorities"), self._fn("build_report")
        parsed = []
        for i, d in enumerate(demos):
            self._prog(jid, "parsing", i, n, f"Разбор демки {i + 1}/{n}: {d.name}")
            parsed.append(parse(d))
        self._prog(jid, "parsing", n, n)
        result: dict = {"demos": [str(d) for d in demos], "steamid": steamid}
        if steamid is None:
            self._update(jid, status="done", progress=100, result=result,
                         message="Демки разобраны; steamid не указан — отчёт не строился")
            return
        duels = []
        for i, p in enumerate(parsed):
            self._prog(jid, "analyzing", i, n, f"Анализ дуэлей {i + 1}/{n}")
            duels.append(extract(p, steamid))
        duels_all = _concat(duels)
        agg = aggregate(duels_all)
        prio = rank(agg)
        self._prog(jid, "reporting", 0, 1, "Построение отчёта")
        report = build(steamid, [str(d) for d in demos])
        if report is not None:
            rdir = _app_dir() / "reports"
            rdir.mkdir(parents=True, exist_ok=True)
            rpath = rdir / f"{jid}.json"
            rpath.write_text(json.dumps(report, ensure_ascii=False, default=str), encoding="utf-8")
            result["report_id"] = jid
            result["report_path"] = str(rpath)
        else:
            result["stub"] = True
        result["priorities_ready"] = prio is not None
        self._update(jid, status="done", progress=100, result=result, message="Готово")


def _saved_steamid() -> int | None:
    try:
        v = str(_cfg_get(_load_cfg(), "last_steamid", "") or "").strip()
        return int(v) if v.isdigit() else None
    except Exception:
        return None


def sniff_not_dem(p: Path) -> bool:
    try:
        return unpack.sniff(p) != "dem"
    except OSError:
        return False


def _concat(items: list):
    items = [x for x in items if x is not None]
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    try:
        import polars as pl

        return pl.concat(items, how="vertical_relaxed")
    except Exception:
        return items[0]


_default: JobQueue | None = None
_default_lock = threading.Lock()


def get_pipeline() -> JobQueue:
    global _default
    with _default_lock:
        if _default is None:
            _default = JobQueue()
        return _default


def submit(job: Job) -> str:
    return get_pipeline().submit(job)
