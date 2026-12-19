"""服装卡智能重命名与真名推断（无损仅改文件名，支持一键撤销）。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import diagnostics
from .safety import ToolError, is_subpath, make_backup_session

if TYPE_CHECKING:
    from .index_db import IndexDB

ProgressCB = Callable[[int, int, str], None]

REPORT_FILENAME = "coord_rename_report.json"

_GENERIC_COORD_STEM_RE = re.compile(
    r"^(?:(?:kk|koikatu|kks)[_-]?coord[_-]?e?[_-]?[fm]?_\d+|\d{8,})$",
    re.IGNORECASE,
)

_PLACEHOLDER_NAMES = {
    "",
    "coordinate",
    "コーディネート",
    "coord",
    "default",
    "unnamed",
    "clothes",
    "服装",
    "無題",
    "コーデ",
    "outfit",
    "none",
    "null",
    "new",
    "test",
    "名称未設定",
}

_COMMON_PACK_RE = re.compile(
    r"(nail|eyelash|eyebrow|tattoo|overlay|shader|materialeditor|collider|uncensor|"
    r"body|skin|hair|head|face|sock|stocking|panty|panties|bra\b|shoe|heel|stiletto|"
    r"glass|choker|accessor|pack\b|collection|blendshape|pasties|thong|glove)",
    re.IGNORECASE,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")

_WIN_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")
_HASH_SUFFIX_RE = re.compile(r"__[0-9a-f]{8,16}$", re.IGNORECASE)
_LEADING_TAG_RE = re.compile(r"^(?:\[[^\]]{1,40}\]|\([^)]{1,40}\))\s*")
_TRAILING_VER_RE = re.compile(r"(?:\s+v?\d+(?:\.\d+)*[a-z]?|\s+rev\d+|\s+r\d+)$", re.IGNORECASE)
_GUID_LIKE_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}$")

_UNCLASSIFIED_FOLDERS = {"", "_未分类", "unclassified"}
_COMMON_MOD_FREQ_THRESHOLD = 25


def is_generic_coord_filename(filename: str) -> bool:
    stem = Path(filename).stem.strip()
    return bool(_GENERIC_COORD_STEM_RE.match(stem))


def is_meaningful_coord_name(name: str | None) -> bool:
    s = str(name or "").strip()
    if not s:
        return False
    low = s.lower()
    if low in _PLACEHOLDER_NAMES:
        return False
    if _GENERIC_COORD_STEM_RE.match(s):
        return False
    if s.isdigit():
        return False
    return True


def sanitize_filename_stem(raw: str | None, max_len: int = 80) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    s = _ILLEGAL_CHARS_RE.sub(" ", s)
    s = _WHITESPACE_RE.sub(" ", s).strip()
    s = s.strip(". ")
    if not s:
        return ""
    if max_len > 0 and len(s) > max_len:
        s = s[:max_len].strip(". ")
    if s.upper() in _WIN_RESERVED:
        s = f"_{s}"
    return s


def _strip_mod_affixes(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    while True:
        low = s.lower()
        if low.endswith(".zipmod"):
            s = s[: -len(".zipmod")].strip()
        elif low.endswith(".zip"):
            s = s[: -len(".zip")].strip()
        else:
            break
    s = _HASH_SUFFIX_RE.sub("", s).strip()
    while True:
        nxt = _LEADING_TAG_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = _TRAILING_VER_RE.sub("", s).strip()
    s = s.strip("_- ")
    return s


def clean_mod_outfit_name(mod_name: str, filename: str, author: str = "") -> str:
    clean_mn = _strip_mod_affixes(mod_name)
    clean_fn = _strip_mod_affixes(filename)

    # 仅保留合法文件名字符，避免标签清理后残留非法符号
    clean_mn = sanitize_filename_stem(clean_mn)
    clean_fn = sanitize_filename_stem(clean_fn)

    mn_cjk = bool(_CJK_RE.search(clean_mn))
    fn_cjk = bool(_CJK_RE.search(clean_fn))
    if mn_cjk and not fn_cjk:
        return clean_mn
    if fn_cjk and not mn_cjk:
        return clean_fn

    if clean_mn and not _GUID_LIKE_RE.match(clean_mn):
        return clean_mn
    if clean_fn:
        return clean_fn
    return clean_mn


def build_coord_mod_freq(conn: Any) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT cd.mod_guid_lower, COUNT(*) AS cnt
        FROM card_deps cd
        JOIN cards c ON c.path = cd.card_path
        WHERE c.card_type = 'coordinate' AND cd.mod_guid_lower != ''
        GROUP BY cd.mod_guid_lower
        """
    ).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def infer_coord_name(
    card_row: dict[str, Any],
    resolved_mods: list[dict[str, Any]],
    total_dep_count: int,
    mod_freq: dict[str, int],
) -> dict[str, Any]:
    # 构造去重候选列表（最多 8 个）
    seen_labels: set[str] = set()
    candidates: list[dict[str, Any]] = []
    enriched: list[tuple[bool, int, str, dict[str, Any]]] = []
    for m in resolved_mods:
        mn = str(m.get("mod_name") or "")
        fn = str(m.get("name") or "")
        gl = str(m.get("guid_lower") or "").lower()
        freq = mod_freq.get(gl, 0)
        is_common = freq >= _COMMON_MOD_FREQ_THRESHOLD or bool(_COMMON_PACK_RE.search(f"{mn} {fn}"))
        label = clean_mod_outfit_name(mn, fn, str(m.get("author") or ""))
        if not label:
            continue
        enriched.append((is_common, freq, label, m))

    enriched.sort(key=lambda t: (t[0], t[1], t[2].casefold()))
    for is_common, _freq, label, m in enriched:
        key = label.casefold()
        if key in seen_labels:
            continue
        seen_labels.add(key)
        candidates.append({
            "label": label,
            "mod_name": str(m.get("mod_name") or ""),
            "filename": str(m.get("name") or ""),
            "guid": str(m.get("guid") or ""),
            "author": str(m.get("author") or ""),
            "is_common": is_common,
        })
        if len(candidates) >= 8:
            break

    # Tier 1: 卡片内置名
    disp = str(card_row.get("display_name") or "").strip()
    if is_meaningful_coord_name(disp):
        suggested = sanitize_filename_stem(disp)
        if suggested:
            return {
                "tier": "internal",
                "source_label": "internal",
                "suggested_name": suggested,
                "matched_mod": None,
                "candidates": candidates,
            }

    # Tier 2: 专属主套装 Mod 反推
    if len(resolved_mods) == 1 and total_dep_count <= 2:
        m = resolved_mods[0]
        cleaned = clean_mod_outfit_name(
            str(m.get("mod_name") or ""),
            str(m.get("name") or ""),
            str(m.get("author") or ""),
        )
        if cleaned and is_meaningful_coord_name(cleaned):
            return {
                "tier": "mod",
                "source_label": "mod_single",
                "suggested_name": cleaned,
                "matched_mod": {
                    "guid": str(m.get("guid") or ""),
                    "mod_name": str(m.get("mod_name") or ""),
                    "filename": str(m.get("name") or ""),
                    "author": str(m.get("author") or ""),
                },
                "candidates": candidates,
            }
    elif len(resolved_mods) > 1:
        primary = [
            m
            for m in resolved_mods
            if mod_freq.get(str(m.get("guid_lower") or "").lower(), 0) < _COMMON_MOD_FREQ_THRESHOLD
            and not _COMMON_PACK_RE.search(f"{m.get('mod_name') or ''} {m.get('name') or ''}")
        ]
        if len(primary) == 1:
            m = primary[0]
            cleaned = clean_mod_outfit_name(
                str(m.get("mod_name") or ""),
                str(m.get("name") or ""),
                str(m.get("author") or ""),
            )
            if cleaned and is_meaningful_coord_name(cleaned):
                return {
                    "tier": "mod",
                    "source_label": "mod_primary",
                    "suggested_name": cleaned,
                    "matched_mod": {
                        "guid": str(m.get("guid") or ""),
                        "mod_name": str(m.get("mod_name") or ""),
                        "filename": str(m.get("name") or ""),
                        "author": str(m.get("author") or ""),
                    },
                    "candidates": candidates,
                }

    # Tier 3: 混搭或无依赖
    return {
        "tier": "mix" if resolved_mods else "unknown",
        "source_label": "mix" if resolved_mods else "unknown",
        "suggested_name": "",
        "matched_mod": None,
        "candidates": candidates,
    }


def _pick_author_prefix(card_row: dict[str, Any], matched_mod: dict[str, Any] | None) -> str:
    for raw in (
        card_row.get("author"),
        card_row.get("folder_name"),
        (matched_mod or {}).get("author"),
    ):
        s = sanitize_filename_stem(str(raw or "").strip(), max_len=40)
        if s and s not in _UNCLASSIFIED_FOLDERS:
            return s
    return ""


def _apply_author_prefix(stem: str, author: str) -> str:
    base = sanitize_filename_stem(stem)
    if not base or not author:
        return base
    if base.lower().startswith(f"[{author.lower()}]"):
        return base
    return sanitize_filename_stem(f"[{author}] {base}")


def _list_existing_lower(parent: Path, dir_cache: dict[str, set[str]] | None = None) -> set[str]:
    key = os.path.normcase(str(parent))
    if dir_cache is not None and key in dir_cache:
        return dir_cache[key]
    names: set[str] = set()
    if parent.is_dir():
        try:
            for entry in parent.iterdir():
                names.add(entry.name.lower())
        except OSError:
            pass
    if dir_cache is not None:
        dir_cache[key] = names
    return names


def resolve_collision_name(
    parent: Path,
    desired_stem: str,
    reserved_lower: set[str],
    current_name: str = "",
    *,
    dir_cache: dict[str, set[str]] | None = None,
) -> str:
    stem = sanitize_filename_stem(desired_stem)
    if not stem:
        return ""
    existing = _list_existing_lower(parent, dir_cache)
    cur_low = current_name.lower()

    def _is_taken(cand: str) -> bool:
        cl = cand.lower()
        if cl in reserved_lower:
            return True
        if cl in existing and cl != cur_low:
            return True
        return False

    cand = f"{stem}.png"
    if not _is_taken(cand):
        return cand
    idx = 2
    while True:
        cand = f"{stem}_{idx}.png"
        if not _is_taken(cand):
            return cand
        idx += 1


def _validate_backup_session_name(backup_root: Path, session_name: str) -> Path:
    raw = str(session_name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ToolError("invalid_session", f"无效的撤销会话名：{session_name}")
    target = (backup_root / raw).resolve()
    if not is_subpath(target, backup_root.resolve()):
        raise ToolError("path_outside_scope", f"撤销会话路径超出备份目录：{session_name}")
    return target


def list_coord_rename_sessions(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    backup_root = Path(str(cfg["paths"].get("backup_root") or ""))
    if not backup_root.is_dir():
        return []
    sessions: list[dict[str, Any]] = []
    for entry in backup_root.iterdir():
        if not entry.is_dir() or "_coord_rename" not in entry.name:
            continue
        rep_path = entry / REPORT_FILENAME
        if not rep_path.is_file():
            continue
        try:
            data = json.loads(rep_path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if not isinstance(data, dict) or data.get("undone"):
            continue
        renamed = data.get("renamed") or []
        if not renamed:
            continue
        sessions.append({
            "session_name": entry.name,
            "created_at": str(data.get("created_at") or ""),
            "renamed_count": len(renamed),
            "summary": str(data.get("summary") or f"重命名 {len(renamed)} 张服装卡"),
        })
    sessions.sort(key=lambda s: s["session_name"], reverse=True)
    return sessions


def _card_rel_dir(
    card_path: str | Path,
    coord_root: Path | None,
    cache: dict[str, str] | None = None,
) -> str:
    parent = Path(card_path).parent
    key = str(parent)
    if cache is not None and key in cache:
        return cache[key]
    if coord_root is not None:
        try:
            parent_res = parent.resolve()
        except OSError:
            parent_res = parent
        if is_subpath(parent_res, coord_root):
            rel = os.path.relpath(str(parent_res), str(coord_root)).replace("\\", "/")
            res = "." if rel in ("", ".") else rel
        else:
            res = parent.name or "."
    else:
        res = parent.name or "."
    if cache is not None:
        cache[key] = res
    return res


def preview_coord_rename(
    cfg: dict[str, Any],
    db: IndexDB,
    *,
    include_author: bool = False,
    only_generic: bool = True,
    folder: str = "",
) -> dict[str, Any]:
    coord_root_raw = str((cfg.get("paths") or {}).get("coordinate_dir") or "").strip()
    coord_root = Path(coord_root_raw).resolve() if coord_root_raw else None

    with db._connect() as conn:
        card_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT path, name, display_name, author, folder_name, game, size, mtime_ns, mod_count "
                "FROM cards WHERE card_type = 'coordinate' ORDER BY folder_name COLLATE NOCASE ASC, name COLLATE NOCASE ASC"
            ).fetchall()
        ]
        mod_freq = build_coord_mod_freq(conn)
        deps_by_card: dict[str, list[str]] = {}
        needed_guids: set[str] = set()
        for r in conn.execute(
            """
            SELECT cd.card_path, cd.mod_guid_lower
            FROM card_deps cd
            JOIN cards c ON c.path = cd.card_path
            WHERE c.card_type = 'coordinate' AND cd.mod_guid_lower != ''
            """
        ).fetchall():
            cp, gl = r[0], r[1]
            deps_by_card.setdefault(cp, []).append(gl)
            needed_guids.add(gl)

        mods_by_gl: dict[str, dict[str, Any]] = {}
        gl_list = list(needed_guids)
        for i in range(0, len(gl_list), 800):
            chunk = gl_list[i : i + 800]
            ph = ",".join("?" for _ in chunk)
            for mr in conn.execute(
                f"SELECT guid, guid_lower, mod_name, name, author, kks_loadable, parse_error "
                f"FROM mods WHERE guid_lower IN ({ph})",
                chunk,
            ).fetchall():
                d = dict(mr)
                gl = d["guid_lower"]
                prev = mods_by_gl.get(gl)
                # 优先选择可加载且无解析错误的 Mod 记录
                if prev is None or (prev.get("kks_loadable") != 1 and d.get("kks_loadable") == 1):
                    mods_by_gl[gl] = d

    rel_dir_cache: dict[str, str] = {}
    rel_dir_map: dict[str, str] = {
        c["path"]: _card_rel_dir(c["path"], coord_root, rel_dir_cache)
        for c in card_rows
    }
    card_rows.sort(key=lambda c: (rel_dir_map[c["path"]].casefold(), c["name"].casefold()))

    folder_counts: dict[str, int] = {}
    for c in card_rows:
        if only_generic and not is_generic_coord_filename(c["name"]):
            continue
        fn = rel_dir_map[c["path"]]
        folder_counts[fn] = folder_counts.get(fn, 0) + 1
    folders = [
        {"name": k, "count": v}
        for k, v in sorted(folder_counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
    ]

    dir_cache: dict[str, set[str]] = {}
    reserved_by_dir: dict[str, set[str]] = {}
    items: list[dict[str, Any]] = []
    summary = {
        "total": 0,
        "internal": 0,
        "mod": 0,
        "mix": 0,
        "unknown": 0,
        "selected": 0,
        "unchanged": 0,
    }

    raw_folder = str(folder or "").strip().replace("\\", "/")
    folder_filter = "." if raw_folder == "." else raw_folder.strip("/")
    for c in card_rows:
        if only_generic and not is_generic_coord_filename(c["name"]):
            continue
        fn_folder = rel_dir_map[c["path"]]
        if folder_filter and fn_folder != folder_filter:
            continue

        dep_gls = deps_by_card.get(c["path"], [])
        resolved_mods = [mods_by_gl[gl] for gl in dep_gls if gl in mods_by_gl]
        inf = infer_coord_name(c, resolved_mods, len(dep_gls), mod_freq)

        tier = inf["tier"]
        base_stem = inf["suggested_name"]
        author_val = _pick_author_prefix(c, inf["matched_mod"])
        if base_stem and include_author and author_val:
            proposed_stem = _apply_author_prefix(base_stem, author_val)
        else:
            proposed_stem = base_stem

        p = Path(c["path"])
        parent_key = os.path.normcase(str(p.parent))
        reserved = reserved_by_dir.setdefault(parent_key, set())
        if proposed_stem:
            proposed_name = resolve_collision_name(
                p.parent,
                proposed_stem,
                reserved,
                current_name=c["name"],
                dir_cache=dir_cache,
            )
            if proposed_name:
                reserved.add(proposed_name.lower())
        else:
            proposed_name = ""

        is_same = bool(proposed_name) and proposed_name.lower() == c["name"].lower()
        selected = tier in ("internal", "mod") and bool(proposed_name) and not is_same

        summary["total"] += 1
        summary[tier] = summary.get(tier, 0) + 1
        if is_same:
            summary["unchanged"] += 1
        if selected:
            summary["selected"] += 1

        proposed_final_stem = Path(proposed_name).stem if proposed_name else proposed_stem
        items.append({
            "path": c["path"],
            "name": c["name"],
            "folder_name": fn_folder,
            "author": author_val,
            "display_name": c.get("display_name") or "",
            "game": c.get("game") or "",
            "size": int(c.get("size") or 0),
            "tier": tier,
            "source_label": inf["source_label"],
            "suggested_stem": proposed_final_stem,
            "proposed_name": proposed_name,
            "matched_mod": inf["matched_mod"],
            "candidates": inf["candidates"],
            "selected": selected,
        })

    last_undo = (list_coord_rename_sessions(cfg)[:1] or [None])[0]
    return {
        "summary": summary,
        "folders": folders,
        "items": items,
        "last_undo": last_undo,
    }


def _normalize_target_stem(new_name: str) -> str:
    raw = str(new_name or "").strip()
    if not raw:
        raise ToolError("invalid_name", "新文件名不能为空")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ToolError("invalid_name", f"新文件名不能包含路径分隔符或 ..：{raw}")
    if raw.lower().endswith(".png"):
        raw = raw[:-4]
    stem = sanitize_filename_stem(raw)
    if not stem:
        raise ToolError("invalid_name", f"新文件名清理后为空：{new_name}")
    return stem


def _rename_file_safe(src: Path, dst: Path) -> None:
    if src.name == dst.name and os.path.normcase(str(src)) == os.path.normcase(str(dst)):
        return
    if os.path.normcase(str(src)) == os.path.normcase(str(dst)):
        # Windows 仅大小写变更：经由同目录临时文件名中转
        tmp = src.with_name(f".__rename_tmp_{uuid.uuid4().hex}.png")
        src.rename(tmp)
        try:
            tmp.rename(dst)
        except Exception:
            if tmp.exists() and not src.exists():
                tmp.rename(src)
            raise
        return
    if dst.exists():
        raise ToolError("target_exists", f"目标文件已存在：{dst.name}")
    src.rename(dst)


def apply_coord_rename(
    items: list[dict[str, str]],
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    if not items:
        return {"renamed_count": 0, "skipped_count": 0, "failed": [], "session_name": "", "renamed": []}

    coord_root_raw = str(cfg["paths"].get("coordinate_dir") or "").strip()
    if not coord_root_raw:
        raise ToolError("coord_dir_missing", "未配置服装卡目录（coordinate_dir）")
    coord_root = Path(coord_root_raw).resolve()

    renamed: list[dict[str, str]] = []
    skipped = 0
    failed: list[dict[str, str]] = []
    total = len(items)

    for idx, rec in enumerate(items, 1):
        raw_path = str(rec.get("path") or "").strip()
        raw_new = str(rec.get("new_name") or "").strip()
        if not raw_path:
            skipped += 1
            continue
        src = Path(raw_path)
        if progress_cb:
            progress_cb(idx, total, f"重命名 {idx}/{total}：{src.name}")
        try:
            if not src.is_file():
                raise ToolError("file_missing", f"文件不存在：{src}")
            src_resolved = src.resolve()
            if not is_subpath(src_resolved, coord_root):
                raise ToolError("path_outside_scope", f"拒绝重命名服装卡目录之外的文件：{src}")
            if src_resolved.suffix.lower() != ".png":
                raise ToolError("invalid_type", f"仅支持重命名 .png 服装卡：{src.name}")

            desired_stem = _normalize_target_stem(raw_new)
            # 若仅大小写改变且目标等于自身，保留精确大小写不追加 _2
            if f"{desired_stem}.png".lower() == src_resolved.name.lower():
                dst = src_resolved.parent / f"{desired_stem}.png"
                if dst.name == src_resolved.name:
                    skipped += 1
                    continue
            else:
                final_name = resolve_collision_name(
                    src_resolved.parent,
                    desired_stem,
                    set(),
                    current_name=src_resolved.name,
                )
                dst = src_resolved.parent / final_name

            _rename_file_safe(src_resolved, dst)
            try:
                db.rename_card_path(src_resolved, dst)
            except Exception:
                try:
                    _rename_file_safe(dst, src_resolved)
                except Exception:
                    pass
                raise
            renamed.append({
                "old_path": str(src_resolved),
                "new_path": str(dst),
                "old_name": src_resolved.name,
                "new_name": dst.name,
            })
        except Exception as e:
            failed.append({"path": raw_path, "error": str(e)})

    session_name = ""
    if renamed:
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        summary = f"重命名 {len(renamed)} 张服装卡"
        session = make_backup_session(
            "coord_rename",
            Path(cfg["paths"]["backup_root"]),
            meta={
                "kind": "coord_rename",
                "summary": summary,
            },
        )
        session_name = session.name
        report = {
            "kind": "coord_rename",
            "created_at": now_iso,
            "summary": summary,
            "undone": False,
            "renamed": renamed,
            "skipped": skipped,
            "failed": failed,
        }
        (session / REPORT_FILENAME).write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        diagnostics.log_event(
            "coord_renamer",
            logging.WARNING if failed else logging.INFO,
            f"服装卡批量重命名完成：成功 {len(renamed)}，跳过 {skipped}，失败 {len(failed)}（会话 {session_name}）",
            extra={"renamed": len(renamed), "skipped": skipped, "failed": len(failed), "session": session_name},
        )

    return {
        "renamed_count": len(renamed),
        "skipped_count": skipped,
        "failed": failed,
        "session_name": session_name,
        "renamed": renamed,
    }


def undo_coord_rename(
    session_name: str,
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    backup_root = Path(str(cfg["paths"].get("backup_root") or "")).resolve()
    target_dir = _validate_backup_session_name(backup_root, session_name)
    rep_path = target_dir / REPORT_FILENAME
    if not rep_path.is_file():
        raise ToolError("report_missing", f"未找到重命名记录：{session_name}")

    report = json.loads(rep_path.read_text(encoding="utf-8-sig"))
    if report.get("undone"):
        raise ToolError("already_undone", f"该重命名会话已撤销：{session_name}")

    entries = list(report.get("renamed") or [])
    restored = 0
    skipped = 0
    failed: list[dict[str, str]] = []
    total = len(entries)

    for idx, rec in enumerate(reversed(entries), 1):
        new_p = Path(str(rec.get("new_path") or ""))
        old_p = Path(str(rec.get("old_path") or ""))
        if progress_cb:
            progress_cb(idx, total, f"撤销 {idx}/{total}：{new_p.name}")
        try:
            if not new_p.is_file():
                skipped += 1
                continue
            same_ci = os.path.normcase(str(new_p)) == os.path.normcase(str(old_p))
            if not same_ci and old_p.exists():
                skipped += 1
                continue
            _rename_file_safe(new_p, old_p)
            db.rename_card_path(new_p, old_p)
            restored += 1
        except Exception as e:
            failed.append({"path": str(new_p), "error": str(e)})

    report["undone"] = True
    report["undone_at"] = dt.datetime.now().isoformat(timespec="seconds")
    report["undo_result"] = {"restored": restored, "skipped": skipped, "failed": len(failed)}
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    diagnostics.log_event(
        "coord_renamer",
        logging.WARNING if failed else logging.INFO,
        f"撤销重命名完成（{session_name}）：还原 {restored}，跳过 {skipped}，失败 {len(failed)}",
        extra={"session": session_name, "restored": restored, "skipped": skipped, "failed": len(failed)},
    )
    return {
        "session_name": session_name,
        "restored": restored,
        "skipped": skipped,
        "failed": failed,
    }


def rename_single_card(
    path: str,
    new_name: str,
    cfg: dict[str, Any],
    db: IndexDB,
) -> dict[str, Any]:
    raw_path = str(path or "").strip()
    if not raw_path:
        raise ToolError("file_missing", "文件路径为空")
    src = Path(raw_path)
    if not src.is_file():
        raise ToolError("file_missing", f"文件不存在：{src}")
    src_resolved = src.resolve()
    if src_resolved.suffix.lower() != ".png":
        raise ToolError("invalid_type", f"仅支持重命名 .png 卡片：{src.name}")

    pc = cfg.get("paths") or {}
    allowed_roots = [
        Path(str(pc[k])).resolve()
        for k in ("chara_female_dir", "chara_male_dir", "coordinate_dir", "scene_dir", "game_root")
        if str(pc.get(k) or "").strip()
    ]
    if not any(is_subpath(src_resolved, root) for root in allowed_roots):
        raise ToolError("path_outside_scope", f"拒绝重命名游戏库之外的文件：{src}")

    desired_stem = _normalize_target_stem(new_name)
    if f"{desired_stem}.png".lower() == src_resolved.name.lower():
        dst = src_resolved.parent / f"{desired_stem}.png"
        if dst.name == src_resolved.name:
            return {
                "old_path": str(src_resolved),
                "new_path": str(src_resolved),
                "old_name": src_resolved.name,
                "new_name": src_resolved.name,
                "session_name": "",
            }
    else:
        final_name = resolve_collision_name(
            src_resolved.parent,
            desired_stem,
            set(),
            current_name=src_resolved.name,
        )
        dst = src_resolved.parent / final_name

    _rename_file_safe(src_resolved, dst)
    db.rename_card_path(src_resolved, dst)

    session_name = ""
    backup_root_raw = str(pc.get("backup_root") or "").strip()
    if backup_root_raw:
        coord_raw = str(pc.get("coordinate_dir") or "").strip()
        is_coord = bool(coord_raw) and is_subpath(src_resolved, Path(coord_raw).resolve())
        tag = "coord_rename" if is_coord else "card_rename"
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        summary = f"单卡重命名：{src_resolved.name} -> {dst.name}"
        session = make_backup_session(tag, Path(backup_root_raw), meta={"kind": tag, "summary": summary})
        session_name = session.name
        report = {
            "kind": tag,
            "created_at": now_iso,
            "summary": summary,
            "undone": False,
            "renamed": [{
                "old_path": str(src_resolved),
                "new_path": str(dst),
                "old_name": src_resolved.name,
                "new_name": dst.name,
            }],
        }
        (session / REPORT_FILENAME).write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return {
        "old_path": str(src_resolved),
        "new_path": str(dst),
        "old_name": src_resolved.name,
        "new_name": dst.name,
        "session_name": session_name,
    }
