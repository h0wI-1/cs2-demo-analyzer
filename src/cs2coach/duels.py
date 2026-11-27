"""Извлечение дуэлей игрока. Работает на обычных polars DataFrame (см. ParsedDemo в parser.py).

Определения:
- Дуэль = кластер событий игрок<->конкретный враг в одном раунде (урон в обе стороны и килл),
  разрыв между событиями > 2 с начинает новую дуэль. Дуэль без смерти одного из двоих не учитывается.
- Контакт = первый урон/килл кластера либо первый выстрел игрока (не ранее 0.5 с до первого урона).
- won: игрок убил врага (при взаимных киллах побеждает тот, чей килл раньше).
- crosshair_err_deg: угол между направлением взгляда и направлением на врага за 250 мс до контакта.
- traded: только для проигранных дуэлей — убийца игрока убит союзником игрока в течение 5 с.
- reaction_ms: ПРИБЛИЖЕНИЕ — время от входа врага в конус 30 градусов прицела до первого выстрела
  (окно 1.5 с; None, если враг уже был в конусе в начале окна или выстрела нет). Видимость не проверяется.
- round_win_delta: пока всегда None (нужна модель вероятности победы в раунде).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

GAP_SEC = 2.0
CROSSHAIR_LOOKBACK_SEC = 0.25
TRADE_SEC = 5.0
PEEK_SPEED = 100.0
EYE_Z = 64.0
AIM_Z = 60.0
MAX_SAMPLE_AGE_TICKS = 16
REACTION_WINDOW_SEC = 1.5
REACTION_CONE_DEG = 30.0
PITCH_DOWN_POSITIVE = True  # CS: положительный pitch — взгляд вниз

DUEL_SCHEMA: dict[str, Any] = {
    "demo_id": pl.Utf8, "round": pl.Int64, "tick_start": pl.Int64, "tick_end": pl.Int64, "map": pl.Utf8,
    "side": pl.Utf8, "enemy_steamid": pl.Int64, "won": pl.Boolean, "my_weapon": pl.Utf8, "enemy_weapon": pl.Utf8,
    "distance": pl.Float64, "zone": pl.Utf8, "peek_type": pl.Utf8, "my_speed_at_shot": pl.Float64,
    "enemy_speed_at_shot": pl.Float64, "crosshair_err_deg": pl.Float64, "reaction_ms": pl.Float64,
    "first_shot_hit": pl.Boolean, "headshot": pl.Boolean, "flashed": pl.Boolean, "enemy_flashed": pl.Boolean,
    "through_smoke": pl.Boolean, "hp_start": pl.Int64, "enemy_hp_start": pl.Int64, "teammates_alive": pl.Int64,
    "enemies_alive": pl.Int64, "traded": pl.Boolean, "opening": pl.Boolean, "economy": pl.Utf8,
    "round_win_delta": pl.Float64,
}

_CLASSES = {
    "rifle": {"ak47", "m4a1", "m4a1_silencer", "famas", "galilar", "aug", "sg556", "m4a4"},
    "sniper": {"awp", "ssg08", "scar20", "g3sg1"},
    "smg": {"mac10", "mp9", "mp7", "mp5sd", "ump45", "p90", "bizon"},
    "shotgun": {"nova", "xm1014", "sawedoff", "mag7"},
    "lmg": {"m249", "negev"},
    "pistol": {"glock", "hkp2000", "usp_silencer", "usp_silencer_off", "p250", "elite", "fiveseven", "tec9",
               "cz75a", "deagle", "revolver", "p2000"},
}
_NON_GUN = {"knife", "knife_t", "c4", "hegrenade", "flashbang", "smokegrenade", "molotov", "incgrenade",
            "decoy", "inferno", "taser", "world", "planted_c4"}


def norm_weapon(name: str | None) -> str | None:
    if not name:
        return None
    n = str(name).lower().removeprefix("weapon_")
    return n


def weapon_class(name: str | None) -> str:
    n = norm_weapon(name)
    if not n:
        return "unknown"
    if n.startswith("knife") or n in _NON_GUN:
        return "other"
    for cls, ws in _CLASSES.items():
        if n in ws:
            return cls
    return "other"


def _is_gun(name: str | None) -> bool:
    n = norm_weapon(name)
    return bool(n) and not (n.startswith("knife") or n in _NON_GUN)


def view_error_deg(pitch: float, yaw: float, src: tuple[float, float, float], dst: tuple[float, float, float]) -> float:
    """Угол между взглядом (pitch/yaw в градусах) и направлением src(глаза)->dst."""
    p = math.radians(pitch if PITCH_DOWN_POSITIVE else -pitch)
    y = math.radians(yaw)
    v = (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p))
    d = (dst[0] - src[0], dst[1] - src[1], dst[2] - src[2])
    n = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
    if n < 1e-6:
        return 0.0
    c = (v[0] * d[0] + v[1] * d[1] + v[2] * d[2]) / n
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


class _Track:
    """Сэмплы одного игрока, поиск «последний сэмпл <= tick»."""

    def __init__(self, df: pl.DataFrame):
        df = df.sort("tick")
        self.tick = df["tick"].to_numpy()
        g = lambda c: df[c].to_numpy() if c in df.columns else np.full(df.height, np.nan)  # noqa: E731
        self.x, self.y, self.z = g("x"), g("y"), g("z")
        self.pitch, self.yaw = g("pitch"), g("yaw")
        self.vx, self.vy = g("vx"), g("vy")
        self.health = df["health"].to_numpy() if "health" in df.columns else np.zeros(df.height)
        self.flash = g("flash_duration")
        self.equip = g("equip_value")
        self.team = df["team"].to_list() if "team" in df.columns else [None] * df.height

    def idx(self, tick: int) -> int | None:
        i = int(np.searchsorted(self.tick, tick, side="right")) - 1
        if i < 0 or tick - int(self.tick[i]) > MAX_SAMPLE_AGE_TICKS:
            return None
        return i

    def speed(self, i: int | None) -> float | None:
        if i is None or np.isnan(self.vx[i]) or np.isnan(self.vy[i]):
            return None
        v = float(math.hypot(self.vx[i], self.vy[i]))
        return v if v <= MAX_PLAUSIBLE_SPEED else None  # телепорты/смена раунда дают выбросы

    def pos(self, i: int, z_off: float = 0.0) -> tuple[float, float, float]:
        return float(self.x[i]), float(self.y[i]), float(self.z[i]) + z_off


MAX_PLAUSIBLE_SPEED = 400.0  # u/s; на реальной демке встречались значения >100000
COMPUTE_REACTION = False  # на реальной демке медиана ~1000 мс: без данных видимости метрика недостоверна


def _economy(v: float | None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "full"
    return "eco" if v < 1500 else "force" if v < 3500 else "full"


def _nn(x) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


def extract_duels_from_tables(
    deaths: pl.DataFrame, hurts: pl.DataFrame, fires: pl.DataFrame, ticks: pl.DataFrame, rounds: pl.DataFrame,
    steamid: int, demo_id: str = "", map_name: str = "", tick_rate: float = 64.0,
) -> pl.DataFrame:
    empty = pl.DataFrame(schema=DUEL_SCHEMA)
    if deaths.height == 0 or ticks.height == 0 or rounds.height == 0:
        return empty
    me = int(steamid)
    gap = int(GAP_SEC * tick_rate)
    tracks = {
        int(k[0] if isinstance(k, tuple) else k): _Track(df)
        for k, df in ticks.partition_by("steamid", as_dict=True).items()
    }
    if me not in tracks:
        return empty
    tm = tracks[me]
    if hurts.height == 0:
        hurts = pl.DataFrame(schema={"tick": pl.Int64, "round": pl.Int64, "attacker": pl.Int64, "victim": pl.Int64,
                                     "weapon": pl.Utf8, "hitgroup": pl.Utf8, "dmg_health": pl.Int64})
    if fires.height == 0:
        fires = pl.DataFrame(schema={"tick": pl.Int64, "round": pl.Int64, "steamid": pl.Int64, "weapon": pl.Utf8})

    def team_of(sid: int, tick: int) -> str | None:
        t = tracks.get(sid)
        if t is None:
            return None
        i = t.idx(tick)
        if i is None:  # допускаем более старый сэмпл для команды
            j = int(np.searchsorted(t.tick, tick, side="right")) - 1
            i = j if j >= 0 else None
        return None if i is None else t.team[i]

    rows: list[dict[str, Any]] = []
    for rd in rounds.iter_rows(named=True):
        r = rd["round"]
        d_r = deaths.filter(pl.col("round") == r).sort("tick")
        if d_r.height == 0:
            continue
        h_r = hurts.filter(pl.col("round") == r).sort("tick")
        f_me = fires.filter((pl.col("round") == r) & (pl.col("steamid") == me)).sort("tick")
        my_team = team_of(me, rd["start_tick"])
        if my_team is None:
            continue
        first_death_tick = int(d_r["tick"].min())
        d_rows = list(d_r.iter_rows(named=True))
        h_rows = list(h_r.iter_rows(named=True))
        enemies = set()
        for e in d_rows:
            if e["attacker"] == me and e["victim"] not in (None, me):
                enemies.add(e["victim"])
            if e["victim"] == me and e["attacker"] not in (None, me):
                enemies.add(e["attacker"])
        for h in h_rows:
            if h["attacker"] == me and h["victim"] not in (None, me):
                enemies.add(h["victim"])
            if h["victim"] == me and h["attacker"] not in (None, me):
                enemies.add(h["attacker"])
        for en in enemies:
            if en not in tracks or team_of(en, rd["start_tick"]) == my_team:
                continue
            te = tracks[en]
            ev = []  # (tick, kind, row)
            for h in h_rows:
                if (h["attacker"], h["victim"]) in ((me, en), (en, me)):
                    ev.append((int(h["tick"]), "hurt", h))
            for e in d_rows:
                if (e["attacker"], e["victim"]) in ((me, en), (en, me)):
                    ev.append((int(e["tick"]), "death", e))
            ev.sort(key=lambda z: z[0])
            clusters: list[list] = []
            for item in ev:
                if clusters and item[0] - clusters[-1][-1][0] <= gap:
                    clusters[-1].append(item)
                else:
                    clusters.append([item])
            for cl in clusters:
                row = _build_duel(cl, me, en, r, rd, tm, te, tracks, f_me, d_rows, my_team, first_death_tick,
                                  demo_id, map_name, tick_rate, team_of)
                if row is not None:
                    rows.append(row)
    if not rows:
        return empty
    return pl.DataFrame(rows, schema=DUEL_SCHEMA).sort("round", "tick_start")


def _build_duel(cl, me, en, r, rd, tm: _Track, te: _Track, tracks, f_me, d_rows, my_team, first_death_tick,
                demo_id, map_name, tr, team_of):
    my_kill = next((x[2] for x in cl if x[1] == "death" and x[2]["attacker"] == me), None)
    en_kill = next((x[2] for x in cl if x[1] == "death" and x[2]["victim"] == me), None)
    if my_kill is None and en_kill is None:
        return None
    won = my_kill is not None and (en_kill is None or my_kill["tick"] <= en_kill["tick"])
    c_start, c_end = cl[0][0], cl[-1][0]

    # первый выстрел игрока (огнестрел) в окне [c_start-0.5с, c_end]
    shots = f_me.filter(
        (pl.col("tick") >= c_start - int(0.5 * tr)) & (pl.col("tick") <= c_end)
    ).filter(pl.col("weapon").map_elements(_is_gun, return_dtype=pl.Boolean))
    fire_tick = int(shots["tick"][0]) if shots.height else None
    fire_weapon = shots["weapon"][0] if shots.height else None
    contact = min(c_start, fire_tick) if fire_tick is not None else c_start
    shot_tick = fire_tick if fire_tick is not None else contact

    my_hurts = [x[2] for x in cl if x[1] == "hurt" and x[2]["attacker"] == me]
    en_hurts = [x[2] for x in cl if x[1] == "hurt" and x[2]["attacker"] == en]
    my_w_src = my_hurts[0] if my_hurts else (my_kill or {})
    my_weapon = norm_weapon(fire_weapon) or norm_weapon(my_w_src.get("weapon"))
    en_src = (en_hurts[0] if en_hurts else en_kill) or {}
    enemy_weapon = norm_weapon(en_src.get("weapon"))

    side = team_of(me, contact) or my_team
    t0 = contact - int(CROSSHAIR_LOOKBACK_SEC * tr)
    im0, ie0 = tm.idx(t0), te.idx(t0)
    err = None
    if im0 is not None and ie0 is not None and not np.isnan(tm.pitch[im0]):
        err = view_error_deg(float(tm.pitch[im0]), float(tm.yaw[im0]), tm.pos(im0, EYE_Z), te.pos(ie0, AIM_Z))

    ic_m, ic_e = tm.idx(contact), te.idx(contact)
    dist = None
    if ic_m is not None and ic_e is not None:
        a, b = tm.pos(ic_m), te.pos(ic_e)
        dist = math.dist(a, b)

    is_, ie_ = tm.idx(shot_tick), te.idx(shot_tick)
    my_speed, en_speed = tm.speed(is_), te.speed(ie_)

    ms0, es0 = tm.speed(im0), te.speed(ie0)
    mm, em = (ms0 or 0) > PEEK_SPEED, (es0 or 0) > PEEK_SPEED
    peek = "both" if mm and em else "me_peek" if mm else "enemy_peek" if em else "static"

    first_hit = fire_tick is not None and any(abs(int(h["tick"]) - fire_tick) <= 2 for h in my_hurts)
    if my_kill is not None:
        hs = bool(my_kill.get("headshot"))
    else:
        hs = any(str(h.get("hitgroup", "")).lower() in ("head", "1") for h in my_hurts)

    reaction = None
    if COMPUTE_REACTION and fire_tick is not None:
        w0 = fire_tick - int(REACTION_WINDOW_SEC * tr)
        sel = np.where((tm.tick >= w0) & (tm.tick <= fire_tick))[0]
        entered = None
        for k, i in enumerate(sel):
            j = te.idx(int(tm.tick[i]))
            if j is None or np.isnan(tm.pitch[i]):
                continue
            e = view_error_deg(float(tm.pitch[i]), float(tm.yaw[i]), tm.pos(i, EYE_Z), te.pos(j, AIM_Z))
            if e <= REACTION_CONE_DEG:
                if k == 0:
                    break  # уже был в конусе в начале окна
                entered = int(tm.tick[i])
                break
        if entered is not None:
            reaction = (fire_tick - entered) / tr * 1000.0

    def flashed(t: _Track, i):
        return bool(i is not None and not np.isnan(t.flash[i]) and t.flash[i] > 0)

    def hp(t: _Track, tick):
        i = t.idx(tick - 1)
        return None if i is None else int(max(1, min(100, t.health[i])))

    tm_alive = en_alive = 0
    for sid, t in tracks.items():
        if sid in (me,):
            continue
        i = t.idx(contact)
        if i is None or t.health[i] <= 0:
            continue
        tt = t.team[i]
        if tt == side:
            tm_alive += 1
        elif tt is not None:
            en_alive += 1

    traded = False
    if not won and en_kill is not None:
        dt = int(en_kill["tick"])
        for e in d_rows:
            if e["victim"] == en and dt < e["tick"] <= dt + int(TRADE_SEC * tr) and e["attacker"] not in (None, en):
                if team_of(e["attacker"], int(e["tick"])) == side:
                    traded = True
                    break

    decisive = (my_kill if won else en_kill)
    opening = decisive is not None and int(decisive["tick"]) == first_death_tick
    ir = tm.idx(rd["start_tick"])
    return {
        "demo_id": demo_id, "round": r, "tick_start": int(contact), "tick_end": int(c_end), "map": map_name,
        "side": side, "enemy_steamid": int(en), "won": bool(won), "my_weapon": my_weapon, "enemy_weapon": enemy_weapon,
        "distance": dist, "zone": None, "peek_type": peek, "my_speed_at_shot": my_speed,
        "enemy_speed_at_shot": en_speed, "crosshair_err_deg": err, "reaction_ms": reaction,
        "first_shot_hit": bool(first_hit), "headshot": bool(hs), "flashed": flashed(tm, ic_m),
        "enemy_flashed": flashed(te, ic_e), "through_smoke": any(
            x[1] == "death" and bool(x[2].get("thrusmoke")) for x in cl),
        "hp_start": hp(tm, c_start), "enemy_hp_start": hp(te, c_start), "teammates_alive": tm_alive,
        "enemies_alive": en_alive, "traded": traded, "opening": bool(opening),
        "economy": _economy(_nn(tm.equip[ir]) if ir is not None else None), "round_win_delta": None,
    }


def extract_duels(pd, steamid: int) -> pl.DataFrame:
    """Дуэли игрока из ParsedDemo (схема DUEL_SCHEMA)."""
    return extract_duels_from_tables(
        pd.deaths, pd.hurts, pd.fires, pd.ticks, pd.rounds, steamid,
        demo_id=pd.demo_id, map_name=pd.map, tick_rate=pd.tick_rate,
    )
