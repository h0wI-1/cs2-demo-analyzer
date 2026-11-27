# CS2 Coach — межмодульный контракт (все агенты обязаны ему следовать)

Пакет: `src/cs2coach/`. Python 3.11+. Данные — Polars DataFrame / Parquet. Без внешней БД (SQLite + файлы).
Рабочая папка приложения: `%LOCALAPPDATA%\CS2Coach\` (на Linux `~/.local/share/cs2coach`) -> `paths.app_dir()`.
  demos/ (распакованные .dem), cache/<sha1>/ (parquet+json), reports/, models/, logs/, config.json

## Модули и владельцы
| Модуль | Владелец | Публичный API |
|---|---|---|
| `paths.py`, `config.py` | core | `app_dir()`, `load_config()`, `save_config(cfg)`; cfg: faceit_api_key, downloads_token, watch_dirs[], demo_count=30, lang="ru", llm_enabled=True |
| `parser.py` | core | `parse_demo(path:Path)->ParsedDemo` (cache в cache/<sha1>/) |
| `duels.py` | core | `extract_duels(pd:ParsedDemo, steamid:int)->pl.DataFrame` (схема ниже) |
| `metrics.py` | core | `aggregate(duels:pl.DataFrame)->dict` срезы win-rate со сглаживанием |
| `priorities.py` | core | `rank_priorities(agg:dict)->dict{develop:[...],keep:[...],ignore:[...]}` |
| `report.py` | core | `build_report(steamid, demos:list[str])->dict` (JSON отчёта, схема ниже); `render_template(report)->str` (markdown, без LLM) |
| `ingest/unpack.py` | ingest | `ensure_dem(path:Path)->Path` (.dem/.zst/.gz/.bz2/.zip/.rar/.7z -> .dem в demos/) |
| `ingest/faceit.py` | ingest | `FaceitClient(api_key, downloads_token=None)`: `resolve_player(url_or_nick)->{player_id,nickname,steamid64}`, `recent_matches(player_id,n)->list[Match{match_id,map,finished_at,demo_urls}]`, `download_demo(match)->Path` (если нет downloads_token -> `DownloadsNotAvailable`) |
| `ingest/watcher.py` | ingest | `FolderWatcher(dirs, on_new:Callable[[Path],None]).start()/stop()`; ждёт окончания записи файла (стабильный размер) |
| `ingest/pipeline.py` | ingest | `submit(job:Job)`, `Job{kind:'faceit'|'file'|'watch', ...}`, статусы `queued/downloading/unpacking/parsing/analyzing/reporting/done/error`, прогресс 0-100, сохранение в SQLite `jobs.db` |
| `hardware.py` | app | `detect()->{gpu_name,vram_mb,backend:'cuda'|'vulkan'|'cpu'}`, `pick_model(hw)->ModelSpec{name,url,sha256,size_mb,n_gpu_layers}` |
| `llm.py` | app | `ensure_model(spec, progress_cb)`, `LlmServer.start()/stop()`, `explain(report:dict)->str` (llama.cpp server, OpenAI-совместимый /v1/chat/completions; без модели -> fallback render_template) |
| `server.py` | app | FastAPI: `/api/jobs` POST/GET, `/api/report/{id}`, `/api/replay/{demo_id}/{round}`, `/api/settings`, `/api/hardware`; раздаёт `web/` |
| `web/` | app | статический UI (RU), 2D-плеер на canvas |
| `launcher.py` | app | точка входа exe: поднимает сервер на 127.0.0.1:free_port, открывает окно/браузер, трей не обязателен |
| `voice.py` | app | `extract_voice(dem:Path)->dict[steamid,Path]|None` через bundled `csgove.exe` (akiver, MIT); None если нет голоса |

## Схема дуэлей (duels.py) — одна строка = одна дуэль игрока
demo_id, round, tick_start, tick_end, map, side('T'|'CT'), enemy_steamid, won(bool), my_weapon, enemy_weapon,
distance, zone(str|None), peek_type('me_peek'|'enemy_peek'|'both'|'static'), my_speed_at_shot, enemy_speed_at_shot,
crosshair_err_deg (за 250мс до контакта), reaction_ms, first_shot_hit(bool), headshot(bool), flashed(bool), enemy_flashed(bool),
through_smoke(bool), hp_start, enemy_hp_start, teammates_alive, enemies_alive, traded(bool), opening(bool), economy('eco'|'force'|'full'), round_win_delta(float|None)

## Схема report JSON
{ "player":{steamid,nickname}, "demos":[{id,map,date,score,result}], "totals":{duels,wins,winrate},
  "slices":[{key:{map,side,weapon_class,dist_bucket,peek_type,zone?}, n, wins, winrate_shrunk, baseline, gap, impact, score}],
  "mechanics":{crosshair_err_median, counter_strafe_pct, reaction_ms_median, first_shot_acc, hs_pct},
  "develop":[{title,why,drill,evidence:[{demo_id,round,tick}]}], "keep":[...], "ignore":[...],
  "insufficient":[slice keys with n<15] }

## Формат реплея (/api/replay/{demo_id}/{round})
{ map, radar:{img_url,scale,pos_x,pos_y}, tick_rate, frames:[{t, players:[{sid,name,team,x,y,yaw,hp,alive,weapon}]}] (шаг 8 тиков),
  events:[{t,type:'kill'|'smoke'|'flash'|'molotov'|'he'|'bomb_plant'|'bomb_defuse',...}], voice:{sid:url}|null }

## Правила
- Язык UI и отчётов: русский. Код/идентификаторы: английский.
- Любой скачанный/распакованный файл — недоверенный: только в свой каталог, Zip-slip защита, лимит размера.
- Никаких обходов защиты Faceit: только официальные Data API + Downloads API (токен задаётся в настройках, пока его нет — режим watch-папки).
- Тестируемость: все модули тестируются без реальной демки (синтетические DataFrame / моки httpx).
- Каждый агент пишет ТОЛЬКО в свои файлы (см. владельцев) и тесты в tests/test_<module>.py.
