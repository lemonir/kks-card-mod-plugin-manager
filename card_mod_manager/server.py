"""FastAPI 本地服务：REST API + SSE 实时任务进度 + 缩略图流。"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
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

from . import converter, importer, kk_compat, missing_mods, organizer
from .config import APP_DIR, CONFIG_PATH, MANUAL_LINKS_PATH, load_config, save_config
from .index_db import IndexDB
from .parsers import read_thumbnail_bytes
from .safety import ToolError, is_subpath

WEB_DIR = APP_DIR / "web"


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
            try:
                res = fn(progress)
                with self._lock:
                    j = self._jobs[job_id]
                    j["status"] = "done"
                    j["current"] = j["total"]
                    j["message"] = "完成"
                    j["result"] = res
                    j["seq"] += 1
            except ToolError as e:
                with self._lock:
                    j = self._jobs[job_id]
                    j["status"] = "error"
                    j["error"] = {"code": e.code, "message": e.message}
                    j["message"] = e.message
                    j["seq"] += 1
            except Exception as e:
                with self._lock:
                    j = self._jobs[job_id]
                    j["status"] = "error"
                    j["error"] = {"code": "internal_error", "message": str(e)}
                    j["message"] = str(e)
                    j["seq"] += 1
            finally:
                self._prune_old()

        threading.Thread(target=runner, daemon=True).start()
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


def _pick_dialog_fallback(kind: str, initial_dir: str = "") -> list[str]:
    """使用 tkinter 文件/文件夹选择框（线程独立初始化）。"""
    import tkinter as tk
    from tkinter import filedialog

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
                filetypes=[("压缩包与卡片/Mod", "*.zip *.7z *.rar *.png *.zipmod *.zipmod_ *.xltd"), ("全部文件", "*.*")],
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
                filetypes=[("压缩包 / 卡片 / Mod", "*.zip *.7z *.rar *.png *.zipmod *.zipmod_ *.xltd"), ("全部文件", "*.*")],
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
        file_types = ("压缩包与卡片/Mod (*.zip;*.7z;*.rar;*.png;*.zipmod;*.zipmod_;*.xltd)", "全部文件 (*.*)")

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


def create_app(
    cfg_path: Path | None = None,
    db: IndexDB | None = None,
    manual_links_path: Path | None = None,
    window_provider: Callable[[], Any] | None = None,
) -> FastAPI:
    app = FastAPI(title="KKS CardModManager v2")
    cpath = Path(cfg_path) if cfg_path else CONFIG_PATH
    mpath = Path(manual_links_path) if manual_links_path else MANUAL_LINKS_PATH
    index_db = db or IndexDB()
    jobs = JobManager()
    preview_allowed_dirs: list[Path] = []
    dialog_lock = threading.Lock()
    cfg_cache_lock = threading.Lock()
    cfg_cache: dict[str, Any] = {"mtime_ns": -1, "cfg": None}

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
            return loaded

    @app.exception_handler(ToolError)
    async def tool_error_handler(_req: Request, exc: ToolError):
        return JSONResponse(status_code=400, content={"code": exc.code, "message": exc.message})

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
        stats = index_db.get_stats()
        return {"config": cfg, "stats": stats, "version": "2.0.0"}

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
        tmp_dir = Path(tempfile.mkdtemp(prefix="kks_upload_"))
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
    def card_thumb(path: str = Query(...)):
        p = Path(path)
        if not p.is_file():
            raise HTTPException(status_code=404, detail="file_not_found")
        cfg = _get_cfg()
        pc = cfg["paths"]
        allowed = [
            Path(pc["chara_female_dir"]),
            Path(pc["chara_male_dir"]),
            Path(pc["coordinate_dir"]),
            Path(pc["scene_dir"]),
            Path(pc["game_root"]),
            *preview_allowed_dirs,
        ]
        if not any(is_subpath(p, r) for r in allowed):
            raise HTTPException(status_code=403, detail="path_forbidden")
        data = read_thumbnail_bytes(p)
        if not data:
            raise HTTPException(status_code=404, detail="no_thumbnail")
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "max-age=86400"})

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

    # -------------------- 设置 & Shell --------------------

    @app.get("/api/settings")
    def get_settings():
        return _get_cfg()

    @app.put("/api/settings")
    def put_settings(payload: dict[str, Any]):
        saved = save_config(payload, cpath)
        with cfg_cache_lock:
            try:
                cfg_cache["mtime_ns"] = cpath.stat().st_mtime_ns if cpath.is_file() else -2
            except OSError:
                cfg_cache["mtime_ns"] = -1
            cfg_cache["cfg"] = saved
        return saved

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
