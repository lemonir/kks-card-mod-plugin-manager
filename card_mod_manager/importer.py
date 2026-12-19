"""一键智能导入引擎：支持压缩包(zip/7z/rar/嵌套)、文件夹与散落文件混合预览与安全入库。"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import diagnostics
from .archives import ARCHIVE_EXTS, extract_archive
from .author_matcher import authors_equivalent, cluster_authors, match_existing_author
from .config import RUNTIME_DIR, resolve_bepinex_root, temp_root
from .index_db import IndexDB
from .parsers import (
    _sanitize_fallback_dir,
    compare_versions,
    extract_author_from_name,
    inspect_card,
    inspect_zipmod,
    read_thumbnail_bytes,
    resolve_author_folder,
    sanitize_folder_name,
)
from . import plugins as plugin_mgr
from .safety import (
    ToolError,
    backup_and_quarantine,
    backup_directory_filtered,
    content_hash,
    detect_running_processes,
    is_subpath,
    make_backup_session,
    safe_copy,
    safe_target,
    write_backup_meta,
)

ProgressCB = Callable[[int, int, str], None]

SKIP_DIR_TOKENS = ("/overlays/", "/materialeditor/")
SKIP_EXTS = {".txt", ".md", ".pdf", ".doc", ".docx", ".ini", ".cfg", ".xml", ".json", ".url", ".lnk"}


@dataclass
class ImportSession:
    session_id: str
    staging_dir: tempfile.TemporaryDirectory
    created_at: float
    items: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    existing_authors: dict[str, list[str]] = field(default_factory=dict)
    _item_map: dict[str, dict[str, Any]] = field(default_factory=dict)

    def cleanup(self) -> None:
        try:
            self.staging_dir.cleanup()
        except Exception:
            pass


_SESSIONS: dict[str, ImportSession] = {}
_SESS_LOCK = threading.RLock()


def _cleanup_expired_sessions(max_age_sec: int = 3600) -> None:
    now = time.time()
    with _SESS_LOCK:
        dead = [sid for sid, s in _SESSIONS.items() if now - s.created_at > max_age_sec]
        for sid in dead:
            _SESSIONS.pop(sid).cleanup()


def discard_session(session_id: str) -> bool:
    with _SESS_LOCK:
        sess = _SESSIONS.pop(session_id, None)
    if sess:
        sess.cleanup()
        return True
    return False


def get_session_thumb(session_id: str, item_id: str) -> bytes | None:
    with _SESS_LOCK:
        sess = _SESSIONS.get(session_id)
        item = sess._item_map.get(item_id) if sess else None
    if not item:
        return None
    p = Path(item["staging_path"])
    if not p.is_file():
        return None
    return read_thumbnail_bytes(p)


_GENERIC_SUBDIRS = {
    "chara", "female", "male", "chara_f", "chara_m", "coordinate", "coord", "clothes",
    "scene", "studio", "mods", "mod", "zipmod", "zipmods", "userdata", "abdata",
    "overlays", "materialeditor", "bepinex", "card", "cards",
    "キャラ", "キャラカード", "衣装", "服装", "角色", "角色卡", "服装卡",
    "场景", "场景卡", "本体", "おまけ", "bonus", "extra", "alt", "lite",
    "new", "old", "backup", "other", "misc", "files", "data", "textures",
    "texture", "hair", "top", "bot", "shoes", "acc", "accessories",
    "presets", "preset", "screenshots", "preview", "previews", "未分类", "_未分类",
}


def _hint_author_from_origin(origin: str) -> str | None:
    if not origin:
        return None
    return extract_author_from_name(Path(origin).name)


def _hint_author_from_rel_path(rel_path: str, existing_maps: list[dict[str, str]]) -> str | None:
    parts = [p for p in rel_path.replace("\\", "/").split("/")[:-1] if p and p != "."]
    for seg in reversed(parts):
        if seg.strip().lower() in _GENERIC_SUBDIRS:
            continue
        bracket_hit = extract_author_from_name(seg)
        if bracket_hit:
            return bracket_hit
        for amap in existing_maps:
            matched, _ = match_existing_author(seg, amap)
            if matched:
                return matched
    return None


def _should_skip_rel(rel_path: str, name: str) -> str | None:
    norm = "/" + rel_path.replace("\\", "/").lower().lstrip("/")
    for tok in SKIP_DIR_TOKENS:
        if tok in norm:
            return f"目录属于资源覆盖/插件配置（{tok.strip('/')}）"
    low = name.lower()
    if low.endswith(".zipmod.xltd"):
        return None
    ext = Path(low).suffix
    if ext in SKIP_EXTS:
        return f"非卡非 mod 文件（{ext}）"
    return None


def _target_root_for_kind(kind: str, cfg: dict[str, Any]) -> Path:
    pc = cfg["paths"]
    return {
        "zipmod": Path(pc["mods_import_target"]),
        "chara_f": Path(pc["chara_female_dir"]),
        "chara_m": Path(pc["chara_male_dir"]),
        "coordinate": Path(pc["coordinate_dir"]),
        "scene": Path(pc["scene_dir"]),
    }[kind]


def _xltd_valid(p: Path) -> tuple[bool, str]:
    try:
        with zipfile.ZipFile(p) as z:
            bad = z.testzip()
            if bad:
                return False, f"包内文件损坏：{bad}"
            if not any(n.lower().endswith("manifest.xml") for n in z.namelist()):
                return False, "包内缺少 manifest.xml"
        return True, ""
    except Exception as e:
        return False, f"下载未完成或压缩结构损坏 ({type(e).__name__})"


def _pick_group_dominant_author(
    group_prs: list[dict[str, Any]],
) -> tuple[list[str], str, bool] | None:
    """分析一组条目，选出可信主作者簇 → (簇内作者列表, 推断依据标签, 是否多作者冲突)。"""
    card_votes: list[str] = []
    mod_votes: list[str] = []
    origin_archive = ""

    for pr in group_prs:
        ptype = pr.get("type")
        if ptype == "card":
            cinfo = pr["cinfo"]
            if cinfo.get("author_source") in ("authordata", "card_info", "filename", "archive_hint"):
                au = (cinfo.get("author") or "").strip()
                if au:
                    card_votes.append(au)
        elif ptype == "zipmod":
            zinfo = pr["zinfo"]
            if not zinfo.get("parse_error") and zinfo.get("author_source") in ("manifest", "filename"):
                au = (zinfo.get("author") or "").strip()
                if au:
                    mod_votes.append(au)
        if not origin_archive:
            origin_archive = pr["cand"].get("origin_archive") or ""

    if card_votes:
        clusters = cluster_authors(card_votes)
        if len(clusters) == 1:
            return clusters[0], "同包卡片", False
        c0_set = set(clusters[0])
        top_count = sum(1 for a in card_votes if a in c0_set)
        if top_count >= 2 and top_count / len(card_votes) >= 0.75:
            return clusters[0], "同包多数卡片", False
        return None, "", True

    if mod_votes:
        clusters = cluster_authors(mod_votes)
        if len(clusters) == 1:
            return clusters[0], "同包 zipmod", False
        arc_author = extract_author_from_name(origin_archive) if origin_archive else None
        if arc_author:
            for cl in clusters:
                if any(authors_equivalent(arc_author, m) for m in cl):
                    return cl, "压缩包名与同包 zipmod", False
        c0_set = set(clusters[0])
        top_count = sum(1 for a in mod_votes if a in c0_set)
        if len(clusters) <= 2 and top_count / len(mod_votes) >= 0.75:
            return clusters[0], "同包多数 zipmod", False
        return None, "", True

    return None


def _resolve_cluster_target(
    cluster: list[str],
    kind: str,
    author_maps: dict[str, dict[str, str]],
    cfg: dict[str, Any],
) -> tuple[str, str, bool]:
    """根据主作者簇解析某类型的目标目录 → (folder, rep_author, matched_existing)。"""
    amap = author_maps.get(kind, {})
    for variant in cluster:
        m_dir, cross = match_existing_author(variant, amap)
        if m_dir:
            return m_dir, variant, cross or (m_dir.casefold() != variant.casefold())
    rep = cluster[0]
    folder, author_raw, _src = resolve_author_folder([(rep, "inferred_archive")], cfg, existing_map=amap)
    return folder, (author_raw or rep), False


def _infer_archive_authors(
    pre_results: list[dict[str, Any]],
    author_maps: dict[str, dict[str, str]],
    cfg: dict[str, Any],
) -> None:
    """两级同包作者聚类推断：先直接所在压缩包/子目录，再外层压缩包/顶层目录。"""
    for group_field in ("archive_group", "top_archive_group"):
        groups: dict[str, list[dict[str, Any]]] = {}
        for pr in pre_results:
            if pr.get("type") not in ("card", "zipmod"):
                continue
            gkey = pr["cand"].get(group_field) or ""
            if not gkey:
                continue
            groups.setdefault(gkey, []).append(pr)

        for gkey, g_prs in groups.items():
            picked = _pick_group_dominant_author(g_prs)
            if not picked:
                continue
            cluster, basis, has_conflict = picked
            if has_conflict:
                for pr in g_prs:
                    if pr.get("type") == "card" and pr["cinfo"].get("author_source") == "unclassified":
                        pr.setdefault("infer_note", "同包存在多位作者，未自动推断")
                    elif pr.get("type") == "zipmod" and not pr["zinfo"].get("parse_error") and pr["zinfo"].get("author_source") == "unclassified":
                        pr.setdefault("infer_note", "同包存在多位作者，未自动推断")
                continue

            # 同包等价作者在目标目录尚无已有目录时，统一到主簇代表目录，避免同一包拆成两个目录
            card_rep = next(
                (
                    pr["cinfo"]["author"]
                    for pr in g_prs
                    if pr.get("type") == "card"
                    and pr["cinfo"].get("author")
                    and pr["cinfo"]["author"] in cluster
                ),
                cluster[0],
            )
            ordered_cluster = [card_rep] + [c for c in cluster if c != card_rep]

            for pr in g_prs:
                ptype = pr.get("type")
                if ptype == "card":
                    cinfo = pr["cinfo"]
                    ctype = cinfo["card_type"]
                    if cinfo.get("author_source") == "unclassified":
                        folder, rep_author, matched_ex = _resolve_cluster_target(
                            ordered_cluster, ctype, author_maps, cfg
                        )
                        cinfo["folder_name"] = folder
                        cinfo["author"] = rep_author
                        cinfo["author_source"] = "inferred_archive"
                        pr["inferred_from"] = f"{rep_author}（{basis}）"
                        pr["author_matched_existing"] = matched_ex
                    elif not pr.get("author_matched_existing") and any(
                        authors_equivalent(cinfo.get("author", ""), v) for v in ordered_cluster
                    ):
                        # 同包卡片存在跨语言写法（如 Makise vs マキス）且库内尚未建立目录时统一
                        folder, _rep, matched_ex = _resolve_cluster_target(
                            ordered_cluster, ctype, author_maps, cfg
                        )
                        if folder != cinfo["folder_name"]:
                            cinfo["folder_name"] = folder
                            pr["author_matched_existing"] = matched_ex or True
                elif ptype == "zipmod":
                    zinfo = pr["zinfo"]
                    if zinfo.get("parse_error"):
                        continue
                    if zinfo.get("author_source") == "unclassified":
                        folder, rep_author, matched_ex = _resolve_cluster_target(
                            ordered_cluster, "zipmod", author_maps, cfg
                        )
                        zinfo["folder_name"] = folder
                        zinfo["author"] = rep_author
                        zinfo["author_source"] = "inferred_archive"
                        pr["inferred_from"] = f"{rep_author}（{basis}）"
                        pr["author_matched_existing"] = matched_ex


def preview_import(
    paths: list[str],
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
    preset_repo_url: str = "",
) -> dict[str, Any]:
    """拆包、扫描、识别、查重、版本对比与缺失 Mod 预估（纯只读预览）。"""
    _cleanup_expired_sessions()
    if not paths:
        raise ToolError("empty_input", "请先选择或拖入要导入的文件/压缩包/文件夹")

    staging = tempfile.TemporaryDirectory(prefix="kks_desk_imp_", dir=str(temp_root()))
    staging_root = Path(staging.name)

    try:
        candidates: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        total_inputs = len(paths)
        for idx, raw_p in enumerate(paths, 1):
            p = Path(raw_p)
            if progress_cb:
                progress_cb(idx, total_inputs, f"正在解包/扫描：{p.name}")
            if not p.exists():
                skipped.append({"name": p.name, "origin": str(p), "reason": "路径不存在"})
                continue
            if p.is_dir():
                dir_group = f"dir:{idx}:{p.name}"
                for f in sorted(p.rglob("*")):
                    if not f.is_file():
                        continue
                    if f.suffix.lower() in ARCHIVE_EXTS:
                        try:
                            candidates.extend(extract_archive(f, staging_root))
                        except ToolError as e:
                            skipped.append({"name": f.name, "origin": str(f), "reason": e.message})
                    else:
                        rel = f.relative_to(p).as_posix()
                        rel_dir = f.parent.relative_to(p).as_posix()
                        candidates.append({
                            "path": f,
                            "rel_path": rel,
                            "origin_archive": p.name,
                            "origin_chain": p.name,
                            "archive_group": f"{dir_group}/{rel_dir}",
                            "top_archive_group": dir_group,
                            "origin_group": dir_group,
                            "origin_label": p.name,
                            "origin_kind": "folder",
                            "origin_source_path": str(p),
                        })
            elif p.is_file():
                if p.suffix.lower() in ARCHIVE_EXTS:
                    try:
                        candidates.extend(
                            extract_archive(
                                p,
                                staging_root,
                                top_group_key=f"arc:{idx}:{p.name}",
                                top_origin_label=p.name,
                            )
                        )
                    except ToolError as e:
                        skipped.append({"name": p.name, "origin": str(p), "reason": e.message})
                else:
                    candidates.append({
                        "path": p,
                        "rel_path": p.name,
                        "origin_archive": "",
                        "origin_chain": "本地散落文件",
                        "archive_group": "",
                        "top_archive_group": "",
                        "origin_group": "local_files",
                        "origin_label": "本地散落文件",
                        "origin_kind": "file",
                        "origin_source_path": str(p),
                    })

        # 同批不同来源若出现同名压缩包/目录，用其父目录名消歧
        label_groups: dict[str, set[str]] = {}
        for c in candidates:
            label_groups.setdefault(c["origin_label"], set()).add(c["origin_group"])
        dup_labels = {lbl for lbl, gs in label_groups.items() if len(gs) > 1}
        if dup_labels:
            for c in candidates:
                if c["origin_label"] in dup_labels and c.get("origin_source_path"):
                    sp = Path(c["origin_source_path"])
                    if sp.parent and sp.parent.name:
                        c["origin_label"] = f"{sp.parent.name}/{c['origin_label']}"

        # 获取目标库已有作者名映射（用于大小写/跨语言对齐 & 前端自动补全）
        author_maps: dict[str, dict[str, str]] = {}
        existing_authors: dict[str, list[str]] = {}
        for kind in ("zipmod", "chara_f", "chara_m", "coordinate", "scene"):
            amap, alist = db.list_existing_authors(_target_root_for_kind(kind, cfg))
            author_maps[kind] = amap
            existing_authors[kind] = alist
        card_amaps = [author_maps[k] for k in ("chara_f", "chara_m", "coordinate", "scene")]

        total_c = len(candidates)
        if progress_cb:
            progress_cb(0, max(total_c, 1), f"共发现 {total_c} 个待识别文件，正在并行解析…")

        def _preparse(cand: dict[str, Any]) -> dict[str, Any]:
            f: Path = cand["path"]
            rel = cand["rel_path"]
            low = f.name.lower()
            norm_rel = "/" + rel.replace("\\", "/").lower().lstrip("/")

            if low.endswith((".dll", ".dll.disabled")):
                pinfo = plugin_mgr.inspect_plugin_dll(f)
                if not pinfo.get("is_pe"):
                    return {"type": "skip", "cand": cand, "reason": "非有效 PE/DLL 插件文件"}
                return {"type": "plugin", "cand": cand, "pinfo": pinfo}

            if "/bepinex/" in norm_rel and not low.endswith((".zipmod", ".zipmod_", ".zipmod.xltd")):
                return {"type": "bepinex_bundle", "cand": cand, "rel_path": rel}

            skip_reason = _should_skip_rel(rel, f.name)
            if skip_reason:
                return {"type": "skip", "cand": cand, "reason": skip_reason}

            is_xltd = low.endswith(".zipmod.xltd")
            is_mod = low.endswith((".zipmod", ".zipmod_"))
            if is_xltd:
                base_name = f.name[:-5]
                if f.with_name(base_name).exists():
                    return {"type": "skip", "cand": cand, "reason": "同名 .zipmod 已存在（下载残留）"}
                ok, why = _xltd_valid(f)
                if not ok:
                    return {"type": "xltd_err", "cand": cand, "name": base_name, "why": why, "size": f.stat().st_size}
                zinfo = inspect_zipmod(f, cfg, verify_zip=False, existing_map=author_maps["zipmod"])
                return {
                    "type": "zipmod",
                    "cand": cand,
                    "name": base_name,
                    "zinfo": zinfo,
                    "author_matched_existing": bool(
                        zinfo["author"] and zinfo["folder_name"].casefold() != zinfo["author"].casefold()
                    ),
                }
            if is_mod:
                zinfo = inspect_zipmod(f, cfg, verify_zip=False, existing_map=author_maps["zipmod"])
                return {
                    "type": "zipmod",
                    "cand": cand,
                    "name": f.name,
                    "zinfo": zinfo,
                    "author_matched_existing": bool(
                        zinfo["author"] and zinfo["folder_name"].casefold() != zinfo["author"].casefold()
                    ),
                }
            if low.endswith((".png", ".jpg", ".jpeg")):
                hint = _hint_author_from_origin(cand["origin_archive"]) or _hint_author_from_rel_path(rel, card_amaps)
                cinfo = inspect_card(f, cfg, include_deps=True, hint_author=hint)
                if cinfo["card_type"] == "other":
                    return {"type": "skip", "cand": cand, "reason": "普通图片，非游戏卡片"}
                ctype = cinfo["card_type"]
                matched_existing = False
                if cinfo["author_source"] != "unclassified":
                    m_dir, cross = match_existing_author(cinfo["folder_name"], author_maps[ctype])
                    if m_dir:
                        matched_existing = cross or (m_dir.casefold() != (cinfo["author"] or "").casefold())
                        cinfo["folder_name"] = m_dir
                return {
                    "type": "card",
                    "cand": cand,
                    "cinfo": cinfo,
                    "author_matched_existing": matched_existing,
                }
            return {"type": "skip", "cand": cand, "reason": "非卡片非 zipmod"}

        pre_results: list[dict[str, Any]] = []
        if candidates:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for idx, pr in enumerate(ex.map(_preparse, candidates), 1):
                    pre_results.append(pr)
                    if progress_cb and (idx % 20 == 0 or idx == total_c):
                        progress_cb(idx, total_c, f"解析识别 {idx}/{total_c}")

        # Pass 2：同压缩包/同目录作者聚类推断（先直接归属包，再外层归属包）
        _infer_archive_authors(pre_results, author_maps, cfg)

        # 收集同来源组的 BepInEx 附属文件，准备挂靠到同组首个插件条目
        bep_bundles_by_origin: dict[str, list[dict[str, Any]]] = {}
        plugin_origin_groups = {
            pr["cand"]["origin_group"]
            for pr in pre_results
            if pr.get("type") == "plugin"
        }
        for pr in pre_results:
            if pr.get("type") != "bepinex_bundle":
                continue
            cand = pr["cand"]
            og = cand["origin_group"]
            if og not in plugin_origin_groups:
                skipped.append({"name": cand["path"].name, "origin": cand["origin_chain"], "reason": "BepInEx 附属文件（未发现对应插件 DLL）"})
                continue
            rel_norm = "/" + pr["rel_path"].replace("\\", "/").lstrip("/")
            idx_b = rel_norm.lower().find("/bepinex/")
            sub_rel = rel_norm[idx_b + len("/bepinex/") :] if idx_b >= 0 else pr["rel_path"].replace("\\", "/").lstrip("/")
            bep_bundles_by_origin.setdefault(og, []).append({
                "staging_path": str(cand["path"]),
                "rel_path": sub_rel,
                "skip_if_exists": sub_rel.lower().startswith("config/"),
            })

        bep_root = resolve_bepinex_root(cfg)
        plugin_links = plugin_mgr.load_plugin_links()
        plugin_catalog = plugin_mgr._load_catalog()
        preset_slug, preset_norm_url = plugin_mgr.normalize_github_url(preset_repo_url, strict=False) if preset_repo_url else ("", "")

        items: list[dict[str, Any]] = []
        seen_batch_guids: dict[str, str] = {}
        seen_batch_shaders: dict[str, dict[str, str]] = {}
        seen_batch_shas: dict[str, str] = {}

        for pr in pre_results:
            cand = pr["cand"]
            f = cand["path"]
            ptype = pr["type"]

            if ptype == "bepinex_bundle":
                continue

            if ptype == "skip":
                skipped.append({"name": f.name, "origin": cand["origin_chain"], "reason": pr["reason"]})
                continue

            if ptype == "plugin":
                pinfo = pr["pinfo"]
                # 若源文件不在 staging_root 内（如单文件上传或 GitHub 下载临时文件），拷入 staging_root 以确保 apply_import 时仍存在
                staged_f = f
                if not is_subpath(f, staging_root):
                    stage_dir = staging_root / "plugins_stage" / uuid.uuid4().hex[:8]
                    stage_dir.mkdir(parents=True, exist_ok=True)
                    staged_f = stage_dir / f.name
                    shutil.copy2(f, staged_f)

                rel_posix = cand["rel_path"].replace("\\", "/").lstrip("/")
                rel_low = rel_posix.lower()
                if "/bepinex/" in ("/" + rel_low):
                    idx_b = ("/" + rel_low).find("/bepinex/")
                    plugin_rel = rel_posix[idx_b + len("/bepinex/") - 1 :].lstrip("/")
                elif rel_low.startswith(("plugins/", "patchers/")):
                    plugin_rel = rel_posix
                else:
                    hit_rel = plugin_mgr._find_existing_dll_rel(bep_root, f.name) if (bep_root and bep_root.is_dir()) else ""
                    plugin_rel = hit_rel or f"plugins/{f.name}"

                if preset_norm_url:
                    repo_slug, repo_url, repo_source = preset_slug, preset_norm_url, "preset"
                else:
                    repo_slug, repo_url, repo_source = plugin_mgr.resolve_plugin_repo(
                        plugin_rel,
                        f.name,
                        embedded_slug=pinfo.get("embedded_repo_slug") or "",
                        links=plugin_links,
                        catalog=plugin_catalog,
                    )

                new_ver = pinfo.get("version") or ""
                existing_ver = ""
                existing_path_str = ""
                status = "import"
                selected = True
                is_downgrade = False
                will_replace = False
                conflict_info = None
                reason = f"新插件入库 → {plugin_rel}"

                if bep_root and bep_root.is_dir():
                    cand_dst = bep_root / plugin_rel
                    if not cand_dst.is_file() and cand_dst.suffix.lower() == ".dll":
                        dis = cand_dst.with_name(cand_dst.name + ".disabled")
                        if dis.is_file():
                            cand_dst = dis
                    if cand_dst.is_file():
                        existing_path_str = str(cand_dst)
                        old_info = plugin_mgr.inspect_plugin_dll(cand_dst)
                        existing_ver = old_info.get("version") or ""
                        same_sz = old_info.get("size") == pinfo.get("size")
                        same_hash = False
                        if same_sz:
                            try:
                                same_hash = content_hash(staged_f) == content_hash(cand_dst)
                            except OSError:
                                same_hash = False
                        if same_hash:
                            status = "duplicate"
                            selected = False
                            reason = f"本地已存在完全相同的插件（{plugin_rel}）"
                        else:
                            cmp_res = compare_versions(new_ver, existing_ver) if (new_ver and existing_ver) else "changed"
                            if cmp_res == "downgrade":
                                status = "version_conflict"
                                selected = False
                                is_downgrade = True
                                reason = f"包内版本较旧（{existing_ver} → {new_ver}），默认防降级保护"
                                conflict_info = {
                                    "existing_path": existing_path_str,
                                    "existing_version": existing_ver,
                                    "new_version": new_ver,
                                    "cmp": "downgrade",
                                }
                            else:
                                will_replace = True
                                ver_note = f"{existing_ver or '未知'} → {new_ver or '未知'}"
                                reason = f"将先备份 BepInEx 再更新替换（{ver_note}）"

                bundles = bep_bundles_by_origin.pop(cand["origin_group"], [])
                items.append({
                    "id": uuid.uuid4().hex[:10],
                    "kind": "plugin",
                    "name": f.name,
                    "display_name": pinfo.get("display_name") or f.name,
                    "staging_path": str(staged_f),
                    "origin": cand["origin_chain"],
                    "origin_group": cand["origin_group"],
                    "origin_label": cand["origin_label"],
                    "origin_kind": cand["origin_kind"],
                    "rel_path": cand["rel_path"],
                    "size": pinfo.get("size") or f.stat().st_size,
                    "status": status,
                    "selected": selected,
                    "reason": reason,
                    "folder": plugin_rel,
                    "plugin_rel_path": plugin_rel,
                    "repo_slug": repo_slug,
                    "repo_url": repo_url,
                    "repo_source": repo_source,
                    "author": pinfo.get("company") or "",
                    "author_source": "plugin",
                    "inferred_from": "",
                    "author_matched_existing": False,
                    "guid": "",
                    "version": new_ver,
                    "existing_version": existing_ver,
                    "existing_path": existing_path_str,
                    "is_downgrade": is_downgrade,
                    "will_replace": will_replace,
                    "conflict": conflict_info,
                    "bundle_files": bundles,
                    "mod_count": 0,
                    "missing_mods": [],
                    "missing_count": 0,
                })
                continue

            if ptype == "xltd_err":
                items.append({
                    "id": uuid.uuid4().hex[:10],
                    "kind": "zipmod",
                    "name": pr["name"],
                    "display_name": pr["name"],
                    "staging_path": str(f),
                    "origin": cand["origin_chain"],
                    "origin_group": cand["origin_group"],
                    "origin_label": cand["origin_label"],
                    "origin_kind": cand["origin_kind"],
                    "rel_path": cand["rel_path"],
                    "size": pr["size"],
                    "status": "error",
                    "selected": False,
                    "reason": pr["why"],
                    "folder": "",
                    "author": "",
                    "author_source": "error",
                    "inferred_from": "",
                    "author_matched_existing": False,
                    "guid": "",
                    "version": "",
                })
                continue

            if ptype == "zipmod":
                target_filename = pr["name"]
                zinfo = pr["zinfo"]
                item_id = uuid.uuid4().hex[:10]
                if zinfo["parse_error"]:
                    items.append({
                        "id": item_id,
                        "kind": "zipmod",
                        "name": target_filename,
                        "display_name": target_filename,
                        "staging_path": str(f),
                        "origin": cand["origin_chain"],
                        "origin_group": cand["origin_group"],
                        "origin_label": cand["origin_label"],
                        "origin_kind": cand["origin_kind"],
                        "rel_path": cand["rel_path"],
                        "size": zinfo["size"],
                        "status": "error",
                        "selected": False,
                        "reason": zinfo["parse_error"],
                        "folder": zinfo["folder_name"],
                        "author": zinfo["author"],
                        "author_source": zinfo.get("author_source", "error"),
                        "inferred_from": "",
                        "author_matched_existing": False,
                        "guid": "",
                        "version": "",
                    })
                    continue

                guid = zinfo["guid"]
                gl = zinfo["guid_lower"]
                ver = zinfo["version"]
                status = "import"
                selected = True
                if zinfo["author_source"] == "inferred_archive" and pr.get("inferred_from"):
                    reason = f"新入库（由{pr['inferred_from']}推断作者 → {zinfo['folder_name']}）"
                elif pr.get("author_matched_existing") and zinfo["folder_name"] != zinfo["author"]:
                    reason = f"新入库（按 {zinfo['author_source']} 识别 {zinfo['author']} → 已对齐库目录 {zinfo['folder_name']}）"
                elif pr.get("infer_note"):
                    reason = f"新入库（{pr['infer_note']}）"
                else:
                    reason = f"新入库（按 {zinfo['author_source']} 识别作者）"
                conflict_info: dict[str, Any] | None = None

                if gl and gl in seen_batch_guids:
                    status = "dup_in_batch"
                    selected = False
                    reason = f"本批重复 GUID（已保留 {seen_batch_guids[gl]}）"
                else:
                    hits = db.lookup_mod_by_guid(guid) if gl else []
                    if hits:
                        h0 = hits[0]
                        same_size = h0["size"] == zinfo["size"]
                        same_ver = (h0["version"] or "").strip() == ver
                        is_exact = False
                        if same_size:
                            try:
                                if content_hash(f) == db.get_or_compute_mod_hash(h0["path"]):
                                    is_exact = True
                            except OSError:
                                is_exact = same_ver
                        if is_exact or (same_size and same_ver):
                            status = "duplicate"
                            selected = False
                            reason = f"库内已有相同版本（{h0['path']}）"
                        else:
                            cmp_res = compare_versions(ver, h0["version"])
                            status = "version_conflict"
                            selected = False
                            label = {"upgrade": "新版本可升级", "downgrade": "包内版本较旧", "changed": "同 GUID 内容变更", "same": "同版本号但内容不同"}[cmp_res]
                            reason = f"{label}：{h0['version'] or '未知'} → {ver or '未知'}"
                            conflict_info = {
                                "existing_path": h0["path"],
                                "existing_version": h0["version"],
                                "new_version": ver,
                                "existing_size": h0["size"],
                                "cmp": cmp_res,
                            }
                    else:
                        size_hits = db.lookup_mods_by_size(zinfo["size"])
                        if size_hits:
                            my_h = content_hash(f)
                            for sh in size_hits:
                                try:
                                    if db.get_or_compute_mod_hash(sh["path"]) == my_h:
                                        status = "duplicate"
                                        selected = False
                                        reason = f"内容指纹完全相同（{sh['path']}）"
                                        break
                                except OSError:
                                    continue

                incoming_shaders: list[str] = zinfo.get("shaders") or []
                incoming_unity = (zinfo.get("unity_version") or "").strip()
                if status == "import" and incoming_shaders:
                    db_shader_hits = db.lookup_mods_by_shaders(incoming_shaders, exclude_guid_lower=gl)
                    colliding_shaders: list[str] = []
                    seen_col_lower: set[str] = set()
                    existing_mods_map: dict[str, dict[str, str]] = {}
                    in_batch_map: dict[str, dict[str, str]] = {}
                    for sname in incoming_shaders:
                        sl = sname.strip().lower()
                        if not sl:
                            continue
                        hit_list = db_shader_hits.get(sl) or []
                        batch_hit = seen_batch_shaders.get(sl)
                        if batch_hit and (not gl or batch_hit.get("guid_lower") != gl):
                            in_batch_map.setdefault(
                                batch_hit["name"],
                                {
                                    "name": batch_hit["name"],
                                    "guid": batch_hit.get("guid", ""),
                                    "unity_version": batch_hit.get("unity_version", ""),
                                    "in_batch": "1",
                                },
                            )
                            if sl not in seen_col_lower:
                                seen_col_lower.add(sl)
                                colliding_shaders.append(sname)
                        if hit_list:
                            if sl not in seen_col_lower:
                                seen_col_lower.add(sl)
                                colliding_shaders.append(sname)
                            for hm in hit_list:
                                existing_mods_map.setdefault(
                                    hm["path"],
                                    {
                                        "path": hm["path"],
                                        "name": hm["name"],
                                        "guid": hm.get("guid", ""),
                                        "version": hm.get("version", ""),
                                        "unity_version": hm.get("unity_version", ""),
                                    },
                                )
                    if colliding_shaders:
                        status = "shader_conflict"
                        selected = False
                        existing_mods = list(existing_mods_map.values())
                        in_batch_mods = list(in_batch_map.values())
                        all_targets = existing_mods + in_batch_mods
                        first_t = all_targets[0]
                        sample_s = ", ".join(colliding_shaders[:3])
                        if len(colliding_shaders) > 3:
                            sample_s += f" 等 {len(colliding_shaders)} 个"
                        target_label = first_t["name"]
                        if first_t.get("guid"):
                            target_label += f" (GUID: {first_t['guid']})"
                        ver_warn = ""
                        has_kks_target = any(
                            str(t.get("unity_version", "")).startswith("2019.")
                            or "exclusive kks" in str(t.get("path", "")).lower()
                            for t in all_targets
                        )
                        if incoming_unity.startswith("5.") and has_kks_target:
                            ver_warn = f"（旧版 Unity {incoming_unity} 着色器会覆盖销毁 KKS 原生着色器，强烈建议跳过）"
                        elif incoming_unity and first_t.get("unity_version") and incoming_unity != first_t.get("unity_version"):
                            ver_warn = f"（Unity 版本差异：{incoming_unity} vs {first_t['unity_version']}）"
                        reason = f"同名着色器冲突：{sample_s} → 与 {target_label} 撞车{ver_warn}"
                        conflict_info = {
                            "type": "shader_conflict",
                            "colliding_shaders": colliding_shaders,
                            "incoming_unity": incoming_unity,
                            "existing_mods": existing_mods,
                            "in_batch": in_batch_mods,
                        }

                if status == "import":
                    if gl:
                        seen_batch_guids[gl] = target_filename
                    if incoming_shaders:
                        for sname in incoming_shaders:
                            sl = sname.strip().lower()
                            if sl and sl not in seen_batch_shaders:
                                seen_batch_shaders[sl] = {
                                    "name": target_filename,
                                    "guid": guid,
                                    "guid_lower": gl,
                                    "unity_version": incoming_unity,
                                }
                    dst_probe = _target_root_for_kind("zipmod", cfg) / zinfo["folder_name"] / target_filename
                    if dst_probe.exists():
                        reason += "（目标同名不同 GUID，将自动加序号）"

                items.append({
                    "id": item_id,
                    "kind": "zipmod",
                    "name": target_filename,
                    "display_name": zinfo["mod_name"] or target_filename,
                    "staging_path": str(f),
                    "origin": cand["origin_chain"],
                    "origin_group": cand["origin_group"],
                    "origin_label": cand["origin_label"],
                    "origin_kind": cand["origin_kind"],
                    "rel_path": cand["rel_path"],
                    "size": zinfo["size"],
                    "status": status,
                    "selected": selected,
                    "reason": reason,
                    "folder": zinfo["folder_name"],
                    "author": zinfo["author"],
                    "author_source": zinfo["author_source"],
                    "inferred_from": pr.get("inferred_from", ""),
                    "author_matched_existing": bool(pr.get("author_matched_existing")),
                    "guid": guid,
                    "guid_lower": gl,
                    "version": ver,
                    "shaders": incoming_shaders,
                    "unity_version": incoming_unity,
                    "conflict": conflict_info,
                    "mod_count": 0,
                    "missing_mods": [],
                    "missing_count": 0,
                })
                continue

            if ptype == "card":
                cinfo = pr["cinfo"]
                ctype = cinfo["card_type"]
                folder = cinfo["folder_name"]

                sha = cinfo["payload_sha256"]
                status = "import"
                selected = True
                if cinfo["author_source"] == "inferred_archive" and pr.get("inferred_from"):
                    reason = f"新入库（由{pr['inferred_from']}推断作者 → {folder}）"
                elif pr.get("author_matched_existing") and folder != cinfo["author"]:
                    reason = f"新入库（按 {cinfo['author_source']} 识别 {cinfo['author']} → 已对齐库目录 {folder}）"
                elif pr.get("infer_note"):
                    reason = f"新入库（{pr['infer_note']}）"
                else:
                    reason = f"新入库（按 {cinfo['author_source']} 识别作者）"
                if ctype == "scene":
                    reason = f"Studio 场景卡（{reason}）"

                if sha in seen_batch_shas:
                    status = "dup_in_batch"
                    selected = False
                    reason = f"本批重复卡片（已保留 {seen_batch_shas[sha]}）"
                else:
                    hits = db.lookup_card_by_sha(sha)
                    if hits:
                        status = "duplicate"
                        selected = False
                        reason = f"库内已有完全相同的卡片（{hits[0]['path']}）"
                    else:
                        seen_batch_shas[sha] = f.name
                        dst_probe = _target_root_for_kind(ctype, cfg) / folder / f.name
                        if dst_probe.exists():
                            reason += "（存在同名不同卡，将自动加序号）"

                items.append({
                    "id": uuid.uuid4().hex[:10],
                    "kind": ctype,
                    "name": f.name,
                    "display_name": cinfo["display_name"],
                    "game": cinfo["game"],
                    "staging_path": str(f),
                    "origin": cand["origin_chain"],
                    "origin_group": cand["origin_group"],
                    "origin_label": cand["origin_label"],
                    "origin_kind": cand["origin_kind"],
                    "rel_path": cand["rel_path"],
                    "size": cinfo["size"],
                    "status": status,
                    "selected": selected,
                    "reason": reason,
                    "folder": folder,
                    "author": cinfo["author"],
                    "author_source": cinfo["author_source"],
                    "inferred_from": pr.get("inferred_from", ""),
                    "author_matched_existing": bool(pr.get("author_matched_existing")),
                    "mod_ids": cinfo["mod_ids"],
                    "mod_count": len(cinfo["mod_ids"]),
                    "missing_mods": [],
                    "missing_count": 0,
                })

        # 计算每张卡在「已装索引 ∪ 本批勾选入库的 zipmod」后的缺失 Mod 状态
        installed_guids = db.all_installed_guids_lower()
        batch_guids = {
            it["guid_lower"]
            for it in items
            if it["kind"] == "zipmod" and it["selected"] and it.get("guid_lower")
        }
        available = installed_guids | batch_guids
        for it in items:
            mids = it.pop("mod_ids", None) or []
            if it["kind"] in ("chara_f", "chara_m", "coordinate", "scene") and mids:
                miss = [g for g in mids if g.lower() not in available]
                it["missing_mods"] = miss
                it["missing_count"] = len(miss)

        session_id = uuid.uuid4().hex[:12]
        sess = ImportSession(
            session_id=session_id,
            staging_dir=staging,
            created_at=time.time(),
            items=items,
            skipped=skipped,
            existing_authors=existing_authors,
            _item_map={it["id"]: it for it in items},
        )
        with _SESS_LOCK:
            _SESSIONS[session_id] = sess

        summary = {
            "total_items": len(items),
            "selected": sum(1 for it in items if it["selected"]),
            "zipmod": sum(1 for it in items if it["kind"] == "zipmod"),
            "chara_f": sum(1 for it in items if it["kind"] == "chara_f"),
            "chara_m": sum(1 for it in items if it["kind"] == "chara_m"),
            "coordinate": sum(1 for it in items if it["kind"] == "coordinate"),
            "scene": sum(1 for it in items if it["kind"] == "scene"),
            "plugin": sum(1 for it in items if it["kind"] == "plugin"),
            "conflicts": sum(1 for it in items if it["status"] == "version_conflict"),
            "shader_conflicts": sum(1 for it in items if it["status"] == "shader_conflict"),
            "duplicates": sum(1 for it in items if it["status"] in ("duplicate", "dup_in_batch")),
            "errors": sum(1 for it in items if it["status"] == "error"),
            "skipped": len(skipped),
        }
        origin_map: dict[str, dict[str, Any]] = {}
        for it in items:
            og = it.get("origin_group") or "local_files"
            if og not in origin_map:
                origin_map[og] = {
                    "key": og,
                    "label": it.get("origin_label") or it.get("origin") or "本地散落文件",
                    "kind": it.get("origin_kind") or "file",
                    "total": 0,
                    "importable": 0,
                    "selected": 0,
                    "kinds": {},
                }
            entry = origin_map[og]
            entry["total"] += 1
            if it["status"] == "import":
                entry["importable"] += 1
            if it["selected"]:
                entry["selected"] += 1
            entry["kinds"][it["kind"]] = entry["kinds"].get(it["kind"], 0) + 1
        origins = list(origin_map.values())

        return {
            "session_id": session_id,
            "summary": summary,
            "origins": origins,
            "items": items,
            "skipped": skipped,
            "existing_authors": existing_authors,
        }
    except Exception:
        staging.cleanup()
        raise


def apply_import(
    session_id: str,
    decisions: list[dict[str, Any]],
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """按用户预览确认的勾选与作者目录执行安全入库。"""
    with _SESS_LOCK:
        sess = _SESSIONS.get(session_id)
    if not sess:
        raise ToolError("session_expired", "导入预览会话已过期，请重新拖入文件预览")

    dec_map = {str(d["id"]): d for d in decisions}
    selected_items: list[tuple[dict[str, Any], str, dict[str, Any] | None]] = []
    fallback_dir = _sanitize_fallback_dir(cfg.get("authors", {}).get("fallback_dir", "_未分类"))
    for it in sess.items:
        d = dec_map.get(it["id"])
        sel = bool(d.get("selected", it["selected"])) if d is not None else bool(it["selected"])
        if not sel or it["status"] == "error":
            continue
        if it["kind"] == "plugin":
            raw_rel = ((d.get("plugin_rel_path") if d else None) or it.get("plugin_rel_path") or f"plugins/{it['name']}").strip()
            selected_items.append((it, raw_rel.replace("\\", "/").lstrip("/"), d))
            continue
        raw_folder = ((d.get("folder") if d else None) or it["folder"] or "").strip()
        if not raw_folder or raw_folder == fallback_dir:
            folder = fallback_dir
        else:
            folder = sanitize_folder_name(raw_folder)
        selected_items.append((it, folder, d))

    if not selected_items:
        raise ToolError("nothing_selected", "没有勾选任何待导入项")

    backup_root = Path(cfg["paths"]["backup_root"])
    has_conflict = any(it["status"] == "version_conflict" and it["kind"] != "plugin" for it, _, _ in selected_items)
    backup_session = make_backup_session("import_upgrade" if has_conflict else "import", backup_root) if has_conflict else None

    reserved: set[Path] = set()
    imported: list[dict[str, Any]] = []
    upgraded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    skipped_downgrades: list[dict[str, Any]] = []
    bound_links: list[dict[str, Any]] = []
    plugin_backup_session = ""

    plugin_entries = [(it, folder, d) for it, folder, d in selected_items if it["kind"] == "plugin"]
    if plugin_entries:
        bep_root = resolve_bepinex_root(cfg)
        if not bep_root or not bep_root.is_dir():
            raise ToolError("bepinex_missing", "未配置或未找到 BepInEx 目录，无法导入插件")
        danger = cfg.get("danger") or {}
        p_cfg = cfg.get("plugins") or {}
        if not danger.get("skip_game_process_check"):
            running = detect_running_processes(p_cfg.get("game_processes") or [])
            if running:
                raise ToolError("game_running", f"检测到游戏正在运行（{', '.join(running)}），请先关闭游戏再导入插件")

        needs_bep_backup = False
        for _it, rel_s, _d in plugin_entries:
            dst_probe = bep_root / rel_s
            if dst_probe.exists() or (dst_probe.suffix.lower() == ".dll" and dst_probe.with_name(dst_probe.name + ".disabled").exists()):
                needs_bep_backup = True
                break
        if needs_bep_backup and not danger.get("skip_pre_update_backup"):
            psess = make_backup_session(
                "bepinex_import",
                backup_root,
                meta={"kind": "bepinex_snapshot", "summary": "导入替换插件前的 BepInEx 备份"},
            )
            plugin_backup_session = str(psess)
            bstats = backup_directory_filtered(
                bep_root,
                psess / "BepInEx",
                p_cfg.get("bepinex_backup_excludes") or [],
                progress_cb=progress_cb,
            )
            write_backup_meta(
                psess,
                {
                    "tag": "bepinex_import",
                    "kind": "bepinex_snapshot",
                    "summary": "导入替换插件前的 BepInEx 备份",
                    "backup_stats": bstats,
                },
            )

    total = len(selected_items)
    try:
        for idx, (it, folder, dec) in enumerate(selected_items, 1):
            src = Path(it["staging_path"])
            if progress_cb:
                progress_cb(idx, total, f"导入 {idx}/{total}：{it['name']}")
            try:
                if it["kind"] == "plugin":
                    bep_root = resolve_bepinex_root(cfg)
                    assert bep_root is not None
                    if not folder or ".." in Path(folder).parts:
                        raise ToolError("invalid_path", f"非法插件相对路径：{folder}")
                    dst = bep_root / folder
                    if not is_subpath(dst, bep_root):
                        raise ToolError("invalid_path", f"插件路径越界：{folder}")

                    if not dst.exists() and dst.suffix.lower() == ".dll":
                        dis = dst.with_name(dst.name + ".disabled")
                        if dis.exists():
                            dst = dis

                    danger = cfg.get("danger") or {}
                    if dst.is_file() and not danger.get("allow_plugin_downgrade"):
                        old_v = plugin_mgr.inspect_plugin_dll(dst).get("version") or ""
                        new_v = it.get("version") or ""
                        if old_v and new_v and compare_versions(new_v, old_v) == "downgrade":
                            skipped_downgrades.append({
                                "name": it["name"],
                                "rel_path": folder,
                                "existing_version": old_v,
                                "incoming_version": new_v,
                            })
                            continue

                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    if dst.stat().st_size != src.stat().st_size:
                        raise ToolError("copy_size_mismatch", f"插件写入校验失败：{folder}")

                    for bf in it.get("bundle_files") or []:
                        b_src = Path(bf["staging_path"])
                        b_rel = str(bf["rel_path"]).replace("\\", "/").lstrip("/")
                        if not b_rel or ".." in Path(b_rel).parts or not b_src.is_file():
                            continue
                        b_dst = bep_root / b_rel
                        if not is_subpath(b_dst, bep_root):
                            continue
                        if bf.get("skip_if_exists") and b_dst.exists():
                            continue
                        b_dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(b_src, b_dst)

                    raw_repo = ((dec.get("repo_url") if dec else None) if dec and "repo_url" in dec else it.get("repo_url")) or ""
                    raw_repo = str(raw_repo).strip()
                    if raw_repo:
                        link_res = plugin_mgr.set_plugin_repo_link(folder, raw_repo, scope="rel_path")
                        bound_links.append(link_res)

                    imported.append({
                        "kind": "plugin",
                        "name": it["name"],
                        "folder": folder,
                        "destination": str(dst),
                        "repo_url": raw_repo,
                        "upgraded": bool(it.get("will_replace")),
                    })
                    continue

                if it["status"] == "version_conflict" and it.get("conflict"):
                    assert backup_session is not None
                    old_path = Path(it["conflict"]["existing_path"])
                    if old_path.is_file():
                        qres = backup_and_quarantine(
                            old_path,
                            backup_session,
                            f"upgraded_to_{it.get('version') or 'new'}",
                        )
                        db.delete_mod(old_path)
                        upgraded.append(qres)

                target_root = _target_root_for_kind(it["kind"], cfg)
                dst = safe_target(target_root / folder, it["name"], reserved=reserved)
                reserved.add(dst)
                safe_copy(src, dst, verify_size=True)

                if it["kind"] == "zipmod":
                    db.upsert_mod(dst, cfg)
                else:
                    db.upsert_card(dst, cfg)

                imported.append({
                    "kind": it["kind"],
                    "name": it["name"],
                    "folder": folder,
                    "destination": str(dst),
                    "upgraded": it["status"] == "version_conflict",
                })
            except Exception as e:
                failed.append({"name": it["name"], "error": str(e)})

        rep_dir = backup_session if backup_session else (Path(plugin_backup_session) if plugin_backup_session else (RUNTIME_DIR / "reports"))
        rep_dir.mkdir(parents=True, exist_ok=True)
        report_path = safe_target(rep_dir, f"import_{session_id}.json")
        report_payload = {
            "session_id": session_id,
            "imported_count": len(imported),
            "upgraded_count": len(upgraded),
            "failed_count": len(failed),
            "skipped_downgrades": skipped_downgrades,
            "bound_links": bound_links,
            "imported": imported,
            "upgraded": upgraded,
            "failed": failed,
        }
        report_path.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        diagnostics.log_event(
            "importer",
            logging.WARNING if failed else logging.INFO,
            f"导入执行完成：入库 {len(imported)}，升级 {len(upgraded)}，失败 {len(failed)}",
            extra={
                "session_id": session_id,
                "imported": len(imported),
                "upgraded": len(upgraded),
                "failed": len(failed),
                "skipped_downgrades": len(skipped_downgrades),
            },
        )
        return {
            **report_payload,
            "report_path": str(report_path),
            "backup_session": str(backup_session) if backup_session else "",
            "plugin_backup_session": plugin_backup_session,
        }
    finally:
        discard_session(session_id)
