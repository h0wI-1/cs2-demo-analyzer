import bz2
import gzip
import io
import json
import os
import sys
import types
import zipfile
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cs2coach  # noqa: E402

DEM = b"PBDEMS2\x00" + b"x" * 500


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Isolate app_dir()/load_config() (modules may not exist yet: install stand-ins)."""
    monkeypatch.setenv("CS2COACH_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    for name, attr, fn in (("paths", "app_dir", lambda: tmp_path / "home"),
                           ("config", "load_config", lambda: {})):
        mod_name = f"cs2coach.{name}"
        try:
            mod = __import__(mod_name, fromlist=[attr])
        except ImportError:
            mod = types.ModuleType(mod_name)
            monkeypatch.setitem(sys.modules, mod_name, mod)
        monkeypatch.setattr(mod, attr, fn, raising=False)
    return tmp_path / "home"


def zst(data: bytes) -> bytes:
    zstandard = pytest.importorskip("zstandard")
    return zstandard.ZstdCompressor().compress(data)


# ---------------- unpack ----------------
from cs2coach.ingest import unpack  # noqa: E402


def test_plain_dem_by_signature_not_extension(tmp_path):
    p = tmp_path / "weird.bin"
    p.write_bytes(DEM)
    assert unpack.ensure_dem(p) == p


def test_gzip_bz2_zstd(tmp_path, home):
    for name, blob in (("a.dem.gz", gzip.compress(DEM)), ("b.dem.bz2", bz2.compress(DEM)),
                       ("c.dem.zst", zst(DEM))):
        p = tmp_path / name
        p.write_bytes(blob)
        out = unpack.ensure_dem(p)
        assert out.parent == home / "demos" and out.suffix == ".dem"
        assert out.read_bytes() == DEM
    assert not [x for x in (home / "demos").iterdir() if x.name.startswith(".unpack")]


def test_misnamed_extension(tmp_path):
    p = tmp_path / "x.dem"  # really gzip
    p.write_bytes(gzip.compress(DEM))
    assert unpack.ensure_dem(p).read_bytes() == DEM


def test_zip_with_nested_zst(tmp_path, home):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "hi")
        z.writestr("sub/match.dem.zst", zst(DEM))
    p = tmp_path / "m.zip"
    p.write_bytes(buf.getvalue())
    out = unpack.ensure_dem(p)
    assert out.name == "match.dem" and out.read_bytes() == DEM


def test_zip_slip_rejected(tmp_path, home):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../evil.dem", DEM)
    p = tmp_path / "evil.zip"
    p.write_bytes(buf.getvalue())
    with pytest.raises(unpack.UnsafeArchive):
        unpack.ensure_dem(p)
    assert not (home.parent / "evil.dem").exists()


def test_size_limit(tmp_path):
    p = tmp_path / "bomb.gz"
    p.write_bytes(gzip.compress(b"PBDEMS2\x00" + b"\0" * 200_000))
    with pytest.raises(unpack.ArchiveTooLarge):
        unpack.ensure_dem(p, max_bytes=50_000)


def test_zip_declared_size_limit(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.dem", DEM + b"\0" * 100_000)
    p = tmp_path / "b.zip"
    p.write_bytes(buf.getvalue())
    with pytest.raises(unpack.ArchiveTooLarge):
        unpack.ensure_dem(p, max_bytes=10_000)


def test_unknown_and_missing_dep(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("hello")
    with pytest.raises(unpack.UnsupportedFormat):
        unpack.ensure_dem(p)
    r = tmp_path / "x.rar"
    r.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\0" * 20)
    try:
        import rarfile  # noqa: F401
    except ImportError:
        with pytest.raises(unpack.MissingDependency):
            unpack.ensure_dem(r)
    s = tmp_path / "x.7z"
    s.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\0" * 20)
    try:
        import py7zr  # noqa: F401
    except ImportError:
        with pytest.raises(unpack.MissingDependency):
            unpack.ensure_dem(s)


def test_sniff():
    assert unpack.sniff.__doc__


# ---------------- faceit ----------------
from cs2coach.ingest import faceit  # noqa: E402


def make_client(handler, token="tok", **kw):
    return faceit.FaceitClient("key", token, transport=httpx.MockTransport(handler),
                               sleep=lambda s: None, backoff=0, **kw)


def test_parse_player_ref():
    assert faceit.parse_player_ref("https://www.faceit.com/ru/players/s1mple?x=1") == "s1mple"
    assert faceit.parse_player_ref("faceit.com/players/Nick-1") == "Nick-1"
    assert faceit.parse_player_ref("  donk ") == "donk"
    with pytest.raises(faceit.PlayerNotFound):
        faceit.parse_player_ref("https://example.com/foo")


def test_resolve_and_matches():
    def handler(req: httpx.Request):
        assert req.headers["Authorization"] == "Bearer key"
        u = req.url
        if u.path == "/data/v4/players":
            assert u.params["nickname"] == "s1mple"
            return httpx.Response(200, json={"player_id": "pid", "nickname": "s1mple",
                                             "games": {"cs2": {"game_player_id": "76561198000000001"}}})
        if u.path == "/data/v4/players/pid/history":
            assert u.params["game"] == "cs2"
            return httpx.Response(200, json={"items": [{"match_id": "m1"}, {"match_id": "m2"}]})
        if u.path.startswith("/data/v4/matches/"):
            mid = u.path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"finished_at": 111, "demo_url": [f"https://d/{mid}.dem.zst"],
                                             "voting": {"map": {"pick": ["de_mirage"]}}})
        return httpx.Response(404)

    c = make_client(handler)
    p = c.resolve_player("https://www.faceit.com/en/players/s1mple")
    assert p == {"player_id": "pid", "nickname": "s1mple", "steamid64": 76561198000000001}
    ms = c.recent_matches("pid", 2)
    assert [m.match_id for m in ms] == ["m1", "m2"]
    assert ms[0].map == "de_mirage" and ms[0].demo_urls == ["https://d/m1.dem.zst"] and ms[0].finished_at == 111


def test_player_not_found():
    c = make_client(lambda r: httpx.Response(404))
    with pytest.raises(faceit.PlayerNotFound):
        c.resolve_player("nobody")


def test_429_backoff_then_ok():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"player_id": "p", "nickname": "n", "steam_id_64": "76561198000000002"})

    assert make_client(handler).resolve_player("n")["steamid64"] == 76561198000000002
    assert len(calls) == 3


def test_429_gives_up():
    c = make_client(lambda r: httpx.Response(429), max_retries=2)
    with pytest.raises(faceit.FaceitError):
        c.resolve_player("n")


def test_download_requires_token():
    c = make_client(lambda r: httpx.Response(500), token=None)
    with pytest.raises(faceit.DownloadsNotAvailable) as e:
        c.download_demo(faceit.Match("m", demo_urls=["u"]))
    assert "downloads_token" in str(e.value)


def test_download_flow(tmp_path):
    payload = b"DATA" * 1000
    seen = {}

    def handler(req: httpx.Request):
        if req.url.host == "open.faceit.com" and req.url.path == "/download/v2/demos/download":
            seen["auth"] = req.headers["Authorization"]
            seen["body"] = json.loads(req.content)
            return httpx.Response(200, json={"payload": {"download_url": "https://cdn.x/y/demo_1.dem.zst"}})
        seen["cdn_auth"] = req.headers.get("Authorization")
        return httpx.Response(200, content=payload)

    c = make_client(handler, token="dl", download_dir=tmp_path / "dl")
    out = c.download_demo(faceit.Match("1-abc", demo_urls=["https://res/1.dem.zst"]))
    assert out.read_bytes() == payload and out.name.endswith(".dem.zst")
    assert seen["auth"] == "Bearer dl" and seen["body"] == {"resource_url": "https://res/1.dem.zst"}
    assert seen["cdn_auth"] is None


def test_download_retry_and_limit(tmp_path):
    n = {"c": 0}

    def handler(req):
        if req.url.host == "open.faceit.com":
            return httpx.Response(200, json={"payload": {"download_url": "https://cdn/f.dem.gz"}})
        n["c"] += 1
        return httpx.Response(503) if n["c"] == 1 else httpx.Response(200, content=b"z" * 100)

    c = make_client(handler, download_dir=tmp_path)
    assert c.download_demo(faceit.Match("m", demo_urls=["u"])).stat().st_size == 100
    c2 = make_client(handler, download_dir=tmp_path / "2", max_demo_bytes=10)
    with pytest.raises(faceit.DemoTooLarge):
        c2.download_demo(faceit.Match("m", demo_urls=["u"]))
    assert not list((tmp_path / "2").glob("*.part"))


# ---------------- watcher ----------------
from cs2coach.ingest.watcher import FolderWatcher  # noqa: E402


def test_watcher_stability_filter_dedup(tmp_path):
    got = []
    w = FolderWatcher([tmp_path], got.append, process_existing=True)
    (tmp_path / "a.dem").write_bytes(DEM)
    (tmp_path / "note.txt").write_text("x")
    assert w.scan_once() == []          # first sighting
    (tmp_path / "a.dem").write_bytes(DEM + b"more")  # still growing
    assert w.scan_once() == []
    assert [p.name for p in w.scan_once()] == ["a.dem"]  # stable twice
    assert w.scan_once() == []
    (tmp_path / "copy.dem").write_bytes(DEM + b"more")   # same content -> duplicate
    w.scan_once()
    w.scan_once()
    assert [p.name for p in got] == ["a.dem"]


def test_watcher_ignores_preexisting(tmp_path):
    (tmp_path / "old.dem").write_bytes(DEM)
    got = []
    w = FolderWatcher([tmp_path], got.append)
    w.scan_once(); w.scan_once()
    (tmp_path / "new.zst").write_bytes(b"1" * 50)
    w.scan_once(); w.scan_once()
    assert [p.name for p in got] == ["new.zst"]


def test_watcher_thread(tmp_path):
    import time
    got = []
    w = FolderWatcher([tmp_path], got.append, interval=0.05).start()
    try:
        (tmp_path / "t.dem").write_bytes(DEM)
        for _ in range(100):
            if got:
                break
            time.sleep(0.05)
    finally:
        w.stop()
    assert got


# ---------------- pipeline ----------------
from cs2coach.ingest import pipeline  # noqa: E402


@pytest.fixture
def jq(home):
    calls = []
    core = {
        "parse_demo": lambda p: calls.append(("parse", p)) or {"p": str(p)},
        "extract_duels": lambda pd, sid: calls.append(("duels", sid)) or None,
        "aggregate": lambda d: {"agg": 1},
        "rank_priorities": lambda a: {"develop": []},
        "build_report": lambda sid, demos: {"player": {"steamid": sid}, "demos": demos},
    }
    q = pipeline.JobQueue(core=core, workers=1)
    q.calls = calls
    yield q
    q.shutdown()


def test_file_job_done(jq, tmp_path, home):
    p = tmp_path / "m.dem.gz"
    p.write_bytes(gzip.compress(DEM))
    jid = jq.submit(pipeline.Job(kind="file", path=str(p), steamid=765))
    j = jq.wait(jid, 10)
    assert j["status"] == "done" and j["progress"] == 100, j
    rep = json.loads((home / "reports" / f"{jid}.json").read_text())
    assert rep["player"]["steamid"] == 765
    assert j["result"]["report_id"] == jid
    assert [c[0] for c in jq.calls] == ["parse", "duels"]
    assert (home / "jobs.db").exists()


def test_file_job_stub_core(home, tmp_path, monkeypatch):
    def no_module(name):
        raise ImportError(name)

    monkeypatch.setattr(pipeline.importlib, "import_module", no_module)
    q = pipeline.JobQueue(workers=1)  # core modules absent -> stubs
    try:
        p = tmp_path / "a.dem"
        p.write_bytes(DEM)
        j = q.wait(q.submit(pipeline.Job(kind="file", path=str(p), steamid=1)), 10)
        assert j["status"] == "done"
    finally:
        q.shutdown()


def test_file_job_error(jq, tmp_path):
    p = tmp_path / "junk.txt"
    p.write_text("nope")
    j = jq.wait(jq.submit(pipeline.Job(kind="file", path=str(p))), 10)
    assert j["status"] == "error" and "PBDEMS2" in j["error"]


def test_faceit_job_without_token(jq, monkeypatch):
    monkeypatch.setattr(sys.modules["cs2coach.config"], "load_config", lambda: {"faceit_api_key": "k"})
    j = jq.wait(jq.submit(pipeline.Job(kind="faceit", player="nick")), 10)
    assert j["status"] == "error" and "downloads_token" in j["error"]


def test_faceit_job_ok(home, tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules["cs2coach.config"], "load_config",
                        lambda: {"faceit_api_key": "k", "downloads_token": "t", "demo_count": 2})

    class Fake:
        def resolve_player(self, s):
            return {"player_id": "pid", "nickname": "n", "steamid64": 7656}

        def recent_matches(self, pid, n):
            return [faceit.Match(f"m{i}", demo_urls=["u"]) for i in range(n)]

        def download_demo(self, m):
            p = tmp_path / f"{m.match_id}.dem.gz"
            p.write_bytes(gzip.compress(DEM + m.match_id.encode()))
            return p

    core = {"parse_demo": lambda p: p, "extract_duels": lambda p, s: None, "aggregate": lambda d: {},
            "rank_priorities": lambda a: {}, "build_report": lambda sid, d: {"n": len(d), "sid": sid}}
    q = pipeline.JobQueue(core=core, workers=1, faceit_factory=lambda k, t: Fake())
    try:
        j = q.wait(q.submit(pipeline.Job(kind="faceit", player="n")), 10)
        assert j["status"] == "done", j
        rep = json.loads((home / "reports" / f"{j['id']}.json").read_text())
        assert rep == {"n": 2, "sid": 7656}
    finally:
        q.shutdown()


def test_watch_job_spawns_file_jobs(home, tmp_path):
    core = {"parse_demo": lambda p: p, "extract_duels": lambda p, s: None, "aggregate": lambda d: {},
            "rank_priorities": lambda a: {}, "build_report": lambda sid, d: {"ok": 1}}
    q = pipeline.JobQueue(core=core, workers=1, watch_interval=0.05)
    try:
        watch = tmp_path / "w"
        watch.mkdir()
        wid = q.submit(pipeline.Job(kind="watch", watch_dirs=[str(watch)], steamid=5))
        (watch / "x.dem").write_bytes(DEM)
        import time
        for _ in range(100):
            files = [j for j in q.list_jobs() if j["kind"] == "file"]
            if files and files[0]["status"] == "done":
                break
            time.sleep(0.05)
        assert files and files[0]["status"] == "done"
        q.stop_watch(wid)
        assert q.get(wid)["status"] == "done"
    finally:
        q.shutdown()


def test_restart_marks_interrupted(home):
    q = pipeline.JobQueue(workers=1)
    q._insert(pipeline.Job(kind="file", path="x", id="stuck", status="parsing"))
    q._update("stuck", status="parsing")
    q.shutdown()
    q2 = pipeline.JobQueue(workers=1)
    try:
        assert q2.get("stuck")["status"] == "error"
    finally:
        q2.shutdown()
