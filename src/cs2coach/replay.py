"""Сборка 2D-реплея раунда из кэша парсера (формат — docs/CONTRACT.md, /api/replay)."""
from __future__ import annotations

from .parser import ParsedDemo, load_cached
from .paths import cache_dir

FRAME_STEP = 8  # тиков между кадрами

# Параметры радаров (из overview-файлов игры). ВНИМАНИЕ: значения по памяти, не сверены с игрой —
# проверить по game/csgo/resource/overviews/*.txt или через `awpy get maps`.
RADAR = {
    "de_mirage": (-3230, 1713, 5.0), "de_dust2": (-2476, 3239, 4.4), "de_inferno": (-2087, 3870, 4.9),
    "de_nuke": (-3453, 2887, 7.0), "de_overpass": (-4831, 1781, 5.2), "de_ancient": (-2953, 2164, 5.0),
    "de_anubis": (-2796, 3328, 5.22), "de_vertigo": (-3168, 1762, 4.0), "de_train": (-2308, 2078, 4.082),
}


def build_replay_from(pd: ParsedDemo, round_no: int) -> dict | None:
    r = pd.rounds.filter(pd.rounds["round"] == round_no)
    if r.height == 0:
        return None
    row = r.row(0, named=True)
    t0, t1 = int(row["start_tick"]), int(row["end_tick"])
    rate = pd.tick_rate or 64.0
    ticks = pd.ticks.filter((pd.ticks["tick"] >= t0) & (pd.ticks["tick"] <= t1))
    ticks = ticks.filter(ticks["tick"] % FRAME_STEP == t0 % FRAME_STEP) if ticks.height else ticks
    frames = []
    for (tk,), g in ticks.sort("tick").group_by(["tick"], maintain_order=True):
        players = [
            {"sid": str(p["steamid"]), "name": pd.names.get(int(p["steamid"]), str(p["steamid"])),
             "team": p["team"], "x": p["x"], "y": p["y"], "yaw": p["yaw"], "hp": p["health"],
             "alive": (p["health"] or 0) > 0, "weapon": None}
            for p in g.iter_rows(named=True)
        ]
        frames.append({"t": round((tk - t0) / rate, 3), "players": players})
    events = []
    for d in pd.deaths.filter(pd.deaths["round"] == round_no).iter_rows(named=True):
        events.append({"t": round((int(d["tick"]) - t0) / rate, 3), "type": "kill",
                       "killer": str(d["attacker"]) if d["attacker"] else None, "victim": str(d["victim"]),
                       "weapon": d["weapon"], "headshot": bool(d["headshot"])})
    px, py, sc = RADAR.get(pd.map, (0, 0, 5.0))
    return {"map": pd.map, "radar": {"img_url": f"/api/radar/{pd.map}", "scale": sc, "pos_x": px, "pos_y": py},
            "tick_rate": rate, "frames": frames, "events": events, "voice": None}


def build_replay(demo_id: str, round_no: int) -> dict | None:
    pd = load_cached(cache_dir(demo_id))
    return build_replay_from(pd, round_no) if pd else None
