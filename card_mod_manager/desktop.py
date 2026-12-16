"""桌面窗壳入口：pywebview 独立暗色窗口（支持零拷贝原生拖拽）+ Edge --app 降级 + --selftest。"""
from __future__ import annotations

import argparse
import logging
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
if not getattr(sys, "frozen", False) and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from card_mod_manager import __version__, diagnostics  # noqa: E402
from card_mod_manager.config import (  # noqa: E402
    IS_FROZEN,
    RUNTIME_DIR,
    ensure_writable_data_dir,
    load_config,
)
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
    import json as _json

    cfg = load_config()
    db = IndexDB()
    app = create_app(db=db, run_startup_cleanup=False)

    def _run_checks(get_fn):
        r1_code, r1_body = get_fn("/api/bootstrap")
        r2_code, r2_body = get_fn("/api/missing/scan")
        r3_code, _r3_body = get_fn("/")
        r4_code, r4_body = get_fn("/api/plugins")
        r5_code, r5_body = get_fn("/api/backups")
        r6_code, r6_body = get_fn("/api/settings/validate")
        r7_code, r7_body = get_fn("/api/debug/status")

        def _j(raw: bytes) -> dict:
            try:
                return _json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        return {
            "bootstrap_200": r1_code == 200 and "config" in _j(r1_body),
            "missing_scan_200": r2_code == 200 and "rows" in _j(r2_body),
            "web_index_200": r3_code == 200,
            "plugins_200": r4_code == 200 and "plugins" in _j(r4_body),
            "backups_200": r5_code == 200 and "items" in _j(r5_body),
            "settings_validate_200": r6_code == 200 and "path_status" in _j(r6_body),
            "debug_status_200": r7_code == 200 and "effective_level" in _j(r7_body),
            "backup_root_configured": bool(cfg["paths"]["backup_root"]),
        }

    use_live_http = IS_FROZEN
    if not use_live_http:
        try:
            from fastapi.testclient import TestClient

            client = TestClient(app)

            def _tc_get(path: str) -> tuple[int, bytes]:
                resp = client.get(path)
                return resp.status_code, resp.content

            checks = _run_checks(_tc_get)
        except Exception:
            use_live_http = True

    if use_live_http:
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        u_cfg = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            log_config=None,
            access_log=False,
        )
        srv = uvicorn.Server(u_cfg)
        th = threading.Thread(target=srv.run, name="selftest-uvicorn", daemon=True)
        th.start()
        try:
            if not _wait_ready(url, timeout=15.0):
                print("[FAIL] server_ready")
                return 1

            def _http_get(path: str) -> tuple[int, bytes]:
                with urllib.request.urlopen(f"{url}{path}", timeout=5.0) as resp:
                    return int(resp.status), resp.read()

            checks = _run_checks(_http_get)
        finally:
            srv.should_exit = True
            th.join(timeout=5.0)

    for k, v in checks.items():
        print(f"[{'PASS' if v else 'FAIL'}] {k}")
    return 0 if all(checks.values()) else 1


def _open_edge_app(url: str) -> subprocess.Popen | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    edge_profile = RUNTIME_DIR / "webview2_edge"
    edge_profile.mkdir(parents=True, exist_ok=True)
    for exe in candidates:
        if os.path.isfile(exe):
            return subprocess.Popen([
                exe,
                f"--app={url}",
                f"--user-data-dir={edge_profile}",
                "--window-size=1280,820",
            ])
    webbrowser.open(url)
    return None


def _ensure_stdio_streams() -> None:
    """PyInstaller --noconsole 在桌面双击启动时 sys.stdout/sys.stderr 为 None，提前兜底到 devnull 防止第三方库调 isatty() 崩溃。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    _ensure_stdio_streams()
    ap = argparse.ArgumentParser(description=f"KKS Studio Desk v{__version__}")
    ap.add_argument("--selftest", action="store_true", help="无头自检后端与前端资源")
    ap.add_argument("--browser", action="store_true", help="强制使用 Edge --app / 浏览器打开")
    ap.add_argument("--port", type=int, default=0, help="指定端口（默认随机空闲端口）")
    args = ap.parse_args()

    if IS_FROZEN:
        ensure_writable_data_dir()

    if args.selftest:
        return _selftest()

    # 锁定 WebView2 缓存目录在程序 runtime/webview2 内，绝不向 %LOCALAPPDATA% 写入额外数据
    wv2_dir = RUNTIME_DIR / "webview2"
    wv2_dir.mkdir(parents=True, exist_ok=True)
    if IS_FROZEN:
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(wv2_dir)
    else:
        os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", str(wv2_dir))

    cfg = load_config()
    diagnostics.configure_logging(cfg)
    diagnostics.install_exception_hooks()

    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}"
    win_holder: dict[str, object] = {"window": None}
    diagnostics.log_event(
        "desktop",
        logging.INFO,
        f"启动桌面服务：{url}",
        extra={"port": port, "browser_flag": bool(args.browser), "frozen": IS_FROZEN},
    )

    app = create_app(window_provider=lambda: win_holder["window"])
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)

    srv_thread = threading.Thread(target=server.run, name="uvicorn-server", daemon=True)
    srv_thread.start()
    if not _wait_ready(url):
        diagnostics.log_event("desktop", logging.ERROR, f"本地后端服务启动超时：{url}")
        print("[错误] 本地后端服务启动超时", file=sys.stderr)
        return 1

    if not args.browser:
        try:
            import webview
            from webview.dom import DOMEventHandler

            theme = (cfg.get("ui") or {}).get("theme", "light")
            bg_color = "#151310" if theme == "dark" else "#F5F0E6"

            win = webview.create_window(
                "KKS Studio Desk",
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
                    diagnostics.log_event("desktop", logging.DEBUG, f"原生拖拽传入 {len(paths)} 项")
                    win.evaluate_js(f"window.__handleNativeDrop && window.__handleNativeDrop({json.dumps(paths, ensure_ascii=False)})")

            def on_loaded():
                try:
                    win.evaluate_js("window.__isPyWebView = true;")
                    win.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
                    diagnostics.log_event("desktop", logging.INFO, "pywebview WebView2 窗口加载完成")
                except Exception as exc:
                    diagnostics.log_event("desktop", logging.WARNING, f"pywebview on_loaded 钩子异常：{exc}")

            win.events.loaded += on_loaded
            webview.start(debug=bool((cfg.get("debug") or {}).get("enabled", False)))
            diagnostics.log_event("desktop", logging.INFO, "pywebview 窗口已关闭，退出后端服务")
            server.should_exit = True
            return 0
        except Exception as e:
            diagnostics.log_event("desktop", logging.WARNING, f"WebView2 启动回退至 Edge/浏览器：{e}", exc_info=True)
            print(f"[提示] WebView2 启动回退为独立浏览器窗口：{e}")

    diagnostics.log_event("desktop", logging.INFO, f"使用独立浏览器模式打开：{url}")
    proc = _open_edge_app(url)
    try:
        if proc is not None:
            proc.wait()
            server.should_exit = True
        else:
            while srv_thread.is_alive():
                time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
