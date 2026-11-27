import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cs2coach import hardware, llm, server, voice  # noqa: E402


def test_pick_model_tiers():
    assert "7B" in hardware.pick_model({"vram_mb": 8192, "backend": "cuda"}).name
    assert "3B" in hardware.pick_model({"vram_mb": 6000, "backend": "cuda"}).name
    m = hardware.pick_model({"vram_mb": 0, "backend": "cpu"})
    assert "1.5B" in m.name and m.n_gpu_layers == 0
    assert hardware.pick_model({"vram_mb": 7000, "backend": "cuda"}).url.startswith("https://huggingface.co/Qwen/")


def test_parse_nvidia_smi():
    out = "NVIDIA GeForce RTX 3060, 12288\nNVIDIA GeForce GTX 1050, 2048\n"
    hw = hardware.parse_nvidia_smi(out)
    assert hw == {"gpu_name": "NVIDIA GeForce RTX 3060", "vram_mb": 12288, "backend": "cuda"}
    assert hardware.parse_nvidia_smi("NVIDIA RTX A2000, 6144 MiB")["vram_mb"] == 6144
    assert hardware.parse_nvidia_smi("garbage") is None


def test_parse_vulkaninfo():
    s = "deviceType = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU\ndeviceName = AMD Radeon RX 6600\n"
    assert hardware.parse_vulkaninfo(s)["backend"] == "vulkan"


def test_explain_fallback_without_server():
    txt = llm.explain({"totals": {"duels": 5, "wins": 3}})
    assert "5" in txt


def test_ensure_model_resume(tmp_path):
    data = b"x" * 5000
    seen = []

    def handler(req):
        rng = req.headers.get("range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            return httpx.Response(206, content=data[start:],
                                  headers={"content-range": f"bytes {start}-{len(data)-1}/{len(data)}"})
        return httpx.Response(200, content=data)

    (tmp_path / "m.gguf.part").write_bytes(data[:2000])
    spec = hardware.ModelSpec("t", "https://example.com/m.gguf", None, 1, 0)
    c = httpx.Client(transport=httpx.MockTransport(handler))
    p = llm.ensure_model(spec, seen.append, dest_dir=tmp_path, client=c)
    assert p.read_bytes() == data and seen[-1] == 100.0


def test_voice_none_without_binary(tmp_path):
    assert voice.extract_voice(tmp_path / "x.dem") is None


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2COACH_HOME", str(tmp_path))
    from cs2coach.ingest import pipeline
    monkeypatch.setattr(pipeline, "_default", None)
    monkeypatch.setattr(server, "_app_dir", lambda: tmp_path)
    monkeypatch.setattr(hardware, "detect", lambda: {"gpu_name": None, "vram_mb": 0, "backend": "cpu"})
    return TestClient(server.create_app(), base_url="http://127.0.0.1")


def test_host_check(client):
    assert client.get("/api/settings").status_code == 200
    assert client.get("/api/settings", headers={"host": "evil.com"}).status_code == 400


def test_settings_roundtrip_masks_secrets(client):
    client.post("/api/settings", json={"faceit_api_key": "SECRET", "demo_count": 10})
    s = client.get("/api/settings").json()
    assert s["faceit_api_key"] == "" and s["faceit_api_key_set"] is True and s["demo_count"] == 10
    client.post("/api/settings", json={"faceit_api_key": ""})
    assert client.get("/api/settings").json()["faceit_api_key_set"] is True


def test_hardware_and_static(client):
    assert client.get("/api/hardware").json()["backend"] == "cpu"
    assert "CS2" in client.get("/").text


def test_jobs_validation_and_upload(client):
    assert client.post("/api/jobs").status_code in (400, 422)
    r = client.post("/api/jobs", files={"file": ("../a.dem", b"abc")})
    assert r.status_code == 200 and r.json()["kind"] == "file"
    assert ".." not in r.json()["path"].split("uploads")[1]
    assert len(client.get("/api/jobs").json()) == 1


def test_report_and_replay_404_and_traversal(client, tmp_path):
    assert client.get("/api/report/nope").status_code == 404
    assert client.get("/api/report/..%2Fx").status_code in (400, 404)
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "r1.json").write_text(json.dumps({"totals": {}}))
    assert client.get("/api/report/r1").status_code == 200
    assert client.get("/api/replay/d1/3").status_code == 404


SID_A, SID_B = "76561198000000001", "76561198000000002"


def _fake_inspect(files):
    demos = [{"demo_id": "d1", "map": "de_mirage", "rounds": 24, "path": str(files[0])}]
    players = [{"steamid": SID_A, "name": "Alice", "team_at_start": "CT", "demos": 1, "kills": 3, "deaths": 2},
               {"steamid": SID_B, "name": "Bob", "team_at_start": "T", "demos": 1, "kills": 1, "deaths": 4}]
    return demos, players


@pytest.fixture
def inspected(client, monkeypatch):
    monkeypatch.setattr(server, "_inspect_files", _fake_inspect)
    r = client.post("/api/inspect", files=[("files", ("m.dem", b"abc")), ("files", ("../x.dem", b"def"))])
    assert r.status_code == 200
    return r.json()


def test_inspect_returns_players_and_registers_upload(client, inspected, tmp_path):
    assert inspected["demos"] == [{"demo_id": "d1", "map": "de_mirage", "rounds": 24}]
    assert [p["steamid"] for p in inspected["players"]] == [SID_A, SID_B]
    assert "path" not in json.dumps(inspected) and inspected["suggested"] is None
    assert any((tmp_path / "uploads" / inspected["upload_id"]).iterdir())
    assert client.post("/api/inspect").status_code == 400


def test_inspect_error_cleans_up(client, monkeypatch, tmp_path):
    def boom(files):
        raise RuntimeError("x")
    monkeypatch.setattr(server, "_inspect_files", boom)
    assert client.post("/api/inspect", files={"file": ("a.dem", b"abc")}).status_code == 422
    assert not list((tmp_path / "uploads").iterdir())


def test_job_from_upload_remembers_steamid(client, inspected):
    r = client.post("/api/jobs", data={"upload_id": inspected["upload_id"], "steamid": SID_B})
    assert r.status_code == 200 and r.json()["steamid"] == SID_B
    assert client.get("/api/settings").json()["last_steamid"] == SID_B
    r = client.post("/api/inspect", files={"file": ("a.dem", b"abc")})
    assert r.json()["suggested"] == SID_B


def test_job_from_upload_validation(client, inspected):
    uid = inspected["upload_id"]
    assert client.post("/api/jobs", data={"upload_id": "../../etc", "steamid": SID_A}).status_code == 404
    assert client.post("/api/jobs", data={"upload_id": uid}).status_code == 400
    assert client.post("/api/jobs", data={"upload_id": uid, "steamid": "76561198999999999"}).status_code == 400
    assert client.post("/api/jobs", data={"upload_id": uid, "steamid": "abc"}).status_code == 400


def test_settings_last_steamid(client):
    client.post("/api/settings", json={"last_steamid": SID_A})
    assert client.get("/api/settings").json()["last_steamid"] == SID_A
    assert client.post("/api/settings", json={"last_steamid": "no"}).status_code == 400


def test_watch_last_players(client, monkeypatch, tmp_path):
    assert client.get("/api/watch/last-players").status_code == 404
    d = tmp_path / "w"
    d.mkdir()
    (d / "a.dem").write_bytes(b"x")
    monkeypatch.setattr(server, "_inspect_files", _fake_inspect)
    client.post("/api/settings", json={"watch_dirs": [str(d)]})
    r = client.get("/api/watch/last-players")
    assert r.status_code == 200 and r.json()["demo"]["name"] == "a.dem" and len(r.json()["players"]) == 2


def test_compare_unavailable_503(client, inspected, monkeypatch):
    monkeypatch.setitem(sys.modules, "cs2coach.compare", None)
    assert client.get("/api/compare", params={"upload_id": inspected["upload_id"]}).status_code == 503


def test_compare_with_stub(client, inspected, monkeypatch):
    import types
    calls = {}

    def compare_demos(paths):
        calls["paths"] = paths
        return {"players": [{"steamid": int(SID_A), "name": "Alice", "duels": 10, "winrate": 0.6},
                            {"steamid": int(SID_B), "name": "Bob", "duels": 8, "winrate": 0.4}],
                "leaders": {"winrate": {"best": [{"steamid": int(SID_A), "name": "Alice", "value": 0.6}], "worst": []}},
                "demos": ["d1"]}

    def compare_two(a, b, paths):
        calls["two"] = (a, b)
        return {"h2h": {"a_kills": 2}}

    monkeypatch.setitem(sys.modules, "cs2coach.compare",
                        types.SimpleNamespace(compare_demos=compare_demos, compare_two=compare_two))
    uid = inspected["upload_id"]
    r = client.get("/api/compare", params={"upload_id": uid})
    assert r.status_code == 200 and r.json()["players"][0]["steamid"] == SID_A  # string, not int
    assert len(calls["paths"]) == 1 and calls["paths"][0].endswith("m.dem")
    r = client.post("/api/compare", json={"upload_id": uid, "a": SID_A, "b": SID_B})
    assert r.json()["pair"] == {"h2h": {"a_kills": 2}} and calls["two"] == (int(SID_A), int(SID_B))
    assert client.post("/api/compare", json={"upload_id": uid, "demo_ids": ["d1"]}).status_code == 200
    assert client.post("/api/compare", json={"upload_id": uid, "demo_ids": ["/etc/passwd"]}).status_code == 400
    assert client.post("/api/compare", json={}).status_code == 400
    assert client.get("/api/compare", params={"upload_id": "nope"}).status_code == 404
