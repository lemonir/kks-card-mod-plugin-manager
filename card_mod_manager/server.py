"""FastAPI 本地服务：REST API + SSE 实时任务进度 + 缩略图流。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import backups, converter, coord_renamer, diagnostics, importer, kk_compat, missing_mods, organizer, plugins
from .config import (
    APP_DIR,
    CONFIG_PATH,
    DEFAULT_CONFIG,
    MANUAL_LINKS_PATH,
    RUNTIME_DIR,
    WEB_DIR,
    derive_paths_from_game_root,
    detect_os_language,
    load_config,
    save_config,
    temp_root,
    validate_paths,
)
from .index_db import IndexDB
from .parsers import read_thumbnail_bytes, read_thumbnail_resized
from .safety import ToolError, is_subpath


class JobManager:
    """后台任务管理器：支持同步进度回调并通过 SSE 推流到前端。"""

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def start(self, title: str, fn: Callable[[Callable[[int, int, str], None]], Any]) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[job_id] = {
                "id": job_id,
                "title": title,
                "status": "running",
                "current": 0,
                "total": 1,
                "message": "正在准备…",
                "result": None,
                "error": None,
                "seq": 1,
            }

        def progress(cur: int, tot: int, msg: str) -> None:
            with self._lock:
                j = self._jobs.get(job_id)
                if j:
                    j["current"] = cur
                    j["total"] = max(tot, 1)
                    j["message"] = msg
                    j["seq"] += 1

        def runner() -> None:
            t0 = time.monotonic()
            with diagnostics.bind_job_id(job_id):
                diagnostics.log_event("jobs", logging.INFO, f"后台任务启动：{title}", extra={"title": title})
                try:
                    res = fn(progress)
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    with self._lock:
                        j = self._jobs[job_id]
                        j["status"] = "done"
                        j["current"] = j["total"]
                        j["message"] = "完成"
                        j["result"] = res
                        j["seq"] += 1
                    diagnostics.log_event(
                        "jobs",
                        logging.INFO,
                        f"后台任务完成：{title}",
                        extra={"title": title, "elapsed_ms": elapsed_ms},
                    )
                except ToolError as e:
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    with self._lock:
                        j = self._jobs[job_id]
                        j["status"] = "error"
                        j["error"] = {"code": e.code, "message": e.message}
                        j["message"] = e.message
                        j["seq"] += 1
                    diagnostics.log_event(
                        "jobs",
                        logging.WARNING,
                        f"后台任务业务中止：{title} ({e.code}: {e.message})",
                        extra={"title": title, "code": e.code, "elapsed_ms": elapsed_ms},
                    )
                except Exception as e:
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    with self._lock:
                        j = self._jobs[job_id]
                        j["status"] = "error"
                        j["error"] = {"code": "internal_error", "message": str(e)}
                        j["message"] = str(e)
                        j["seq"] += 1
                    diagnostics.log_event(
                        "jobs",
                        logging.ERROR,
                        f"后台任务未捕获异常：{title} ({e})",
                        extra={"title": title, "elapsed_ms": elapsed_ms},
                        exc_info=True,
                    )
                finally:
                    self._prune_old()

        threading.Thread(target=runner, name=f"job-{job_id}", daemon=True).start()
        return job_id

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return None
            return {
                "id": j["id"],
                "title": j["title"],
                "status": j["status"],
                "current": j["current"],
                "total": j["total"],
                "message": j["message"],
                "error": j["error"],
                "seq": j["seq"],
            }

    def get_result(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return None
            return {
                "id": j["id"],
                "status": j["status"],
                "result": j["result"],
                "error": j["error"],
            }

    def _prune_old(self, keep: int = 30) -> None:
        with self._lock:
            done_ids = [jid for jid, j in self._jobs.items() if j["status"] in ("done", "error")]
            for jid in done_ids[:-keep]:
                self._jobs.pop(jid, None)


def _pick_dialog_windows_powershell(kind: str, initial_dir: str = "") -> list[str]:
    """在未打包 tkinter 的便携版或纯浏览器模式下，通过 Windows STA PowerShell WinForms 唤起文件/目录选择框。"""
    init = initial_dir if initial_dir and Path(initial_dir).is_dir() else str(Path.home())
    if kind == "folder":
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "[System.Windows.Forms.Application]::EnableVisualStyles(); "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "if ($env:KKS_PICK_INIT_DIR -and (Test-Path -LiteralPath $env:KKS_PICK_INIT_DIR)) { $dlg.SelectedPath = $env:KKS_PICK_INIT_DIR }; "
            "$dlg.ShowNewFolderButton = $true; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK -and $dlg.SelectedPath) { "
            "[Console]::Out.WriteLine($dlg.SelectedPath) }"
        )
    else:
        if kind == "cards":
            flt = "Cards (*.png)|*.png|All files (*.*)|*.*"
        else:
            flt = "Archives, Cards, Mods & Plugins (*.zip;*.7z;*.rar;*.png;*.zipmod;*.zipmod_;*.xltd;*.dll)|*.zip;*.7z;*.rar;*.png;*.zipmod;*.zipmod_;*.xltd;*.dll|All files (*.*)|*.*"
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "[System.Windows.Forms.Application]::EnableVisualStyles(); "
            "$dlg = New-Object System.Windows.Forms.OpenFileDialog; "
            "if ($env:KKS_PICK_INIT_DIR -and (Test-Path -LiteralPath $env:KKS_PICK_INIT_DIR)) { $dlg.InitialDirectory = $env:KKS_PICK_INIT_DIR }; "
            "$dlg.Multiselect = $true; "
            f"$dlg.Filter = '{flt}'; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
            "$dlg.FileNames | ForEach-Object { [Console]::Out.WriteLine($_) } }"
        )

    env = os.environ.copy()
    env["KKS_PICK_INIT_DIR"] = init
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=creation_flags,
            timeout=300,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]


def _pick_dialog_fallback(kind: str, initial_dir: str = "") -> list[str]:
    """使用 tkinter 文件/文件夹选择框（线程独立初始化）；未打包 tkinter 时回退 Windows WinForms。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError:
        if sys.platform == "win32":
            return _pick_dialog_windows_powershell(kind, initial_dir)
        return []

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        root.lift()
        root.focus_force()
    except Exception:
        pass
    init = initial_dir if initial_dir and Path(initial_dir).is_dir() else str(Path.home())
    try:
        if kind == "folder":
            p = filedialog.askdirectory(initialdir=init, parent=root)
            return [p] if p else []
        elif kind == "archives":
            ps = filedialog.askopenfilenames(
                initialdir=init,
                parent=root,
                filetypes=[("压缩包 / 卡片 / Mod / 插件", "*.zip *.7z *.rar *.png *.zipmod *.zipmod_ *.xltd *.dll"), ("全部文件", "*.*")],
            )
            return list(ps)
        elif kind == "cards":
            ps = filedialog.askopenfilenames(
                initialdir=init,
                parent=root,
                filetypes=[("卡片文件", "*.png"), ("全部文件", "*.*")],
            )
            return list(ps)
        else:
            ps = filedialog.askopenfilenames(
                initialdir=init,
                parent=root,
                filetypes=[("压缩包 / 卡片 / Mod / 插件", "*.zip *.7z *.rar *.png *.zipmod *.zipmod_ *.xltd *.dll"), ("全部文件", "*.*")],
            )
            return list(ps)
    finally:
        root.destroy()


def _pick_dialog_pywebview(win: Any, kind: str, initial_dir: str = "") -> list[str]:
    """在 WinForms STA UI 线程上安全唤起 pywebview 原生文件/目录选择框。"""
    import webview

    file_dialog_enum = getattr(webview, "FileDialog", None)
    folder_dlg = file_dialog_enum.FOLDER if file_dialog_enum else getattr(webview, "FOLDER_DIALOG", 20)
    open_dlg = file_dialog_enum.OPEN if file_dialog_enum else getattr(webview, "OPEN_DIALOG", 10)

    init_dir = initial_dir if initial_dir and Path(initial_dir).is_dir() else ""
    if kind == "folder":
        file_types: tuple[str, ...] = ()
    elif kind == "cards":
        file_types = ("卡片文件 (*.png)", "全部文件 (*.*)")
    else:
        file_types = ("压缩包与卡片/Mod/插件 (*.zip;*.7z;*.rar;*.png;*.zipmod;*.zipmod_;*.xltd;*.dll)", "全部文件 (*.*)")

    def _invoke_dialog() -> list[str]:
        if kind == "folder":
            res = win.create_file_dialog(folder_dlg, directory=init_dir)
        else:
            res = win.create_file_dialog(
                open_dlg,
                directory=init_dir,
                allow_multiple=True,
                file_types=file_types,
            )
        return list(res) if res else []

    native = getattr(win, "native", None)
    if native is not None and getattr(native, "InvokeRequired", False):
        import clr  # noqa: F401
        from System import Action

        done = threading.Event()
        box: dict[str, Any] = {"paths": [], "err": None}

        def _ui_runner() -> None:
            try:
                try:
                    native.Activate()
                except Exception:
                    pass
                box["paths"] = _invoke_dialog()
            except Exception as exc:
                box["err"] = exc
            finally:
                done.set()

        native.BeginInvoke(Action(_ui_runner))
        done.wait()
        if box["err"] is not None:
            raise box["err"]
        return box["paths"]

    return _invoke_dialog()


# -------------------- 请求模型 --------------------

class PathsReq(BaseModel):
    paths: list[str]


class ImportApplyReq(BaseModel):
    session_id: str
    decisions: list[dict[str, Any]] = []


class PickReq(BaseModel):
    kind: str = "files"
    initial_dir: str = ""


class OrganizeReq(BaseModel):
    kind: str
    src_dir: str
    target_dir: str
    mode: str = "move"
    recursive: bool = False
    scan_scope: str | None = None
    move_unclassified: bool = False
    selected_sources: list[str] | None = None


class DedupPreviewReq(BaseModel):
    scope: str
    strategy: str = "content_hash"


class DedupApplyReq(BaseModel):
    scope: str
    quarantine_paths: list[str]


class CoordRenamePreviewReq(BaseModel):
    include_author: bool = False
    only_generic: bool = True
    folder: str = ""


class CoordRenameApplyReq(BaseModel):
    items: list[dict[str, str]]


class CoordRenameUndoReq(BaseModel):
    session_name: str


class CardRenameReq(BaseModel):
    path: str
    new_name: str


class ManualLinkAddReq(BaseModel):
    guid: str
    label: str
    url: str


class ManualLinkDelReq(BaseModel):
    guid: str
    url: str


class DownloadReq(BaseModel):
    guids: list[str]


class ConvertReq(BaseModel):
    paths: list[str]
    target: str = "KKS"
    output_dir: str | None = None


class KkCompatPreviewReq(BaseModel):
    include_disabled: bool = False
    refresh: bool = True


class KkCompatApplyReq(BaseModel):
    paths: list[str]


class ShellOpenReq(BaseModel):
    action: str
    target: str


class SyncReq(BaseModel):
    include_scenes: bool = False


class SetAuthorReq(BaseModel):
    paths: list[str]
    author: str
    move_to_folder: bool = True
    target_dir: str = ""
    write_to_card: bool = False


class GithubInspectReq(BaseModel):
    url: str


class GithubPreviewReq(BaseModel):
    repo_url: str
    asset_url: str
    asset_name: str = ""


class PluginLinkSetReq(BaseModel):
    key: str
    repo_url: str
    scope: str = "rel_path"


class PluginLinkDelReq(BaseModel):
    key: str
    scope: str = "rel_path"


class PluginCheckUpdatesReq(BaseModel):
    repo_slugs: list[str] | None = None


class PluginUpdateReq(BaseModel):
    repo_slug: str
    asset_name: str | None = None
    asset_url: str | None = None
    allow_downgrade: bool | None = None
    install_new_files: bool = False


class PluginToggleReq(BaseModel):
    rel_path: str
    enabled: bool


class PluginAckReleaseReq(BaseModel):
    repo_slug: str
    tag: str = ""


class BackupPinReq(BaseModel):
    pinned: bool


class BackupCleanupReq(BaseModel):
    include_external: bool = False
    dry_run: bool = False


class DerivePathsReq(BaseModel):
    game_root: str


class ValidatePathsReq(BaseModel):
    paths: dict[str, Any] | None = None


class SettingsResetReq(BaseModel):
    section: str = "all"
    include_paths: bool = False


class ClientLogReq(BaseModel):
    events: list[dict[str, Any]] = []


def create_app(
    cfg_path: Path | None = None,
    db: IndexDB | None = None,
    manual_links_path: Path | None = None,
    window_provider: Callable[[], Any] | None = None,
    run_startup_cleanup: bool = True,
    plugin_links_path: Path | None = None,
    plugin_cache_path: Path | None = None,
    logs_dir: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="KKS Studio Desk")
    cpath = Path(cfg_path) if cfg_path else CONFIG_PATH
    mpath = Path(manual_links_path) if manual_links_path else MANUAL_LINKS_PATH
    pl_path = Path(plugin_links_path) if plugin_links_path else None
    pc_path = Path(plugin_cache_path) if plugin_cache_path else None
    ldir = Path(logs_dir) if logs_dir else None
    index_db = db or IndexDB()
    jobs = JobManager()
    preview_allowed_dirs: list[Path] = []
    dialog_lock = threading.Lock()
    cfg_cache_lock = threading.Lock()
    cfg_cache: dict[str, Any] = {"mtime_ns": -1, "cfg": None, "allowed_roots": None, "preview_ver": -1}
    preview_ver = [0]
    thumb_cache_dir = RUNTIME_DIR / "cache" / "thumbs"
    startup_lock = threading.Lock()
    startup_state: dict[str, Any] = {"done": False, "result": None}

    def _get_cfg() -> dict[str, Any]:
        with cfg_cache_lock:
            try:
                mtime_ns = cpath.stat().st_mtime_ns if cpath.is_file() else -2
            except OSError:
                mtime_ns = -1
            if cfg_cache["cfg"] is not None and cfg_cache["mtime_ns"] == mtime_ns:
                return cfg_cache["cfg"]
            loaded = load_config(cpath)
            try:
                cfg_cache["mtime_ns"] = cpath.stat().st_mtime_ns if cpath.is_file() else -2
            except OSError:
                cfg_cache["mtime_ns"] = -1
            cfg_cache["cfg"] = loaded
            cfg_cache["allowed_roots"] = None
            return loaded

    def _get_thumb_allowed_roots() -> list[Path]:
        cfg = _get_cfg()
        with cfg_cache_lock:
            if cfg_cache["allowed_roots"] is not None and cfg_cache["preview_ver"] == preview_ver[0]:
                return cfg_cache["allowed_roots"]
            pc = cfg["paths"]
            raw_roots = [
                pc.get("chara_female_dir"),
                pc.get("chara_male_dir"),
                pc.get("coordinate_dir"),
                pc.get("scene_dir"),
                pc.get("game_root"),
            ]
            resolved: list[Path] = []
            for r in raw_roots:
                s = str(r or "").strip()
                if s:
                    try:
                        resolved.append(Path(s).resolve())
                    except OSError:
                        pass
            for pr in preview_allowed_dirs:
                try:
                    resolved.append(pr.resolve())
                except OSError:
                    pass
            cfg_cache["allowed_roots"] = resolved
            cfg_cache["preview_ver"] = preview_ver[0]
            return resolved

    diagnostics.configure_logging(_get_cfg(), logs_dir=ldir)

    @app.middleware("http")
    async def request_audit_middleware(request: Request, call_next):
        req_id = (request.headers.get("X-Request-ID") or "").strip()[:24] or uuid.uuid4().hex[:8]
        path = request.url.path
        method = request.method
        t0 = time.monotonic()
        with diagnostics.bind_request_id(req_id):
            try:
                response = await call_next(request)
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                diagnostics.log_event(
                    "server",
                    logging.ERROR,
                    f"HTTP {method} {path} 未捕获异常 ({elapsed_ms}ms)",
                    extra={"method": method, "path": path, "query": str(request.url.query)[:200], "elapsed_ms": elapsed_ms},
                    exc_info=exc,
                )
                return JSONResponse(
                    status_code=500,
                    content={"code": "internal_error", "message": f"服务器内部错误：{exc}", "request_id": req_id},
                    headers={"X-Request-ID": req_id},
                )
            response.headers["X-Request-ID"] = req_id
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            cfg_now = _get_cfg()
            d_cfg = cfg_now.get("debug") or {}
            status_code = response.status_code
            is_noisy_static = (
                path.startswith("/web/")
                or path == "/api/thumb"
                or path == "/api/debug/client-log"
                or path.endswith("/events")
            )
            if status_code >= 500:
                diagnostics.log_event(
                    "server",
                    logging.ERROR,
                    f"HTTP {method} {path} -> {status_code} ({elapsed_ms}ms)",
                    extra={"method": method, "path": path, "status": status_code, "elapsed_ms": elapsed_ms},
                )
            elif status_code >= 400:
                diagnostics.log_event(
                    "server",
                    logging.WARNING,
                    f"HTTP {method} {path} -> {status_code} ({elapsed_ms}ms)",
                    extra={"method": method, "path": path, "status": status_code, "elapsed_ms": elapsed_ms},
                )
            elif d_cfg.get("log_http_requests", True):
                if not is_noisy_static:
                    lvl = logging.DEBUG if path in ("/api/debug/logs", "/api/debug/status") else logging.INFO
                    if d_cfg.get("enabled") or lvl >= logging.INFO:
                        diagnostics.log_event(
                            "server",
                            lvl,
                            f"HTTP {method} {path} -> {status_code} ({elapsed_ms}ms)",
                            extra={"method": method, "path": path, "status": status_code, "elapsed_ms": elapsed_ms},
                        )
            return response

    @app.exception_handler(ToolError)
    async def tool_error_handler(req: Request, exc: ToolError):
        req_id = diagnostics.REQUEST_ID_VAR.get("")
        diagnostics.log_event(
            "server",
            logging.WARNING,
            f"业务错误 [{exc.code}] {req.method} {req.url.path}: {exc.message}",
            extra={"code": exc.code, "path": req.url.path, "method": req.method},
        )
        return JSONResponse(
            status_code=400,
            content={"code": exc.code, "message": exc.message, "request_id": req_id},
            headers={"X-Request-ID": req_id} if req_id else None,
        )

    if WEB_DIR.is_dir():
        app.mount("/web", StaticFiles(directory=str(WEB_DIR)), name="web")

    @app.get("/")
    def index_page():
        idx = WEB_DIR / "index.html"
        if not idx.is_file():
            return JSONResponse({"status": "no_web_assets"})
        return FileResponse(idx)

    @app.get("/api/bootstrap")
    def bootstrap():
        cfg = _get_cfg()
        cleanup_res = None
        if run_startup_cleanup:
            with startup_lock:
                if not startup_state["done"]:
                    startup_state["done"] = True
                    b_cfg = cfg.get("backups") or {}
                    if (
                        b_cfg.get("auto_cleanup_enabled", True)
                        and b_cfg.get("auto_cleanup_on_startup", True)
                        and int(b_cfg.get("retention_days", 30)) > 0
                    ):
                        try:
                            cleanup_res = backups.cleanup_expired_backups(cfg, include_external=False, dry_run=False)
                        except Exception as exc:
                            cleanup_res = {"error": str(exc), "deleted": [], "freed_bytes": 0}
                    startup_state["result"] = cleanup_res
        stats = index_db.get_stats()
        backup_summary = backups.list_backups(cfg)["summary"]
        return {
            "config": cfg,
            "stats": stats,
            "version": diagnostics.APP_VERSION,
            "system_language": detect_os_language(),
            "startup_cleanup": cleanup_res,
            "backup_summary": backup_summary,
            "path_status": validate_paths(cfg),
            "debug_status": diagnostics.get_diagnostics_status(ldir),
        }

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str):
        j = jobs.get(job_id)
        if not j:
            raise HTTPException(status_code=404, detail="job_not_found")
        return j

    @app.get("/api/jobs/{job_id}/result")
    def job_result(job_id: str):
        j = jobs.get_result(job_id)
        if not j:
            raise HTTPException(status_code=404, detail="job_not_found")
        return j

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str):
        async def gen():
            last_seq = -1
            last_ping = time.monotonic()
            while True:
                j = jobs.get(job_id)
                if not j:
                    yield f"data: {json.dumps({'status': 'error', 'message': '任务不存在'})}\n\n"
                    break
                if j["seq"] != last_seq:
                    last_seq = j["seq"]
                    last_ping = time.monotonic()
                    yield f"data: {json.dumps(j, ensure_ascii=False)}\n\n"
                elif time.monotonic() - last_ping >= 2.0:
                    last_ping = time.monotonic()
                    yield ": ping\n\n"
                if j["status"] in ("done", "error"):
                    break
                await asyncio.sleep(0.12)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/api/index/sync")
    def sync_index(req: SyncReq):
        def task(progress):
            cfg = _get_cfg()
            m_res = index_db.sync_mods(cfg, progress_cb=progress)
            c_res = index_db.sync_cards(cfg, include_scenes=req.include_scenes, progress_cb=progress)
            return {"mods": m_res, "cards": c_res, "stats": index_db.get_stats()}

        jid = jobs.start("增量刷新索引", task)
        return {"job_id": jid}

    @app.post("/api/dialog/pick")
    async def dialog_pick(req: PickReq):
        if not dialog_lock.acquire(blocking=False):
            return {"paths": [], "busy": True}

        def _run_dialog() -> list[str]:
            try:
                win = window_provider() if window_provider else None
                if win is not None:
                    try:
                        return _pick_dialog_pywebview(win, req.kind, req.initial_dir)
                    except Exception:
                        pass
                return _pick_dialog_fallback(req.kind, req.initial_dir)
            finally:
                dialog_lock.release()

        paths = await asyncio.to_thread(_run_dialog)
        return {"paths": paths}

    # -------------------- 模块 1：一键导入 --------------------

    @app.post("/api/import/preview")
    def import_preview_async(req: PathsReq):
        def task(progress):
            cfg = _get_cfg()
            return importer.preview_import(req.paths, cfg, index_db, progress_cb=progress)

        jid = jobs.start("解析导入预览", task)
        return {"job_id": jid}

    @app.post("/api/import/preview-sync")
    def import_preview_sync(req: PathsReq):
        cfg = _get_cfg()
        return importer.preview_import(req.paths, cfg, index_db)

    @app.post("/api/import/upload")
    async def import_upload(files: list[UploadFile] = File(...)):
        """浏览器模式兜底：接收拖拽上传的临时文件后走同一预览逻辑。"""
        tmp_dir = Path(tempfile.mkdtemp(prefix="kks_upload_", dir=str(temp_root())))
        saved: list[str] = []
        for uf in files:
            safe_name = Path(uf.filename or "upload.bin").name
            dst = tmp_dir / safe_name
            with dst.open("wb") as out:
                shutil.copyfileobj(uf.file, out, 1 << 20)
            saved.append(str(dst))

        def task(progress):
            try:
                cfg = load_config(cpath)
                return importer.preview_import(saved, cfg, index_db, progress_cb=progress)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        jid = jobs.start("上传文件预览", task)
        return {"job_id": jid}

    @app.get("/api/import/thumb/{session_id}/{item_id}")
    def import_thumb(session_id: str, item_id: str):
        data = importer.get_session_thumb(session_id, item_id)
        if not data:
            raise HTTPException(status_code=404, detail="no_thumb")
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "max-age=300"})

    @app.post("/api/import/apply")
    def import_apply(req: ImportApplyReq):
        def task(progress):
            cfg = _get_cfg()
            res = importer.apply_import(req.session_id, req.decisions, cfg, index_db, progress_cb=progress)
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("执行导入", task)
        return {"job_id": jid}

    @app.delete("/api/import/session/{session_id}")
    def import_discard(session_id: str):
        return {"discarded": importer.discard_session(session_id)}

    @app.post("/api/import/github-inspect")
    def import_github_inspect(req: GithubInspectReq):
        cfg = _get_cfg()
        return plugins.fetch_github_release_for_import(req.url, cfg)

    @app.post("/api/import/github-preview")
    def import_github_preview(req: GithubPreviewReq):
        def task(progress):
            cfg = _get_cfg()
            dl_path = plugins.download_github_asset_to_temp(
                req.asset_url,
                req.asset_name or "plugin.zip",
                cfg,
                progress_cb=progress,
            )
            try:
                return importer.preview_import(
                    [str(dl_path)],
                    cfg,
                    index_db,
                    progress_cb=progress,
                    preset_repo_url=req.repo_url,
                )
            finally:
                shutil.rmtree(dl_path.parent, ignore_errors=True)

        jid = jobs.start("从 GitHub 导入插件预览", task)
        return {"job_id": jid}

    # -------------------- 模块 2：卡片画廊 --------------------

    @app.get("/api/gallery")
    def gallery_list(
        type: str = Query("chara_f"),
        author: str = Query(""),
        q: str = Query(""),
        missing_only: bool = Query(False),
        sort: str = Query("mtime_desc"),
        page: int = Query(1, ge=1),
        page_size: int = Query(60, ge=1, le=200),
    ):
        return index_db.query_gallery(
            card_type=type,
            author=author,
            q=q,
            missing_only=missing_only,
            sort=sort,
            page=page,
            page_size=page_size,
        )

    @app.get("/api/gallery/detail")
    def gallery_detail(path: str = Query(...)):
        detail = index_db.get_card_detail(path)
        if not detail:
            raise HTTPException(status_code=404, detail="card_not_found")
        return detail

    @app.post("/api/cards/set-author")
    def cards_set_author(req: SetAuthorReq):
        return index_db.set_cards_author(
            req.paths,
            req.author,
            _get_cfg(),
            move_to_folder=req.move_to_folder,
            target_dir=req.target_dir,
            write_to_card=req.write_to_card,
        )

    @app.get("/api/thumb")
    def card_thumb(request: Request, path: str = Query(...), w: int = Query(0, ge=0, le=1200)):
        p = Path(path)
        try:
            st = p.stat()
            if not p.is_file():
                raise HTTPException(status_code=404, detail="file_not_found")
        except OSError:
            raise HTTPException(status_code=404, detail="file_not_found")
        allowed = _get_thumb_allowed_roots()
        if not any(is_subpath(p, r) for r in allowed):
            raise HTTPException(status_code=403, detail="path_forbidden")

        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}-{w}"'
        headers = {"Cache-Control": "public, max-age=86400", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)

        if w > 0:
            res = read_thumbnail_resized(p, w, thumb_cache_dir)
            if not res:
                raise HTTPException(status_code=404, detail="no_thumbnail")
            data, media_type = res
            return Response(content=data, media_type=media_type, headers=headers)

        data = read_thumbnail_bytes(p)
        if not data:
            raise HTTPException(status_code=404, detail="no_thumbnail")
        return Response(content=data, media_type="image/png", headers=headers)

    # -------------------- 模块 3：整理与去重 --------------------

    @app.post("/api/organize/preview")
    def org_preview(req: OrganizeReq):
        src_p = Path(req.src_dir)
        if src_p.is_dir():
            rp = src_p.resolve()
            if rp not in preview_allowed_dirs:
                preview_allowed_dirs.append(rp)
                if len(preview_allowed_dirs) > 16:
                    preview_allowed_dirs.pop(0)
                preview_ver[0] += 1

        def task(progress):
            cfg = _get_cfg()
            return organizer.preview_organize(
                req.kind, req.src_dir, req.target_dir, req.mode, req.recursive, cfg, index_db,
                progress_cb=progress,
                scan_scope=req.scan_scope,
                move_unclassified=req.move_unclassified,
            )

        jid = jobs.start("生成整理计划", task)
        return {"job_id": jid}

    @app.post("/api/organize/apply")
    def org_apply(req: OrganizeReq):
        def task(progress):
            cfg = _get_cfg()
            res = organizer.apply_organize(
                req.kind, req.src_dir, req.target_dir, req.mode, req.recursive, cfg, index_db,
                progress_cb=progress,
                scan_scope=req.scan_scope,
                move_unclassified=req.move_unclassified,
                selected_sources=req.selected_sources,
            )
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("执行库内整理", task)
        return {"job_id": jid}

    @app.post("/api/dedup/preview")
    def dedup_preview(req: DedupPreviewReq):
        def task(progress):
            cfg = _get_cfg()
            return organizer.preview_dedup(req.scope, req.strategy, cfg, index_db, progress_cb=progress)

        jid = jobs.start("扫描重复与冲突", task)
        return {"job_id": jid}

    @app.post("/api/dedup/apply")
    def dedup_apply(req: DedupApplyReq):
        def task(progress):
            cfg = _get_cfg()
            res = organizer.apply_dedup(req.quarantine_paths, req.scope, cfg, index_db, progress_cb=progress)
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("隔离重复文件", task)
        return {"job_id": jid}

    @app.post("/api/coord-rename/preview")
    def coord_rename_preview(req: CoordRenamePreviewReq):
        cfg = _get_cfg()
        return coord_renamer.preview_coord_rename(
            cfg,
            index_db,
            include_author=req.include_author,
            only_generic=req.only_generic,
            folder=req.folder,
        )

    @app.post("/api/coord-rename/apply")
    def coord_rename_apply(req: CoordRenameApplyReq):
        def task(progress):
            cfg = _get_cfg()
            res = coord_renamer.apply_coord_rename(req.items, cfg, index_db, progress_cb=progress)
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("重命名服装卡", task)
        return {"job_id": jid}

    @app.post("/api/coord-rename/undo")
    def coord_rename_undo(req: CoordRenameUndoReq):
        cfg = _get_cfg()
        res = coord_renamer.undo_coord_rename(req.session_name, cfg, index_db)
        res["stats"] = index_db.get_stats()
        return res

    @app.post("/api/cards/rename")
    def card_rename(req: CardRenameReq):
        cfg = _get_cfg()
        return coord_renamer.rename_single_card(req.path, req.new_name, cfg, index_db)

    # -------------------- 模块 4：缺失 Mod --------------------

    @app.get("/api/missing/scan")
    async def missing_scan(
        types: str = Query("chara_f,chara_m,coordinate"),
        only_verified: bool = Query(False),
        q: str = Query(""),
        refresh: bool = Query(False),
    ):
        cfg = _get_cfg()
        tlist = [t.strip() for t in types.split(",") if t.strip()]
        if refresh:
            await asyncio.to_thread(index_db.sync_mods, cfg)
            await asyncio.to_thread(index_db.sync_cards, cfg, "scene" in tlist)
        res = await asyncio.to_thread(
            missing_mods.scan_missing,
            cfg, index_db, card_types=tlist, only_verified=only_verified, q=q, manual_links_path=mpath,
        )
        res["stats"] = index_db.get_stats()
        return res

    @app.post("/api/missing/manual-links")
    def missing_add_link(req: ManualLinkAddReq):
        data = missing_mods.add_manual_link(req.guid, req.label, req.url, path=mpath)
        return {"ok": True, "count": len(data)}

    @app.delete("/api/missing/manual-links")
    def missing_del_link(req: ManualLinkDelReq):
        data = missing_mods.remove_manual_link(req.guid, req.url, path=mpath)
        return {"ok": True, "count": len(data)}

    @app.post("/api/missing/online-lookup")
    def missing_online_lookup():
        def task(progress):
            cfg = _get_cfg()
            return missing_mods.refresh_online_sources(cfg, progress_cb=progress)

        jid = jobs.start("联网刷新 Mod 源站", task)
        return {"job_id": jid}

    @app.post("/api/missing/download")
    def missing_download(req: DownloadReq):
        def task(progress):
            cfg = _get_cfg()
            res = missing_mods.download_missing(req.guids, cfg, index_db, progress_cb=progress)
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("下载并校验缺失 Mod", task)
        return {"job_id": jid}

    # -------------------- 模块 5：KK <-> KKS 转换 & 纯 KK 兼容修复 --------------------

    @app.post("/api/kk-compat/preview")
    def kk_compat_preview(req: KkCompatPreviewReq):
        def task(progress):
            cfg = _get_cfg()
            res = kk_compat.preview_kk_compat(
                cfg, index_db, include_disabled=req.include_disabled, refresh=req.refresh, progress_cb=progress
            )
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("扫描纯 KK 兼容包", task)
        return {"job_id": jid}

    @app.post("/api/kk-compat/apply")
    def kk_compat_apply(req: KkCompatApplyReq):
        def task(progress):
            cfg = _get_cfg()
            res = kk_compat.apply_kk_compat(req.paths, cfg, index_db, progress_cb=progress)
            res["stats"] = index_db.get_stats()
            return res

        jid = jobs.start("修复纯 KK 包 KKS 兼容标签", task)
        return {"job_id": jid}

    @app.post("/api/convert/preview")
    def convert_preview(req: ConvertReq):
        cfg = _get_cfg()
        return {"items": converter.preview_convert(req.paths, req.target, cfg)}

    @app.post("/api/convert/apply")
    def convert_apply(req: ConvertReq):
        cfg = _get_cfg()
        return converter.apply_convert(req.paths, req.target, req.output_dir, cfg)

    # -------------------- 模块 5：插件管理 --------------------

    @app.get("/api/plugins")
    def plugins_list(include_libs: bool = Query(False)):
        cfg = _get_cfg()
        return plugins.scan_local_plugins(
            cfg,
            include_libs=include_libs,
            links_path=pl_path,
            cache_path=pc_path,
        )

    @app.post("/api/plugins/link")
    def plugins_set_link(req: PluginLinkSetReq):
        return plugins.set_plugin_repo_link(req.key, req.repo_url, scope=req.scope, path=pl_path)

    @app.delete("/api/plugins/link")
    def plugins_del_link(req: PluginLinkDelReq):
        return plugins.remove_plugin_repo_link(req.key, scope=req.scope, path=pl_path)

    @app.post("/api/plugins/check-updates")
    def plugins_check_updates(req: PluginCheckUpdatesReq):
        def task(progress):
            cfg = _get_cfg()
            return plugins.check_plugin_updates(
                cfg,
                repo_slugs=req.repo_slugs,
                progress_cb=progress,
                links_path=pl_path,
                cache_path=pc_path,
            )

        jid = jobs.start("检查插件 GitHub 更新", task)
        return {"job_id": jid}

    @app.post("/api/plugins/update")
    def plugins_apply_update(req: PluginUpdateReq):
        def task(progress):
            cfg = _get_cfg()
            return plugins.apply_plugin_update(
                cfg,
                repo_slug=req.repo_slug,
                asset_name=req.asset_name,
                asset_url=req.asset_url,
                allow_downgrade=req.allow_downgrade,
                install_new_files=req.install_new_files,
                progress_cb=progress,
                links_path=pl_path,
                cache_path=pc_path,
            )

        jid = jobs.start(f"更新插件 {req.repo_slug}", task)
        return {"job_id": jid}

    @app.post("/api/plugins/toggle")
    def plugins_toggle(req: PluginToggleReq):
        cfg = _get_cfg()
        return plugins.toggle_plugin_enabled(cfg, req.rel_path, req.enabled)

    @app.post("/api/plugins/ack-release")
    def plugins_ack_release(req: PluginAckReleaseReq):
        return plugins.ack_plugin_release(req.repo_slug, req.tag, cache_path=pc_path)

    # -------------------- 模块 7：备份管理 --------------------

    @app.get("/api/backups")
    def backups_list():
        cfg = _get_cfg()
        return backups.list_backups(cfg)

    @app.get("/api/backups/{name}")
    def backups_detail(name: str):
        cfg = _get_cfg()
        return backups.get_backup_detail(cfg, name)

    @app.post("/api/backups/{name}/pin")
    def backups_pin(name: str, req: BackupPinReq):
        cfg = _get_cfg()
        return backups.set_backup_pinned(cfg, name, req.pinned)

    @app.delete("/api/backups/{name}")
    def backups_delete(name: str, permanent: bool | None = Query(None)):
        cfg = _get_cfg()
        return backups.delete_backup(cfg, name, permanent=permanent)

    @app.post("/api/backups/cleanup")
    def backups_cleanup(req: BackupCleanupReq):
        cfg = _get_cfg()
        return backups.cleanup_expired_backups(
            cfg,
            include_external=req.include_external,
            dry_run=req.dry_run,
        )

    @app.post("/api/backups/{name}/restore")
    def backups_restore(name: str):
        def task(progress):
            cfg = _get_cfg()
            return backups.restore_backup(cfg, name, progress_cb=progress)

        jid = jobs.start(f"还原备份 {name}", task)
        return {"job_id": jid}

    # -------------------- 设置 & Shell --------------------

    @app.get("/api/settings")
    def get_settings():
        return _get_cfg()

    @app.put("/api/settings")
    def put_settings(payload: dict[str, Any]):
        if not isinstance(payload, dict):
            raise ToolError("invalid_settings", "配置格式必须为 JSON 对象")
        authors = payload.get("authors")
        if isinstance(authors, dict) and "aliases" in authors and not isinstance(authors["aliases"], dict):
            raise ToolError("invalid_aliases", "authors.aliases 必须是键值对对象")
        saved = save_config(payload, cpath)
        with cfg_cache_lock:
            try:
                cfg_cache["mtime_ns"] = cpath.stat().st_mtime_ns if cpath.is_file() else -2
            except OSError:
                cfg_cache["mtime_ns"] = -1
            cfg_cache["cfg"] = saved
        diagnostics.configure_logging(saved, logs_dir=ldir)
        diagnostics.log_event("server", logging.INFO, "系统设置已更新并落盘")
        return saved

    @app.post("/api/settings/derive-paths")
    def settings_derive_paths(req: DerivePathsReq):
        return {"paths": derive_paths_from_game_root(req.game_root)}

    @app.get("/api/settings/validate")
    def settings_validate():
        return {"path_status": validate_paths(_get_cfg())}

    @app.post("/api/settings/validate")
    def settings_validate_draft(req: ValidatePathsReq):
        cur = _get_cfg()
        if req.paths is None:
            return {"path_status": validate_paths(cur)}
        merged_paths = {**(cur.get("paths") or {}), **req.paths}
        return {"path_status": validate_paths({**cur, "paths": merged_paths})}

    @app.post("/api/settings/reset")
    def settings_reset(req: SettingsResetReq):
        cur = _get_cfg()
        sec = (req.section or "all").strip()
        if sec == "all":
            next_cfg = json.loads(json.dumps(DEFAULT_CONFIG))
            if not req.include_paths:
                next_cfg["paths"] = cur.get("paths") or next_cfg["paths"]
        elif sec in DEFAULT_CONFIG:
            next_cfg = {**cur, sec: json.loads(json.dumps(DEFAULT_CONFIG[sec]))}
        else:
            raise ToolError("invalid_section", f"未知设置分组：{sec}")
        saved = save_config(next_cfg, cpath)
        with cfg_cache_lock:
            try:
                cfg_cache["mtime_ns"] = cpath.stat().st_mtime_ns if cpath.is_file() else -2
            except OSError:
                cfg_cache["mtime_ns"] = -1
            cfg_cache["cfg"] = saved
        diagnostics.configure_logging(saved, logs_dir=ldir)
        diagnostics.log_event("server", logging.INFO, f"系统设置已重置（section={sec}, include_paths={req.include_paths}）")
        return saved

    # -------------------- 诊断与日志 --------------------

    @app.get("/api/debug/status")
    def debug_status():
        return diagnostics.get_diagnostics_status(ldir)

    @app.get("/api/debug/logs")
    def debug_logs(
        level: str = Query(""),
        logger: str = Query(""),
        q: str = Query(""),
        limit: int = Query(200, ge=10, le=1000),
    ):
        return diagnostics.read_log_events(
            logs_dir=ldir,
            level=level,
            logger_filter=logger,
            q=q,
            limit=limit,
        )

    @app.post("/api/debug/client-log")
    def debug_client_log(req: ClientLogReq):
        accepted = diagnostics.record_frontend_events(req.events, _get_cfg())
        return {"ok": True, "accepted": accepted}

    @app.post("/api/debug/clear-logs")
    def debug_clear_logs():
        return diagnostics.clear_logs(_get_cfg(), logs_dir=ldir)

    @app.get("/api/debug/report-md")
    def debug_report_md():
        cfg = _get_cfg()
        return {
            "markdown": diagnostics.build_bug_report_markdown(
                cfg,
                stats=index_db.get_stats(),
                logs_dir=ldir,
            )
        }

    def _collect_plugin_summary_safe(cfg: dict[str, Any]) -> dict[str, Any] | None:
        try:
            sc = plugins.scan_local_plugins(cfg, include_libs=False, links_path=pl_path, cache_path=pc_path)
            return {
                "bepinex_exists": sc.get("bepinex_exists"),
                "summary": sc.get("summary"),
                "error_repos": [
                    {"repo_slug": r["repo_slug"], "error": r.get("error")}
                    for r in (sc.get("repos") or [])
                    if r.get("error")
                ],
                "needs_review_repos": [
                    {"repo_slug": r["repo_slug"], "match_method": r.get("match_method"), "match_note": r.get("match_note")}
                    for r in (sc.get("repos") or [])
                    if r.get("update_status") == "needs_review"
                ],
            }
        except Exception as exc:
            diagnostics.log_event("diagnostics", logging.WARNING, f"采集插件摘要失败：{exc}")
            return None

    @app.post("/api/debug/bundle-save")
    def debug_bundle_save():
        cfg = _get_cfg()
        bundle = diagnostics.build_diagnostic_bundle(
            cfg,
            stats=index_db.get_stats(),
            path_status=validate_paths(cfg),
            plugin_summary=_collect_plugin_summary_safe(cfg),
            logs_dir=ldir,
            save_to_disk=True,
        )
        return {
            "ok": True,
            "filename": bundle["filename"],
            "saved_path": bundle["saved_path"],
            "size_bytes": bundle["size_bytes"],
            "included_files": bundle["included_files"],
            "sanitized": bundle["sanitized"],
        }

    @app.get("/api/debug/bundle")
    def debug_bundle_download():
        cfg = _get_cfg()
        bundle = diagnostics.build_diagnostic_bundle(
            cfg,
            stats=index_db.get_stats(),
            path_status=validate_paths(cfg),
            plugin_summary=_collect_plugin_summary_safe(cfg),
            logs_dir=ldir,
            save_to_disk=False,
        )
        return Response(
            content=bundle["bytes"],
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{bundle["filename"]}"'},
        )

    @app.post("/api/shell/open")
    def shell_open(req: ShellOpenReq):
        if req.action == "open_url":
            if not req.target.startswith(("http://", "https://")):
                raise ToolError("invalid_url", "非法 URL")
            webbrowser.open(req.target)
            return {"ok": True}
        p = Path(req.target)
        if req.action == "reveal":
            if p.exists():
                subprocess.Popen(["explorer", "/select,", str(p)])
                return {"ok": True}
        elif req.action == "open_dir":
            if p.is_dir():
                os.startfile(str(p))
                return {"ok": True}
        raise ToolError("path_missing", f"路径不存在：{req.target}")

    return app
