"""Агрегация дуэлей в срезы win-rate с байесовским сглаживанием.

winrate_shrunk = (wins + k*prior) / (n + k), prior = личный средний winrate, k = PRIOR_STRENGTH (10).
baseline по умолчанию = личный средний winrate; gap = winrate_shrunk - baseline.
Срезы с n < MIN_N попадают только в "insufficient".
"""
from __future__ import annotations

from itertools import combinations
from typing import Any

import polars as pl

from .duels import weapon_class

PRIOR_STRENGTH = 10.0
MIN_N = 15
DIMS = ("map", "side", "weapon_class", "dist_bucket", "peek_type")
CLOSE_MAX, MID_MAX = 500.0, 1200.0  # игровые юниты
COUNTER_STRAFE_SPEED = 40.0  # u/s: ниже — выстрел «стоя»
EVIDENCE_PER_SLICE = 3


def prepare(duels: pl.DataFrame) -> pl.DataFrame:
    """Добавляет weapon_class и dist_bucket."""
    return duels.with_columns(
        pl.col("my_weapon").map_elements(weapon_class, return_dtype=pl.Utf8).alias("weapon_class"),
        pl.when(pl.col("distance").is_null()).then(None)
        .when(pl.col("distance") < CLOSE_MAX).then(pl.lit("close"))
        .when(pl.col("distance") < MID_MAX).then(pl.lit("mid"))
        .otherwise(pl.lit("long")).alias("dist_bucket"),
    )


def _is_gun_row() -> pl.Expr:
    return ~pl.col("weapon_class").is_in(["other", "unknown"])


def _stats(df: pl.DataFrame) -> dict[str, Any]:
    gun = df.filter(_is_gun_row())
    cs = gun.filter(pl.col("my_speed_at_shot").is_not_null())
    won = df.filter(pl.col("won"))

    def med(c, d=df):
        v = d[c].drop_nulls()
        return float(v.median()) if v.len() else None

    return {
        "crosshair_err_median": med("crosshair_err_deg"),
        "counter_strafe_pct": float((cs["my_speed_at_shot"] <= COUNTER_STRAFE_SPEED).mean()) if cs.height else None,
        "reaction_ms_median": med("reaction_ms"),
        "first_shot_acc": float(gun["first_shot_hit"].mean()) if gun.height else None,
        "hs_pct": float(won["headshot"].mean()) if won.height else None,
        # размеры выборок (для проверки значимости)
        "crosshair_n": int(df["crosshair_err_deg"].drop_nulls().len()),
        "counter_strafe_n": int(cs.height),
        "first_shot_n": int(gun.height),
    }


def _evidence(df: pl.DataFrame) -> list[dict[str, Any]]:
    lost = df.filter(~pl.col("won")).sort("crosshair_err_deg", descending=True, nulls_last=True)
    return [
        {"demo_id": r["demo_id"], "round": int(r["round"]), "tick": int(r["tick_start"])}
        for r in lost.head(EVIDENCE_PER_SLICE).iter_rows(named=True)
    ]


def mechanics_evidence(df: pl.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """Примеры проигранных дуэлей по каждой механике (для отдельных механических находок)."""
    def pick(d: pl.DataFrame, col: str | None, desc: bool = True) -> list[dict[str, Any]]:
        if col:
            d = d.filter(pl.col(col).is_not_null()).sort(col, descending=desc)
        return [{"demo_id": r["demo_id"], "round": int(r["round"]), "tick": int(r["tick_start"])}
                for r in d.head(EVIDENCE_PER_SLICE).iter_rows(named=True)]

    lost = df.filter(~pl.col("won") & _is_gun_row())
    return {
        "crosshair": pick(lost, "crosshair_err_deg"),
        "counter_strafe": pick(lost.filter(pl.col("my_speed_at_shot") > COUNTER_STRAFE_SPEED), "my_speed_at_shot"),
        "first_shot": pick(lost.filter(~pl.col("first_shot_hit")), "crosshair_err_deg"),
    }


def shrink(wins: float, n: float, prior: float, k: float = PRIOR_STRENGTH) -> float:
    return (wins + k * prior) / (n + k)


def aggregate(
    duels: pl.DataFrame, baseline: float | None = None, prior_strength: float = PRIOR_STRENGTH, min_n: int = MIN_N
) -> dict[str, Any]:
    total = duels.height
    if total == 0:
        return {"totals": {"duels": 0, "wins": 0, "winrate": 0.0}, "baseline": baseline or 0.0,
                "prior_strength": prior_strength, "min_n": min_n, "slices": [], "insufficient": [],
                "mechanics": {k: None for k in _stats(prepare(pl.DataFrame(schema=_empty_schema())))},
                "mechanics_by_side": {}, "mech_evidence": {},
                "mech_evidence_by_side": {}}
    df = prepare(duels)
    wins = int(df["won"].sum())
    personal = wins / total
    base = personal if baseline is None else float(baseline)
    mech = _stats(df)

    slices: list[dict[str, Any]] = []
    insufficient: list[dict[str, str]] = []
    avail = [d for d in DIMS if df[d].null_count() < total]
    for r in (1, 2):
        for dims in combinations(avail, r):
            sub = df.drop_nulls(list(dims))
            for key_vals, g in sub.group_by(list(dims), maintain_order=True):
                key = dict(zip(dims, key_vals))
                n, w = g.height, int(g["won"].sum())
                if n < min_n:
                    insufficient.append(key)
                    continue
                sh = shrink(w, n, personal, prior_strength)
                slices.append({
                    "key": key, "n": n, "wins": w, "winrate": w / n, "winrate_shrunk": sh, "baseline": base,
                    "gap": sh - base, "freq": n / total,
                    "impact": 1.0 + float(g["opening"].mean()),  # вскрывающие дуэли весят больше
                    "stats": _stats(g), "evidence": _evidence(g),
                })
    return {
        "totals": {"duels": total, "wins": wins, "winrate": personal}, "baseline": base,
        "prior_strength": prior_strength, "min_n": min_n, "slices": slices, "insufficient": insufficient,
        "mechanics": mech,
        "mechanics_by_side": {sd: _stats(g) for sd in ("T", "CT") if (g := df.filter(pl.col("side") == sd)).height},
        "mech_evidence": mechanics_evidence(df),
        "mech_evidence_by_side": {sd: mechanics_evidence(g) for sd in ("T", "CT")
                                  if (g := df.filter(pl.col("side") == sd)).height},
    }


def _empty_schema():
    from .duels import DUEL_SCHEMA
    return DUEL_SCHEMA
