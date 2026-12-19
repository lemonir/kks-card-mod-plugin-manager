"""库内整理与去重引擎：按作者归档 + 内容/GUID 去重与安全隔离。"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import diagnostics
from .index_db import IndexDB, _scan_files
from .parsers import FILENAME_AUTHOR_RE, _sanitize_fallback_dir, _ver_tuple, inspect_card, inspect_zipmod, resolve_author_folder
from .safety import (
    ToolError,
    backup_and_quarantine,
    content_hash,
    is_subpath,
    make_backup_session,
    safe_copy,
    safe_move,
    safe_target,
)

ProgressCB = Callable[[int, int, str], None]

ORGANIZE_KINDS = {
    "zipmods": {"label": "zipmod", "exts": (".zipmod", ".zipmod_")},
    "chara_f": {"label": "女角色卡", "exts": (".png",)},
    "chara_m": {"label": "男角色卡", "exts": (".png",)},
    "coordinate": {"label": "服装卡", "exts": (".png",)},
}
PROTECTED_DIR_NAMES = {"_autosave"}
ORGANIZE_SCOPES = ("root_only", "root_and_unclassified", "all_subdirs")


def _collect_organize_files(
    src: Path,
    exts: tuple[str, ...],
    scan_scope: str,
    fallback_dir: str,
) -> list[Path]:
    """按整理范围收集待扫描文件，默认保护已有子目录及 _autosave 等系统目录。"""
    if scan_scope not in ORGANIZE_SCOPES:
        raise ToolError("bad_scope", f"不支持的整理范围：{scan_scope}")
    if scan_scope == "root_only":
        return sorted(p for p in src.glob("*") if p.is_file() and p.suffix.lower() in exts)
    if scan_scope == "root_and_unclassified":
        files = [p for p in src.glob("*") if p.is_file() and p.suffix.lower() in exts]
        fb_names = {fallback_dir.casefold(), fallback_dir.lstrip("_").casefold()}
        try:
            for sub in src.iterdir():
                if sub.is_dir() and sub.name.casefold() in fb_names:
                    files.extend(p for p in sub.glob("*") if p.is_file() and p.suffix.lower() in exts)
        except OSError:
            pass
        return sorted(files)

    # all_subdirs：递归全部子目录，但跳过 _autosave 等系统目录（除非源目录本身就是它）
    files = []
    src_is_protected = src.name.lower() in PROTECTED_DIR_NAMES
    for p in sorted(src.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        if not src_is_protected:
            try:
                rel_parts = p.relative_to(src).parts[:-1]
                if any(part.lower() in PROTECTED_DIR_NAMES for part in rel_parts):
                    continue
            except ValueError:
                pass
        files.append(p)
    return files


def _check_zipmod_copy_redline(kind: str, src_dir: Path, target_dir: Path, mode: str, cfg: dict[str, Any]) -> None:
    if kind != "zipmods" or mode != "copy":
        return
    mods_root = Path(cfg["paths"]["mods_root"])
    if is_subpath(src_dir, mods_root) or is_subpath(target_dir, mods_root):
        raise ToolError(
            "zipmod_copy_forbidden",
            "安全红线：在游戏 mods 目录内整理 zipmod 禁止使用 copy（会产生双份同 GUID 导致 Sideloader 冲突），请使用 move。",
        )


def preview_organize(
    kind: str,
    src_dir: str,
    target_dir: str,
    mode: str,
    recursive: bool,
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
    *,
    scan_scope: str | None = None,
    move_unclassified: bool = False,
) -> dict[str, Any]:
    if kind not in ORGANIZE_KINDS:
        raise ToolError("bad_kind", f"不支持的整理类别：{kind}")
    if mode not in ("move", "copy"):
        raise ToolError("bad_mode", f"无效模式：{mode}")
    src = Path(src_dir)
    dst_root = Path(target_dir)
    if not src.is_dir():
        raise ToolError("dir_missing", f"源目录不存在：{src}")
    if not dst_root.is_dir():
        raise ToolError("dir_missing", f"目标目录不存在：{dst_root}")
    _check_zipmod_copy_redline(kind, src, dst_root, mode, cfg)

    effective_scope = scan_scope if scan_scope is not None else ("all_subdirs" if recursive else "root_only")
    fallback_dir = _sanitize_fallback_dir(cfg.get("authors", {}).get("fallback_dir", "_未分类"))
    exts = ORGANIZE_KINDS[kind]["exts"]
    existing_map, _ = db.list_existing_authors(dst_root)
    if fallback_dir.casefold() in existing_map:
        fallback_resolved = existing_map[fallback_dir.casefold()]
    else:
        fallback_resolved = fallback_dir

    files = _collect_organize_files(src, exts, effective_scope, fallback_dir)

    # 先从 SQLite 索引加载已有缓存，命中 (size, mtime_ns) 即可零磁盘读取
    cached_map: dict[str, tuple[int, int, str, str, str, str, str]] = {}
    with db._connect() as conn:
        if kind == "zipmods":
            for r in conn.execute("SELECT path, size, mtime_ns, author, parse_error FROM mods"):
                cached_map[os.path.normcase(r["path"])] = (r["size"], r["mtime_ns"], "zipmod", r["author"], "", "", r["parse_error"])
        else:
            for r in conn.execute("SELECT path, size, mtime_ns, card_type, author, author_source, folder_name, parse_error FROM cards"):
                cached_map[os.path.normcase(r["path"])] = (r["size"], r["mtime_ns"], r["card_type"], r["author"], r["author_source"], r["folder_name"], r["parse_error"])

    total = len(files)
    if progress_cb:
        progress_cb(0, max(total, 1), f"扫描到 {total} 个文件，匹配缓存中…")

    parsed_list: list[tuple[Path, int, dict[str, Any]] | None] = [None] * total
    misses: list[tuple[int, Path, int]] = []

    for idx, p in enumerate(files):
        try:
            st = p.stat()
        except OSError:
            continue
        rp_key = os.path.normcase(str(p.resolve()))
        hit = cached_map.get(rp_key)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            _, _, ctype, c_author, c_author_src, c_folder, c_err = hit
            if kind == "zipmods":
                cands: list[tuple[str, str]] = []
                if c_author:
                    cands.append((c_author, "manifest"))
                m = FILENAME_AUTHOR_RE.match(p.name)
                if m:
                    cands.append((m.group(1), "filename"))
                folder, author_raw, author_src = resolve_author_folder(cands, cfg, existing_map=existing_map)
                has_author = author_src != "unclassified"
                parsed_list[idx] = (p, st.st_size, {
                    "card_type": "zipmod",
                    "folder": folder,
                    "author": author_raw or c_author,
                    "has_author": has_author,
                    "err": c_err,
                })
                continue
            elif ctype == "other":
                continue
            else:
                has_author = (c_author_src != "unclassified") and bool((c_author or "").strip())
                if not has_author:
                    folder = fallback_resolved
                else:
                    folder = c_folder or fallback_resolved
                    if folder.casefold() in existing_map:
                        folder = existing_map[folder.casefold()]
                parsed_list[idx] = (p, st.st_size, {
                    "card_type": ctype,
                    "folder": folder,
                    "author": c_author,
                    "has_author": has_author,
                    "err": c_err,
                })
                continue
        misses.append((idx, p, st.st_size))

    if misses:
        miss_total = len(misses)
        if progress_cb:
            progress_cb(0, miss_total, f"缓存命中 {total - miss_total} 项，正在解析 {miss_total} 项…")

        def _parse_miss(item: tuple[int, Path, int]) -> tuple[int, Path, int, dict[str, Any] | None]:
            i, p, sz = item
            if kind == "zipmods":
                info = inspect_zipmod(p, cfg, verify_zip=False, existing_map=existing_map)
                return i, p, sz, {
                    "card_type": "zipmod",
                    "folder": info["folder_name"],
                    "author": info["author"],
                    "has_author": info["author_source"] != "unclassified",
                    "err": info["parse_error"],
                }
            info = inspect_card(p, cfg, include_deps=False, existing_map=existing_map)
            if info["card_type"] == "other":
                return i, p, sz, None
            has_author = info["author_source"] != "unclassified"
            folder = info["folder_name"] if has_author else fallback_resolved
            return i, p, sz, {
                "card_type": info["card_type"],
                "folder": folder,
                "author": info["author"],
                "has_author": has_author,
                "err": info["parse_error"],
            }

        with ThreadPoolExecutor(max_workers=8) as ex:
            for done_i, (i, p, sz, res) in enumerate(ex.map(_parse_miss, misses), 1):
                if res is not None:
                    parsed_list[i] = (p, sz, res)
                if progress_cb and (done_i % 20 == 0 or done_i == miss_total):
                    progress_cb(done_i, miss_total, f"解析整理项 {done_i}/{miss_total}")

    rows: list[dict[str, Any]] = []
    reserved: set[Path] = set()
    by_author: dict[str, int] = {}
    by_source_dir: dict[str, int] = {}
    unparsable = 0
    src_resolved = src.resolve()

    for entry in parsed_list:
        if entry is None:
            continue
        p, sz, info = entry
        folder = info["folder"]
        author = info["author"]
        has_author = bool(info["has_author"])
        err = info["err"]
        if err:
            unparsable += 1

        try:
            rel_parent = p.resolve().parent.relative_to(src_resolved)
            src_rel_dir = "" if str(rel_parent) == "." else rel_parent.as_posix()
        except Exception:
            src_rel_dir = ""

        if not has_author and not move_unclassified:
            action = "skip_unclassified"
            dst = p
        else:
            dst = dst_root / folder / p.name
            if os.path.normcase(str(dst.resolve())) == os.path.normcase(str(p.resolve())):
                action = "skip_in_place"
            else:
                dst = safe_target(dst_root / folder, p.name, reserved=reserved)
                reserved.add(dst)
                action = "place"
                by_source_dir[src_rel_dir] = by_source_dir.get(src_rel_dir, 0) + 1

        by_author[folder] = by_author.get(folder, 0) + 1
        rows.append({
            "source": str(p),
            "src_rel_dir": src_rel_dir,
            "name": p.name,
            "author": author or "（未标明）",
            "has_author": has_author,
            "folder": folder,
            "action": action,
            "destination": str(dst),
            "size": sz,
            "parse_error": err or "",
        })

    return {
        "kind": kind,
        "mode": mode,
        "scan_scope": effective_scope,
        "move_unclassified": move_unclassified,
        "total": len(rows),
        "to_place": sum(1 for r in rows if r["action"] == "place"),
        "in_place": sum(1 for r in rows if r["action"] == "skip_in_place"),
        "skipped_unclassified": sum(1 for r in rows if r["action"] == "skip_unclassified"),
        "unparsable": unparsable,
        "existing_authors": sorted(existing_map.values(), key=str.casefold),
        "by_author": dict(sorted(by_author.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_source_dir": dict(sorted(by_source_dir.items(), key=lambda kv: (-kv[1], kv[0]))),
        "rows": rows,
    }


def apply_organize(
    kind: str,
    src_dir: str,
    target_dir: str,
    mode: str,
    recursive: bool,
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
    *,
    scan_scope: str | None = None,
    move_unclassified: bool = False,
    selected_sources: list[str] | None = None,
) -> dict[str, Any]:
    plan = preview_organize(
        kind, src_dir, target_dir, mode, recursive, cfg, db,
        scan_scope=scan_scope, move_unclassified=move_unclassified,
    )
    todo = [r for r in plan["rows"] if r["action"] == "place"]
    if selected_sources is not None:
        sel_set = {os.path.normcase(str(Path(s).resolve())) for s in selected_sources}
        todo = [r for r in todo if os.path.normcase(str(Path(r["source"]).resolve())) in sel_set]
    skipped_count = plan["in_place"] + plan["skipped_unclassified"] + (plan["to_place"] - len(todo))
    if not todo:
        return {"placed": 0, "skipped": skipped_count, "failed": [], "backup_session": ""}

    session = make_backup_session(f"organize_{kind}", Path(cfg["paths"]["backup_root"]))
    placed = 0
    failed: list[dict[str, str]] = []
    total = len(todo)

    for idx, r in enumerate(todo, 1):
        src = Path(r["source"])
        dst = Path(r["destination"])
        if progress_cb:
            progress_cb(idx, total, f"整理 {idx}/{total}：{src.name}")
        try:
            if dst.exists():
                dst = safe_target(dst.parent, dst.name)
            if mode == "move":
                safe_move(src, dst, session)
                if kind == "zipmods":
                    db.delete_mod(src)
                    db.upsert_mod(dst, cfg)
                else:
                    db.delete_card(src)
                    db.upsert_card(dst, cfg)
            else:
                safe_copy(src, dst)
                db.upsert_card(dst, cfg)
            placed += 1
        except Exception as e:
            failed.append({"source": str(src), "error": str(e)})

    rep = {
        "kind": kind,
        "mode": mode,
        "placed": placed,
        "skipped": skipped_count,
        "failed": failed,
        "backup_session": str(session),
    }
    (session / "organize_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    diagnostics.log_event(
        "organizer",
        logging.WARNING if failed else logging.INFO,
        f"整理执行完成（kind={kind}, mode={mode}）：归位 {placed}，跳过 {skipped_count}，失败 {len(failed)}",
        extra={"kind": kind, "mode": mode, "placed": placed, "skipped": skipped_count, "failed": len(failed)},
    )
    return rep


# -------------------- 去重与冲突清理 --------------------

DUMMY_GUIDS = {
    "none", "null", "unknown", "test", "default", "mod",
    "guid", "example", "author.mod", "your.guid.here",
}
COPY_SUFFIX_RE = re.compile(r"(?:\s*\(\d+\)|\s*-\s*副本|_copy)$", re.IGNORECASE)


def _normalized_ver_tuple(v: str) -> tuple[int, ...] | None:
    """将版本串规范为裁剪末尾 0 的数字元组（1.0.0 == 1.0 == 1），便于全序比较。"""
    vt = _ver_tuple(v)
    if not vt:
        return None
    nums = list(vt)
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def _kks_compat_score(game: str, path_str: str) -> int:
    """KKS 适配度评分：明确 KKS/通用双端为 2，未限定为 1，仅 KK 为 0。"""
    g = (game or "").strip().lower()
    if "sunshine" in g:
        return 2
    p = Path(path_str)
    for part in p.parts[:-1]:
        pl = part.lower()
        if "exclusive kks" in pl or "exclusive kk kks" in pl or pl.startswith("sideloader modpack - kks_"):
            return 2
    if not g:
        return 1
    return 0


def _inspect_zipmod_quality(path_str: str, parse_error: str) -> dict[str, Any]:
    """只读 ZIP 中央目录（不做全量 CRC 解压），提取完整性、打包格式、打包时间与资产列表。"""
    fallback = {
        "valid": False,
        "is_store": False,
        "zip_mtime": (1980, 1, 1, 0, 0, 0),
        "zip_date": "",
        "entry_count": 0,
        "uncompressed_size": 0,
        "asset_files": set(),
    }
    p = Path(path_str)
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return fallback
        with zipfile.ZipFile(p) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
    except Exception:
        return fallback

    if not infos:
        return fallback

    is_store = all(i.compress_type == 0 for i in infos)
    max_dt = max((i.date_time for i in infos), default=(1980, 1, 1, 0, 0, 0))
    zip_date = f"{max_dt[0]:04d}-{max_dt[1]:02d}-{max_dt[2]:02d}" if max_dt[0] > 1980 else ""
    uncompressed = sum(max(0, i.file_size) for i in infos)
    assets = {
        i.filename.replace("\\", "/").lower()
        for i in infos
        if not i.filename.lower().endswith("manifest.xml")
    }
    return {
        "valid": not bool(parse_error),
        "is_store": is_store,
        "zip_mtime": max_dt,
        "zip_date": zip_date,
        "entry_count": len(infos),
        "uncompressed_size": uncompressed,
        "asset_files": assets,
    }


def _path_quality(path_str: str, fallback_dir: str, root_dir: Path | None = None) -> tuple[int, int, int, int]:
    """路径规范度：(不在未分类目录, 已在子目录归档, 无副本后缀, -路径长度)。"""
    p = Path(path_str)
    not_unclassified = 0 if fallback_dir.lower() in [part.lower() for part in p.parts] else 1
    in_organized = 0
    if root_dir is not None:
        try:
            rel_parts = p.resolve().relative_to(root_dir.resolve()).parts
            if len(rel_parts) >= 2:
                in_organized = 1
        except Exception:
            pass
    no_copy_suffix = 0 if COPY_SUFFIX_RE.search(p.stem) else 1
    return (not_unclassified, in_organized, no_copy_suffix, -len(path_str))


def _explain_guid_winner(winner: dict[str, Any], runner_up: dict[str, Any]) -> str:
    """对比第 1 名与第 2 名，生成 1-2 个决定性中文推荐理由。"""
    reasons: list[str] = []
    checks = [
        (winner["_q"]["valid"], runner_up["_q"]["valid"], "文件完整"),
        (winner["_enabled"], runner_up["_enabled"], "启用状态"),
        ((winner["_has_ver"], winner["_vt"]), (runner_up["_has_ver"], runner_up["_vt"]), "版本最新"),
        (winner["_kks"], runner_up["_kks"], "KKS 适配"),
        (winner["_q"]["is_store"], runner_up["_q"]["is_store"], "STORE 标准包"),
        (winner["_q"]["zip_mtime"], runner_up["_q"]["zip_mtime"], "打包较新"),
        (winner["_q"]["entry_count"], runner_up["_q"]["entry_count"], "资源更全"),
        (winner["_pq"], runner_up["_pq"], "路径规范"),
        (winner["_q"]["uncompressed_size"], runner_up["_q"]["uncompressed_size"], "内容更完整"),
    ]
    for wv, rv, label in checks:
        if wv > rv:
            reasons.append(label)
            if len(reasons) >= 2:
                break
    return " · ".join(reasons) if reasons else "路径规范"


def _explain_content_winner(winner_pq: tuple[int, int, int, int], winner_en: int, runner_pq: tuple[int, int, int, int], runner_en: int) -> str:
    if winner_en > runner_en:
        return "启用状态"
    if winner_pq[0] > runner_pq[0]:
        return "已归类目录"
    if winner_pq[1] > runner_pq[1]:
        return "已归档目录"
    if winner_pq[2] > runner_pq[2]:
        return "非副本命名"
    return "路径更简洁"


def _unity_native_score(unity_version: str) -> int:
    uv = (unity_version or "").strip()
    if uv.startswith("2019."):
        return 2
    if uv.startswith("2018."):
        return 1
    return 0


def _explain_shader_winner(keeper: dict[str, Any], runner_up: dict[str, Any]) -> str:
    if keeper["_q"]["valid"] and not runner_up["_q"]["valid"]:
        return "压缩包完整无损"
    if keeper["_enabled"] > runner_up["_enabled"]:
        return "当前已启用"
    if keeper["_unity_score"] > runner_up["_unity_score"]:
        ku = keeper.get("unity_version") or "2019.x"
        ru = runner_up.get("unity_version") or "旧版/未知"
        return f"KKS 原生 Unity {ku} 优先（对比 {ru}）"
    if keeper["_kks"] > runner_up["_kks"]:
        return "原生兼容 KKS"
    if keeper["_shader_count"] > runner_up["_shader_count"]:
        return f"着色器覆盖更全（{keeper['_shader_count']} vs {runner_up['_shader_count']}）"
    if keeper["_has_ver"] and not runner_up["_has_ver"]:
        return "包含版本号"
    if keeper["_vt"] != runner_up["_vt"]:
        kv = keeper.get("version") or "无"
        rv = runner_up.get("version") or "无"
        return f"版本号更高（{kv} vs {rv}）"
    if keeper["_pq"][0] > runner_up["_pq"][0]:
        return "位于作者子目录"
    return "路径更规范"


def preview_dedup(
    scope: str,
    strategy: str,
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """扫描内容重复、同 GUID 冲突或 MaterialEditor 同名着色器冲突，结合引擎版本与包质量推荐保留项。"""
    pc = cfg["paths"]
    fallback = cfg["authors"].get("fallback_dir", "_未分类")

    if strategy == "shader_conflict":
        if scope != "mods":
            raise ToolError("bad_strategy", "着色器冲突检测仅适用于 zipmods")
        if progress_cb:
            progress_cb(0, 1, "正在增量同步 zipmod 与着色器索引…")
        db.sync_mods(cfg)
        mods_root = Path(pc["mods_root"])
        rows = db.list_active_mod_shaders()

        by_shader: dict[str, dict[str, str]] = {}
        mod_meta: dict[str, dict[str, Any]] = {}
        mod_shader_counts: dict[str, set[str]] = {}
        for r in rows:
            mp = r["mod_path"]
            sl = r["shader_lower"]
            sn = r["shader_name"]
            by_shader.setdefault(sl, {})[mp] = sn
            mod_shader_counts.setdefault(mp, set()).add(sl)
            if mp not in mod_meta:
                mod_meta[mp] = {
                    "path": mp,
                    "name": r["name"],
                    "size": r["size"],
                    "mtime_ns": r["mtime_ns"],
                    "guid": r["guid"],
                    "guid_lower": r["guid_lower"],
                    "version": r["version"],
                    "mod_name": r["mod_name"],
                    "author": r["author"],
                    "game": r["game"],
                    "kks_loadable": r["kks_loadable"],
                    "unity_version": r["unity_version"],
                    "parse_error": r["parse_error"],
                }

        # 仅保留涉及 >= 2 个不同 mod_path 的同名着色器，避免单包重复声明误报
        colliding_by_shader = {sl: mp_map for sl, mp_map in by_shader.items() if len(mp_map) >= 2}
        if not colliding_by_shader:
            return {"scope": scope, "strategy": strategy, "groups": [], "group_count": 0}

        # 并查集按共享冲突着色器聚类
        parent: dict[str, str] = {}

        def _find(x: str) -> str:
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def _union(a: str, b: str) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        for mp_map in colliding_by_shader.values():
            mps = sorted(mp_map.keys())
            for mp in mps:
                parent.setdefault(mp, mp)
            for mp in mps[1:]:
                _union(mps[0], mp)

        clusters: dict[str, list[str]] = {}
        for mp in parent:
            clusters.setdefault(_find(mp), []).append(mp)

        all_paths = sorted(parent.keys())
        quality_map: dict[str, dict[str, Any]] = {}
        if all_paths:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for pstr, qres in ex.map(
                    lambda p: (p, _inspect_zipmod_quality(p, mod_meta[p].get("parse_error", ""))),
                    all_paths,
                ):
                    quality_map[pstr] = qres

        groups = []
        for cluster_mps in clusters.values():
            if len(cluster_mps) < 2:
                continue
            cluster_set = set(cluster_mps)
            shared_names: list[str] = []
            for sl, mp_map in colliding_by_shader.items():
                if len(cluster_set & set(mp_map.keys())) >= 2:
                    shared_names.append(next(iter(mp_map.values())))
            shared_names.sort(key=str.lower)

            enriched: list[dict[str, Any]] = []
            for mp in cluster_mps:
                it = mod_meta[mp]
                q = quality_map.get(mp) or _inspect_zipmod_quality(mp, it.get("parse_error", ""))
                vt = _normalized_ver_tuple(it.get("version", ""))
                has_ver = 1 if vt is not None else 0
                vt_cmp = vt if vt is not None else ()
                enabled = 0 if it["name"].lower().endswith(".zipmod_") else 1
                unity_score = _unity_native_score(it.get("unity_version", ""))
                kks = _kks_compat_score(it.get("game", ""), mp)
                shader_count = len(mod_shader_counts.get(mp, ()))
                pq = _path_quality(mp, fallback, root_dir=mods_root)
                score = (
                    1 if q["valid"] else 0,
                    enabled,
                    unity_score,
                    kks,
                    shader_count,
                    has_ver,
                    vt_cmp,
                    pq[0],
                    pq[1],
                    q["zip_mtime"],
                    pq[2],
                    it["mtime_ns"],
                    pq[3],
                )
                enriched.append({
                    **it,
                    "_q": q,
                    "_vt": vt_cmp,
                    "_has_ver": has_ver,
                    "_enabled": enabled,
                    "_unity_score": unity_score,
                    "_kks": kks,
                    "_shader_count": shader_count,
                    "_pq": pq,
                    "_score": score,
                })

            enriched.sort(key=lambda x: x["_score"], reverse=True)
            keeper = enriched[0]
            runner_up = enriched[1]
            reason = _explain_shader_winner(keeper, runner_up)
            key_label = ", ".join(shared_names[:3])
            if len(shared_names) > 3:
                key_label += f" (+{len(shared_names) - 3})"
            has_ver_diff = len({(x["_unity_score"], x.get("unity_version", ""), x["_vt"]) for x in enriched}) > 1

            groups.append({
                "key": key_label,
                "kind": "shader_conflict",
                "keep": keeper["path"],
                "default_enabled": True,
                "suspect_different_mod": False,
                "low_overlap": False,
                "has_version_diff": has_ver_diff,
                "shared_shaders": shared_names,
                "recommend_reason": reason,
                "items": [
                    {
                        "path": it["path"],
                        "name": it["name"],
                        "guid": it.get("guid", ""),
                        "version": it["version"],
                        "unity_version": it.get("unity_version", ""),
                        "shader_count": it["_shader_count"],
                        "size": it["size"],
                        "valid": it["_q"]["valid"],
                        "format": ("STORE" if it["_q"]["is_store"] else "DEFLATE") if it["_q"]["entry_count"] else "",
                        "zip_date": it["_q"]["zip_date"],
                        "entry_count": it["_q"]["entry_count"],
                        "game": it.get("game", ""),
                        "kks_compat": it["_unity_score"] >= 2 or it["_kks"] == 2,
                        "recommended_keep": it["path"] == keeper["path"],
                        "recommend_reason": reason if it["path"] == keeper["path"] else "",
                    }
                    for it in enriched
                ],
            })

        groups.sort(key=lambda g: g["key"].lower())
        return {"scope": scope, "strategy": strategy, "groups": groups, "group_count": len(groups)}

    if strategy == "guid_conflict":
        if scope != "mods":
            raise ToolError("bad_strategy", "GUID 冲突检测仅适用于 zipmods")
        if progress_cb:
            progress_cb(0, 1, "正在增量同步 zipmod 索引…")
        db.sync_mods(cfg)
        mods_root = Path(pc["mods_root"])
        with db._connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM mods WHERE guid_lower != ''")]
        by_guid: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_guid.setdefault(r["guid_lower"], []).append(r)

        conflict_entries = [(gl, items) for gl, items in by_guid.items() if len(items) >= 2]
        all_items = [(it["path"], it.get("parse_error", "")) for _, items in conflict_entries for it in items]
        total_zips = len(all_items)
        quality_map: dict[str, dict[str, Any]] = {}
        if total_zips:
            if progress_cb:
                progress_cb(0, total_zips, f"正在评估 {total_zips} 个冲突 zipmod 质量…")
            with ThreadPoolExecutor(max_workers=8) as ex:
                for idx, (path_str, qres) in enumerate(
                    ex.map(lambda pair: (pair[0], _inspect_zipmod_quality(pair[0], pair[1])), all_items),
                    1,
                ):
                    quality_map[path_str] = qres
                    if progress_cb and (idx % 60 == 0 or idx == total_zips):
                        progress_cb(idx, total_zips, f"评估 zipmod 质量 {idx}/{total_zips}")

        groups = []
        for gl, items in conflict_entries:
            enriched: list[dict[str, Any]] = []
            for it in items:
                q = quality_map.get(it["path"]) or _inspect_zipmod_quality(it["path"], it.get("parse_error", ""))
                vt = _normalized_ver_tuple(it.get("version", ""))
                has_ver = 1 if vt is not None else 0
                vt_cmp = vt if vt is not None else ()
                enabled = 0 if it["name"].lower().endswith(".zipmod_") else 1
                kks = _kks_compat_score(it.get("game", ""), it["path"])
                pq = _path_quality(it["path"], fallback, root_dir=mods_root)
                score = (
                    1 if q["valid"] else 0,
                    enabled,
                    has_ver,
                    vt_cmp,
                    kks,
                    1 if q["is_store"] else 0,
                    q["zip_mtime"],
                    q["entry_count"],
                    pq[0],
                    pq[1],
                    q["uncompressed_size"],
                    pq[2],
                    it["mtime_ns"],
                    pq[3],
                )
                enriched.append({
                    **it,
                    "_q": q,
                    "_vt": vt_cmp,
                    "_has_ver": has_ver,
                    "_enabled": enabled,
                    "_kks": kks,
                    "_pq": pq,
                    "_score": score,
                })

            enriched.sort(key=lambda x: x["_score"], reverse=True)
            keeper = enriched[0]
            runner_up = enriched[1]
            reason = _explain_guid_winner(keeper, runner_up)

            valid_assets = [x["_q"]["asset_files"] for x in enriched if x["_q"]["asset_files"]]
            if len(valid_assets) >= 2:
                union_assets = set().union(*valid_assets)
                inter_assets = set.intersection(*valid_assets)
                overlap_ratio = (len(inter_assets) / len(union_assets)) if union_assets else 1.0
            else:
                overlap_ratio = 1.0

            authors = {(x.get("author") or "").strip().lower() for x in enriched if (x.get("author") or "").strip()}
            suspect_diff = (gl in DUMMY_GUIDS) or (overlap_ratio == 0.0 and len(authors) >= 2)
            low_overlap = (not suspect_diff) and (overlap_ratio < 0.3)
            has_ver_diff = len({(x["_has_ver"], x["_vt"]) for x in enriched}) > 1

            groups.append({
                "key": keeper["guid"],
                "kind": "guid_conflict",
                "keep": keeper["path"],
                "default_enabled": not suspect_diff,
                "suspect_different_mod": suspect_diff,
                "low_overlap": low_overlap,
                "has_version_diff": has_ver_diff,
                "recommend_reason": reason,
                "items": [
                    {
                        "path": it["path"],
                        "name": it["name"],
                        "version": it["version"],
                        "size": it["size"],
                        "valid": it["_q"]["valid"],
                        "format": ("STORE" if it["_q"]["is_store"] else "DEFLATE") if it["_q"]["entry_count"] else "",
                        "zip_date": it["_q"]["zip_date"],
                        "entry_count": it["_q"]["entry_count"],
                        "game": it.get("game", ""),
                        "kks_compat": it["_kks"] == 2,
                        "recommended_keep": it["path"] == keeper["path"],
                        "recommend_reason": reason if it["path"] == keeper["path"] else "",
                    }
                    for it in enriched
                ],
            })

        groups.sort(key=lambda g: (1 if g["suspect_different_mod"] else 0, 0 if g["has_version_diff"] else 1, g["key"].lower()))
        return {"scope": scope, "strategy": strategy, "groups": groups, "group_count": len(groups)}

    # 内容完全重复（Size + SHA256）
    if scope == "mods":
        root = Path(pc["mods_root"])
        exts = (".zipmod", ".zipmod_")
    elif scope in ("chara_f", "chara_m", "coordinate", "scene"):
        key_map = {
            "chara_f": "chara_female_dir",
            "chara_m": "chara_male_dir",
            "coordinate": "coordinate_dir",
            "scene": "scene_dir",
        }
        root = Path(pc[key_map[scope]])
        exts = (".png",)
    else:
        raise ToolError("bad_scope", f"不支持的去重范围：{scope}")

    if not root.is_dir():
        raise ToolError("dir_missing", f"目录不存在：{root}")

    found = _scan_files([root], exts)
    by_size: dict[int, list[tuple[str, int, int]]] = {}
    for rp, sz, mt in found:
        by_size.setdefault(sz, []).append((rp, sz, mt))

    size_dups = [grp for grp in by_size.values() if len(grp) > 1]
    by_hash: dict[str, list[tuple[str, int, int]]] = {}
    total = len(size_dups)
    for idx, grp in enumerate(size_dups, 1):
        if idx % 10 == 0:
            time.sleep(0)
        if progress_cb and (idx % 20 == 0 or idx == total):
            progress_cb(idx, max(total, 1), f"计算内容指纹 {idx}/{total}")
        for rp, sz, mt in grp:
            try:
                h = content_hash(Path(rp), method="full")
                by_hash.setdefault(h, []).append((rp, sz, mt))
            except OSError:
                continue

    groups = []
    for h, items in by_hash.items():
        if len(items) < 2:
            continue
        scored = []
        for it in items:
            rp, sz, mt = it
            en = 0 if rp.lower().endswith(".zipmod_") else 1
            pq = _path_quality(rp, fallback, root_dir=root)
            scored.append(((en, pq[0], pq[1], pq[2], pq[3], rp.lower()), it, pq, en))
        scored.sort(key=lambda x: x[0], reverse=True)
        keeper = scored[0][1]
        reason = _explain_content_winner(scored[0][2], scored[0][3], scored[1][2], scored[1][3])
        groups.append({
            "key": h[:16],
            "kind": "content_hash",
            "keep": keeper[0],
            "default_enabled": True,
            "suspect_different_mod": False,
            "low_overlap": False,
            "has_version_diff": False,
            "recommend_reason": reason,
            "items": [
                {
                    "path": it[0],
                    "name": Path(it[0]).name,
                    "version": "",
                    "size": it[1],
                    "valid": True,
                    "format": "",
                    "zip_date": "",
                    "entry_count": 0,
                    "game": "",
                    "kks_compat": False,
                    "recommended_keep": it[0] == keeper[0],
                    "recommend_reason": reason if it[0] == keeper[0] else "",
                }
                for _, it, _, _ in scored
            ],
        })
    return {"scope": scope, "strategy": strategy, "groups": groups, "group_count": len(groups)}


def apply_dedup(
    quarantine_paths: list[str],
    scope: str,
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    if not quarantine_paths:
        raise ToolError("nothing_selected", "未勾选任何待隔离文件")

    pc = cfg["paths"]
    allowed_roots = [
        Path(pc["mods_root"]),
        Path(pc["chara_female_dir"]),
        Path(pc["chara_male_dir"]),
        Path(pc["coordinate_dir"]),
        Path(pc["scene_dir"]),
    ]

    session = make_backup_session(f"dedup_{scope}", Path(cfg["paths"]["backup_root"]))
    quarantined: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    total = len(quarantine_paths)

    for idx, raw_p in enumerate(quarantine_paths, 1):
        src = Path(raw_p)
        if progress_cb:
            progress_cb(idx, total, f"安全隔离 {idx}/{total}：{src.name}")
        try:
            if not any(is_subpath(src, r) for r in allowed_roots):
                raise ToolError("path_outside_scope", f"拒绝隔离游戏库之外的文件：{src}")
            if not src.is_file():
                continue
            res = backup_and_quarantine(src, session, f"dedup_{scope}")
            if scope == "mods":
                db.delete_mod(src)
            else:
                db.delete_card(src)
            quarantined.append(res)
        except Exception as e:
            failed.append({"path": str(src), "error": str(e)})

    rep = {
        "scope": scope,
        "quarantined_count": len(quarantined),
        "failed_count": len(failed),
        "quarantined": quarantined,
        "failed": failed,
        "backup_session": str(session),
    }
    (session / "dedup_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    diagnostics.log_event(
        "organizer",
        logging.WARNING if failed else logging.INFO,
        f"去重隔离完成（scope={scope}）：隔离 {len(quarantined)}，失败 {len(failed)}",
        extra={"scope": scope, "quarantined": len(quarantined), "failed": len(failed)},
    )
    return rep
