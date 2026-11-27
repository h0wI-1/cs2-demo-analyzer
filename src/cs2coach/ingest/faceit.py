"""Faceit Data API + official Downloads API client (no protection bypasses)."""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

DATA_API = "https://open.faceit.com/data/v4"
DOWNLOAD_API = "https://open.faceit.com/download/v2/demos/download"
MAX_DEMO_BYTES = 2 * 1024**3
_PROFILE_RE = re.compile(r"faceit\.com/(?:[A-Za-z\-]{2,8}/)?players/([^/?#\s]+)", re.I)


class FaceitError(Exception):
    pass


class PlayerNotFound(FaceitError):
    pass


class DownloadsNotAvailable(FaceitError):
    def __init__(self, message: str | None = None):
        super().__init__(
            message
            or "Скачивание демок с Faceit недоступно: не задан downloads_token (Downloads API). "
            "Укажите токен в настройках или скачайте демку вручную и положите её в наблюдаемую папку."
        )


class DemoTooLarge(FaceitError):
    pass


@dataclass
class Match:
    match_id: str
    map: str | None = None
    finished_at: int | None = None
    demo_urls: list[str] = field(default_factory=list)


def parse_player_ref(url_or_nick: str) -> str:
    """Extract a nickname from a profile link, or return the stripped nickname."""
    s = (url_or_nick or "").strip()
    if not s:
        raise PlayerNotFound("Не указан ник или ссылка на профиль Faceit.")
    m = _PROFILE_RE.search(s)
    if m:
        return unquote(m.group(1))
    if "/" in s or s.lower().startswith("http"):
        raise PlayerNotFound("Не удалось распознать ссылку на профиль Faceit (ожидается faceit.com/<язык>/players/<ник>).")
    return s


class FaceitClient:
    def __init__(self, api_key: str, downloads_token: str | None = None, *,
                 transport: httpx.BaseTransport | None = None, max_retries: int = 4,
                 backoff: float = 1.0, sleep=time.sleep, timeout: float = 30.0,
                 max_demo_bytes: int = MAX_DEMO_BYTES, download_dir: Path | None = None):
        self.api_key = api_key
        self.downloads_token = downloads_token or None
        self.max_retries = max_retries
        self.backoff = backoff
        self._sleep = sleep
        self.max_demo_bytes = max_demo_bytes
        self._download_dir = download_dir
        self._http = httpx.Client(transport=transport, timeout=timeout, follow_redirects=True)

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # ---- low-level -------------------------------------------------------
    def _delay(self, attempt: int, resp: httpx.Response | None) -> float:
        if resp is not None:
            ra = resp.headers.get("Retry-After")
            if ra:
                try:
                    return min(float(ra), 60.0)
                except ValueError:
                    pass
        return min(self.backoff * (2 ** attempt), 60.0)

    def _send(self, method: str, url: str, *, token: str | None, stream: bool = False, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            resp = None
            try:
                req = self._http.build_request(method, url, headers=headers, **kw)
                resp = self._http.send(req, stream=stream)
            except httpx.TransportError as e:
                last = e
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = FaceitError(f"Faceit вернул {resp.status_code}")
                    delay = self._delay(attempt, resp)
                    resp.close()
                    if attempt < self.max_retries:
                        self._sleep(delay)
                    continue
                return resp
            if attempt < self.max_retries:
                self._sleep(self._delay(attempt, None))
        raise FaceitError(f"Faceit API недоступен или ограничивает запросы (rate limit): {last}")

    def _get_json(self, path: str, params: dict | None = None) -> dict:
        if not self.api_key:
            raise FaceitError("Не задан faceit_api_key (Data API) в настройках.")
        resp = self._send("GET", DATA_API + path, token=self.api_key, params=params)
        if resp.status_code == 404:
            raise PlayerNotFound("Не найдено на Faceit (404).")
        if resp.status_code in (401, 403):
            raise FaceitError("Faceit отклонил API-ключ (проверьте faceit_api_key).")
        if resp.status_code >= 400:
            raise FaceitError(f"Ошибка Faceit API: HTTP {resp.status_code}")
        return resp.json()

    # ---- public API ------------------------------------------------------
    def resolve_player(self, url_or_nick: str) -> dict:
        nick = parse_player_ref(url_or_nick)
        try:
            data = self._get_json("/players", {"nickname": nick})
        except PlayerNotFound:
            raise PlayerNotFound(f"Игрок «{nick}» не найден на Faceit.") from None
        cs2 = (data.get("games") or {}).get("cs2") or {}
        steam = data.get("steam_id_64") or cs2.get("game_player_id")
        if not steam:
            raise FaceitError(f"У игрока «{data.get('nickname', nick)}» нет привязанного Steam-аккаунта CS2.")
        return {"player_id": data["player_id"], "nickname": data.get("nickname", nick), "steamid64": int(steam)}

    def recent_matches(self, player_id: str, n: int = 30) -> list[Match]:
        items: list[dict] = []
        offset = 0
        while len(items) < n:
            limit = min(100, n - len(items))
            page = self._get_json(f"/players/{player_id}/history",
                                  {"game": "cs2", "offset": offset, "limit": limit}).get("items", [])
            items.extend(page)
            if len(page) < limit:
                break
            offset += limit
        out: list[Match] = []
        for it in items[:n]:
            mid = it["match_id"]
            try:
                det = self._get_json(f"/matches/{mid}")
            except PlayerNotFound:
                continue
            pick = ((det.get("voting") or {}).get("map") or {}).get("pick") or []
            out.append(Match(
                match_id=mid,
                map=pick[0] if pick else None,
                finished_at=det.get("finished_at") or it.get("finished_at"),
                demo_urls=list(det.get("demo_url") or []),
            ))
        return out

    def download_demo(self, match: Match, index: int = 0) -> Path:
        if not self.downloads_token:
            raise DownloadsNotAvailable()
        if not match.demo_urls:
            raise FaceitError(f"У матча {match.match_id} нет ссылки на демку (демка ещё не доступна или удалена).")
        resource_url = match.demo_urls[index]
        resp = self._send("POST", DOWNLOAD_API, token=self.downloads_token, json={"resource_url": resource_url})
        if resp.status_code in (401, 403):
            raise DownloadsNotAvailable("Faceit отклонил downloads_token (недействителен или нет доступа к Downloads API).")
        if resp.status_code >= 400:
            raise FaceitError(f"Не удалось получить ссылку на демку: HTTP {resp.status_code}")
        url = (resp.json().get("payload") or {}).get("download_url")
        if not url:
            raise FaceitError("Faceit не вернул download_url.")

        name = unquote(Path(urlparse(url).path).name) or "demo.dem.zst"
        name = re.sub(r"[^\w.\-]", "_", name)
        suffix = "".join(Path(name).suffixes[-2:]) or ".dem"
        dest_dir = self._download_dir or self._default_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"faceit_{re.sub(r'[^A-Za-z0-9_-]', '_', match.match_id)}{suffix}"
        part = dest.with_suffix(dest.suffix + ".part")

        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                # signed URL: no Authorization header
                r = self._send("GET", url, token=None, stream=True)
                try:
                    if r.status_code >= 400:
                        raise FaceitError(f"Ошибка скачивания демки: HTTP {r.status_code}")
                    cl = r.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > self.max_demo_bytes:
                        raise DemoTooLarge("Демка превышает допустимый размер.")
                    size = 0
                    with open(part, "wb") as f:
                        for chunk in r.iter_bytes(1024 * 1024):
                            size += len(chunk)
                            if size > self.max_demo_bytes:
                                raise DemoTooLarge("Демка превышает допустимый размер.")
                            f.write(chunk)
                finally:
                    r.close()
                os.replace(part, dest)
                return dest
            except httpx.TransportError as e:
                last = e
                if attempt < self.max_retries:
                    self._sleep(self._delay(attempt, None))
            except FaceitError as e:
                part.unlink(missing_ok=True)
                if isinstance(e, DemoTooLarge) or attempt >= self.max_retries:
                    raise
                last = e
                self._sleep(self._delay(attempt, None))
            except BaseException:
                part.unlink(missing_ok=True)
                raise
        part.unlink(missing_ok=True)
        raise FaceitError(f"Не удалось скачать демку: {last}")

    @staticmethod
    def _default_dir() -> Path:
        from cs2coach.paths import app_dir

        return Path(app_dir()) / "downloads"
