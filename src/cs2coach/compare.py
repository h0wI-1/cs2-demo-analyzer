"""Сравнение всех игроков по набору демок (игроки объединяются по steamid)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from .duels import DUEL_SCHEMA, extract_duels
from .metrics import prepare, _stats
from .parser import ParsedDemo, parse_demo

MIN_RELIABLE_N = 10
TOP_BEST = 3
# метрика -> (лучше больше?, чем измеряется выборка)
METRICS: dict[str, bool] = {
    "duels": True, "winrate": True, "crosshair_err_median": False, "counter_strafe_pct": True,
    "first_shot_acc": True, "hs_pct": True, "opening_winrate": True, "trade_rate": True,
    "winrate_ct": True, "winrate_t": True, "rifle_winrate": True, "kd": True,
}
LEADER_METRICS = [m for m in METRICS if m != "duels"]  # число дуэлей — объём, а не качество
TIE_EPS = 1e-9


def _rate(df: pl.DataFrame) -> tuple[float | None, int]:
    n = df.height
    return (float(df["won"].sum()) / n if n else None), n


def player_metrics(duels: pl.DataFrame, kills: int = 0, deaths: int = 0) -> tuple[dict[str, Any], dict[str, int]]:
    """Метрики игрока по его дуэлям и выборка (n) для каждой метрики."""
    df = prepare(duels)
    st = _stats(df) if df.height else {}
    lost = df.filter(~pl.col("won"))
    wins = df.filter(pl.col("won"))
    wr, n = _rate(df)
    opening, n_open = _rate(df.filter(pl.col("opening")))
    ct, n_ct = _rate(df.filter(pl.col("side") == "CT"))
    t, n_t = _rate(df.filter(pl.col("side") == "T"))
    rifle, n_rifle = _rate(df.filter(pl.col("weapon_class") == "rifle"))
    trade = float(lost["traded"].mean()) if lost.height else None
    m = {
        "duels": n, "winrate": wr, "crosshair_err_median": st.get("crosshair_err_median"),
        "counter_strafe_pct": st.get("counter_strafe_pct"), "first_shot_acc": st.get("first_shot_acc"),
        "hs_pct": st.get("hs_pct"), "opening_winrate": opening, "trade_rate": trade,
        "winrate_ct": ct, "winrate_t": t, "rifle_winrate": rifle,
        "kd": (kills / deaths) if deaths else (float(kills) if kills else None),
    }
    ns = {
        "duels": n, "winrate": n, "crosshair_err_median": st.get("crosshair_n", 0),
        "counter_strafe_pct": st.get("counter_strafe_n", 0), "first_shot_acc": st.get("first_shot_n", 0),
        "hs_pct": wins.height, "opening_winrate": n_open, "trade_rate": lost.height,
        "winrate_ct": n_ct, "winrate_t": n_t, "rifle_winrate": n_rifle, "kd": kills + deaths,
    }
    return m, ns


def _count(deaths: pl.DataFrame, col: str, sid: int) -> int:
    if deaths.height == 0 or col not in deaths.columns:
        return 0
    return int(deaths.filter(pl.col(col).cast(pl.Int64, strict=False) == sid).height)


def compare_demos(demo_paths: list[str]) -> dict[str, Any]:
    frames: dict[int, list[pl.DataFrame]] = {}
    kd: dict[int, list[int]] = {}
    names: dict[int, str] = {}
    appeared: dict[int, set[str]] = {}
    demo_ids: list[str] = []
    for path in demo_paths:
        pd: ParsedDemo = parse_demo(Path(path))
        demo_ids.append(pd.demo_id)
        for sid, nm in pd.names.items():
            sid = int(sid)
            names[sid] = nm or names.get(sid) or str(sid)
            d = extract_duels(pd, sid)
            k, dd = _count(pd.deaths, "attacker", sid), _count(pd.deaths, "victim", sid)
            if d.height == 0 and not (k or dd):
                continue
            frames.setdefault(sid, []).append(d)
            acc = kd.setdefault(sid, [0, 0])
            acc[0] += k
            acc[1] += dd
            appeared.setdefault(sid, set()).add(pd.demo_id)
    return _assemble(frames, kd, names, appeared, demo_ids)


def _assemble(frames, kd, names, appeared, demo_ids) -> dict[str, Any]:
    players = []
    for sid, fs in frames.items():
        duels = pl.concat(fs) if fs else pl.DataFrame(schema=DUEL_SCHEMA)
        m, ns = player_metrics(duels, *kd.get(sid, [0, 0]))
        players.append({
            "steamid": sid, "name": names.get(sid, str(sid)), **m,
            "n": ns, "reliable": {k: ns[k] >= MIN_RELIABLE_N for k in METRICS},
            "n_demos": len(appeared.get(sid, ())),
        })
    players.sort(key=lambda p: p["duels"], reverse=True)
    leaders: dict[str, Any] = {}
    for metric in LEADER_METRICS:
        pool = [p for p in players if p["reliable"][metric] and p[metric] is not None]
        pool.sort(key=lambda p: p[metric], reverse=METRICS[metric])
        row = lambda p: {"steamid": p["steamid"], "name": p["name"], "value": p[metric]}  # noqa: E731
        leaders[metric] = {"best": [row(p) for p in pool[:TOP_BEST]],
                           "worst": [row(pool[-1])] if len(pool) > TOP_BEST else []}
    return {"players": players, "leaders": leaders, "demos": demo_ids}


def compare_two(a_sid: int, b_sid: int, demo_paths: list[str]) -> dict[str, Any]:
    res = compare_demos(demo_paths)
    return compare_players(res, int(a_sid), int(b_sid))


def compare_players(res: dict[str, Any], a_sid: int, b_sid: int) -> dict[str, Any]:
    by = {p["steamid"]: p for p in res["players"]}
    for s in (a_sid, b_sid):
        if s not in by:
            raise ValueError(f"игрок {s} не найден в демках")
    a, b = by[a_sid], by[b_sid]
    metrics: dict[str, Any] = {}
    for m, higher_better in METRICS.items():
        va, vb = a[m], b[m]
        rel = bool(a["reliable"][m] and b["reliable"][m])
        if va is None or vb is None:
            better, diff = None, None
        else:
            diff = va - vb
            better = "tie" if abs(diff) < TIE_EPS else ("a" if (diff > 0) == higher_better else "b")
        metrics[m] = {"a": va, "b": vb, "diff": diff, "better": better, "reliable": rel,
                      "higher_is_better": higher_better}
    return {"a": {"steamid": a_sid, "name": a["name"]}, "b": {"steamid": b_sid, "name": b["name"]},
            "metrics": metrics, "demos": res["demos"]}
