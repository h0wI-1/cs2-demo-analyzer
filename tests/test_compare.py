"""Тесты compare.py на синтетике (без реальных демок)."""
from __future__ import annotations

import polars as pl
import pytest

from cs2coach import compare
from cs2coach.compare import _assemble, compare_players, player_metrics
from cs2coach.duels import DUEL_SCHEMA


def duels(n_win, n_loss, side="CT", weapon="ak47", speed=0.0, err=2.0, opening=False, traded=False, demo="d"):
    rows = []
    for i in range(n_win + n_loss):
        won = i < n_win
        r = {k: None for k in DUEL_SCHEMA}
        r.update(demo_id=demo, round=i + 1, tick_start=i, tick_end=i + 10, map="de_mirage", side=side,
                 enemy_steamid=9, won=won, my_weapon=weapon, distance=300.0, my_speed_at_shot=speed,
                 crosshair_err_deg=err, first_shot_hit=won, headshot=won, opening=opening,
                 traded=traded and not won)
        rows.append(r)
    return pl.DataFrame(rows, schema=DUEL_SCHEMA)


def test_player_metrics():
    d = pl.concat([duels(8, 2, side="CT", opening=True, traded=True), duels(2, 8, side="T", speed=200.0, err=6.0)])
    m, n = player_metrics(d, kills=10, deaths=10)
    assert m["duels"] == 20 and m["winrate"] == 0.5
    assert m["winrate_ct"] == 0.8 and m["winrate_t"] == 0.2 and n["winrate_t"] == 10
    assert m["opening_winrate"] == 0.8 and n["opening_winrate"] == 10
    assert m["counter_strafe_pct"] == 0.5 and m["crosshair_err_median"] == pytest.approx(4.0)
    assert m["rifle_winrate"] == 0.5 and m["first_shot_acc"] == 0.5 and m["hs_pct"] == 1.0
    assert m["trade_rate"] == pytest.approx(2 / 10) and m["kd"] == 1.0


def test_empty_and_zero_deaths():
    m, n = player_metrics(pl.DataFrame(schema=DUEL_SCHEMA), 0, 0)
    assert m["duels"] == 0 and m["winrate"] is None and m["kd"] is None
    assert player_metrics(duels(1, 0), 5, 0)[0]["kd"] == 5.0


def build():
    frames = {1: [duels(30, 10, demo="a"), duels(10, 10, demo="b")],  # объединение по steamid
              2: [duels(10, 30)], 3: [duels(5, 4)], 4: [duels(20, 20, err=9.0)], 5: [duels(25, 15, err=1.0)]}
    kd = {1: [50, 20], 2: [10, 40], 3: [5, 4], 4: [20, 20], 5: [25, 15]}
    names = {i: f"p{i}" for i in frames}
    appeared = {1: {"a", "b"}, 2: {"a"}, 3: {"a"}, 4: {"a"}, 5: {"b"}}
    return _assemble(frames, kd, names, appeared, ["a", "b"])


def test_assemble_and_leaders():
    res = build()
    assert res["demos"] == ["a", "b"]
    p1 = next(p for p in res["players"] if p["steamid"] == 1)
    assert p1["duels"] == 60 and p1["n_demos"] == 2 and p1["winrate"] == pytest.approx(40 / 60)
    p3 = next(p for p in res["players"] if p["steamid"] == 3)
    assert not p3["reliable"]["winrate"] and p3["duels"] == 9
    wl = res["leaders"]["winrate"]
    assert [x["steamid"] for x in wl["best"]] == [1, 5, 4] and wl["worst"][0]["steamid"] == 2
    assert all(x["steamid"] != 3 for x in wl["best"] + wl["worst"])  # n<10 не попадает в лидеров
    ce = res["leaders"]["crosshair_err_median"]  # ошибка прицела: меньше = лучше
    assert ce["best"][0]["steamid"] == 5 and ce["worst"][0]["steamid"] == 4
    assert "duels" not in res["leaders"]


def test_compare_players():
    res = build()
    r = compare_players(res, 1, 4)
    assert r["a"]["name"] == "p1"
    assert r["metrics"]["winrate"]["better"] == "a" and r["metrics"]["winrate"]["diff"] > 0
    assert r["metrics"]["crosshair_err_median"]["better"] == "a"  # у a ошибка меньше
    assert r["metrics"]["winrate"]["reliable"]
    r2 = compare_players(res, 1, 3)
    assert not r2["metrics"]["winrate"]["reliable"]
    assert compare_players(res, 1, 1)["metrics"]["winrate"]["better"] == "tie"
    with pytest.raises(ValueError):
        compare_players(res, 1, 999)


def test_compare_demos_with_mock(monkeypatch):
    class PD:
        def __init__(self, i):
            self.demo_id = f"d{i}"
            self.names = {1: "a", 2: "b"}
            self.deaths = pl.DataFrame({"attacker": [1, 1, 2], "victim": [2, 2, 1]})
    monkeypatch.setattr(compare, "parse_demo", lambda p: PD(str(p)))
    monkeypatch.setattr(compare, "extract_duels", lambda pd, sid: duels(6, 4) if sid == 1 else duels(4, 6))
    res = compare.compare_demos(["x", "y"])
    p = {x["steamid"]: x for x in res["players"]}
    assert res["demos"] == ["dx", "dy"] and p[1]["duels"] == 20 and p[1]["n_demos"] == 2
    assert p[1]["kd"] == 2.0 and p[2]["kd"] == 0.5
    assert compare.compare_two(1, 2, ["x"])["metrics"]["kd"]["better"] == "a"
