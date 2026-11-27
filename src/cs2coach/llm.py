"""Local LLM (llama.cpp server) integration with template fallback."""
from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

import httpx

from .hardware import ModelSpec


def _models_dir() -> Path:
    try:
        from . import paths  # type: ignore
        d = Path(paths.app_dir()) / "models"
    except Exception:
        d = Path.home() / ".local" / "share" / "cs2coach" / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _bin_dir() -> Path:
    return Path(__file__).resolve().parent / "resources" / "bin"


def llama_server_path(backend: Optional[str] = None) -> Optional[Path]:
    """cuda -> llama-cuda, vulkan -> llama-vulkan, cpu/unknown -> any available."""
    exe = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    order = {"cuda": ["llama-cuda", "llama-vulkan"]}.get(backend or "", ["llama-vulkan", "llama-cuda"])
    for d in order:
        p = _bin_dir() / d / exe
        if p.exists():
            return p
    p = _bin_dir() / exe  # legacy flat layout
    return p if p.exists() else None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(spec: ModelSpec, progress_cb: Optional[Callable[[float], None]] = None,
                 dest_dir: Optional[Path] = None, client: Optional[httpx.Client] = None) -> Path:
    """Download model with resume (Range). progress_cb(0..100). Returns local path."""
    dest_dir = Path(dest_dir) if dest_dir else _models_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = spec.filename or Path(spec.url).name
    final = dest_dir / name
    part = dest_dir / (name + ".part")
    cb = progress_cb or (lambda p: None)
    if final.exists():
        cb(100.0)
        return final
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=60))
    try:
        for _attempt in range(2):
            have = part.stat().st_size if part.exists() else 0
            headers = {"Range": f"bytes={have}-"} if have else {}
            with client.stream("GET", spec.url, headers=headers) as r:
                if r.status_code == 416:  # already complete
                    break
                r.raise_for_status()
                if have and r.status_code == 200:  # server ignored Range
                    have = 0
                    part.unlink(missing_ok=True)
                mode = "ab" if have else "wb"
                total = None
                cr = r.headers.get("content-range")
                if cr and "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                    total = int(cr.rsplit("/", 1)[1])
                elif r.headers.get("content-length"):
                    total = have + int(r.headers["content-length"])
                done = have
                with open(part, mode) as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            cb(min(99.0, done * 100.0 / total))
            break
        if spec.sha256 and _sha256(part).lower() != spec.sha256.lower():
            part.unlink(missing_ok=True)
            raise ValueError("Контрольная сумма модели не совпала")
        part.replace(final)
        cb(100.0)
        return final
    finally:
        if own:
            client.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LlmServer:
    def __init__(self, model_path: Path, n_gpu_layers: int = 0, port: Optional[int] = None,
                 backend: Optional[str] = None):
        self.backend = backend
        self.model_path = Path(model_path)
        self.n_gpu_layers = n_gpu_layers
        self.port = port or _free_port()
        self.proc: Optional[subprocess.Popen] = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, wait: float = 120) -> bool:
        exe = llama_server_path(self.backend)
        if exe is None or not self.model_path.exists():
            return False
        self.proc = subprocess.Popen(
            [str(exe), "-m", str(self.model_path), "-ngl", str(self.n_gpu_layers),
             "--host", "127.0.0.1", "--port", str(self.port), "-c", "4096"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + wait
        while time.time() < end:
            if self.proc.poll() is not None:
                return False
            try:
                if httpx.get(self.base_url + "/health", timeout=2).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.stop()
        return False

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


def compact_report(report: dict, top: int = 6) -> dict:
    """Truncate report to the top slices / items to fit a small context."""
    slices = sorted(report.get("slices", []), key=lambda s: abs(s.get("score") or 0), reverse=True)[:top]
    out = {
        "player": report.get("player"),
        "totals": report.get("totals"),
        "mechanics": report.get("mechanics"),
        "slices": [{k: s.get(k) for k in ("key", "n", "winrate_shrunk", "baseline", "gap", "score")}
                   for s in slices],
    }
    for k in ("develop", "keep", "ignore"):
        out[k] = [{"title": i.get("title"), "why": i.get("why"), "drill": i.get("drill")}
                  for i in (report.get(k) or [])[:3]]
    return out


SYSTEM_PROMPT = (
    "Ты тренер по CS2. Объясни игроку по-русски, кратко и по делу, его сильные и слабые стороны "
    "и что тренировать в первую очередь. Используй ТОЛЬКО цифры из переданного JSON, "
    "ничего не выдумывай и не добавляй чисел, которых там нет. Формат: markdown, 3 раздела: "
    "«Сильные стороны», «Что качать», «Что не трогать»."
)


def _fallback(report: dict) -> str:
    try:
        from .report import render_template  # type: ignore
        return render_template(report)
    except Exception:
        t = report.get("totals") or {}
        lines = ["# Отчёт", f"Дуэлей: {t.get('duels', 0)}, побед: {t.get('wins', 0)}"]
        for k, title in (("develop", "Что качать"), ("keep", "Сильные стороны"), ("ignore", "Не трогать")):
            items = report.get(k) or []
            if items:
                lines.append(f"\n## {title}")
                lines += [f"- {i.get('title', '')}: {i.get('why', '')}" for i in items]
        return "\n".join(lines)


def explain(report: dict, server: Optional[LlmServer] = None, timeout: float = 120,
            enabled: bool = True) -> str:
    if not enabled or server is None:
        return _fallback(report)
    payload = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(compact_report(report), ensure_ascii=False)},
        ],
        "temperature": 0.2, "max_tokens": 700,
    }
    try:
        r = httpx.post(server.base_url + "/v1/chat/completions", json=payload, timeout=timeout)
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"].strip()
        return text or _fallback(report)
    except Exception:
        return _fallback(report)
