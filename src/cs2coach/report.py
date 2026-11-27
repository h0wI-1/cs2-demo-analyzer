"""Сборка JSON-отчёта и шаблонный markdown (без LLM)."""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path
from typing import Any

import polars as pl

from .duels import DUEL_SCHEMA, extract_duels
from .metrics import aggregate
from .parser import ParsedDemo, parse_demo
from .priorities import rank_priorities, score_slice


_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-._]?(0[1-9]|1[0-2])[-._]?(0[1-9]|[12]\d|3[01])(?!\d)")


def demo_date(pd: ParsedDemo) -> tuple[str, str]:
    """(YYYY-MM-DD, источник): дата из имени файла, если она там есть (заголовок демки даты не содержит),
    иначе mtime файла; ("", "") если ничего нет."""
    m = _DATE_RE.search(Path(pd.path or "").name)
    if m:
        try:
            return _dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat(), "filename"
        except ValueError:
            pass
    if pd.mtime:
        return _dt.datetime.fromtimestamp(pd.mtime, _dt.timezone.utc).strftime("%Y-%m-%d"), "mtime"
    return "", ""


def demo_summary(pd: ParsedDemo, steamid: int) -> dict[str, Any]:
    """{id,map,date,score,result} с точки зрения игрока (счёт: за свою команду : за соперника)."""
    mine = theirs = 0
    t = pd.ticks.filter(pl.col("steamid") == steamid) if pd.ticks.height else pd.ticks
    for r in pd.rounds.iter_rows(named=True):
        if r["winner"] is None or t.height == 0:
            continue
        row = t.filter(pl.col("tick") <= r["start_tick"]).sort("tick").tail(1)
        if row.height == 0 or row["team"][0] is None:
            continue
        if row["team"][0] == r["winner"]:
            mine += 1
        else:
            theirs += 1
    result = "W" if mine > theirs else "L" if mine < theirs else "D"
    date, src = demo_date(pd)
    return {"id": pd.demo_id, "map": pd.map, "date": date, "date_source": src, "score": f"{mine}:{theirs}",
            "result": result}


def report_from_duels(
    steamid: int, nickname: str, duels: pl.DataFrame, demos: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    agg = aggregate(duels)
    pri = rank_priorities(agg)
    slices = []
    for s in agg["slices"]:
        slices.append({
            "key": s["key"], "n": s["n"], "wins": s["wins"], "winrate_shrunk": s["winrate_shrunk"],
            "baseline": s["baseline"], "gap": s["gap"], "impact": s["impact"], "score": score_slice(s, agg["mechanics"]),
        })
    slices.sort(key=lambda s: s["score"], reverse=True)
    return {
        "player": {"steamid": steamid, "nickname": nickname},
        "demos": demos or [],
        "totals": agg["totals"],
        "slices": slices,
        "mechanics": agg["mechanics"],
        "mechanics_by_side": agg.get("mechanics_by_side", {}),
        "develop": pri["develop"], "keep": pri["keep"], "ignore": pri["ignore"],
        "insufficient": agg["insufficient"],
    }


def build_report(steamid: int, demos: list[str]) -> dict[str, Any]:
    steamid = int(steamid)
    frames, metas, nick = [], [], str(steamid)
    for path in demos:
        pd = parse_demo(Path(path))
        nick = pd.names.get(steamid, nick)
        frames.append(extract_duels(pd, steamid))
        metas.append(demo_summary(pd, steamid))
    duels = pl.concat(frames) if frames else pl.DataFrame(schema=DUEL_SCHEMA)
    return report_from_duels(steamid, nick, duels, metas)


# ------------------------------------------------------------------ markdown

_SIDE = {"T": "T", "CT": "CT"}
_DIM_RU = {"map": "карта", "side": "сторона", "weapon_class": "оружие", "dist_bucket": "дистанция", "peek_type": "пик"}


def _fmt(v, suffix="", digits=1, pct=False) -> str:
    if v is None:
        return "н/д"
    return f"{v * 100:.0f}%" if pct else f"{v:.{digits}f}{suffix}"


def _key_str(key: dict[str, str]) -> str:
    return ", ".join(f"{_DIM_RU.get(k, k)}: {v}" for k, v in key.items())


def _section(title: str, items: list[dict[str, Any]], empty: str = "Нет пунктов с достаточным количеством данных.") -> list[str]:
    out = [f"## {title}", ""]
    if not items:
        return out + [empty, ""]
    for i, it in enumerate(items, 1):
        out += [f"### {i}. {it['title']}", "", f"**Почему:** {it['why']}", "", f"**Что делать:** {it['drill']}", ""]
        ev = it.get("evidence") or []
        if ev:
            out.append("**Примеры в демках:** " + "; ".join(
                f"демо {e['demo_id'][:8]}, раунд {e['round']}, тик {e['tick']}" for e in ev))
            out.append("")
    return out


def render_template(report: dict[str, Any]) -> str:
    p, t, m = report["player"], report["totals"], report["mechanics"]
    lines = [f"# Разбор игры: {p['nickname']}", ""]
    if report.get("demos"):
        lines += ["## Демки", ""]
        for d in report["demos"]:
            lines.append(f"- {d['map']} {d['date']} — {d['score']} ({d['result']})")
        lines.append("")
    lines += [
        "## Итоги", "",
        f"Дуэлей проанализировано: **{t['duels']}**, побед: **{t['wins']}** ({_fmt(t['winrate'], pct=True)}).", "",
        "| Механика | Значение |", "|---|---|",
        f"| Ошибка прицела за 250 мс до контакта (медиана) | {_fmt(m.get('crosshair_err_median'), ' град.')} |",
        f"| Контрстрейф (выстрел в остановке) | {_fmt(m.get('counter_strafe_pct'), pct=True)} |",
        f"| Точность первого выстрела | {_fmt(m.get('first_shot_acc'), pct=True)} |",
        f"| Хедшоты среди выигранных дуэлей | {_fmt(m.get('hs_pct'), pct=True)} |", "",
    ]
    bs = report.get("mechanics_by_side") or {}
    if bs.get("T") and bs.get("CT"):
        lines += ["| Механика по сторонам | T | CT |", "|---|---|---|"]
        for lbl, k, kw in (("Ошибка прицела (медиана)", "crosshair_err_median", {"suffix": " град."}),
                           ("Контрстрейф", "counter_strafe_pct", {"pct": True}),
                           ("Точность первого выстрела", "first_shot_acc", {"pct": True})):
            lines.append(f"| {lbl} | {_fmt(bs['T'].get(k), **kw)} | {_fmt(bs['CT'].get(k), **kw)} |")
        lines.append("")
    if t["duels"] == 0:
        lines += ["Дуэли не найдены: проверьте SteamID и демки.", ""]
    lines += _section("Что развивать", report["develop"])
    lines += _section("Что сохранить", report["keep"], "Нет сторон, где преимущество статистически подтверждено.")
    if report["ignore"]:
        lines += _section("Не приоритет", report["ignore"])
    ins = report.get("insufficient") or []
    if ins:
        lines += ["## Недостаточно данных", "", f"Срезов с числом дуэлей меньше порога: {len(ins)} "
                  "(например: " + "; ".join(_key_str(k) for k in ins[:3]) + "). Добавьте больше демок.", ""]
    return "\n".join(lines).rstrip() + "\n"
