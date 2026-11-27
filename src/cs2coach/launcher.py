"""Entry point: start the local server on a free port and open the UI."""
from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser

import httpx
import uvicorn


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int) -> uvicorn.Server:
    from .server import create_app
    cfg = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    threading.Thread(target=server.run, daemon=True, name="cs2coach-server").start()
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/api/settings", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    return server


def start_watcher(server_port: int):
    """Watch configured folders; new demos are submitted as file jobs. Soft-fails."""
    try:
        from .ingest.watcher import FolderWatcher  # type: ignore
        from .server import _load_cfg
        dirs = [d for d in _load_cfg().get("watch_dirs", []) if d]
        if not dirs:
            return None

        def on_new(path):
            try:
                from .ingest import pipeline  # type: ignore
                pipeline.submit(pipeline.Job(kind="watch", path=str(path)))
            except Exception:
                pass
        w = FolderWatcher(dirs, on_new)
        w.start()
        return w
    except Exception:
        return None


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true", help="server + folder watching, no window")
    args = ap.parse_args(argv)
    port = free_port()
    server = start_server(port)
    watcher = start_watcher(port) if args.watch else None
    if args.watch:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        if watcher:
            watcher.stop()
        server.should_exit = True
        return
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview  # type: ignore
        webview.create_window("CS2 Coach", url, width=1360, height=860)
        webview.start()
    except ImportError:
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    server.should_exit = True


if __name__ == "__main__":
    main()
