"""桌面窗壳入口：pywebview 独立暗色窗口（支持零拷贝原生拖拽）+ Edge --app 降级 + --selftest。"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from card_mod_manager.config import load_config  # noqa: E402
from card_mod_manager.index_db import IndexDB  # noqa: E402
from card_mod_manager.server import create_app  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/bootstrap", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.1)
    return False


def _selftest() -> int:
    from fastapi.testclient import TestClient

    cfg = load_config()
    db = IndexDB()
    app = create_app(db=db)
    client = TestClient(app)

    r1 = client.get("/api/bootstrap")
    r2 = client.get("/api/missing/scan")
    r3 = client.get("/")

    checks = {
        "bootstrap_200": r1.status_code == 200 and "config" in r1.json(),
        "missing_scan_200": r2.status_code == 200 and "rows" in r2.json(),
        "web_index_200": r3.status_code == 200,
        "backup_root_configured": bool(cfg["paths"]["backup_root"]),
    }
    for k, v in checks.items():
        print(f"[{'PASS' if v else 'FAIL'}] {k}")
    return 0 if all(checks.values()) else 1


def _open_edge_app(url: str) -> bool:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for exe in candidates:
        if os.path.isfile(exe):
            subprocess.Popen([exe, f"--app={url}", "--window-size=1280,820"])
            return True
    webbrowser.open(url)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="KKS CardModManager v2")
    ap.add_argument("--selftest", action="store_true", help="无头自检后端与前端资源")
    ap.add_argument("--browser", action="store_true", help="强制使用 Edge --app / 浏览器打开")
    ap.add_argument("--port", type=int, default=0, help="指定端口（默认随机空闲端口）")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()

    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}"
    win_holder: dict[str, object] = {"window": None}

    app = create_app(window_provider=lambda: win_holder["window"])
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    if not _wait_ready(url):
        print("[错误] 本地后端服务启动超时", file=sys.stderr)
        return 1

    if not args.browser:
        try:
            import webview
            from webview.dom import DOMEventHandler

            cfg = load_config()
            theme = (cfg.get("ui") or {}).get("theme", "light")
            bg_color = "#151310" if theme == "dark" else "#F5F0E6"

            win = webview.create_window(
                "KKS CardModManager",
                url,
                width=1280,
                height=820,
                min_size=(1024, 680),
                background_color=bg_color,
            )
            win_holder["window"] = win

            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                if paths:
                    import json
                    win.evaluate_js(f"window.__handleNativeDrop && window.__handleNativeDrop({json.dumps(paths, ensure_ascii=False)})")

            def on_loaded():
                try:
                    win.evaluate_js("window.__isPyWebView = true;")
                    win.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
                except Exception:
                    pass

            win.events.loaded += on_loaded
            webview.start()
            server.should_exit = True
            return 0
        except Exception as e:
            print(f"[提示] WebView2 启动回退为独立浏览器窗口：{e}")

    _open_edge_app(url)
    try:
        while srv_thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
