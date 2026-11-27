"""FastAPI local server. Binds to 127.0.0.1 only (see launcher)."""
from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import hardware

MAX_UPLOAD = 4 * 1024 ** 3
MAX_FILES = 30           # files per /api/inspect
MAX_UPLOADS_KEPT = 20    # upload registry size
MAX_COMPARE_DEMOS = 60
WEB_DIR = Path(__file__).parent / "web"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
SECRET_KEYS = ("faceit_api_key", "downloads_token")
DEFAULT_CFG = {"faceit_api_key": "", "downloads_token": "", "watch_dirs": [], "demo_count": 30,
               "lang": "ru", "llm_enabled": True, "last_steamid": ""}


def _app_dir() -> Path:
    try:
        from . import paths  # type: ignore
        d = Path(paths.app_dir())
    except Exception:
        d = Path.home() / ".local" / "share" / "cs2coach"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_cfg() -> dict:
    try:
        from . import config  # type: ignore
        cfg = dict(config.load_config())
    except Exception:
        f = _app_dir() / "config.json"
        try:
            cfg = json.loads(f.read_text("utf-8"))
        except Exception:
            cfg = {}
    return {**DEFAULT_CFG, **cfg}


def _save_cfg(cfg: dict) -> None:
    try:
        from . import config  # type: ignore
        config.save_config(cfg)
    except Exception:
        (_app_dir() / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")


def _safe_name(name: str) -> str:
    name = Path(name or "demo").name
    return re.sub(r"[^\w.\- ]", "_", name)[:120] or "demo"


def _valid_steamid(v) -> Optional[str]:
    v = str(v or "").strip()
    if not v:
        return None
    if not re.fullmatch(r"\d{15,20}", v):
        raise HTTPException(400, "SteamID64 должен состоять из 15-20 цифр")
    return v


def _stringify_ids(obj):
    """JS loses precision on SteamID64 (> 2^53): send every steamid as a string."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and (k in ("steamid", "sid") or k.endswith("_steamid")) \
                    and isinstance(v, int) and not isinstance(v, bool):
                v = str(v)
            out[k] = _stringify_ids(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_stringify_ids(x) for x in obj]
    return obj


def _demo_players(pd) -> dict[int, dict]:
    """steamid -> {name, team, kills, deaths} for one parsed demo."""
    teams: dict[int, str] = {}
    try:
        t = pd.ticks
        if t.height and "team" in t.columns:
            t0 = int(pd.rounds["start_tick"].min()) if pd.rounds.height else int(t["tick"].min())
            sub = t.filter((t["tick"] >= t0) & t["team"].is_not_null()).sort("tick") \
                .unique("steamid", keep="first", maintain_order=True)
            teams = {int(a): str(b) for a, b in zip(sub["steamid"].to_list(), sub["team"].to_list())}
    except Exception:
        pass
    kills: dict[int, int] = {}
    deaths: dict[int, int] = {}
    try:
        d = pd.deaths
        if d.height:
            for a, v in zip(d["attacker"].to_list(), d["victim"].to_list()):
                if a and a != v:
                    kills[int(a)] = kills.get(int(a), 0) + 1
                if v:
                    deaths[int(v)] = deaths.get(int(v), 0) + 1
    except Exception:
        pass
    sids = set(pd.names) | set(teams)
    return {int(s): {"name": str(pd.names.get(s) or s), "team": teams.get(s), "kills": kills.get(s, 0),
                     "deaths": deaths.get(s, 0)} for s in sids if s}


def _merge_players(parsed: list) -> list[dict]:
    acc: dict[int, dict] = {}
    for pd in parsed:
        for sid, p in _demo_players(pd).items():
            a = acc.setdefault(sid, {"names": {}, "team": None, "demos": 0, "kills": 0, "deaths": 0})
            a["names"][p["name"]] = a["names"].get(p["name"], 0) + 1
            a["team"] = a["team"] or p["team"]
            a["demos"] += 1
            a["kills"] += p["kills"]
            a["deaths"] += p["deaths"]
    res = [{"steamid": str(sid), "name": max(a["names"], key=a["names"].get), "team_at_start": a["team"],
            "demos": a["demos"], "kills": a["kills"], "deaths": a["deaths"]} for sid, a in acc.items()]
    res.sort(key=lambda p: (-p["demos"], p["name"].lower()))
    return res


def _inspect_files(files: list[Path]) -> tuple[list[dict], list[dict]]:
    """Blocking: unpack + parse. Returns (demos[{demo_id,map,rounds,path}], players)."""
    from .ingest import unpack
    from . import parser
    demos: list[dict] = []
    parsed = []
    seen: set[str] = set()
    for f in files:
        for dem in unpack.ensure_dems(f):
            pd = parser.parse_demo(dem)
            if pd.demo_id in seen:
                continue
            seen.add(pd.demo_id)
            parsed.append(pd)
            demos.append({"demo_id": pd.demo_id, "map": pd.map, "rounds": int(pd.rounds.height),
                          "path": str(dem)})
    return demos, _merge_players(parsed)


def _find_last_demo(dirs: list[str]) -> Optional[Path]:
    best, best_m = None, -1.0
    for d in dirs:
        base = Path(d)
        if not base.is_dir():
            continue
        for root, subdirs, names in os.walk(base):
            if len(Path(root).relative_to(base).parts) >= 3:
                subdirs[:] = []
            for n in names:
                if n.lower().endswith(".dem"):
                    p = Path(root) / n
                    try:
                        m = p.stat().st_mtime
                    except OSError:
                        continue
                    if m > best_m:
                        best, best_m = p, m
    return best


def _load_compare():
    try:
        return importlib.import_module(__package__ + ".compare")
    except ImportError:
        raise HTTPException(503, "Модуль сравнения недоступен")


def _safe_id(s: str) -> str:
    if not re.fullmatch(r"[\w.-]{1,128}", s) or ".." in s:
        raise HTTPException(400, "Некорректный идентификатор")
    return s


class JobRegistry:
    """In-memory job view; delegates processing to ingest.pipeline when present."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def add(self, kind: str, **kw) -> dict:
        job = {"id": uuid.uuid4().hex[:12], "kind": kind, "status": "queued", "progress": 0,
               "error": None, "created": time.time(), **kw}
        with self.lock:
            self.jobs[job["id"]] = job
        self._submit(job)
        return job

    def update(self, jid: str, **kw) -> None:
        with self.lock:
            if jid in self.jobs:
                self.jobs[jid].update(kw)

    def _submit(self, job: dict) -> None:
        try:
            from .ingest import pipeline  # type: ignore
            sid = job.get("steamid")
            pj = pipeline.Job(kind=job["kind"], path=job.get("path"), paths=job.get("paths"),
                              player=job.get("query"),
                              demo_count=job.get("count"),
                              steamid=int(sid) if str(sid or "").isdigit() else None)
            job["pipeline_id"] = str(pipeline.submit(pj))
        except Exception as e:  # pipeline missing or incompatible
            job["status"] = "error"
            job["error"] = f"Конвейер анализа недоступен: {type(e).__name__}"

    def _sync(self, job: dict) -> None:
        pid = job.get("pipeline_id")
        if not pid or job["status"] in ("done", "error"):
            return
        try:
            from .ingest import pipeline  # type: ignore
            info = pipeline.get_pipeline().get(pid)
            if info:
                g = (lambda k: info.get(k) if isinstance(info, dict) else getattr(info, k, None))
                for k in ("status", "progress", "error", "message"):
                    v = g(k)
                    if v is not None:
                        job[k] = v
                if job.get("status") == "done":
                    job["report_id"] = pid
        except Exception:
            pass

    def list(self) -> list[dict]:
        with self.lock:
            for j in self.jobs.values():
                self._sync(j)
            return sorted(self.jobs.values(), key=lambda j: -j["created"])

    def get(self, jid: str) -> Optional[dict]:
        with self.lock:
            j = self.jobs.get(jid)
            if j:
                self._sync(j)
            return j


def create_app() -> FastAPI:
    app = FastAPI(title="CS2 Coach", docs_url=None, redoc_url=None, openapi_url=None)
    reg = JobRegistry()
    app.state.jobs = reg

    @app.middleware("http")
    async def host_check(request: Request, call_next):
        host = (request.headers.get("host") or "").lower()
        h = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if h not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "Недопустимый Host"}, status_code=400)
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD"):
            oh = re.sub(r"^https?://", "", origin).rsplit(":", 1)[0]
            if oh not in ("127.0.0.1", "localhost", "[::1]"):
                return JSONResponse({"detail": "Недопустимый Origin"}, status_code=403)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
        return resp

    hw_cache: dict = {}

    @app.get("/api/hardware")
    def api_hardware():
        if not hw_cache:
            hw = hardware.detect()
            hw_cache.update({**hw, "model": hardware.pick_model(hw).to_dict()})
        return hw_cache

    @app.get("/api/settings")
    def get_settings():
        cfg = _load_cfg()
        for k in SECRET_KEYS:
            cfg[k + "_set"] = bool(cfg.get(k))
            cfg[k] = ""
        return cfg

    @app.post("/api/settings")
    async def set_settings(request: Request):
        try:
            data = await request.json()
        except Exception:
            raise HTTPException(400, "Ожидался JSON")
        if not isinstance(data, dict):
            raise HTTPException(400, "Ожидался объект")
        cfg = _load_cfg()
        for k in DEFAULT_CFG:
            if k not in data:
                continue
            v = data[k]
            if k in SECRET_KEYS and v in ("", None):
                continue  # empty = keep existing secret
            if k == "watch_dirs":
                if not isinstance(v, list):
                    raise HTTPException(400, "watch_dirs должен быть списком")
                v = [str(x) for x in v if str(x).strip()][:20]
            elif k == "demo_count":
                v = max(1, min(100, int(v)))
            elif k == "llm_enabled":
                v = bool(v)
            elif k == "last_steamid":
                v = _valid_steamid(v) or ""
            elif k in ("faceit_api_key", "downloads_token", "lang"):
                v = str(v).strip()
            cfg[k] = v
        _save_cfg(cfg)
        return {"ok": True}

    @app.get("/api/jobs")
    def list_jobs():
        return reg.list()

    @app.get("/api/jobs/{jid}")
    def get_job(jid: str):
        j = reg.get(jid)
        if not j:
            raise HTTPException(404, "Задание не найдено")
        return j

    @app.get("/api/jobs/{jid}/events")
    def job_events(jid: str):
        """SSE stream of job state."""
        if not reg.get(jid):
            raise HTTPException(404, "Задание не найдено")

        def gen():
            last = None
            for _ in range(3600):
                j = reg.get(jid) or {}
                s = json.dumps(j, ensure_ascii=False)
                if s != last:
                    yield f"data: {s}\n\n"
                    last = s
                if j.get("status") in ("done", "error"):
                    return
                time.sleep(0.5)
        return StreamingResponse(gen(), media_type="text/event-stream")

    uploads: dict[str, dict] = {}
    uploads_lock = threading.Lock()
    app.state.uploads = uploads

    async def _save_upload(file: UploadFile, dest: Path, budget: int) -> int:
        size = 0
        try:
            with open(dest, "wb") as out:
                while chunk := await file.read(1 << 20):
                    size += len(chunk)
                    if size > min(MAX_UPLOAD, budget):
                        raise HTTPException(413, "Файл больше 4 ГБ")
                    out.write(chunk)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return size

    def _get_upload(uid: str) -> dict:
        with uploads_lock:
            u = uploads.get(uid or "")
        if not u:
            raise HTTPException(404, "Загрузка не найдена, загрузите файлы заново")
        return u

    @app.post("/api/inspect")
    async def api_inspect(request: Request, files: list[UploadFile] = File(None),
                          file: UploadFile = File(None)):
        """Save upload(s), unpack + parse, return demos and the list of players to choose from."""
        items = [f for f in (files or []) + ([file] if file is not None else []) if f and f.filename]
        if not items:
            raise HTTPException(400, "Нужен файл демки или архив")
        if len(items) > MAX_FILES:
            raise HTTPException(400, f"Не более {MAX_FILES} файлов за раз")
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_UPLOAD + 1024 * 1024:
            raise HTTPException(413, "Файл больше 4 ГБ")
        uid = uuid.uuid4().hex[:16]
        udir = _app_dir() / "uploads" / uid
        udir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        total = 0
        try:
            for i, f in enumerate(items):
                dest = udir / f"{i}_{_safe_name(f.filename)}"
                total += await _save_upload(f, dest, MAX_UPLOAD - total)
                saved.append(dest)
            try:
                demos, players = await run_in_threadpool(_inspect_files, saved)
            except HTTPException:
                raise
            except Exception as e:
                msg = str(e) if type(e).__name__ == "UnpackError" else f"Не удалось разобрать демку: {type(e).__name__}"
                raise HTTPException(400 if type(e).__name__ == "UnpackError" else 422, msg)
            if not demos:
                raise HTTPException(422, "В загрузке не найдено демок")
        except BaseException:
            shutil.rmtree(udir, ignore_errors=True)
            raise
        with uploads_lock:
            uploads[uid] = {"files": [str(p) for p in saved], "demos": demos,
                            "players": {p["steamid"] for p in players},
                            "name": ", ".join(f.filename for f in items)[:200], "created": time.time()}
            while len(uploads) > MAX_UPLOADS_KEPT:
                uploads.pop(next(iter(uploads)))
        last = str(_load_cfg().get("last_steamid") or "")
        return {"upload_id": uid,
                "demos": [{k: d[k] for k in ("demo_id", "map", "rounds")} for d in demos],
                "players": players, "last_steamid": last,
                "suggested": last if last in {p["steamid"] for p in players} else None}

    @app.get("/api/watch/last-players")
    async def watch_last_players():
        """Players of the newest demo found in the configured watch folders (folder mode helper)."""
        dem = await run_in_threadpool(_find_last_demo, list(_load_cfg().get("watch_dirs") or []))
        if dem is None:
            raise HTTPException(404, "В папках наблюдения демок не найдено")
        try:
            demos, players = await run_in_threadpool(_inspect_files, [dem])
        except Exception as e:
            raise HTTPException(422, f"Не удалось разобрать демку: {type(e).__name__}")
        d = demos[0]
        return {"demo": {"demo_id": d["demo_id"], "map": d["map"], "rounds": d["rounds"], "name": dem.name},
                "players": players, "last_steamid": str(_load_cfg().get("last_steamid") or "")}

    @app.post("/api/jobs")
    async def create_job(request: Request, query: str = Form(None), count: int = Form(None),
                         steamid: str = Form(None), upload_id: str = Form(None),
                         file: UploadFile = File(None)):
        cfg = _load_cfg()
        sid = _valid_steamid(steamid)
        if upload_id:
            u = _get_upload(upload_id)
            if not sid:
                raise HTTPException(400, "Выберите игрока")
            if sid not in u["players"]:
                raise HTTPException(400, "Этого игрока нет в загруженных демках")
            cfg["last_steamid"] = sid
            _save_cfg(cfg)
            paths = [d["path"] for d in u["demos"]]
            return reg.add("file", path=paths[0], paths=paths, name=u["name"], steamid=sid)
        if file is not None and file.filename:
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > MAX_UPLOAD + 1024 * 1024:
                raise HTTPException(413, "Файл больше 4 ГБ")
            up = _app_dir() / "uploads"
            up.mkdir(parents=True, exist_ok=True)
            dest = up / f"{uuid.uuid4().hex[:8]}_{_safe_name(file.filename)}"
            size = await _save_upload(file, dest, MAX_UPLOAD)
            return reg.add("file", path=str(dest), name=file.filename, size=size, steamid=sid)
        if query and query.strip():
            n = max(1, min(100, count or cfg.get("demo_count", 30)))
            return reg.add("faceit", query=query.strip()[:300], count=n)
        raise HTTPException(400, "Нужна ссылка/ник Faceit или файл демки")

    # ---- comparison -----------------------------------------------------
    def _compare_paths(upload_id, job_id, demo_ids) -> list[str]:
        known: dict[str, str] = {}   # demo_id -> path, only demos of this server's own uploads
        if upload_id:
            known.update({d["demo_id"]: d["path"] for d in _get_upload(upload_id)["demos"]})
        elif job_id:
            j = reg.get(job_id)
            if not j:
                raise HTTPException(404, "Задание не найдено")
            ps = list(j.get("paths") or ([j["path"]] if j.get("path") else []))
            if not ps and j.get("pipeline_id"):
                try:
                    from .ingest import pipeline
                    info = pipeline.get_pipeline().get(j["pipeline_id"]) or {}
                    ps = list((info.get("result") or {}).get("demos") or [])
                except Exception:
                    ps = []
            for p in ps:
                if Path(p).is_file() and str(p).lower().endswith(".dem"):
                    known[Path(p).stem] = str(p)
        if demo_ids:
            with uploads_lock:
                for u in uploads.values():
                    for d in u["demos"]:
                        known.setdefault(d["demo_id"], d["path"])
            if not isinstance(demo_ids, list):
                raise HTTPException(400, "demo_ids должен быть списком")
            try:
                paths = [known[str(x)] for x in demo_ids]
            except KeyError:
                raise HTTPException(400, "Неизвестная демка")
        else:
            paths = list(known.values())
        if not paths:
            raise HTTPException(400, "Нужен upload_id, job_id или demo_ids")
        return list(dict.fromkeys(paths))[:MAX_COMPARE_DEMOS]

    async def _do_compare(upload_id, job_id, demo_ids, a, b):
        mod = _load_compare()
        paths = _compare_paths(upload_id, job_id, demo_ids)
        a, b = _valid_steamid(a), _valid_steamid(b)
        try:
            res = await run_in_threadpool(mod.compare_demos, paths)
            if a and b:
                res = dict(res)
                res["pair"] = await run_in_threadpool(mod.compare_two, int(a), int(b), paths)
                res["pair_ids"] = [a, b]
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(500, f"Ошибка сравнения: {type(e).__name__}")
        return _stringify_ids(res)

    @app.get("/api/compare")
    async def api_compare_get(upload_id: str = None, job_id: str = None, demo_ids: str = None,
                              a: str = None, b: str = None):
        ids = [x for x in (demo_ids or "").split(",") if x] or None
        return await _do_compare(upload_id, job_id, ids, a, b)

    @app.post("/api/compare")
    async def api_compare_post(request: Request):
        try:
            data = await request.json()
        except Exception:
            raise HTTPException(400, "Ожидался JSON")
        if not isinstance(data, dict):
            raise HTTPException(400, "Ожидался объект")
        return await _do_compare(data.get("upload_id"), data.get("job_id"), data.get("demo_ids"),
                                 data.get("a"), data.get("b"))

    @app.get("/api/report/{rid}")
    def get_report(rid: str):
        _safe_id(rid)
        f = _app_dir() / "reports" / f"{rid}.json"
        if not f.exists():
            raise HTTPException(404, "Отчёт не найден")
        report = json.loads(f.read_text("utf-8"))
        if "llm_text" not in report and _load_cfg().get("llm_enabled"):
            report["llm_text"] = None
        return report

    @app.get("/api/replay/{demo_id}/{rnd}")
    def get_replay(demo_id: str, rnd: int):
        _safe_id(demo_id)
        data = None
        try:
            from . import replay  # type: ignore
            data = replay.build_replay(demo_id, rnd)
        except Exception:
            pass
        if data is None:
            f = _app_dir() / "cache" / demo_id / f"replay_{int(rnd)}.json"
            if f.exists():
                data = json.loads(f.read_text("utf-8"))
        if data is None:
            raise HTTPException(404, "Реплей не найден")
        vdir = _app_dir() / "cache" / "voice" / demo_id
        if data.get("voice") is None and vdir.is_dir():
            v = {p.stem.split("_")[-1]: f"/api/voice/{demo_id}/{p.name}" for p in vdir.rglob("*.wav")}
            data["voice"] = v or None
        return data

    @app.get("/api/voice/{demo_id}/{name}")
    def get_voice(demo_id: str, name: str):
        _safe_id(demo_id)
        _safe_id(name)
        base = (_app_dir() / "cache" / "voice" / demo_id).resolve()
        for p in base.rglob(name) if base.is_dir() else []:
            if p.is_file() and base in p.resolve().parents:
                return FileResponse(p, media_type="audio/wav")
        raise HTTPException(404, "Дорожка не найдена")

    @app.get("/api/radar/{name}")
    def get_radar(name: str):
        _safe_id(name)
        p = WEB_DIR / "radar" / name
        if p.is_file():
            return FileResponse(p)
        raise HTTPException(404, "Радар не найден")

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()
