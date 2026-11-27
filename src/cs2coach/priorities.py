"""Ранжирование: score = |gap| * freq * impact * trainability -> develop / keep / ignore.

Дополнительно: отдельные МЕХАНИЧЕСКИЕ находки (контрстрейф, ошибка прицела, первый выстрел, разница T/CT),
срезы только по карте -> «разобрать демки», статистическая значимость (интервал Уилсона, z-тест) для keep/ignore.
"""
from __future__ import annotations

import math
from typing import Any

# Тренируемость причины: механика высокая, позиционка ниже
TRAINABILITY = {"crosshair": 1.0, "counter_strafe": 0.95, "peek": 0.85, "aim": 0.6, "positioning": 0.4,
                "review": 0.5}
GAP_DEVELOP = -0.05
GAP_KEEP = 0.05
CROSSHAIR_BAD_DEG = 6.0   # для срезов: абсолютный порог
COUNTER_STRAFE_BAD = 0.6  # для срезов: абсолютный порог (когда нет общего среднего)
SLICE_DEVIATION_CS = 0.10   # срез считается «механически плохим», если хуже личного среднего на столько
SLICE_DEVIATION_CE = 1.0    # градусов
TOP_DEVELOP, TOP_KEEP, TOP_IGNORE, TOP_REVIEW = 3, 3, 3, 2

# Механические находки
MIN_MECH_N = 30
CS_BAD, CS_TARGET = 0.50, 0.60
CE_BAD, CE_TARGET = 4.0, 3.0
FSA_BAD = 0.45
SIDE_DIFF_CS, SIDE_DIFF_FSA, SIDE_DIFF_CE = 0.15, 0.12, 1.0
MAX_MECH_OVERALL, MAX_MECH_SIDE = 3, 2
# Значимость
Z95 = 1.96
IGNORE_MIN_N, IGNORE_MIN_FREQ, IGNORE_BAND = 40, 0.10, 0.10

SIDE_RU = {"T": "за T", "CT": "за CT"}
WEAPON_RU = {"rifle": "винтовок", "sniper": "снайперок", "smg": "SMG", "pistol": "пистолетов",
             "shotgun": "дробовиков", "lmg": "LMG", "other": "прочего оружия", "unknown": "неизвестного оружия"}
DIST_RU = {"close": "ближней дистанции (<500 ед.)", "mid": "средней дистанции (500-1200 ед.)",
           "long": "дальней дистанции (>1200 ед.)"}
PEEK_RU = {"me_peek": "когда вы пикаете первым", "enemy_peek": "когда пикает враг",
           "both": "при встречном движении", "static": "из статичных позиций"}

DRILLS = {
    "crosshair": "Тренировка расстановки прицела: 15 минут в Aim Botz/Recoil Master или deathmatch только на голову; "
                 "в обычных матчах держите прицел на уровне головы вдоль угла, который чекаете.",
    "counter_strafe": "Контрстрейф: в Aim Botz на малой скорости — остановка клавишей противоположного направления "
                      "и выстрел только после полной остановки; 10 минут перед каждой игрой.",
    "peek": "Работа над пиками: отрабатывайте джайгл/виде-пик на пустом сервере; пикайте с поддержкой флешки или "
            "союзника, не в одиночку, и стреляйте после остановки.",
    "aim": "Стрельба по ботам этим оружием на этой дистанции: серии из 2-3 пуль и контролируемые очереди, "
           "по 10-15 минут в день.",
    "positioning": "Разберите проигранные дуэли в 2D-реплее: смените позицию или тайминг, найдите укрытие "
                   "или помощь союзника. Позиционные ошибки исправляются медленнее механических.",
}


# ---------------------------------------------------------------- статистика

def wilson(wins: float, n: float, z: float = Z95) -> tuple[float, float]:
    """Доверительный интервал Уилсона для доли."""
    if n <= 0:
        return 0.0, 1.0
    p = wins / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def two_prop_p(p1: float, n1: int, p2: float, n2: int) -> float:
    """Двусторонний p-value z-теста для разности двух долей."""
    if n1 <= 0 or n2 <= 0:
        return 1.0
    pp = (p1 * n1 + p2 * n2) / (n1 + n2)
    se = math.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0 if p1 == p2 else 0.0
    return math.erfc(abs(p1 - p2) / se / math.sqrt(2))


def significant(sl: dict[str, Any]) -> bool:
    """Интервал Уилсона винрейта среза не содержит личного среднего."""
    lo, hi = wilson(sl.get("wins", 0), sl.get("n", 0))
    base = sl.get("baseline", 0.5)
    return lo > base or hi < base


def describe_key(key: dict[str, str]) -> str:
    parts = []
    if "weapon_class" in key:
        parts.append("дуэли с использованием " + WEAPON_RU.get(key["weapon_class"], key["weapon_class"]))
    else:
        parts.append("дуэли")
    if "map" in key:
        parts.append(f"на карте {key['map']}")
    if "side" in key:
        parts.append(SIDE_RU.get(key["side"], key["side"]))
    if "dist_bucket" in key:
        parts.append("на " + DIST_RU.get(key["dist_bucket"], key["dist_bucket"]))
    if "peek_type" in key:
        parts.append(PEEK_RU.get(key["peek_type"], key["peek_type"]))
    return " ".join(parts)


def classify(sl: dict[str, Any], overall: dict[str, Any] | None = None) -> str:
    """Причина среза -> ключ TRAINABILITY. overall — общие механики игрока: механическая причина среза
    засчитывается только если срез заметно хуже личного среднего (иначе это общая механика, а не срез)."""
    key, st = sl["key"], sl.get("stats") or {}
    if set(key) == {"map"}:
        return "review"  # карта сама по себе не тренируется — только разбор демок
    ce, cs = st.get("crosshair_err_median"), st.get("counter_strafe_pct")
    oce, ocs = (overall or {}).get("crosshair_err_median"), (overall or {}).get("counter_strafe_pct")
    if ce is not None and ce > CROSSHAIR_BAD_DEG and (oce is None or ce > oce + SLICE_DEVIATION_CE):
        return "crosshair"
    if cs is not None and key.get("weapon_class") != "other":
        if ocs is None:
            if cs < COUNTER_STRAFE_BAD:
                return "counter_strafe"
        elif cs < COUNTER_STRAFE_BAD and cs < ocs - SLICE_DEVIATION_CS:
            return "counter_strafe"
    if "peek_type" in key:
        return "peek"
    if "weapon_class" in key or "dist_bucket" in key:
        return "aim"
    return "positioning"


def score_slice(sl: dict[str, Any], overall: dict[str, Any] | None = None) -> float:
    return abs(sl["gap"]) * sl.get("freq", 0.0) * sl.get("impact", 1.0) * TRAINABILITY[classify(sl, overall)]


def _related(a: dict, b: dict) -> bool:
    ia, ib = set(a.items()), set(b.items())
    return ia <= ib or ib <= ia


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _worst_subslice(sl: dict[str, Any], slices: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Самый частный подсрез карты (map + ещё измерение), где провал сильнее всего и сильнее, чем у самой карты."""
    mp = sl["key"].get("map")
    cands = [s for s in slices if s["key"].get("map") == mp and len(s["key"]) >= 2 and s["gap"] < min(sl["gap"], 0)]
    return min(cands, key=lambda s: s["gap"]) if cands else None


def _rounds_str(ev: list[dict[str, Any]]) -> str:
    return ", ".join(f"раунд {e['round']} (демо {str(e['demo_id'])[:8]})" for e in ev)


def _review_drill(sl: dict[str, Any], slices: list[dict[str, Any]]) -> str:
    sub = _worst_subslice(sl, slices)
    out = "Разобрать демки на этой карте: пересмотрите проигранные дуэли в 2D-реплее"
    ev = sl.get("evidence") or []
    if ev:
        out += f" (начните с: {_rounds_str(ev)})"
    if sub:
        out += (f". Сильнее всего провал здесь: {describe_key(sub['key'])} — побед {sub['wins']} из {sub['n']}, "
                f"{_pct(sub['winrate'] if 'winrate' in sub else sub['wins'] / sub['n'])} при вашем среднем "
                f"{_pct(sub['baseline'])}; ищите повторяющуюся позицию или тайминг.")
    else:
        out += ". Выраженного частного подсреза с провалом нет — ищите повторяющиеся позиции и тайминги."
    return out


def _item(sl: dict[str, Any], kind: str, slices: list[dict[str, Any]] | None = None,
          overall: dict[str, Any] | None = None) -> dict[str, Any]:
    cause = classify(sl, overall)
    what = describe_key(sl["key"])
    st = sl.get("stats") or {}
    facts = f"побед {sl['wins']} из {sl['n']}, сглаженный винрейт {_pct(sl['winrate_shrunk'])} при вашем среднем {_pct(sl['baseline'])}"
    extra = []
    if st.get("crosshair_err_median") is not None:
        extra.append(f"медианная ошибка прицела {st['crosshair_err_median']:.1f} град.")
    if st.get("counter_strafe_pct") is not None:
        extra.append(f"выстрелов в остановке {_pct(st['counter_strafe_pct'])}")
    why = facts + ("; " + ", ".join(extra) if extra else "") + "."
    sig = significant(sl)
    if kind == "develop":
        title = f"Подтянуть: {what}"
        if cause == "review":
            drill = _review_drill(sl, slices or [])
        elif cause == "counter_strafe":
            drill = (f"В этом срезе контрстрейф {_pct(st['counter_strafe_pct'])}"
                     + (f" при вашем среднем {_pct(overall['counter_strafe_pct'])}" if overall and overall.get("counter_strafe_pct") is not None else "")
                     + ": отработайте остановку именно в таких ситуациях. " + DRILLS[cause])
        elif cause == "crosshair":
            drill = (f"В этом срезе ошибка прицела {st['crosshair_err_median']:.1f} град."
                     + (f" при вашем среднем {overall['crosshair_err_median']:.1f}" if overall and overall.get("crosshair_err_median") is not None else "")
                     + ": заранее ставьте прицел на высоту головы для этих углов. " + DRILLS[cause])
        else:
            drill = DRILLS[cause]
        if not sig:
            why += " Отклонение пока статистически не подтверждено (мало дуэлей) — относитесь как к гипотезе."
    elif kind == "keep":
        title = f"Сильная сторона: {what}"
        drill = "Сохраняйте текущий подход; для закрепления повторяйте те же действия в разминке."
    else:
        title = f"Не приоритет: {what}"
        drill = "Результат стабильно на уровне вашего среднего; отдельная тренировка не требуется."
    return {"title": title, "why": why, "drill": drill, "evidence": list(sl.get("evidence", [])),
            "key": sl["key"], "cause": cause, "score": score_slice(sl, overall), "significant": sig}


# ---------------------------------------------------------------- механические находки

def _mech_item(mech: str, title: str, why: str, drill: str, evidence: list, severity: float,
               kind: str = "overall", side: str | None = None) -> dict[str, Any]:
    cause = {"counter_strafe": "counter_strafe", "crosshair": "crosshair", "first_shot": "aim"}[mech]
    key: dict[str, str] = {"mechanic": mech if kind == "overall" else f"{mech}_side_gap"}
    if side:
        key["side"] = side
    return {"title": title, "why": why, "drill": drill, "evidence": list(evidence), "key": key, "cause": cause,
            "score": severity * TRAINABILITY[cause], "significant": True, "mechanical": True}


def mechanic_findings(agg: dict[str, Any]) -> list[dict[str, Any]]:
    m = agg.get("mechanics") or {}
    by_side = agg.get("mechanics_by_side") or {}
    ev = agg.get("mech_evidence") or {}
    ev_side = agg.get("mech_evidence_by_side") or {}
    overall: list[dict[str, Any]] = []

    def side_note(metric: str, fmt) -> str:
        t, c = by_side.get("T") or {}, by_side.get("CT") or {}
        if t.get(metric) is None or c.get(metric) is None:
            return ""
        return f" За T: {fmt(t[metric])}, за CT: {fmt(c[metric])}"

    cs, ncs = m.get("counter_strafe_pct"), m.get("counter_strafe_n") or 0
    if cs is not None and ncs >= MIN_MECH_N and cs < CS_BAD:
        overall.append(_mech_item(
            "counter_strafe", "Подтянуть: контрстрейф (общая механика)",
            f"В остановке (скорость до 40 ед./с) сделано только {_pct(cs)} выстрелов из {ncs}; ориентир — "
            f"не менее {_pct(CS_TARGET)}." + side_note("counter_strafe_pct", _pct) + "."
            + " Стрельба на ходу снижает точность первой пули и прямо ведёт к проигранным дуэлям.",
            f"Контрстрейф: сейчас {_pct(cs)}, цель — {_pct(CS_TARGET)}+. В Aim Botz/на пустом сервере отработайте "
            "остановку клавишей противоположного направления и выстрел только после полной остановки: "
            "10 минут перед каждой игрой; в матче перед пиком отпускайте клавишу движения заранее.",
            ev.get("counter_strafe", []), (CS_BAD - cs) / CS_BAD))
    ce, nce = m.get("crosshair_err_median"), m.get("crosshair_n") or 0
    if ce is not None and nce >= MIN_MECH_N and ce > CE_BAD:
        overall.append(_mech_item(
            "crosshair", "Подтянуть: расстановка прицела (общая механика)",
            f"Медианная ошибка прицела за 250 мс до контакта {ce:.1f} град. по {nce} дуэлям; ориентир — около "
            f"{CE_TARGET:.0f} град. и меньше." + side_note("crosshair_err_median", lambda v: f"{v:.1f}") + (
                " град." if (by_side.get("T") or {}).get("crosshair_err_median") is not None else ""),
            f"Расстановка прицела: сейчас {ce:.1f} град., цель — до {CE_TARGET:.0f}. 15 минут в день deathmatch "
            "или Aim Botz только на голову; в матчах держите прицел на уровне головы вдоль угла, который чекаете.",
            ev.get("crosshair", []), (ce - CE_TARGET) / CE_TARGET))
    fsa, nfs = m.get("first_shot_acc"), m.get("first_shot_n") or 0
    if fsa is not None and nfs >= MIN_MECH_N and fsa < FSA_BAD:
        overall.append(_mech_item(
            "first_shot", "Подтянуть: точность первого выстрела (общая механика)",
            f"Первый выстрел в дуэли попадает в {_pct(fsa)} случаев из {nfs}." + side_note("first_shot_acc", _pct) + ("." if by_side else ""),
            f"Первый выстрел: сейчас {_pct(fsa)}. Не стреляйте на ходу и не тапайте вслепую: остановка + прицел на "
            "голове + одиночный выстрел/короткая очередь; серии по 2-3 пули по ботам, 10 минут в день.",
            ev.get("first_shot", []), (FSA_BAD - fsa) / FSA_BAD))
    overall.sort(key=lambda i: i["score"], reverse=True)

    # Разница T/CT
    sides: list[dict[str, Any]] = []
    t, c = by_side.get("T") or {}, by_side.get("CT") or {}
    if t and c:
        for metric, nkey, thr, mech, label in (
            ("counter_strafe_pct", "counter_strafe_n", SIDE_DIFF_CS, "counter_strafe", "контрстрейф"),
            ("first_shot_acc", "first_shot_n", SIDE_DIFF_FSA, "first_shot", "точность первого выстрела"),
        ):
            vt, vc, nt, nc = t.get(metric), c.get(metric), t.get(nkey) or 0, c.get(nkey) or 0
            if vt is None or vc is None or min(nt, nc) < MIN_MECH_N:
                continue
            if abs(vt - vc) >= thr and two_prop_p(vt, nt, vc, nc) < 0.05:
                worse, wv, bv = ("T", vt, vc) if vt < vc else ("CT", vc, vt)
                better = "CT" if worse == "T" else "T"
                sides.append(_mech_item(
                    mech, f"Разница T/CT: {label} {SIDE_RU[worse]} заметно хуже",
                    f"{label.capitalize()} за T: {_pct(vt)} (n={nt}), за CT: {_pct(vc)} (n={nc}); разница "
                    f"{abs(vt - vc) * 100:.0f} п.п., статистически значима (p<0.05): проблема проявляется именно "
                    f"в ситуациях {SIDE_RU[worse]}" + (", где вы чаще стреляете в движении." if mech == "counter_strafe" else "."),
                    f"Контрстрейф и выстрел: {label} {SIDE_RU[worse]} {_pct(wv)} против {_pct(bv)} {SIDE_RU[better]}. "
                    f"Посмотрите в 2D-реплее дуэли {SIDE_RU[worse]}: где вы стреляете на бегу (раш, ретейк, "
                    f"широкие пики) — и заранее притормаживайте перед контактом, как вы делаете {SIDE_RU[better]}.",
                    (ev_side.get(worse) or {}).get(mech, ev.get(mech, [])), abs(vt - vc) / max(vt, vc, 1e-9),
                    kind="side", side=worse))
        ct_, cc_ = t.get("crosshair_err_median"), c.get("crosshair_err_median")
        nt, nc = t.get("crosshair_n") or 0, c.get("crosshair_n") or 0
        if ct_ is not None and cc_ is not None and min(nt, nc) >= 40 and abs(ct_ - cc_) >= SIDE_DIFF_CE:
            worse = "T" if ct_ > cc_ else "CT"
            sides.append(_mech_item(
                "crosshair", f"Разница T/CT: прицел {SIDE_RU[worse]} расставлен хуже",
                f"Медианная ошибка прицела за T: {ct_:.1f} град. (n={nt}), за CT: {cc_:.1f} град. (n={nc}).",
                f"Расстановка прицела {SIDE_RU[worse]}: {max(ct_, cc_):.1f} град. против {min(ct_, cc_):.1f}. "
                "Отработайте предварительный прицел по стандартным углам карт для этой стороны.",
                (ev_side.get(worse) or {}).get("crosshair", ev.get("crosshair", [])),
                abs(ct_ - cc_) / max(ct_, cc_), kind="side", side=worse))
    sides.sort(key=lambda i: i["score"], reverse=True)
    return overall[:MAX_MECH_OVERALL] + sides[:MAX_MECH_SIDE]


# ---------------------------------------------------------------- ранжирование

def rank_priorities(agg: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    overall = agg.get("mechanics")
    all_slices = agg.get("slices", [])
    slices = sorted(all_slices, key=lambda s: score_slice(s, overall), reverse=True)
    out: dict[str, list] = {"develop": [], "keep": [], "ignore": []}
    chosen: dict[str, list[dict]] = {"develop": [], "keep": [], "ignore": []}
    seen_sig: set[tuple] = set()  # срезы с тем же набором дуэлей (n, wins) считаем дублями

    def take(kind: str, limit: int, cond) -> None:
        got = 0
        for sl in slices:
            if got >= limit:
                return
            sig = (kind, sl["n"], sl["wins"])
            if cond(sl) and sig not in seen_sig and not any(_related(sl["key"], k) for k in chosen[kind]):
                seen_sig.add(sig)
                chosen[kind].append(sl["key"])
                out[kind].append(_item(sl, kind, all_slices, overall))
                got += 1

    out["develop"].extend(mechanic_findings(agg))
    # срезы только по карте: «разобрать демки» (с указанием худшего подсреза), занимают место своих подсрезов
    take("develop", TOP_REVIEW, lambda s: s["gap"] <= GAP_DEVELOP and set(s["key"]) == {"map"})
    take("develop", TOP_DEVELOP, lambda s: s["gap"] <= GAP_DEVELOP and set(s["key"]) != {"map"})
    take("keep", TOP_KEEP, lambda s: s["gap"] >= GAP_KEEP and significant(s))

    def solid_average(s: dict[str, Any]) -> bool:
        lo, hi = wilson(s["wins"], s["n"])
        b = s["baseline"]
        return (s["n"] >= IGNORE_MIN_N and s.get("freq", 0) >= IGNORE_MIN_FREQ
                and lo > b - IGNORE_BAND and hi < b + IGNORE_BAND and abs(s["gap"]) < abs(GAP_DEVELOP))

    used = chosen["develop"] + chosen["keep"]
    take("ignore", TOP_IGNORE, lambda s: solid_average(s) and not any(_related(s["key"], k) for k in used))
    return out
