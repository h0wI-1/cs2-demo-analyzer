"""Тесты аналитического ядра на синтетических данных (без реальной демки)."""
from __future__ import annotations

import math
import random

import polars as pl
import pytest

from cs2coach import __version__, config, paths
from cs2coach.duels import (DUEL_SCHEMA, extract_duels_from_tables, view_error_deg, weapon_class)
from cs2coach.metrics import aggregate, shrink
from cs2coach.parser import ParsedDemo, assign_rounds, build_rounds, load_cached, _save
from cs2coach.priorities import rank_priorities, score_slice
from cs2coach.report import render_template, report_from_duels

TR = 64.0
ME, EN, EN2, MATE = 1, 2, 3, 4


def make_ticks(start=1000, end=3000, me_yaw=0.0, over=None):
    """Позиции каждые 4 тика. ME(CT) в 0,0 смотрит на +x; EN(T) в 500,0; MATE(CT), EN2(T) просто стоят."""
    players = {
        ME: ("CT", 0.0, 0.0, me_yaw), EN: ("T", 500.0, 0.0, 180.0),
        EN2: ("T", 0.0, 800.0, 0.0), MATE: ("CT", 0.0, -800.0, 0.0),
    }
    rows = []
    for t in range(start, end + 1, 4):
        for sid, (team, x, y, yaw) in players.items():
            rows.append({"tick": t, "steamid": sid, "x": x, "y": y, "z": 0.0, "pitch": 0.0, "yaw": yaw,
                         "vx": 0.0, "vy": 0.0, "vz": 0.0, "health": 100, "team": team,
                         "flash_duration": 0.0, "equip_value": 4800.0})
    df = pl.DataFrame(rows)
    for (sid, cond_lo, cond_hi), fields in (over or {}).items():
        m = (pl.col("steamid") == sid) & (pl.col("tick") >= cond_lo) & (pl.col("tick") <= cond_hi)
        df = df.with_columns([pl.when(m).then(pl.lit(v)).otherwise(pl.col(k)).alias(k) for k, v in fields.items()])
    return df


def rounds_df(*specs):
    return pl.DataFrame([{"round": i + 1, "start_tick": s, "end_tick": e, "winner": w}
                         for i, (s, e, w) in enumerate(specs)],
                        schema={"round": pl.Int64, "start_tick": pl.Int64, "end_tick": pl.Int64, "winner": pl.Utf8})


def death(tick, rnd, att, vic, weapon="ak47", hs=False, smoke=False):
    return {"tick": tick, "round": rnd, "attacker": att, "victim": vic, "assister": None, "weapon": weapon,
            "headshot": hs, "thrusmoke": smoke, "attackerblind": False, "noscope": False, "assistedflash": False}


def hurt(tick, rnd, att, vic, weapon="ak47", hg="head", dmg=100):
    return {"tick": tick, "round": rnd, "attacker": att, "victim": vic, "weapon": weapon, "hitgroup": hg,
            "dmg_health": dmg, "victim_health": 0}


def fire(tick, rnd, sid, weapon="ak47"):
    return {"tick": tick, "round": rnd, "steamid": sid, "weapon": weapon}


def run(deaths, hurts, fires, ticks, rounds):
    return extract_duels_from_tables(pl.DataFrame(deaths), pl.DataFrame(hurts), pl.DataFrame(fires),
                                     ticks, rounds, ME, "demo1", "de_mirage", TR)


# ---------------------------------------------------------------- базовое

def test_version():
    assert __version__


def test_weapon_class():
    assert weapon_class("weapon_ak47") == "rifle"
    assert weapon_class("awp") == "sniper"
    assert weapon_class("glock") == "pistol"
    assert weapon_class("knife_t") == "other"
    assert weapon_class(None) == "unknown"


def test_view_error():
    assert view_error_deg(0, 0, (0, 0, 0), (100, 0, 0)) == pytest.approx(0, abs=1e-6)
    assert view_error_deg(0, 0, (0, 0, 0), (0, 100, 0)) == pytest.approx(90, abs=1e-6)
    assert view_error_deg(0, 10, (0, 0, 0), (100, 0, 0)) == pytest.approx(10, abs=1e-6)


def test_paths_config(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2COACH_HOME", str(tmp_path / "home"))
    assert (paths.app_dir() / "cache").is_dir()
    cfg = config.load_config()
    assert cfg["demo_count"] == 30 and cfg["lang"] == "ru" and cfg["llm_enabled"] is True
    cfg["watch_dirs"] = ["/x"]
    config.save_config(cfg)
    assert config.load_config()["watch_dirs"] == ["/x"]


def test_rounds_and_cache(tmp_path):
    r = build_rounds([100, 500, 900], [(400, "CT"), (800, "T"), (1200, "CT")])
    assert r["round"].to_list() == [1, 2, 3] and r["winner"].to_list() == ["CT", "T", "CT"]
    ev = pl.DataFrame({"tick": [50, 150, 450, 650]})
    a = assign_rounds(ev, r)
    assert a["round"].to_list() == [1, 2]  # 50 (разминка) и 450 (между раундами) отброшены
    pd = ParsedDemo("abc", "de_mirage", 64.0, pl.DataFrame({"tick": [1]}), pl.DataFrame({"tick": [1]}),
                    pl.DataFrame({"tick": [1]}), pl.DataFrame({"tick": [1]}), r, {7: "nick"}, "/p", 1.0)
    _save(pd, tmp_path)
    back = load_cached(tmp_path)
    assert back.names == {7: "nick"} and back.rounds.equals(r) and back.map == "de_mirage"


# ---------------------------------------------------------------- дуэли

def test_duel_win_static_counterstrafe():
    ticks = make_ticks()
    d = run([death(2010, 1, ME, EN, hs=True)], [hurt(2000, 1, ME, EN)], [fire(2000, 1, ME)], ticks,
            rounds_df((1000, 3000, "CT")))
    assert d.height == 1 and d.schema == DUEL_SCHEMA
    r = d.row(0, named=True)
    assert r["won"] and r["side"] == "CT" and r["my_weapon"] == "ak47" and r["enemy_steamid"] == EN
    assert r["distance"] == pytest.approx(500) and r["tick_start"] == 2000 and r["tick_end"] == 2010
    assert r["crosshair_err_deg"] == pytest.approx(0, abs=1.0)
    assert r["my_speed_at_shot"] == 0 and r["peek_type"] == "static"
    assert r["first_shot_hit"] and r["headshot"] and r["opening"] and not r["traded"]
    assert r["economy"] == "full" and r["teammates_alive"] == 1 and r["enemies_alive"] == 2
    assert r["round_win_delta"] is None


def test_crosshair_error_and_peek():
    over = {(ME, 1900, 2010): {"yaw": 10.0, "vx": 220.0}}
    ticks = make_ticks(over=over)
    d = run([death(2010, 1, ME, EN)], [hurt(2000, 1, ME, EN, hg="chest")], [fire(2000, 1, ME)], ticks,
            rounds_df((1000, 3000, "CT")))
    r = d.row(0, named=True)
    assert 9 < r["crosshair_err_deg"] < 11
    assert r["peek_type"] == "me_peek" and r["my_speed_at_shot"] == 220.0


def test_loss_traded_by_teammate():
    ticks = make_ticks()
    d = run([death(2000, 1, EN, ME), death(2128, 1, MATE, EN)], [hurt(1990, 1, EN, ME, hg="chest", dmg=50),
                                                              hurt(2000, 1, EN, ME)], [], ticks,
            rounds_df((1000, 3000, "T")))
    r = d.row(0, named=True)
    assert not r["won"] and r["traded"] and r["opening"] and r["enemy_weapon"] == "ak47"
    # без трейда
    d2 = run([death(2000, 1, EN, ME), death(2500, 1, MATE, EN)], [hurt(2000, 1, EN, ME)], [], ticks,
             rounds_df((1000, 3000, "T")))
    assert not d2.row(0, named=True)["traded"]


def test_gap_splits_duels_and_unresolved_skipped():
    ticks = make_ticks()
    hurts = [hurt(1500, 1, ME, EN, hg="chest", dmg=30), hurt(2000, 1, ME, EN, hg="chest", dmg=40),
             hurt(2060, 1, ME, EN)]
    d = run([death(2060, 1, ME, EN)], hurts, [fire(1500, 1, ME), fire(2000, 1, ME)], ticks,
            rounds_df((1000, 3000, "CT")))
    assert d.height == 1  # первый кластер без смерти пропущен (разрыв > 2с)
    assert d["tick_start"][0] == 2000 and d["won"][0]


def test_two_rounds_and_flash_smoke_economy():
    t1 = make_ticks(1000, 1500)
    t2 = make_ticks(2000, 2500, over={(ME, 2000, 2500): {"flash_duration": 2.0, "equip_value": 800.0}})
    ticks = pl.concat([t1, t2])
    d = run([death(1300, 1, ME, EN), death(2300, 2, EN, ME, smoke=True)],
            [hurt(1300, 1, ME, EN), hurt(2300, 2, EN, ME)], [fire(1300, 1, ME), fire(2290, 2, ME)], ticks,
            rounds_df((1000, 1500, "CT"), (2000, 2500, "T")))
    assert d["round"].to_list() == [1, 2] and d["won"].to_list() == [True, False]
    assert d["flashed"].to_list() == [False, True]
    assert d["through_smoke"].to_list() == [False, True]
    assert d["economy"].to_list() == ["full", "eco"]


def test_empty_inputs():
    d = extract_duels_from_tables(pl.DataFrame(), pl.DataFrame(), pl.DataFrame(), pl.DataFrame(),
                                  rounds_df(), ME)
    assert d.height == 0 and d.schema == DUEL_SCHEMA


# ---------------------------------------------------------------- метрики / приоритеты

def synth_duels(n_bad=40, n_good=40, n_small=5, seed=1):
    rnd = random.Random(seed)
    rows = []

    def add(n, p, **kw):
        for i in range(n):
            base = {k: None for k in DUEL_SCHEMA}
            base.update(demo_id="d1", round=i + 1, tick_start=1000 + i, tick_end=1100 + i, map="de_mirage", side="CT",
                        enemy_steamid=2, won=rnd.random() < p, my_weapon="ak47", enemy_weapon="m4a1",
                        distance=300.0, peek_type="static", my_speed_at_shot=0.0, crosshair_err_deg=2.0,
                        first_shot_hit=True, headshot=False, flashed=False, enemy_flashed=False,
                        through_smoke=False, hp_start=100, enemy_hp_start=100, teammates_alive=2, enemies_alive=2,
                        traded=False, opening=False, economy="full")
            base.update(kw)
            rows.append(base)

    add(n_bad, 0.2, my_weapon="awp", distance=1500.0, crosshair_err_deg=9.0, my_speed_at_shot=150.0, side="T")
    add(n_good, 0.8)
    add(n_small, 0.0, map="de_nuke", my_weapon="glock", distance=700.0, peek_type="me_peek")
    return pl.DataFrame(rows, schema=DUEL_SCHEMA)


def test_shrink():
    assert shrink(0, 10, 0.5, 10) == pytest.approx(0.25)
    assert shrink(0, 0, 0.5, 10) == pytest.approx(0.5)


def test_aggregate():
    duels = synth_duels()
    agg = aggregate(duels)
    t = agg["totals"]
    assert t["duels"] == 85 and agg["baseline"] == pytest.approx(t["winrate"])
    keys = [s["key"] for s in agg["slices"]]
    assert {"weapon_class": "sniper"} in keys and {"weapon_class": "rifle"} in keys
    assert {"map": "de_nuke"} not in keys and {"map": "de_nuke"} in agg["insufficient"]
    sn = next(s for s in agg["slices"] if s["key"] == {"weapon_class": "sniper"})
    assert sn["n"] == 40 and sn["winrate_shrunk"] > sn["winrate"]  # сглаживание тянет к среднему
    assert sn["gap"] < -0.1 and sn["stats"]["crosshair_err_median"] == pytest.approx(9.0)
    assert sn["stats"]["counter_strafe_pct"] == 0.0
    assert agg["mechanics"]["counter_strafe_pct"] == pytest.approx(45 / 85)
    # явный baseline
    assert aggregate(duels, baseline=0.5)["slices"][0]["baseline"] == 0.5
    assert aggregate(duels.head(0))["totals"]["duels"] == 0


def test_priorities():
    agg = aggregate(synth_duels())
    pri = rank_priorities(agg)
    assert pri["develop"] and pri["keep"]
    top = next(i for i in pri["develop"] if not i.get("mechanical"))
    assert top["cause"] == "crosshair" and top["drill"] and top["why"] and top["evidence"]
    assert set(top["evidence"][0]) == {"demo_id", "round", "tick"}
    assert all(i["key"] != top["key"] for i in pri["keep"])
    # trainability: механика весомее позиционки при равных прочих
    base = {"gap": -0.2, "freq": 0.3, "impact": 1.0}
    pos = {**base, "key": {"side": "T"}, "stats": {}}
    mech = {**base, "key": {"side": "T"}, "stats": {"crosshair_err_median": 10.0}}
    assert score_slice(mech) > score_slice(pos)


def test_report_and_render():
    rep = report_from_duels(76561198000000000, "tester", synth_duels(), [])
    for k in ("player", "demos", "totals", "slices", "mechanics", "develop", "keep", "ignore", "insufficient"):
        assert k in rep
    s = rep["slices"][0]
    assert {"key", "n", "wins", "winrate_shrunk", "baseline", "gap", "impact", "score"} <= set(s)
    md = render_template(rep)
    assert "# Разбор игры: tester" in md and "## Что развивать" in md and "Что делать" in md
    assert "Недостаточно данных" in md
    empty = render_template(report_from_duels(1, "x", pl.DataFrame(schema=DUEL_SCHEMA)))
    assert "Дуэли не найдены" in empty


# ---------------------------------------------------------------- механические находки / значимость / дата

def _sl(key, n, wins, base=0.6, stats=None, freq=0.2):
    wr = wins / n
    return {"key": key, "n": n, "wins": wins, "winrate": wr, "winrate_shrunk": wr, "baseline": base,
            "gap": wr - base, "freq": freq, "impact": 1.0, "stats": stats or {}, "evidence": []}


def test_wilson_and_ztest():
    from cs2coach.priorities import two_prop_p, wilson
    lo, hi = wilson(50, 100)
    assert 0.40 < lo < 0.41 and 0.59 < hi < 0.60
    assert two_prop_p(0.25, 100, 0.47, 137) < 0.01
    assert two_prop_p(0.5, 10, 0.55, 10) > 0.5


def test_mechanic_findings_and_side_gap():
    mech = {"crosshair_err_median": 4.5, "crosshair_n": 365, "counter_strafe_pct": 0.38, "counter_strafe_n": 237,
            "first_shot_acc": 0.44, "first_shot_n": 317}
    side = {"T": {"counter_strafe_pct": 0.25, "counter_strafe_n": 100, "first_shot_acc": 0.37, "first_shot_n": 140,
                  "crosshair_err_median": 5.1, "crosshair_n": 165},
            "CT": {"counter_strafe_pct": 0.47, "counter_strafe_n": 137, "first_shot_acc": 0.49, "first_shot_n": 177,
                   "crosshair_err_median": 4.3, "crosshair_n": 200}}
    agg = {"mechanics": mech, "mechanics_by_side": side, "slices": [], "mech_evidence": {}}
    items = rank_priorities(agg)["develop"]
    titles = " | ".join(i["title"] for i in items)
    assert "контрстрейф (общая механика)" in titles and "Разница T/CT: контрстрейф за T" in titles
    cs = next(i for i in items if i["cause"] == "counter_strafe" and "общая" in i["title"])
    assert "38%" in cs["why"] and "25%" in cs["why"] and "38%" in cs["drill"]
    # хорошие механики — находок нет
    good = {"mechanics": {**mech, "counter_strafe_pct": 0.7, "crosshair_err_median": 2.0, "first_shot_acc": 0.6},
            "mechanics_by_side": {}, "slices": []}
    assert rank_priorities(good)["develop"] == []
    # малая выборка — находок нет
    small = {"mechanics": {**mech, "counter_strafe_n": 10, "crosshair_n": 10, "first_shot_n": 10},
             "mechanics_by_side": {}, "slices": []}
    assert rank_priorities(small)["develop"] == []


def test_map_slice_is_review_not_mechanics():
    st = {"counter_strafe_pct": 0.2, "crosshair_err_median": 8.0}
    m = _sl({"map": "de_inferno"}, 80, 40, stats=st)
    sub = _sl({"map": "de_inferno", "side": "T"}, 40, 14, stats=st)
    agg = {"mechanics": {"counter_strafe_pct": 0.4, "crosshair_err_median": 4.0}, "slices": [m, sub]}
    dev = rank_priorities(agg)["develop"]
    assert len(dev) == 1 and dev[0]["cause"] == "review"
    d = dev[0]["drill"]
    assert d.startswith("Разобрать демки на этой карте") and "за T" in d and "Контрстрейф:" not in d


def test_keep_ignore_require_significance():
    weak = _sl({"side": "CT"}, 20, 14)               # 70% vs 60%, но n=20: интервал накрывает 60%
    strong = _sl({"weapon_class": "rifle"}, 200, 150)  # 75%
    flat = _sl({"side": "T"}, 300, 180, freq=0.5)    # ровно среднее при большом n
    small_flat = _sl({"peek_type": "static"}, 30, 18)  # среднее, но n мало: не выводим
    pri = rank_priorities({"mechanics": {}, "slices": [weak, strong, flat, small_flat]})
    assert [i["key"] for i in pri["keep"]] == [{"weapon_class": "rifle"}]
    assert [i["key"] for i in pri["ignore"]] == [{"side": "T"}]


def test_demo_date_and_score(tmp_path):
    from cs2coach.report import demo_date
    r = rounds_df((1, 2, "CT"))
    pd = ParsedDemo("x", "de_mirage", 64.0, pl.DataFrame(), pl.DataFrame(), pl.DataFrame(), pl.DataFrame(), r, {},
                    "/d/match_2026-03-05_x.dem", 1700000000.0)
    assert demo_date(pd) == ("2026-03-05", "filename")
    pd.path = "/d/1-abc.dem"
    assert demo_date(pd) == ("2023-11-14", "mtime")
    pd.mtime = 0
    assert demo_date(pd) == ("", "")
