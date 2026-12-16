"""备份中心引擎：区分托管与外部目录、加锁永久保留、详情查看、30天自动清理与一键还原。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Callable

from . import diagnostics
from .config import resolve_bepinex_root
from .safety import (
    BACKUP_META_NAME,
    ToolError,
    backup_directory_filtered,
    detect_running_processes,
    is_subpath,
    make_backup_session,
    move_to_trash,
    read_backup_meta,
    safe_copy,
    write_backup_meta,
)

ProgressCB = Callable[[int, int, str], None]

MANAGED_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_(?:KKSStudioDesk|CardModManager)_.+")


def _validate_backup_entry(cfg: dict[str, Any], name: str) -> tuple[Path, Path]:
    backup_root = Path(cfg["paths"]["backup_root"])
    clean = (name or "").strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        raise ToolError("invalid_backup_name", f"非法备份名称：{name}")
    target = backup_root / clean
    if not is_subpath(target, backup_root) or target.resolve() == backup_root.resolve():
        raise ToolError("invalid_backup_path", f"备份路径越界：{name}")
    if not target.is_dir():
        raise ToolError("backup_not_found", f"备份目录不存在：{name}")
    return backup_root, target


def _dir_stats(entry: Path) -> tuple[int, int]:
    files = 0
    total = 0
    for cur, _dirs, fnames in os.walk(entry):
        cp = Path(cur)
        for fn in fnames:
            try:
                total += (cp / fn).stat().st_size
                files += 1
            except OSError:
                pass
    return files, total


def _has_restorable_reports(entry: Path) -> bool:
    for jf in entry.glob("*.json"):
        if jf.name == BACKUP_META_NAME:
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(data, dict):
            for key in ("quarantined", "upgraded"):
                arr = data.get(key)
                if isinstance(arr, list) and any(isinstance(x, dict) and x.get("source") for x in arr):
                    return True
    return False


def _parse_created_dt(entry: Path, meta: dict[str, Any] | None) -> dt.datetime:
    if meta and meta.get("created_at"):
        try:
            return dt.datetime.fromisoformat(str(meta["created_at"]))
        except ValueError:
            pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})_(?:KKSStudioDesk|CardModManager)_.*?_(\d{6})", entry.name)
    if m:
        try:
            return dt.datetime.strptime(
                f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4)}", "%Y%m%d%H%M%S"
            )
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(entry.stat().st_mtime)


def _classify_backup_dir(entry: Path, retention_days: int, now: dt.datetime | None = None) -> dict[str, Any]:
    now_dt = now or dt.datetime.now()
    meta = read_backup_meta(entry)
    is_managed = bool(meta and meta.get("managed", True)) or bool(MANAGED_NAME_RE.match(entry.name))

    has_bep = (entry / "BepInEx").is_dir()
    has_q = (entry / "quarantine").is_dir() or (entry / "backup").is_dir()
    if meta and meta.get("kind"):
        kind = str(meta["kind"])
    elif has_bep:
        kind = "bepinex_snapshot"
    elif has_q:
        kind = "quarantine_files"
    else:
        kind = "external"

    if has_bep:
        restorable_kind = "bepinex_snapshot"
    elif _has_restorable_reports(entry):
        restorable_kind = "quarantine_files"
    else:
        restorable_kind = "none"

    created_dt = _parse_created_dt(entry, meta)
    age_days = max(0.0, (now_dt - created_dt).total_seconds() / 86400.0)
    pinned = bool(meta.get("pinned", False)) if meta else False
    file_count, total_bytes = _dir_stats(entry)
    expired = bool(is_managed and (not pinned) and retention_days > 0 and age_days > retention_days)

    return {
        "name": entry.name,
        "path": str(entry),
        "is_managed": is_managed,
        "kind": kind,
        "restorable_kind": restorable_kind,
        "tag": (meta or {}).get("tag") or "",
        "repo_slug": (meta or {}).get("repo_slug") or "",
        "summary": (meta or {}).get("summary") or "",
        "pinned": pinned,
        "created_at": created_dt.isoformat(timespec="seconds"),
        "age_days": round(age_days, 1),
        "expired": expired,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "backup_stats": (meta or {}).get("backup_stats"),
    }


def list_backups(cfg: dict[str, Any]) -> dict[str, Any]:
    """列出 backup_root 下全部托管与外部备份目录。"""
    backup_root = Path(cfg["paths"]["backup_root"])
    b_cfg = cfg.get("backups") or {}
    retention_days = max(0, int(b_cfg.get("retention_days", 30)))
    auto_enabled = bool(b_cfg.get("auto_cleanup_enabled", True))
    auto_startup = bool(b_cfg.get("auto_cleanup_on_startup", True))

    if not backup_root.is_dir():
        return {
            "backup_root": str(backup_root),
            "exists": False,
            "retention_days": retention_days,
            "auto_cleanup_enabled": auto_enabled,
            "auto_cleanup_on_startup": auto_startup,
            "items": [],
            "summary": {
                "total_count": 0,
                "managed_count": 0,
                "external_count": 0,
                "pinned_count": 0,
                "expired_count": 0,
                "total_bytes": 0,
                "expired_bytes": 0,
            },
        }

    now = dt.datetime.now()
    items = [
        _classify_backup_dir(p, retention_days, now=now)
        for p in backup_root.iterdir()
        if p.is_dir()
    ]
    items.sort(key=lambda x: x["created_at"], reverse=True)

    summary = {
        "total_count": len(items),
        "managed_count": sum(1 for x in items if x["is_managed"]),
        "external_count": sum(1 for x in items if not x["is_managed"]),
        "pinned_count": sum(1 for x in items if x["pinned"]),
        "expired_count": sum(1 for x in items if x["expired"]),
        "total_bytes": sum(x["total_bytes"] for x in items),
        "expired_bytes": sum(x["total_bytes"] for x in items if x["expired"]),
    }
    return {
        "backup_root": str(backup_root),
        "exists": True,
        "retention_days": retention_days,
        "auto_cleanup_enabled": auto_enabled,
        "auto_cleanup_on_startup": auto_startup,
        "items": items,
        "summary": summary,
    }


def get_backup_detail(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """读取单条备份的元信息、排除统计、报告摘要与文件清单（上限 500 条）。"""
    _root, target = _validate_backup_entry(cfg, name)
    retention_days = max(0, int((cfg.get("backups") or {}).get("retention_days", 30)))
    info = _classify_backup_dir(target, retention_days)

    reports: list[dict[str, Any]] = []
    for jf in sorted(target.glob("*.json")):
        if jf.name == BACKUP_META_NAME:
            continue
        try:
            reports.append({"filename": jf.name, "data": json.loads(jf.read_text(encoding="utf-8-sig"))})
        except Exception:
            pass

    files: list[dict[str, Any]] = []
    truncated = False
    for cur, _dirs, fnames in os.walk(target):
        cp = Path(cur)
        for fn in sorted(fnames):
            if fn == BACKUP_META_NAME:
                continue
            fp = cp / fn
            if len(files) >= 500:
                truncated = True
                break
            try:
                sz = fp.stat().st_size
            except OSError:
                sz = 0
            files.append({
                "rel_path": fp.relative_to(target).as_posix(),
                "size": sz,
            })
        if truncated:
            break

    return {
        **info,
        "reports": reports,
        "files": files,
        "files_truncated": truncated,
    }


def set_backup_pinned(cfg: dict[str, Any], name: str, pinned: bool) -> dict[str, Any]:
    """设置备份加锁/解锁状态（加锁后不会被自动或批量清理）。"""
    _root, target = _validate_backup_entry(cfg, name)
    meta = read_backup_meta(target) or {
        "managed": bool(MANAGED_NAME_RE.match(target.name)),
        "kind": "bepinex_snapshot" if (target / "BepInEx").is_dir() else "quarantine_files",
        "tag": target.name,
    }
    meta["pinned"] = bool(pinned)
    write_backup_meta(target, meta)
    return {"ok": True, "name": name, "pinned": bool(pinned)}


def delete_backup(cfg: dict[str, Any], name: str, permanent: bool | None = None) -> dict[str, Any]:
    """删除单条备份（默认移入系统回收站；仅危险开关允许永久删除或清理外部目录）。"""
    _root, target = _validate_backup_entry(cfg, name)
    retention_days = max(0, int((cfg.get("backups") or {}).get("retention_days", 30)))
    info = _classify_backup_dir(target, retention_days)

    if info["pinned"]:
        raise ToolError("backup_pinned", "该备份已加锁永久保留，请先解锁后再删除")

    danger = cfg.get("danger") or {}
    if not info["is_managed"] and not danger.get("allow_clean_external_backups"):
        raise ToolError(
            "external_backup_protected",
            "外部非托管目录默认受保护；如需删除请先在设置「危险设置」专区开启允许清理外部目录",
        )

    use_permanent = bool(permanent and danger.get("permanent_delete_backups"))
    if permanent is None:
        use_permanent = bool(danger.get("permanent_delete_backups"))

    freed = info["total_bytes"]
    if use_permanent:
        shutil.rmtree(target)
        mode = "permanent"
    else:
        move_to_trash(target)
        mode = "recycle_bin"
    diagnostics.log_event(
        "backups",
        logging.INFO,
        f"删除备份：{name} ({mode})",
        extra={"name": name, "mode": mode, "freed_bytes": freed},
    )
    return {"ok": True, "deleted": name, "mode": mode, "freed_bytes": freed}


def cleanup_expired_backups(
    cfg: dict[str, Any],
    include_external: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """清理超过保留天数且未加锁的过期备份。"""
    listing = list_backups(cfg)
    danger = cfg.get("danger") or {}
    retention_days = listing["retention_days"]
    use_permanent = bool(danger.get("permanent_delete_backups"))
    mode = "permanent" if use_permanent else "recycle_bin"

    if retention_days <= 0:
        return {"dry_run": dry_run, "candidates": [], "deleted": [], "failed": [], "count": 0, "freed_bytes": 0, "mode": mode}

    allow_ext = bool(include_external and danger.get("allow_clean_external_backups"))
    candidates = [
        it
        for it in listing["items"]
        if (not it["pinned"])
        and it["age_days"] > retention_days
        and (it["is_managed"] or allow_ext)
    ]

    if dry_run:
        return {
            "dry_run": True,
            "candidates": candidates,
            "deleted": [],
            "failed": [],
            "count": len(candidates),
            "freed_bytes": sum(c["total_bytes"] for c in candidates),
            "mode": mode,
        }

    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    freed = 0
    backup_root = Path(cfg["paths"]["backup_root"])

    for c in candidates:
        target = backup_root / c["name"]
        try:
            if use_permanent:
                shutil.rmtree(target)
            else:
                move_to_trash(target)
            deleted.append(c["name"])
            freed += c["total_bytes"]
        except Exception as e:
            failed.append({"name": c["name"], "error": str(e)})

    if deleted or failed:
        diagnostics.log_event(
            "backups",
            logging.WARNING if failed else logging.INFO,
            f"过期备份清理完成：清理 {len(deleted)} 份，失败 {len(failed)} 份",
            extra={"deleted": len(deleted), "failed": len(failed), "freed_bytes": freed, "mode": mode},
        )
    return {
        "dry_run": False,
        "candidates": candidates,
        "deleted": deleted,
        "failed": failed,
        "count": len(deleted),
        "freed_bytes": freed,
        "mode": mode,
    }


def restore_backup(
    cfg: dict[str, Any],
    name: str,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """一键还原备份：BepInEx 快照先做 pre_restore 保护再覆盖；隔离文件按报告无覆盖还原。"""
    backup_root, target = _validate_backup_entry(cfg, name)
    retention_days = max(0, int((cfg.get("backups") or {}).get("retention_days", 30)))
    info = _classify_backup_dir(target, retention_days)
    rkind = info["restorable_kind"]

    if rkind == "none":
        raise ToolError("not_restorable", "该备份目录不包含可一键还原的快照或报告记录")

    if rkind == "bepinex_snapshot":
        danger = cfg.get("danger") or {}
        p_cfg = cfg.get("plugins") or {}
        if not danger.get("skip_game_process_check"):
            running = detect_running_processes(p_cfg.get("game_processes") or [])
            if running:
                raise ToolError("game_running", f"检测到游戏正在运行（{', '.join(running)}），请先关闭游戏再还原 BepInEx")

        bep_root = resolve_bepinex_root(cfg)
        if not bep_root:
            raise ToolError("bepinex_missing", "未配置 BepInEx 目录，无法执行还原")

        pre_sess = ""
        if bep_root.is_dir():
            sess = make_backup_session(
                "bepinex_pre_restore",
                backup_root,
                meta={
                    "kind": "bepinex_snapshot",
                    "summary": f"还原 {name} 前的自动保护快照",
                },
            )
            pre_sess = str(sess)
            stats = backup_directory_filtered(
                bep_root,
                sess / "BepInEx",
                p_cfg.get("bepinex_backup_excludes") or [],
                progress_cb=progress_cb,
            )
            write_backup_meta(
                sess,
                {
                    "tag": "bepinex_pre_restore",
                    "kind": "bepinex_snapshot",
                    "summary": f"还原 {name} 前的自动保护快照",
                    "backup_stats": stats,
                },
            )

        src_bep = target / "BepInEx"
        all_files = [p for p in src_bep.rglob("*") if p.is_file()]
        restored: list[str] = []
        failed: list[dict[str, str]] = []
        tot = max(len(all_files), 1)
        for idx, sf in enumerate(all_files, 1):
            rel = sf.relative_to(src_bep)
            df = bep_root / rel
            if progress_cb and (idx == 1 or idx % 40 == 0 or idx == len(all_files)):
                progress_cb(idx, tot, f"还原 BepInEx：{idx}/{len(all_files)}")
            try:
                df.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sf, df)
                restored.append(rel.as_posix())
            except Exception as e:
                failed.append({"path": rel.as_posix(), "error": str(e)})

        diagnostics.log_event(
            "backups",
            logging.WARNING if failed else logging.INFO,
            f"还原 BepInEx 快照完成：{name}（成功 {len(restored)}，失败 {len(failed)}）",
            extra={"name": name, "restored": len(restored), "failed": len(failed), "pre_restore": pre_sess},
        )
        return {
            "restored_name": name,
            "kind": "bepinex_snapshot",
            "pre_restore_session": pre_sess,
            "restored_files": restored,
            "failed_files": failed,
        }

    # quarantine_files
    entries: list[dict[str, Any]] = []
    for jf in sorted(target.glob("*.json")):
        if jf.name == BACKUP_META_NAME:
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(data, dict):
            for key in ("quarantined", "upgraded"):
                arr = data.get(key)
                if isinstance(arr, list):
                    entries.extend(x for x in arr if isinstance(x, dict) and x.get("source"))

    restored_q: list[str] = []
    skipped_q: list[str] = []
    failed_q: list[dict[str, str]] = []
    tot = max(len(entries), 1)
    for idx, rec in enumerate(entries, 1):
        if progress_cb:
            progress_cb(idx, tot, f"还原隔离文件：{idx}/{len(entries)}")
        dst = Path(rec["source"])
        cand_src = Path(rec.get("quarantined") or "")
        if not cand_src.is_file():
            cand_src = Path(rec.get("backup") or "")
        if not cand_src.is_file():
            failed_q.append({"path": str(dst), "error": "备份源文件缺失"})
            continue
        if dst.exists():
            skipped_q.append(str(dst))
            continue
        try:
            safe_copy(cand_src, dst, verify_size=True)
            restored_q.append(str(dst))
        except Exception as e:
            failed_q.append({"path": str(dst), "error": str(e)})

    diagnostics.log_event(
        "backups",
        logging.WARNING if failed_q else logging.INFO,
        f"还原隔离备份完成：{name}（成功 {len(restored_q)}，跳过 {len(skipped_q)}，失败 {len(failed_q)}）",
        extra={"name": name, "restored": len(restored_q), "skipped": len(skipped_q), "failed": len(failed_q)},
    )
    return {
        "restored_name": name,
        "kind": "quarantine_files",
        "pre_restore_session": "",
        "restored_files": restored_q,
        "skipped_existing": skipped_q,
        "failed_files": failed_q,
    }
