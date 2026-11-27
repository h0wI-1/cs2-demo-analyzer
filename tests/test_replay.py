import polars as pl
from cs2coach.parser import ParsedDemo
from cs2coach.replay import build_replay_from

def _pd():
    ticks = pl.DataFrame({"tick": [100, 108, 116], "steamid": [1, 1, 1], "x": [0.0, 1.0, 2.0], "y": [0.0] * 3,
                          "z": [0.0] * 3, "pitch": [0.0] * 3, "yaw": [90.0] * 3, "vx": [0.0] * 3, "vy": [0.0] * 3,
                          "vz": [0.0] * 3, "flash_duration": [0.0] * 3, "equip_value": [0.0] * 3,
                          "health": [100, 100, 0], "team": ["T"] * 3})
    deaths = pl.DataFrame({"tick": [116], "round": [1], "attacker": [2], "victim": [1], "assister": [None],
                           "weapon": ["ak47"], "headshot": [True]})
    rounds = pl.DataFrame({"round": [1], "start_tick": [100], "end_tick": [120], "winner": ["CT"]})
    e = pl.DataFrame()
    return ParsedDemo("x", "de_mirage", 64.0, deaths, e, e, ticks, rounds, {1: "me"})

def test_replay():
    rp = build_replay_from(_pd(), 1)
    assert len(rp["frames"]) == 3 and rp["frames"][2]["players"][0]["alive"] is False
    assert rp["events"][0]["type"] == "kill" and rp["radar"]["scale"] == 5.0
    assert build_replay_from(_pd(), 9) is None
