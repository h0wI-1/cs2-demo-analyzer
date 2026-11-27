"""Тонкая обёртка над demoparser2 + parquet-кэш в cache/<sha1>/.

Вся аналитика (duels.py и далее) работает на обычных polars DataFrame из ParsedDemo,
поэтому здесь нет логики дуэлей — только извлечение, нормализация и кэш.

ВАЖНО: имена свойств demoparser2 (velocity_X, current_equip_value, flash_duration ...)
проверены по документации, но НЕ на реальной демке CS2 — см. отчёт.

Нормализованные таблицы (steamid -> Int64):
  deaths: tick, round, attacker, victim, assister, weapon, headshot, thrusmoke, attackerblind, noscope, assistedflash
  hurts:  tick, round, attacker, victim, weapon, hitgroup, dmg_health, victim_health
  fires:  tick, round, steamid, weapon
  ticks:  tick, steamid, x, y, z, pitch, yaw, vx, vy, vz, health, team('T'|'CT'), flash_duration, equip_value
  rounds: round, start_tick (freeze_end), end_tick, winner('T'|'CT'|None)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from .paths import cache_dir

CACHE_VERSION = 1
TICK_STEP = 4  # шаг сэмплирования позиций (в тиках) помимо тиков событий
TABLES = ("deaths", "hurts", "fires", "ticks", "rounds")

TICK_PROPS = [
    "X", "Y", "Z", "pitch", "yaw", "health", "team_num",
    "velocity_X", "velocity_Y", "velocity_Z", "flash_duration", "current_equip_value",
]


@dataclass
class ParsedDemo:
    demo_id: str
    map: str
    tick_rate: float
    deaths: pl.DataFrame
    hurts: pl.DataFrame
    fires: pl.DataFrame
    ticks: pl.DataFrame
    rounds: pl.DataFrame
    names: dict[int, str] = field(default_factory=dict)
    path: str = ""
    mtime: float = 0.0


# ---------------------------------------------------------------- чистые помощники

def file_sha1(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def _sid(col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Int64, strict=False)


def build_rounds(freeze_end: list[int], round_end: list[tuple[int, str | None]]) -> pl.DataFrame:
    """Склеивает freeze_end и round_end в раунды: каждый freeze_end -> ближайший следующий round_end."""
    rows = []
    ends = sorted(round_end)
    fe = sorted(set(freeze_end))
    for i, s in enumerate(fe):
        nxt_fe = fe[i + 1] if i + 1 < len(fe) else None
        cand = [e for e in ends if e[0] >= s and (nxt_fe is None or e[0] <= nxt_fe)]
        if not cand:
            continue
        e_tick, win = cand[0]
        rows.append({"round": len(rows) + 1, "start_tick": s, "end_tick": e_tick, "winner": win})
    return pl.DataFrame(
        rows, schema={"round": pl.Int64, "start_tick": pl.Int64, "end_tick": pl.Int64, "winner": pl.Utf8}
    )


def assign_rounds(df: pl.DataFrame, rounds: pl.DataFrame, tick_col: str = "tick", grace: int = 0) -> pl.DataFrame:
    """Добавляет колонку round по тику; события вне раундов (разминка, фриз-тайм) отбрасываются."""
    if df.height == 0 or rounds.height == 0:
        return df.with_columns(pl.lit(None, dtype=pl.Int64).alias("round")).head(0)
    left = df.sort(tick_col).with_columns(pl.col(tick_col).cast(pl.Int64))
    right = rounds.select("round", "start_tick", "end_tick").sort("start_tick")
    out = left.join_asof(right, left_on=tick_col, right_on="start_tick", strategy="backward")
    return out.filter(pl.col("round").is_not_null() & (pl.col(tick_col) <= pl.col("end_tick") + grace)).drop(
        "start_tick", "end_tick"
    )


def ensure_velocity(ticks: pl.DataFrame) -> pl.DataFrame:
    """Если velocity недоступна — оценка по разности позиций (units/sec нужен tick_rate; тут units/tick*64)."""
    if "vx" in ticks.columns and ticks["vx"].null_count() < ticks.height:
        return ticks
    t = ticks.sort("steamid", "tick")
    dt = (pl.col("tick") - pl.col("tick").shift(1).over("steamid")).cast(pl.Float64)
    return t.with_columns(
        ((pl.col("x") - pl.col("x").shift(1).over("steamid")) / dt * 64).alias("vx"),
        ((pl.col("y") - pl.col("y").shift(1).over("steamid")) / dt * 64).alias("vy"),
        ((pl.col("z") - pl.col("z").shift(1).over("steamid")) / dt * 64).alias("vz"),
    )


# ---------------------------------------------------------------- demoparser2

def _pl(df) -> pl.DataFrame:
    return pl.from_pandas(df) if not isinstance(df, pl.DataFrame) else df


def _team(col: str = "team_num") -> pl.Expr:
    return (
        pl.when(pl.col(col) == 2).then(pl.lit("T")).when(pl.col(col) == 3).then(pl.lit("CT")).otherwise(None)
    )


def _parse_with_demoparser2(path: Path, sha1: str) -> ParsedDemo:
    from demoparser2 import DemoParser  # локальный импорт: тесты ядра не требуют demoparser2

    p = DemoParser(str(path))
    header = p.parse_header() or {}
    map_name = str(header.get("map_name") or "unknown")
    tick_rate = 64.0
    try:
        pt, ptime = float(header.get("playback_ticks")), float(header.get("playback_time"))
        if ptime > 0 and 20 < pt / ptime < 140:
            tick_rate = round(pt / ptime)
    except (TypeError, ValueError):
        pass

    def ev(name: str) -> pl.DataFrame:
        try:
            return _pl(p.parse_event(name))
        except Exception:
            return pl.DataFrame()

    fe = ev("round_freeze_end")
    re_ = ev("round_end")
    bm = ev("begin_new_match")
    freeze_ticks = fe["tick"].to_list() if fe.height else []
    if bm.height and freeze_ticks:  # отбрасываем разминку/рестарты
        last_bm = int(bm["tick"].max())
        freeze_ticks = [t for t in freeze_ticks if t >= last_bm]
    end_rows = []
    for r in re_.iter_rows(named=True) if re_.height else []:
        w = r.get("winner")
        w = {"T": "T", "CT": "CT", "2": "T", "3": "CT", 2: "T", 3: "CT"}.get(w)
        end_rows.append((int(r["tick"]), w))
    rounds = build_rounds(freeze_ticks, end_rows)

    d = ev("player_death")
    deaths = pl.DataFrame()
    if d.height:
        cols = {c: c for c in d.columns}
        deaths = d.select(
            pl.col("tick"),
            _sid("attacker_steamid").alias("attacker"),
            _sid("user_steamid").alias("victim"),
            (_sid("assister_steamid") if "assister_steamid" in cols else pl.lit(None, pl.Int64)).alias("assister"),
            pl.col("weapon").cast(pl.Utf8),
            *[
                (pl.col(c).cast(pl.Boolean) if c in cols else pl.lit(False)).alias(c)
                for c in ("headshot", "thrusmoke", "attackerblind", "noscope", "assistedflash")
            ],
        )
        deaths = assign_rounds(deaths, rounds, grace=int(tick_rate))

    h = ev("player_hurt")
    hurts = pl.DataFrame()
    if h.height:
        hurts = h.select(
            "tick",
            _sid("attacker_steamid").alias("attacker"),
            _sid("user_steamid").alias("victim"),
            pl.col("weapon").cast(pl.Utf8),
            pl.col("hitgroup").cast(pl.Utf8) if "hitgroup" in h.columns else pl.lit(None, pl.Utf8).alias("hitgroup"),
            pl.col("dmg_health").cast(pl.Int64),
            pl.col("health").cast(pl.Int64).alias("victim_health"),
        )
        hurts = assign_rounds(hurts, rounds, grace=int(tick_rate))

    f = ev("weapon_fire")
    fires = pl.DataFrame()
    if f.height:
        fires = f.select("tick", _sid("user_steamid").alias("steamid"), pl.col("weapon").cast(pl.Utf8))
        fires = assign_rounds(fires, rounds, grace=int(tick_rate))

    # тики: сетка каждые TICK_STEP + тики событий + freeze_end (для экономики)
    want: set[int] = set()
    for r in rounds.iter_rows(named=True):
        want.update(range(r["start_tick"], r["end_tick"] + 1, TICK_STEP))
        want.add(r["start_tick"])
    for df in (deaths, hurts, fires):
        if df.height:
            want.update(df["tick"].to_list())
    if want:
        try:
            raw = _pl(p.parse_ticks(TICK_PROPS, ticks=sorted(want)))
        except Exception:
            raw = _pl(p.parse_ticks([c for c in TICK_PROPS if not c.startswith("velocity")], ticks=sorted(want)))
        ticks = raw.select(
            pl.col("tick").cast(pl.Int64),
            _sid("steamid").alias("steamid"),
            pl.col("name").cast(pl.Utf8) if "name" in raw.columns else pl.lit(None, pl.Utf8).alias("name"),
            *[
                (pl.col(s).cast(pl.Float64) if s in raw.columns else pl.lit(None, pl.Float64)).alias(o)
                for s, o in [
                    ("X", "x"), ("Y", "y"), ("Z", "z"), ("pitch", "pitch"), ("yaw", "yaw"),
                    ("velocity_X", "vx"), ("velocity_Y", "vy"), ("velocity_Z", "vz"),
                    ("flash_duration", "flash_duration"), ("current_equip_value", "equip_value"),
                ]
            ],
            (pl.col("health").cast(pl.Int64) if "health" in raw.columns else pl.lit(0)).alias("health"),
            (_team() if "team_num" in raw.columns else pl.lit(None, pl.Utf8)).alias("team"),
        ).filter(pl.col("steamid").is_not_null() & (pl.col("steamid") > 0))
    else:
        ticks = pl.DataFrame()
    names: dict[int, str] = {}
    if ticks.height:
        nm = ticks.filter(pl.col("name").is_not_null()).unique("steamid", keep="first").select("steamid", "name")
        names = {int(a): str(b) for a, b in nm.iter_rows()}
        ticks = ensure_velocity(ticks.drop("name"))

    st = path.stat()
    return ParsedDemo(sha1, map_name, float(tick_rate), deaths, hurts, fires, ticks, rounds, names, str(path), st.st_mtime)


# ---------------------------------------------------------------- кэш

def _save(pd: ParsedDemo, d: Path) -> None:
    for t in TABLES:
        getattr(pd, t).write_parquet(d / f"{t}.parquet")
    meta = {
        "version": CACHE_VERSION, "demo_id": pd.demo_id, "map": pd.map, "tick_rate": pd.tick_rate,
        "names": {str(k): v for k, v in pd.names.items()}, "path": pd.path, "mtime": pd.mtime,
    }
    tmp = d / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "meta.json")  # meta пишется последней: признак целостного кэша


def load_cached(d: Path) -> ParsedDemo | None:
    meta_p = d / "meta.json"
    if not meta_p.exists() or not all((d / f"{t}.parquet").exists() for t in TABLES):
        return None
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if meta.get("version") != CACHE_VERSION:
            return None
        tabs = {t: pl.read_parquet(d / f"{t}.parquet") for t in TABLES}
    except Exception:
        return None
    return ParsedDemo(
        meta["demo_id"], meta["map"], float(meta["tick_rate"]), names={int(k): v for k, v in meta["names"].items()},
        path=meta.get("path", ""), mtime=float(meta.get("mtime", 0)), **tabs,
    )


def parse_demo(path: Path) -> ParsedDemo:
    """Парсит .dem (или берёт из cache/<sha1>/)."""
    path = Path(path)
    sha1 = file_sha1(path)
    d = cache_dir(sha1)
    cached = load_cached(d)
    if cached is not None:
        return cached
    pd = _parse_with_demoparser2(path, sha1)
    _save(pd, d)
    return pd
