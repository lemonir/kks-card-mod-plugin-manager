"""BepInEx 插件离线扫描、GitHub 仓库三级映射、手动检查更新与安全更新部署。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable

from . import __version__, diagnostics
from .archives import ARCHIVE_EXTS, extract_archive
from .config import (
    PLUGIN_CATALOG_PATH,
    PLUGIN_LINKS_PATH,
    RUNTIME_DIR,
    resolve_bepinex_root,
    temp_root,
)
from .parsers import compare_versions
from .safety import (
    ToolError,
    backup_directory_filtered,
    detect_running_processes,
    is_subpath,
    make_backup_session,
    write_backup_meta,
)

ProgressCB = Callable[[int, int, str], None]
USER_AGENT = f"KKS-Studio-Desk/{__version__}"

PLUGIN_CACHE_PATH = RUNTIME_DIR / "cache" / "plugin_updates.json"
PLUGIN_CRC_CACHE_PATH = RUNTIME_DIR / "cache" / "plugin_crc_cache.json"
PLUGIN_SCAN_CACHE_PATH = RUNTIME_DIR / "cache" / "plugin_scan_cache.json"
PLUGIN_STATE_PATH = RUNTIME_DIR / "plugin_state.json"
_LINKS_LOCK = threading.RLock()
_CACHE_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()
_CRC_LOCK = threading.RLock()
_SCAN_CACHE_LOCK = threading.RLock()
_DLL_INSPECT_MEM_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}

_ASSET_VER_RE = re.compile(
    r"^(.+?)[._-]v(\d+(?:\.\d+)*)\.(?:zip|7z|rar|dll)$",
    re.IGNORECASE,
)
_DATE_TAG_RE = re.compile(r"^[vVrR]?(?:19|20)\d{2}[-._]\d{1,2}[-._]\d{1,2}(?:[-._]\d+)?$")
_SINGLE_COUNTER_TAG_RE = re.compile(r"^[rR]\d+(?:\.\d+)?$")
_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+)", re.IGNORECASE)
_OTHER_GAME_PREFIXES = ("ai_", "hs2_", "hs_", "ph_", "ec_", "svs_", "ac_", "hc_", "pc_", "sbpr_", "al_")
_MAX_ZIP_CD_BYTES = 512 * 1024

_GH_ASCII_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
_GH_INPUT_RE = re.compile(
    r"^(?:https?://(?:www\.)?github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:/.*)?$",
    re.IGNORECASE,
)
_GH_TAG_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/releases/tag/([^/?#]+)",
    re.IGNORECASE,
)

_FRAMEWORK_GH_OWNERS = {
    "dotnet",
    "microsoft",
    "mono",
    "jamesnk",
    "newtonsoft",
    "icsharpcode",
    "jbevain",
    "unity-technologies",
    "cysharp",
    "google",
    "github",
    "nuget",
    "neuecc",
}
_FRAMEWORK_GH_REPOS = {
    "bepinex/bepinex",
    "pardeike/harmony",
    "harmonyx/harmonyx",
    "saalvage/assimpnetter",
    "bgrainger/indexrange",
}

_LIB_PREFIXES = (
    "system.",
    "microsoft.",
    "newtonsoft.",
    "0harmony",
    "harmonyx",
    "mono.",
    "excss",
    "sharpcompress",
    "icsharpcode",
    "messagepack",
    "naudio",
    "lz4",
    "k4os",
    "zstd",
    "netstandard",
    "mscorlib",
    "protobuf",
    "unicodenorm",
    "assimpnet",
    "indexrange",
    "litjson",
    "ironpython",
    "inputsimulator",
    "nlayer",
)

_PLUGIN_MARKERS = (
    b"BaseUnityPlugin",
    b"BepInPlugin",
    b"BepInDependency",
    b"BepInEx.Bootstrap",
)


def normalize_github_url(url: str, strict: bool = False) -> tuple[str, str]:
    """规范化 GitHub 仓库地址为 (owner/repo, https://github.com/owner/repo)。"""
    raw = (url or "").strip()
    if not raw:
        if strict:
            raise ToolError("invalid_github_url", "GitHub 仓库地址不能为空")
        return "", ""

    cleaned = raw.split("#", 1)[0].split("?", 1)[0].strip().rstrip("/")
    m = _GH_INPUT_RE.match(cleaned)
    if not m:
        if strict:
            raise ToolError("invalid_github_url", f"无效的 GitHub 仓库地址：{raw}")
        return "", ""

    owner, repo = m.group(1), m.group(2)
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo or owner in (".", "..") or repo in (".", ".."):
        if strict:
            raise ToolError("invalid_github_url", f"无效的 GitHub 仓库地址：{raw}")
        return "", ""
    slug = f"{owner}/{repo}"
    return slug, f"https://github.com/{slug}"


def _is_framework_repo(slug: str) -> bool:
    low = slug.lower()
    if low in _FRAMEWORK_GH_REPOS:
        return True
    owner = low.split("/", 1)[0]
    return owner in _FRAMEWORK_GH_OWNERS


def _is_plugin_filename(name: str) -> bool:
    low = (name or "").lower()
    return low.endswith(".dll") or low.endswith(".dll.disabled") or low.endswith(".dl_")


def _is_plugin_disabled(name: str) -> bool:
    low = (name or "").lower()
    return low.endswith(".dll.disabled") or low.endswith(".dl_")


def _normalize_enabled_name(name: str) -> str:
    s = name or ""
    low = s.lower()
    if low.endswith(".dll.disabled"):
        return s[:-9]
    if low.endswith(".dl_"):
        return s[:-4] + ".dll"
    return s


def _dll_stem(name: str) -> str:
    en = _normalize_enabled_name(name)
    return en[:-4] if en.lower().endswith(".dll") else en


def _is_supported_plugin_asset(name: str) -> bool:
    """判断 GitHub Release 附件是否为本工具支持的插件安装格式（.zip/.7z/.rar/.dll）。"""
    low = (name or "").strip().lower()
    if not low:
        return False
    return low.endswith(".dll") or Path(low).suffix in ARCHIVE_EXTS


def _canonicalize_repo_slug(slug: str, catalog: dict[str, Any] | None = None) -> tuple[str, str]:
    clean_slug, norm_url = normalize_github_url(slug, strict=False)
    if not clean_slug:
        return "", ""
    cat = catalog if catalog is not None else _load_catalog()
    low = clean_slug.lower()
    aliases = cat.get("repo_aliases") or {}
    mapped = aliases.get(low)
    if mapped:
        m_slug, m_url = normalize_github_url(str(mapped), strict=False)
        if m_slug:
            return m_slug, m_url
    # 同时与 catalog["repos"] 键做大小写归一化，防止同仓库因大小写差异被拆成两个分组
    for canon_key in (cat.get("repos") or {}).keys():
        if canon_key.lower() == low:
            return canon_key, f"https://github.com/{canon_key}"
    return clean_slug, norm_url


def _extract_vs_strings(data: bytes) -> dict[str, str]:
    """从 PE 二进制中提取 UTF-16LE VS_VERSION_INFO 字符串字段。"""
    keys = (
        "FileVersion",
        "ProductVersion",
        "ProductName",
        "FileDescription",
        "CompanyName",
        "OriginalFilename",
        "Comments",
        "LegalCopyright",
        "LegalTrademarks",
    )
    out: dict[str, str] = {}
    for key in keys:
        needle = (key + "\x00").encode("utf-16-le")
        idx = data.find(needle)
        if idx < 0:
            continue
        pos = idx + len(needle)
        # String 结构按 4 字节对齐，中间可能有 0x0000 填充
        limit = min(len(data), pos + 32)
        while pos + 1 < limit and data[pos : pos + 2] == b"\x00\x00":
            pos += 2
        if pos + 1 >= len(data):
            continue
        end = pos
        max_end = min(len(data), pos + 512)
        while end + 1 < max_end:
            if data[end : end + 2] == b"\x00\x00":
                break
            end += 2
        if end > pos:
            val = data[pos:end].decode("utf-16-le", errors="ignore").strip("\x00 \t\r\n")
            if val and all(ord(ch) >= 32 or ch in "\t" for ch in val):
                out[key] = val
    return out


def _extract_fixed_file_version(data: bytes) -> str:
    """从 VS_FIXEDFILEINFO (0xFEEF04BD) 提取数字版本号。"""
    sig = b"\xbd\x04\xef\xfe"
    idx = data.find(sig)
    if idx < 0 or idx + 20 > len(data):
        return ""
    try:
        # dwFileVersionMS at +8, dwFileVersionLS at +12
        ms, ls = struct.unpack_from("<II", data, idx + 8)
        v1 = (ms >> 16) & 0xFFFF
        v2 = ms & 0xFFFF
        v3 = (ls >> 16) & 0xFFFF
        v4 = ls & 0xFFFF
        if v1 == 0 and v2 == 0 and v3 == 0 and v4 == 0:
            return ""
        return f"{v1}.{v2}.{v3}.{v4}"
    except struct.error:
        return ""


def _extract_embedded_github_url(data: bytes) -> tuple[str, str]:
    """扫描 DLL 二进制中的 ASCII 与 UTF-16LE GitHub URL，过滤框架噪声。"""
    candidates: list[str] = []
    for m in _GH_ASCII_RE.finditer(data.decode("latin-1", errors="ignore")):
        candidates.append(f"{m.group(1)}/{m.group(2)}")

    # 仅在含 github.com UTF-16LE 时再做 UTF-16LE 扫描，兼顾速度
    u16_needle = "github.com".encode("utf-16-le")
    pos = 0
    while True:
        hit = data.find(u16_needle, pos)
        if hit < 0:
            break
        start = max(0, hit - 32)
        end = min(len(data), hit + 240)
        chunk = data[start:end].decode("utf-16-le", errors="ignore")
        for m in _GH_ASCII_RE.finditer(chunk):
            candidates.append(f"{m.group(1)}/{m.group(2)}")
        pos = hit + len(u16_needle)

    for raw_slug in candidates:
        slug, url = normalize_github_url(raw_slug, strict=False)
        if not slug:
            continue
        if _is_framework_repo(slug):
            continue
        # 过滤结尾明显是标点或引号切出的残片
        owner, repo = slug.split("/", 1)
        if len(owner) < 2 or len(repo) < 2:
            continue
        return slug, url
    return "", ""


def _extract_bepinex_plugin_version(data: bytes) -> str:
    """当 PE 版本资源缺失时，回退扫描 .NET [BepInPlugin(guid, name, version)] 属性 Blob。"""
    if b"BepInPlugin" not in data:
        return ""
    ver_re = re.compile(r"^\d+(?:\.\d+){1,3}(?:[-+][A-Za-z0-9._-]+)?$")
    guid_re = re.compile(r"^[A-Za-z0-9._-]{3,120}$")
    pos = 0
    n = len(data)
    while True:
        idx = data.find(b"\x01\x00", pos)
        if idx < 0 or idx + 12 >= n:
            break
        pos = idx + 2
        cur = idx + 2
        # 三段 PackedLen UTF-8 字符串：guid, name, version，后接 2 字节 NamedArgsCount (00 00)
        parts: list[str] = []
        ok = True
        for part_i in range(3):
            if cur >= n:
                ok = False
                break
            slen = data[cur]
            if slen < 1 or slen > 120 or cur + 1 + slen > n:
                ok = False
                break
            raw_s = data[cur + 1 : cur + 1 + slen]
            cur += 1 + slen
            try:
                text = raw_s.decode("utf-8")
            except UnicodeDecodeError:
                ok = False
                break
            if part_i == 0 and ("." not in text or not guid_re.match(text)):
                ok = False
                break
            if part_i == 1 and not all(ord(ch) >= 32 for ch in text):
                ok = False
                break
            if part_i == 2 and not ver_re.match(text):
                ok = False
                break
            parts.append(text)
        if ok and cur + 2 <= n and data[cur : cur + 2] == b"\x00\x00":
            return parts[2].split("+", 1)[0].strip()
    return ""


def inspect_plugin_dll(path: Path) -> dict[str, Any]:
    """纯 Python 解析 PE/DLL 元数据、版本、内嵌 GitHub 地址与依赖库判定。"""
    p = Path(path)
    try:
        st = p.stat()
        data = p.read_bytes()
    except OSError as e:
        return {
            "name": p.name,
            "display_name": _dll_stem(p.name),
            "version": "",
            "company": "",
            "description": "",
            "embedded_repo_slug": "",
            "embedded_repo_url": "",
            "is_library": False,
            "is_pe": False,
            "size": 0,
            "mtime": 0.0,
            "error": str(e),
        }

    is_pe = len(data) >= 64 and data[:2] == b"MZ"
    vs = _extract_vs_strings(data) if is_pe else {}
    fixed_ver = _extract_fixed_file_version(data) if is_pe else ""

    raw_ver = (vs.get("FileVersion") or vs.get("ProductVersion") or fixed_ver or "").strip()
    if not raw_ver and is_pe:
        raw_ver = _extract_bepinex_plugin_version(data)
    # 清理类似 "1.2.3+sha" 为可读前缀
    version = raw_ver.split("+", 1)[0].strip()

    base_stem = _dll_stem(p.name)

    display_name = (vs.get("ProductName") or vs.get("FileDescription") or base_stem).strip() or base_stem
    embedded_slug, embedded_url = _extract_embedded_github_url(data) if is_pe else ("", "")

    has_marker = any(mk in data for mk in _PLUGIN_MARKERS)
    norm_low = p.as_posix().lower()
    fname_low = base_stem.lower()
    in_libs_dir = "/libs/" in norm_low or "/lib/" in norm_low
    is_lib_prefix = fname_low.startswith(_LIB_PREFIXES)
    is_library = (not has_marker) and (in_libs_dir or is_lib_prefix)

    return {
        "name": p.name,
        "display_name": display_name,
        "version": version,
        "company": (vs.get("CompanyName") or "").strip(),
        "description": (vs.get("FileDescription") or vs.get("Comments") or "").strip(),
        "embedded_repo_slug": embedded_slug,
        "embedded_repo_url": embedded_url,
        "is_library": is_library,
        "is_pe": is_pe,
        "size": st.st_size,
        "mtime": st.st_mtime,
    }


_BEP_LOG_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}
_CATALOG_MEM_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def _parse_bepinex_log(bepinex_root: Path) -> dict[str, str]:
    """可选读取 BepInEx/LogOutput.log 中的 Loading [Name Version] 作为展示补充（按 mtime/size 缓存）。"""
    log_path = bepinex_root / "LogOutput.log"
    try:
        st = log_path.stat()
        if not log_path.is_file():
            return {}
    except OSError:
        return {}
    key = (str(log_path), st.st_size, st.st_mtime_ns)
    with _SCAN_CACHE_LOCK:
        hit = _BEP_LOG_CACHE.get(key)
        if hit is not None:
            return hit
    try:
        with log_path.open("rb") as f:
            raw = f.read(4 << 20)
        text = raw.decode("utf-8", errors="ignore")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for m in re.finditer(r"Loading \[(.+?)\s+([0-9][^\]]*)\]", text):
        found[m.group(1).strip().lower()] = m.group(2).strip()
    with _SCAN_CACHE_LOCK:
        if len(_BEP_LOG_CACHE) > 8:
            _BEP_LOG_CACHE.clear()
        _BEP_LOG_CACHE[key] = found
    return found


def _load_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    target = Path(catalog_path) if catalog_path else PLUGIN_CATALOG_PATH
    try:
        st = target.stat()
        if not target.is_file():
            return {"repos": {}, "dir_rules": {}, "file_rules": {}, "prefix_rules": []}
    except OSError:
        return {"repos": {}, "dir_rules": {}, "file_rules": {}, "prefix_rules": []}
    key = (str(target), st.st_size, st.st_mtime_ns)
    with _SCAN_CACHE_LOCK:
        hit = _CATALOG_MEM_CACHE.get(key)
        if hit is not None:
            return hit
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        out = data if isinstance(data, dict) else {"repos": {}, "dir_rules": {}, "file_rules": {}, "prefix_rules": []}
    except Exception:
        out = {"repos": {}, "dir_rules": {}, "file_rules": {}, "prefix_rules": []}
    with _SCAN_CACHE_LOCK:
        if len(_CATALOG_MEM_CACHE) > 8:
            _CATALOG_MEM_CACHE.clear()
        _CATALOG_MEM_CACHE[key] = out
    return out


def load_plugin_links(path: Path | None = None) -> dict[str, dict[str, str]]:
    """读取用户自定义的插件 GitHub 仓库绑定（runtime/plugin_links.json）。"""
    target = Path(path) if path else PLUGIN_LINKS_PATH
    with _LINKS_LOCK:
        if not target.is_file():
            return {"by_rel_path": {}, "by_filename": {}}
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                return {"by_rel_path": {}, "by_filename": {}}
            return {
                "by_rel_path": dict(raw.get("by_rel_path") or {}),
                "by_filename": dict(raw.get("by_filename") or {}),
            }
        except Exception:
            return {"by_rel_path": {}, "by_filename": {}}


def _save_plugin_links(data: dict[str, dict[str, str]], path: Path | None = None) -> dict[str, dict[str, str]]:
    target = Path(path) if path else PLUGIN_LINKS_PATH
    with _LINKS_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data


def set_plugin_repo_link(
    key: str,
    repo_url: str,
    scope: str = "rel_path",
    path: Path | None = None,
) -> dict[str, Any]:
    """保存用户手动绑定的插件 GitHub 仓库映射。"""
    clean_key = _normalize_enabled_name((key or "").strip().replace("\\", "/")).lower()
    if not clean_key:
        raise ToolError("invalid_key", "插件绑定键不能为空")

    slug, norm_url = normalize_github_url(repo_url, strict=True)
    bucket = "by_filename" if scope == "filename" else "by_rel_path"
    with _LINKS_LOCK:
        data = load_plugin_links(path)
        data[bucket][clean_key] = norm_url
        _save_plugin_links(data, path)
    return {"ok": True, "key": clean_key, "scope": scope, "repo_slug": slug, "repo_url": norm_url}


def remove_plugin_repo_link(
    key: str,
    scope: str = "rel_path",
    path: Path | None = None,
) -> dict[str, Any]:
    """移除用户手动绑定的插件 GitHub 仓库映射。"""
    clean_key = _normalize_enabled_name((key or "").strip().replace("\\", "/")).lower()
    bucket = "by_filename" if scope == "filename" else "by_rel_path"
    with _LINKS_LOCK:
        data = load_plugin_links(path)
        removed = data[bucket].pop(clean_key, None) is not None
        _save_plugin_links(data, path)
    return {"ok": True, "removed": removed, "key": clean_key, "scope": scope}


def resolve_plugin_repo(
    rel_path: str,
    dll_name: str,
    embedded_slug: str = "",
    links: dict[str, dict[str, str]] | None = None,
    catalog: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    """三级解析插件 GitHub 仓库：user > embedded > catalog > none。"""
    links_data = links if links is not None else load_plugin_links()
    cat = catalog if catalog is not None else _load_catalog()

    rel_norm = _normalize_enabled_name(rel_path.replace("\\", "/")).lower()
    name_norm = _normalize_enabled_name(dll_name).lower()

    # 1. User manual binding
    user_url = links_data.get("by_rel_path", {}).get(rel_norm) or links_data.get("by_filename", {}).get(name_norm)
    if user_url:
        slug, norm = normalize_github_url(user_url, strict=False)
        if slug:
            return slug, norm, "user"

    # 2. Embedded in DLL binary（经 repo_aliases 合并历史旧仓库）
    if embedded_slug:
        slug, norm = _canonicalize_repo_slug(embedded_slug, cat)
        if slug:
            return slug, norm, "embedded"

    # 3. Bundled catalog
    file_rules = cat.get("file_rules") or {}
    if name_norm in file_rules:
        slug, norm = _canonicalize_repo_slug(file_rules[name_norm], cat)
        if slug:
            return slug, norm, "catalog"

    dir_rules = cat.get("dir_rules") or {}
    parts = [seg.lower() for seg in rel_norm.split("/")[:-1] if seg]
    for seg in reversed(parts):
        if seg in dir_rules:
            slug, norm = _canonicalize_repo_slug(dir_rules[seg], cat)
            if slug:
                return slug, norm, "catalog"

    for rule in cat.get("prefix_rules") or []:
        pref = str(rule.get("prefix") or "").lower()
        if pref and name_norm.startswith(pref):
            slug, norm = _canonicalize_repo_slug(str(rule.get("repo") or ""), cat)
            if slug:
                return slug, norm, "catalog"

    return "", "", "none"


def _load_update_cache(cache_path: Path | None = None) -> dict[str, Any]:
    target = Path(cache_path) if cache_path else PLUGIN_CACHE_PATH
    with _CACHE_LOCK:
        if not target.is_file():
            return {"repos": {}, "rate_limit": None}
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                raw.setdefault("repos", {})
                return raw
        except Exception:
            pass
        return {"repos": {}, "rate_limit": None}


def _save_update_cache(data: dict[str, Any], cache_path: Path | None = None) -> None:
    target = Path(cache_path) if cache_path else PLUGIN_CACHE_PATH
    with _CACHE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _resolve_state_path(state_path: Path | None = None, cache_path: Path | None = None) -> Path:
    if state_path is not None:
        return Path(state_path)
    if cache_path is not None:
        return Path(cache_path).with_name("plugin_state.json")
    return PLUGIN_STATE_PATH


def _resolve_crc_cache_path(cache_path: Path | None = None) -> Path:
    if cache_path is not None:
        return Path(cache_path).with_name("plugin_crc_cache.json")
    return PLUGIN_CRC_CACHE_PATH


def _load_plugin_state(state_path: Path | None = None, cache_path: Path | None = None) -> dict[str, Any]:
    target = _resolve_state_path(state_path, cache_path)
    with _STATE_LOCK:
        if not target.is_file():
            return {"installed": {}, "ignored": {}}
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return {
                    "installed": dict(raw.get("installed") or {}),
                    "ignored": dict(raw.get("ignored") or {}),
                }
        except Exception:
            pass
        return {"installed": {}, "ignored": {}}


def _save_plugin_state(
    data: dict[str, Any],
    state_path: Path | None = None,
    cache_path: Path | None = None,
) -> None:
    target = _resolve_state_path(state_path, cache_path)
    with _STATE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def ack_plugin_release(
    repo_slug: str,
    tag: str = "",
    state_path: Path | None = None,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """将指定仓库的某个 Release Tag 标记为「已是当前版/忽略」（传空 tag 则清除）。"""
    slug, _ = _canonicalize_repo_slug(repo_slug)
    if not slug:
        slug, _ = normalize_github_url(repo_slug, strict=True)
    clean_tag = (tag or "").strip()
    with _STATE_LOCK:
        st = _load_plugin_state(state_path, cache_path)
        if clean_tag:
            st["ignored"][slug] = {
                "tag": clean_tag,
                "acked_at": dt.datetime.now().isoformat(timespec="seconds"),
            }
        else:
            st["ignored"].pop(slug, None)
        _save_plugin_state(st, state_path, cache_path)
    return {"ok": True, "repo_slug": slug, "tag": clean_tag}


def _load_crc_cache(cache_path: Path | None = None) -> dict[str, dict[str, int]]:
    target = _resolve_crc_cache_path(cache_path)
    with _CRC_LOCK:
        if not target.is_file():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}


def _save_crc_cache(data: dict[str, dict[str, int]], cache_path: Path | None = None) -> None:
    target = _resolve_crc_cache_path(cache_path)
    with _CRC_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _compute_file_crc32(path: Path, crc_cache: dict[str, dict[str, int]] | None = None) -> tuple[int, int, bool]:
    """计算文件 (size, crc32_uint32, cache_dirty)，命中 (mtime_ns, size) 缓存时跳过磁盘读取。"""
    st = path.stat()
    key = str(path).lower()
    if crc_cache is not None:
        hit = crc_cache.get(key)
        if hit and hit.get("mtime_ns") == st.st_mtime_ns and hit.get("size") == st.st_size:
            return st.st_size, int(hit["crc32"]) & 0xFFFFFFFF, False
    crc = 0
    with path.open("rb") as f:
        while True:
            chunk = f.read(262144)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
    crc &= 0xFFFFFFFF
    if crc_cache is not None:
        crc_cache[key] = {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "crc32": crc}
        return st.st_size, crc, True
    return st.st_size, crc, False


def _is_date_tag(tag: str) -> bool:
    return bool(_DATE_TAG_RE.match((tag or "").strip()))


def _first_int_component(ver: str) -> int | None:
    m = re.search(r"\d+", ver or "")
    return int(m.group(0)) if m else None


def _is_counter_tag(tag: str, local_ver: str) -> bool:
    clean = (tag or "").strip()
    if not clean:
        return False
    # r9 / r26 / r37 等纯单段发布序号（排除 r21.2 这类带小数且与本地相近的常规号）
    if re.match(r"^[rR]\d+$", clean):
        return True
    # 如 v273.1 对比本地 5.0：远端主版本 >= 100 且本地主版本 < 50（典型单仓递增构建号）
    if re.match(r"^[vVrR]?\d+(?:\.\d+)?$", clean):
        r_maj = _first_int_component(clean)
        l_maj = _first_int_component(local_ver)
        if r_maj is not None and r_maj >= 100 and (l_maj is None or l_maj < 50):
            return True
    return False


def _parse_per_asset_versions(assets: list[dict[str, Any]]) -> list[dict[str, str]]:
    parsed: list[dict[str, str]] = []
    for a in assets or []:
        name = str(a.get("name") or "")
        m = _ASSET_VER_RE.match(name)
        if not m:
            continue
        stem = m.group(1).strip().lower()
        ver = m.group(2).strip()
        if stem and ver:
            parsed.append({"stem": stem, "version": ver, "asset_name": name})
    return parsed


def _match_per_asset_for_dll(dll_stem_low: str, asset_items: list[dict[str, str]]) -> dict[str, str] | None:
    """将本地 DLL stem 与 <PluginName>.v<Ver>.zip 资产名精准匹配，避免跨游戏误配。"""
    # 1. 完全同名优先
    for item in asset_items:
        if item["stem"] == dll_stem_low:
            return item

    # 2. 去 kks_ / kk_ 前缀匹配（跳过明确属于其它游戏的资产，如 ai_/hs2_/ph_）
    dll_is_kks = dll_stem_low.startswith("kks_")
    dll_is_kk = dll_stem_low.startswith("kk_")
    dll_bare = dll_stem_low[4:] if dll_is_kks else (dll_stem_low[3:] if dll_is_kk else dll_stem_low)

    best: dict[str, str] | None = None
    for item in asset_items:
        astem = item["stem"]
        if astem.startswith(_OTHER_GAME_PREFIXES):
            continue
        if astem.startswith("kks_"):
            if astem[4:] == dll_bare and (dll_is_kks or not dll_is_kk):
                return item
        elif astem.startswith("kk_"):
            if astem[3:] == dll_bare and dll_is_kk:
                best = item
        else:
            if astem == dll_bare:
                best = best or item
    return best


def _should_use_per_asset(assets: list[dict[str, Any]], latest_tag: str, version_scheme: str) -> bool:
    parsed = _parse_per_asset_versions(assets)
    if not parsed:
        return False
    if version_scheme == "per_asset":
        return True
    tag_clean = (latest_tag or "").strip()
    # 纯 rN 计数器（如 r9 / r26 / r37）且附件自带各自 vX.Y 版本号
    if re.match(r"^[rR]\d+$", tag_clean):
        return True
    # 排除多游戏同版本单插件包（如 AI_Foo_v5.2.zip + KKS_Foo_v5.2.zip，版本号全相同且等于 tag）
    distinct_versions = {p["version"] for p in parsed}
    if len(distinct_versions) >= 2:
        return True
    return False


def _needs_zip_fingerprint(
    grp: dict[str, Any],
    latest_tag: str,
    local_ver: str,
    assets: list[dict[str, Any]],
    version_scheme: str,
) -> bool:
    """判断该仓库是否需要通过 HTTP Range 读取远端 ZIP 末尾目录做 CRC-32 指纹比对。"""
    if not assets:
        return False
    if _should_use_per_asset(assets, latest_tag, version_scheme):
        return False
    if version_scheme in ("bundle", "date_bundle"):
        return True
    if not local_ver or _is_date_tag(latest_tag) or _is_counter_tag(latest_tag, local_ver):
        return True
    # 任意一个本地 DLL 读不到版本号时，也用 ZIP 指纹精确核对
    if any(not d.get("version") for d in grp.get("dlls") or []):
        return True
    # 多 DLL 仓库内部版本号高度分散（如各插件独立编号）
    vers = {d["version"] for d in grp.get("dlls") or [] if d.get("version")}
    if len(grp.get("dlls") or []) >= 2 and len(vers) >= 2:
        # 若最大版本已与 latest_version 一致（如 AutoTranslator 5.6.4），无需再拉 ZIP
        if local_ver and latest_tag and compare_versions(latest_tag.lstrip("vVrR"), local_ver) in ("same", "downgrade"):
            return False
        return True
    return False


def _pick_zip_asset_for_fingerprint(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not assets:
        return None
    for a in assets:
        if a.get("recommended") and str(a.get("name") or "").lower().endswith(".zip"):
            return a
    for a in assets:
        if str(a.get("name") or "").lower().endswith(".zip") and int(a.get("score") or 0) > -100:
            return a
    return None


def _parse_zip_central_directory(cd_bytes: bytes) -> list[dict[str, Any]]:
    """从 ZIP Central Directory 字节段提取所有 .dll 条目的路径、大小与 CRC-32。"""
    entries: list[dict[str, Any]] = []
    pos = 0
    n = len(cd_bytes)
    while pos + 46 <= n:
        if cd_bytes[pos : pos + 4] != b"PK\x01\x02":
            break
        flags, _method, _mtime, _mdate, crc32, _csize, usize, nlen, elen, clen = struct.unpack_from(
            "<HHHHIIIHHH", cd_bytes, pos + 8
        )
        name_start = pos + 46
        name_end = name_start + nlen
        next_pos = name_end + elen + clen
        if next_pos > n:
            break
        raw_name = cd_bytes[name_start:name_end]
        if usize == 0xFFFFFFFF:
            # ZIP64 条目需额外解析扩展字段，这里直接优雅降级避免错误大小比对
            return []
        try:
            rel_name = raw_name.decode("utf-8" if (flags & 0x0800) else "cp437", errors="replace")
        except Exception:
            rel_name = raw_name.decode("utf-8", errors="replace")
        rel_norm = rel_name.replace("\\", "/").lstrip("/").lower()
        if rel_norm.endswith(".dll") and not rel_norm.endswith("/"):
            if rel_norm.startswith("bepinex/"):
                rel_norm = rel_norm[8:]
            base_name = rel_norm.rsplit("/", 1)[-1]
            entries.append({
                "name": base_name,
                "rel": rel_norm,
                "size": int(usize),
                "crc32": int(crc32) & 0xFFFFFFFF,
            })
        pos = next_pos
    return entries


def _parse_eocd(tail: bytes) -> tuple[int, int] | None:
    """在 ZIP 末尾缓冲中向后定位 EOCD (PK\\x05\\x06)，返回 (cd_offset, cd_size)。"""
    search_start = max(0, len(tail) - 65557)
    idx = tail.rfind(b"PK\x05\x06", search_start)
    while idx >= 0:
        if idx + 22 <= len(tail):
            cd_size, cd_offset, comment_len = struct.unpack_from("<IIH", tail, idx + 12)
            if idx + 22 + comment_len == len(tail):
                if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
                    return None
                return cd_offset, cd_size
        idx = tail.rfind(b"PK\x05\x06", search_start, idx)
    return None


def _inspect_remote_zip_entries(
    asset_url: str,
    asset_name: str,
    cfg: dict[str, Any],
) -> dict[str, Any] | None:
    """通过 HTTP Range 仅读取远端 .zip 末尾目录（<= 512KB），提取全部 DLL 的 size 与 CRC-32。"""
    if not asset_url.startswith(("https://", "http://")) or not asset_name.lower().endswith(".zip"):
        return None
    p_cfg = cfg.get("plugins") or {}
    timeout = max(5, min(20, int(p_cfg.get("request_timeout") or 20)))
    opener = _build_opener(cfg)

    def _range_get(range_header: str) -> tuple[int, bytes, str]:
        req = urllib.request.Request(
            asset_url,
            headers={
                "User-Agent": USER_AGENT,
                "Range": range_header,
                "Accept-Encoding": "identity",
            },
        )
        with opener.open(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
            c_range = resp.headers.get("Content-Range") or ""
            # 防止不支持 Range 的源返回 200 且把几十 MB 整包读进内存
            data = resp.read(_MAX_ZIP_CD_BYTES + 1)
            return status_code, data, c_range

    try:
        status_code, tail, c_range = _range_get("bytes=-65536")
        if len(tail) > _MAX_ZIP_CD_BYTES:
            return None
        eocd = _parse_eocd(tail)
        if not eocd:
            return None
        cd_offset, cd_size = eocd
        if cd_size <= 0 or cd_size > _MAX_ZIP_CD_BYTES:
            return None

        if status_code == 206:
            m = _CONTENT_RANGE_RE.search(c_range)
            if not m:
                return None
            chunk_start = int(m.group(1))
        elif status_code == 200:
            chunk_start = 0
        else:
            return None

        if cd_offset >= chunk_start and (cd_offset - chunk_start + cd_size) <= len(tail):
            rel_start = cd_offset - chunk_start
            cd_bytes = tail[rel_start : rel_start + cd_size]
        else:
            st2, cd_bytes, _ = _range_get(f"bytes={cd_offset}-{cd_offset + cd_size - 1}")
            if st2 != 206 or len(cd_bytes) < cd_size:
                return None

        dlls = _parse_zip_central_directory(cd_bytes)
        if not dlls:
            return None
        return {
            "asset_name": asset_name,
            "dll_count": len(dlls),
            "dlls": dlls,
        }
    except Exception:
        return None


def _evaluate_repo_update(
    grp: dict[str, Any],
    c_entry: dict[str, Any],
    plugin_state: dict[str, Any],
    version_scheme: str,
    crc_cache: dict[str, dict[str, int]],
) -> tuple[bool, str, str, str, list[str], bool]:
    """四层精准更新判定引擎。

    返回: (has_update, update_status, match_method, match_note, changed_dlls, crc_dirty)
    update_status: up_to_date | update | needs_review | error | unchecked
    """
    crc_dirty = False
    slug = grp["repo_slug"]
    local_ver = grp["local_version"]
    latest_ver = grp["latest_version"]
    latest_tag = grp["latest_tag"] or latest_ver
    dlls = grp["dlls"]

    for d in dlls:
        d["has_update"] = False
        d["update_status"] = "unchecked"
        d["diff_reason"] = ""

    if grp.get("error") and not latest_ver:
        for d in dlls:
            d["update_status"] = "error"
        return False, "error", "error", grp["error"], [], False

    if not latest_ver:
        return False, "unchecked", "none", "", [], False

    # 第 1 层：已忽略 / 已通过本工具安装的 Release 收据
    ignored_entry = (plugin_state.get("ignored") or {}).get(slug) or {}
    if ignored_entry.get("tag") and ignored_entry.get("tag") == latest_tag:
        for d in dlls:
            d["update_status"] = "up_to_date"
        return False, "up_to_date", "ignored", f"已标记 {latest_tag} 为当前版", [], False

    installed_entry = (plugin_state.get("installed") or {}).get(slug) or {}
    if installed_entry.get("tag") and installed_entry.get("tag") == latest_tag:
        recorded_crcs = installed_entry.get("dll_crcs") or {}
        receipt_valid = False
        if recorded_crcs:
            matched_receipt = 0
            all_match = True
            for d in dlls:
                norm_rel = _normalize_enabled_name(d["rel_path"]).lower()
                if norm_rel in recorded_crcs:
                    matched_receipt += 1
                    try:
                        _, cur_crc, dirty = _compute_file_crc32(Path(d["full_path"]), crc_cache)
                        crc_dirty = crc_dirty or dirty
                        if cur_crc != int(recorded_crcs[norm_rel]):
                            all_match = False
                            break
                    except OSError:
                        all_match = False
                        break
            receipt_valid = all_match and matched_receipt > 0 and matched_receipt == len(recorded_crcs)
        if receipt_valid:
            for d in dlls:
                d["update_status"] = "up_to_date"
            return False, "up_to_date", "receipt", f"已通过本工具安装 {latest_tag}", [], crc_dirty

    # 附件格式兜底：若 Release 含附件但全部为非插件包格式（如 .nupkg/.snupkg），绝不误报可自动更新
    assets = c_entry.get("assets") or []
    if assets and not any(_is_supported_plugin_asset(str(a.get("name") or "")) for a in assets):
        exts = sorted({Path(str(a.get("name") or "")).suffix.lower() or "未知" for a in assets})
        reason = f"最新 Release 仅包含非插件安装包格式（{', '.join(exts)}），不支持自动更新，请前往 GitHub 手动核对"
        for d in dlls:
            d["update_status"] = "needs_review"
            d["diff_reason"] = reason
        return False, "needs_review", "unsupported_assets", reason, [], crc_dirty

    # 第 2 层：按附件名逐 DLL 匹配（BepInEx.Utility / GeBoPlugins / TranslationTools 等）
    if _should_use_per_asset(assets, latest_tag, version_scheme):
        asset_items = _parse_per_asset_versions(assets)
        matched_any = False
        changed: list[str] = []
        unresolved = False
        for d in dlls:
            stem_low = _dll_stem(d["name"]).lower()
            hit = _match_per_asset_for_dll(stem_low, asset_items)
            if not hit:
                d["update_status"] = "up_to_date"
                continue
            matched_any = True
            a_ver = hit["version"]
            d["latest_version"] = a_ver
            d["latest_tag"] = f"v{a_ver}"
            if not d["version"]:
                unresolved = True
                d["update_status"] = "needs_review"
                d["diff_reason"] = f"附件 {hit['asset_name']} 标明 v{a_ver}，本地 DLL 无版本号"
            elif compare_versions(a_ver, d["version"]) == "upgrade":
                d["has_update"] = True
                d["update_status"] = "update"
                d["diff_reason"] = f"附件 {hit['asset_name']} ({d['version']} → {a_ver})"
                changed.append(d["rel_path"])
            else:
                d["update_status"] = "up_to_date"

        if changed:
            return (
                True,
                "update",
                "per_asset",
                f"按附件版本匹配：检测到 {len(changed)} 个已安装插件有新版",
                changed,
                crc_dirty,
            )
        if unresolved:
            return (
                False,
                "needs_review",
                "per_asset",
                "匹配到对应附件但本地 DLL 无版本号，建议人工核对",
                [],
                crc_dirty,
            )
        if matched_any or version_scheme == "per_asset" or re.match(r"^[rR]\d+$", latest_tag):
            note = "按附件版本逐个比对：已安装插件均为最新" if matched_any else f"最新 Release ({latest_tag}) 未包含当前已安装的 DLL"
            return False, "up_to_date", "per_asset", note, [], crc_dirty

    # 第 3 层：ZIP 末尾目录 CRC-32 内容指纹精确比对
    zip_idx = c_entry.get("zip_index")
    if isinstance(zip_idx, dict) and zip_idx.get("dlls"):
        by_rel: dict[str, dict[str, Any]] = {}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for ze in zip_idx["dlls"]:
            zrel = str(ze.get("rel") or "").lower()
            zname = str(ze.get("name") or "").lower()
            if zrel:
                by_rel[zrel] = ze
            if zname:
                by_name.setdefault(zname, []).append(ze)

        matched_cnt = 0
        changed_crc: list[str] = []
        for d in dlls:
            norm_rel = _normalize_enabled_name(d["rel_path"]).lower()
            norm_name = _normalize_enabled_name(d["name"]).lower()
            target_ze = by_rel.get(norm_rel)
            if target_ze is None:
                cands = by_name.get(norm_name) or []
                if len(cands) == 1:
                    target_ze = cands[0]
                elif len(cands) > 1:
                    # 优先按父目录后缀或 KKS 目录消歧；仍无法确定则跳过该条目，避免误比对其它游戏分支
                    parent_dir = norm_rel.rsplit("/", 1)[0] if "/" in norm_rel else ""
                    dir_hits = [c for c in cands if parent_dir and c["rel"].endswith(f"{parent_dir}/{norm_name}")]
                    if len(dir_hits) == 1:
                        target_ze = dir_hits[0]
                    else:
                        kks_hits = [c for c in cands if "kks" in c["rel"]]
                        if len(kks_hits) == 1:
                            target_ze = kks_hits[0]
            if target_ze is None:
                d["update_status"] = "up_to_date"
                continue

            matched_cnt += 1
            try:
                loc_size, loc_crc, dirty = _compute_file_crc32(Path(d["full_path"]), crc_cache)
                crc_dirty = crc_dirty or dirty
            except OSError:
                continue

            if loc_size == int(target_ze["size"]) and loc_crc == (int(target_ze["crc32"]) & 0xFFFFFFFF):
                d["update_status"] = "up_to_date"
            else:
                d["has_update"] = True
                d["update_status"] = "update"
                d["diff_reason"] = f"内容指纹与远端 {zip_idx.get('asset_name', 'ZIP')} 不一致"
                changed_crc.append(d["rel_path"])

        if matched_cnt > 0:
            if changed_crc:
                return (
                    True,
                    "update",
                    "zip_crc32",
                    f"ZIP 目录指纹比对：已核对 {matched_cnt} 个 DLL，其中 {len(changed_crc)} 个内容有变化",
                    changed_crc,
                    crc_dirty,
                )
            return (
                False,
                "up_to_date",
                "zip_crc32",
                f"ZIP 目录指纹校验一致（{matched_cnt} 个 DLL 与远端最新包完全相同）",
                [],
                crc_dirty,
            )

    # 第 4 层：常规语义版本直比 + 不可比版本安全兜底（中性态 needs_review）
    incomparable = (
        version_scheme in ("bundle", "date_bundle", "per_asset")
        or _is_date_tag(latest_tag)
        or _is_counter_tag(latest_tag, local_ver)
        or not local_ver
    )
    if incomparable:
        reason = (
            "本地 DLL 未读取到版本号且未能获取远端 ZIP 指纹，无法直比"
            if not local_ver
            else f"合集/非标准 Release 标签（{latest_tag}）无法与本地 DLL 版本直比，建议核对后更新或标为当前版"
        )
        for d in dlls:
            d["update_status"] = "needs_review"
            d["diff_reason"] = reason
        return False, "needs_review", "incomparable", reason, [], crc_dirty

    cmp = compare_versions(latest_ver, local_ver)
    if cmp == "upgrade":
        changed_sv: list[str] = []
        for d in dlls:
            if not d["version"] or compare_versions(latest_ver, d["version"]) == "upgrade":
                d["has_update"] = True
                d["update_status"] = "update"
                changed_sv.append(d["rel_path"])
            else:
                d["update_status"] = "up_to_date"
        return True, "update", "semver", f"语义版本升级（{local_ver} → {latest_ver}）", changed_sv, crc_dirty

    # 仓库级已最新时，同仓库内部辅助小 DLL 全部视为已最新，杜绝 AutoTranslator 子 DLL 误报
    for d in dlls:
        d["has_update"] = False
        d["update_status"] = "up_to_date"
    return False, "up_to_date", "semver", f"已是最新版本（{local_ver}）", [], crc_dirty


def _max_version(versions: list[str]) -> str:
    clean = [v.strip() for v in versions if v and v.strip()]
    if not clean:
        return ""
    best = clean[0]
    for v in clean[1:]:
        if compare_versions(v, best) == "upgrade":
            best = v
    return best


def _scan_cache_file(cache_path: Path | None) -> Path:
    if cache_path is not None:
        return Path(cache_path).with_name("plugin_scan_cache.json")
    return PLUGIN_SCAN_CACHE_PATH


def _load_scan_cache(cache_path: Path | None) -> dict[str, dict[str, Any]]:
    target = _scan_cache_file(cache_path)
    with _SCAN_CACHE_LOCK:
        if not target.is_file():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict) and raw.get("v") == 1 and isinstance(raw.get("files"), dict):
                return raw["files"]
        except Exception:
            pass
        return {}


def _save_scan_cache(files_map: dict[str, dict[str, Any]], cache_path: Path | None) -> None:
    target = _scan_cache_file(cache_path)
    with _SCAN_CACHE_LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps({"v": 1, "files": files_map}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, target)
        except OSError:
            pass


def _walk_plugin_files(root: Path) -> list[tuple[Path, int, int]]:
    """使用 os.scandir 递归扫描插件文件，单次系统调用复用 stat 信息。"""
    out: list[tuple[Path, int, int]] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and _is_plugin_filename(entry.name):
                    st = entry.stat(follow_symlinks=False)
                    out.append((Path(entry.path), st.st_size, st.st_mtime_ns))
            except OSError:
                continue
    out.sort(key=lambda item: str(item[0]).lower())
    return out


def scan_local_plugins(
    cfg: dict[str, Any],
    include_libs: bool = False,
    links_path: Path | None = None,
    cache_path: Path | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """纯离线扫描本地 BepInEx/plugins 与 patchers 下所有 DLL 并聚合仓库视图。"""
    bep_root = resolve_bepinex_root(cfg)
    if not bep_root or not bep_root.is_dir():
        return {
            "bepinex_root": str(bep_root) if bep_root else "",
            "bepinex_exists": False,
            "plugins": [],
            "repos": [],
            "rate_limit": None,
            "summary": {
                "total_dlls": 0,
                "enabled_dlls": 0,
                "disabled_dlls": 0,
                "library_dlls": 0,
                "linked_dlls": 0,
                "unlinked_dlls": 0,
                "repo_count": 0,
                "updates_available": 0,
                "needs_review_count": 0,
                "last_checked_at": "",
            },
        }

    links = load_plugin_links(links_path)
    catalog = _load_catalog()
    cache = _load_update_cache(cache_path)
    cached_repos = cache.get("repos") or {}
    plugin_state = _load_plugin_state(state_path, cache_path)
    crc_cache = _load_crc_cache(cache_path)
    crc_dirty_any = False
    log_versions = _parse_bepinex_log(bep_root)
    disk_scan_cache = _load_scan_cache(cache_path)
    next_disk_cache: dict[str, dict[str, Any]] = {}
    scan_cache_dirty = False

    all_items: list[dict[str, Any]] = []
    library_count = 0

    for sub, cat_name in (("plugins", "plugin"), ("patchers", "patcher")):
        sub_dir = bep_root / sub
        if not sub_dir.is_dir():
            continue
        for p, fsize, fmtime_ns in _walk_plugin_files(sub_dir):
            enabled = not _is_plugin_disabled(p.name)
            rel_path = p.relative_to(bep_root).as_posix()
            mem_key = (str(p), fsize, fmtime_ns)
            cached_info: dict[str, Any] | None = None
            with _SCAN_CACHE_LOCK:
                hit = _DLL_INSPECT_MEM_CACHE.get(mem_key)
                if hit is not None:
                    cached_info = dict(hit)
            if cached_info is None:
                d_entry = disk_scan_cache.get(rel_path)
                if (
                    isinstance(d_entry, dict)
                    and d_entry.get("size") == fsize
                    and d_entry.get("mtime_ns") == fmtime_ns
                    and isinstance(d_entry.get("info"), dict)
                ):
                    cached_info = dict(d_entry["info"])
                    with _SCAN_CACHE_LOCK:
                        _DLL_INSPECT_MEM_CACHE[mem_key] = dict(cached_info)
            if cached_info is None:
                cached_info = inspect_plugin_dll(p)
                scan_cache_dirty = True
                with _SCAN_CACHE_LOCK:
                    if len(_DLL_INSPECT_MEM_CACHE) > 2048:
                        _DLL_INSPECT_MEM_CACHE.clear()
                    _DLL_INSPECT_MEM_CACHE[mem_key] = dict(cached_info)
            next_disk_cache[rel_path] = {"size": fsize, "mtime_ns": fmtime_ns, "info": cached_info}
            info = dict(cached_info)
            if cat_name == "patcher":
                # patchers 目录下仅知名依赖库才归为 library
                base_l = _dll_stem(p.name).lower()
                info["is_library"] = base_l.startswith(_LIB_PREFIXES)
            if info["is_library"]:
                library_count += 1
                if not include_libs:
                    continue

            slug, repo_url, repo_source = resolve_plugin_repo(
                rel_path,
                p.name,
                embedded_slug=info["embedded_repo_slug"],
                links=links,
                catalog=catalog,
            )
            ver = info["version"] or log_versions.get(info["display_name"].lower(), "")
            c_entry = cached_repos.get(slug) if slug else None
            latest_ver = (c_entry or {}).get("latest_version") or ""

            all_items.append({
                "name": p.name,
                "display_name": info["display_name"],
                "rel_path": rel_path,
                "full_path": str(p),
                "category": cat_name,
                "enabled": enabled,
                "is_library": info["is_library"],
                "version": ver,
                "company": info["company"],
                "description": info["description"],
                "size": info["size"],
                "mtime": info["mtime"],
                "repo_slug": slug,
                "repo_url": repo_url,
                "repo_source": repo_source,
                "embedded_repo_url": info["embedded_repo_url"],
                "latest_version": latest_ver,
                "latest_tag": (c_entry or {}).get("latest_tag") or "",
                "has_update": False,
                "update_status": "unchecked",
                "diff_reason": "",
                "checked_at": (c_entry or {}).get("checked_at") or "",
            })

    repo_groups: dict[str, dict[str, Any]] = {}
    cat_meta = catalog.get("repos") or {}
    for it in all_items:
        slug = it["repo_slug"]
        if not slug:
            continue
        if slug not in repo_groups:
            c_entry = cached_repos.get(slug) or {}
            meta = cat_meta.get(slug) or {}
            repo_groups[slug] = {
                "repo_slug": slug,
                "repo_url": it["repo_url"],
                "repo_name": meta.get("name") or slug.split("/", 1)[1],
                "repo_description": meta.get("description") or "",
                "version_scheme": meta.get("version_scheme") or "",
                "sources": set(),
                "dlls": [],
                "versions": [],
                "checked_at": c_entry.get("checked_at") or "",
                "latest_tag": c_entry.get("latest_tag") or "",
                "latest_version": c_entry.get("latest_version") or "",
                "release_name": c_entry.get("release_name") or "",
                "release_url": c_entry.get("release_url") or "",
                "published_at": c_entry.get("published_at") or "",
                "body": c_entry.get("body") or "",
                "assets": [
                    {
                        **a,
                        "supported": _is_supported_plugin_asset(str(a.get("name") or "")),
                        "recommended": bool(a.get("recommended")) and _is_supported_plugin_asset(str(a.get("name") or "")),
                    }
                    for a in (c_entry.get("assets") or [])
                ],
                "error": c_entry.get("error") or "",
            }
        grp = repo_groups[slug]
        grp["sources"].add(it["repo_source"])
        grp["dlls"].append(it)
        if it["version"]:
            grp["versions"].append(it["version"])

    repos_out: list[dict[str, Any]] = []
    updates_available = 0
    needs_review_count = 0
    last_checked = ""
    for slug, grp in sorted(repo_groups.items(), key=lambda kv: kv[0].lower()):
        local_ver = _max_version(grp.pop("versions"))
        grp["local_version"] = local_ver
        c_entry = cached_repos.get(slug) or {}
        v_scheme = grp.get("version_scheme") or ""
        has_upd, upd_status, match_method, match_note, changed_dlls, dirty = _evaluate_repo_update(
            grp, c_entry, plugin_state, v_scheme, crc_cache
        )
        crc_dirty_any = crc_dirty_any or dirty
        if has_upd:
            updates_available += 1
        elif upd_status == "needs_review":
            needs_review_count += 1
        if grp["checked_at"] and grp["checked_at"] > last_checked:
            last_checked = grp["checked_at"]
        grp["sources"] = sorted(grp["sources"])
        grp["has_update"] = has_upd
        grp["update_status"] = upd_status
        grp["match_method"] = match_method
        grp["match_note"] = match_note
        grp["changed_dlls"] = changed_dlls
        grp["ignored_tag"] = ((plugin_state.get("ignored") or {}).get(slug) or {}).get("tag") or ""
        grp["installed_tag"] = ((plugin_state.get("installed") or {}).get(slug) or {}).get("tag") or ""
        grp["dll_count"] = len(grp["dlls"])
        grp["enabled_count"] = sum(1 for d in grp["dlls"] if d["enabled"])
        repos_out.append(grp)

    if scan_cache_dirty or len(next_disk_cache) != len(disk_scan_cache):
        _save_scan_cache(next_disk_cache, cache_path)

    if crc_dirty_any:
        _save_crc_cache(crc_cache, cache_path)

    enabled_dlls = sum(1 for it in all_items if it["enabled"])
    linked_dlls = sum(1 for it in all_items if it["repo_slug"])
    return {
        "bepinex_root": str(bep_root),
        "bepinex_exists": True,
        "plugins": all_items,
        "repos": repos_out,
        "rate_limit": cache.get("rate_limit"),
        "summary": {
            "total_dlls": len(all_items),
            "enabled_dlls": enabled_dlls,
            "disabled_dlls": len(all_items) - enabled_dlls,
            "library_dlls": library_count,
            "linked_dlls": linked_dlls,
            "unlinked_dlls": len(all_items) - linked_dlls,
            "repo_count": len(repos_out),
            "updates_available": updates_available,
            "needs_review_count": needs_review_count,
            "last_checked_at": last_checked,
        },
    }


def _build_opener(cfg: dict[str, Any]) -> urllib.request.OpenerDirector:
    proxy = str((cfg.get("plugins") or {}).get("http_proxy") or "").strip()
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _github_headers(cfg: dict[str, Any], etag: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    token = str((cfg.get("plugins") or {}).get("github_token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-None-Match"] = etag
    return headers


def _extract_rate_limit(headers: Any) -> dict[str, Any] | None:
    if not headers:
        return None
    rem = headers.get("X-RateLimit-Remaining")
    lim = headers.get("X-RateLimit-Limit")
    rst = headers.get("X-RateLimit-Reset")
    if rem is None and lim is None:
        return None
    reset_iso = ""
    try:
        if rst:
            reset_iso = dt.datetime.fromtimestamp(int(rst)).strftime("%H:%M:%S")
    except Exception:
        pass
    return {
        "remaining": int(rem) if rem is not None and str(rem).isdigit() else None,
        "limit": int(lim) if lim is not None and str(lim).isdigit() else None,
        "reset_at": reset_iso,
    }


def _score_release_asset(name: str, cfg: dict[str, Any]) -> int:
    low = name.lower()
    if not low.endswith((".zip", ".7z", ".rar", ".dll")):
        return -500
    score = 0
    if low.endswith(".zip"):
        score += 20
    elif low.endswith(".7z"):
        score += 15
    elif low.endswith(".dll"):
        score += 10

    p_cfg = cfg.get("plugins") or {}
    for kw in p_cfg.get("preferred_asset_keywords") or []:
        k = str(kw).strip().lower()
        if k and k in low:
            score += 100
    for kw in p_cfg.get("exclude_asset_keywords") or []:
        k = str(kw).strip().lower()
        if k and k in low:
            # 若资产名同时明确含 KKS，则不误杀
            if "kks" not in low and "sunshine" not in low:
                score -= 150
    return score


def _normalize_release_payload(rel: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    tag = str(rel.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vVrR")
    raw_assets = rel.get("assets") or []
    assets: list[dict[str, Any]] = []
    for a in raw_assets:
        aname = str(a.get("name") or "")
        aurl = str(a.get("browser_download_url") or "")
        if not aname or not aurl:
            continue
        supported = _is_supported_plugin_asset(aname)
        assets.append({
            "name": aname,
            "url": aurl,
            "size": int(a.get("size") or 0),
            "score": _score_release_asset(aname, cfg),
            "supported": supported,
            "recommended": False,
        })
    assets.sort(key=lambda x: (-x["score"], x["name"].lower()))
    if assets and assets[0]["supported"] and assets[0]["score"] > -100:
        assets[0]["recommended"] = True
    return {
        "latest_tag": tag,
        "latest_version": latest_ver,
        "release_name": str(rel.get("name") or tag),
        "release_url": str(rel.get("html_url") or ""),
        "published_at": str(rel.get("published_at") or ""),
        "prerelease": bool(rel.get("prerelease")),
        "body": str(rel.get("body") or "")[:2000],
        "assets": assets,
        "error": "",
    }


def _fetch_repo_latest_release(
    slug: str,
    cfg: dict[str, Any],
    etag: str = "",
) -> tuple[str, dict[str, Any] | None, str, dict[str, Any] | None]:
    """返回 (status: ok|not_modified|error, parsed_release, new_etag, rate_limit)。"""
    p_cfg = cfg.get("plugins") or {}
    timeout = max(5, int(p_cfg.get("request_timeout") or 20))
    include_pre = bool(p_cfg.get("include_prerelease", False))
    opener = _build_opener(cfg)

    endpoints = (
        [f"https://api.github.com/repos/{slug}/releases?per_page=5"]
        if include_pre
        else [
            f"https://api.github.com/repos/{slug}/releases/latest",
            f"https://api.github.com/repos/{slug}/releases?per_page=5",
        ]
    )

    last_rl: dict[str, Any] | None = None
    for idx, api_url in enumerate(endpoints):
        req = urllib.request.Request(api_url, headers=_github_headers(cfg, etag=etag if idx == 0 else ""))
        try:
            with opener.open(req, timeout=timeout) as resp:
                last_rl = _extract_rate_limit(resp.headers)
                new_etag = resp.headers.get("ETag") or ""
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(data, list):
                    if not data:
                        return "error", {"error": "该仓库暂无已发布的 Release"}, new_etag, last_rl
                    picked = data[0]
                else:
                    picked = data
                return "ok", _normalize_release_payload(picked, cfg), new_etag, last_rl
        except urllib.error.HTTPError as e:
            last_rl = _extract_rate_limit(e.headers)
            if e.code == 304:
                return "not_modified", None, etag, last_rl
            if e.code == 404 and idx == 0 and len(endpoints) > 1:
                continue
            if e.code in (403, 429):
                rst = f"（重置时间 {last_rl['reset_at']}）" if last_rl and last_rl.get("reset_at") else ""
                return "error", {"error": f"GitHub API 限流 HTTP {e.code}{rst}，建议在设置中填写 GitHub Token"}, "", last_rl
            if e.code == 404:
                return "error", {"error": "仓库不存在或未发布 Release (HTTP 404)"}, "", last_rl
            return "error", {"error": f"GitHub 请求失败 HTTP {e.code}"}, "", last_rl
        except Exception as e:
            return "error", {"error": f"网络错误：{e}"}, "", last_rl
    return "error", {"error": "未找到可用 Release"}, "", last_rl


def check_plugin_updates(
    cfg: dict[str, Any],
    repo_slugs: list[str] | None = None,
    progress_cb: ProgressCB | None = None,
    links_path: Path | None = None,
    cache_path: Path | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """纯手动检查更新：按 repo_slug 去重请求 GitHub Releases API，必要时按 Range 拉取 ZIP 末尾目录指纹。"""
    scan = scan_local_plugins(
        cfg,
        include_libs=False,
        links_path=links_path,
        cache_path=cache_path,
        state_path=state_path,
    )
    repo_by_slug = {r["repo_slug"]: r for r in scan["repos"]}
    catalog = _load_catalog()

    if repo_slugs is None:
        targets = [r["repo_slug"] for r in scan["repos"]]
    else:
        seen: set[str] = set()
        targets = []
        for s in repo_slugs:
            slug, _ = _canonicalize_repo_slug(s, catalog)
            if slug and slug not in seen:
                seen.add(slug)
                targets.append(slug)

    cache = _load_update_cache(cache_path)
    repos_cache = cache.setdefault("repos", {})
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    results: list[dict[str, Any]] = []
    errors = 0
    latest_rl = cache.get("rate_limit")
    total = len(targets)

    for idx, slug in enumerate(targets, 1):
        if progress_cb:
            progress_cb(idx, max(total, 1), f"检查更新 {idx}/{total}：{slug}")
        prev = repos_cache.get(slug) or {}
        prev_etag = str(prev.get("etag") or "")
        status, parsed, new_etag, rl = _fetch_repo_latest_release(slug, cfg, etag=prev_etag)
        if rl:
            latest_rl = rl

        if status == "not_modified" and prev:
            entry = {**prev, "checked_at": now_iso, "error": ""}
            repos_cache[slug] = entry
        elif status == "ok" and parsed:
            entry = {**parsed, "etag": new_etag, "checked_at": now_iso}
            # 若 tag 未变且旧缓存已有同附件 zip_index，则保留复用
            if (
                prev.get("latest_tag") == entry.get("latest_tag")
                and isinstance(prev.get("zip_index"), dict)
            ):
                entry["zip_index"] = prev["zip_index"]
            repos_cache[slug] = entry
        else:
            errors += 1
            err_msg = (parsed or {}).get("error") or "检查失败"
            entry = {**prev, "checked_at": now_iso, "error": err_msg}
            repos_cache[slug] = entry
            diagnostics.log_event(
                "plugins",
                logging.WARNING,
                f"GitHub 检查更新失败：{slug} -> {err_msg}",
                extra={"repo_slug": slug, "status": status, "rate_limit": rl},
            )
        diagnostics.log_event(
            "plugins",
            logging.DEBUG,
            f"GitHub Release 查询结果：{slug} ({status})",
            extra={
                "repo_slug": slug,
                "status": status,
                "latest_tag": entry.get("latest_tag"),
                "assets_count": len(entry.get("assets") or []),
            },
        )

        # 对合集/非标准版本/缺版本号仓库，按需拉取远端 ZIP 末尾目录 CRC-32（与 tag 绑定缓存）
        grp = repo_by_slug.get(slug)
        if grp and status in ("ok", "not_modified") and entry.get("assets"):
            v_scheme = grp.get("version_scheme") or ""
            l_tag = entry.get("latest_tag") or entry.get("latest_version") or ""
            if _needs_zip_fingerprint(grp, l_tag, grp.get("local_version") or "", entry["assets"], v_scheme):
                z_asset = _pick_zip_asset_for_fingerprint(entry["assets"])
                existing_zi = entry.get("zip_index") if isinstance(entry.get("zip_index"), dict) else None
                if z_asset and (not existing_zi or existing_zi.get("asset_name") != z_asset["name"]):
                    if progress_cb:
                        progress_cb(idx, max(total, 1), f"读取 ZIP 目录指纹 {idx}/{total}：{z_asset['name']}")
                    zi = _inspect_remote_zip_entries(z_asset["url"], z_asset["name"], cfg)
                    if zi:
                        entry["zip_index"] = zi
                        repos_cache[slug] = entry
                        diagnostics.log_event(
                            "plugins",
                            logging.DEBUG,
                            f"ZIP Range 指纹读取成功：{slug} -> {z_asset['name']} ({len(zi.get('dlls') or [])} DLL)",
                            extra={"repo_slug": slug, "asset_name": z_asset["name"], "dlls": len(zi.get("dlls") or [])},
                        )
                    else:
                        diagnostics.log_event(
                            "plugins",
                            logging.WARNING,
                            f"ZIP Range 指纹读取未命中/已降级：{slug} -> {z_asset['name']}",
                            extra={"repo_slug": slug, "asset_name": z_asset["name"]},
                        )

        results.append({"repo_slug": slug, "status": status, **entry})

    cache["rate_limit"] = latest_rl
    _save_update_cache(cache, cache_path)

    updated_scan = scan_local_plugins(
        cfg,
        include_libs=False,
        links_path=links_path,
        cache_path=cache_path,
        state_path=state_path,
    )
    return {
        "checked_count": total,
        "updates_available": updated_scan["summary"]["updates_available"],
        "needs_review_count": updated_scan["summary"]["needs_review_count"],
        "errors": errors,
        "rate_limit": latest_rl,
        "results": results,
        "scan": updated_scan,
    }


def _download_url_to_file(
    url: str,
    dst_file: Path,
    cfg: dict[str, Any],
    progress_cb: ProgressCB | None = None,
    label: str = "下载",
) -> Path:
    if not url.startswith(("https://", "http://")):
        raise ToolError("invalid_url", f"非法下载地址：{url}")
    p_cfg = cfg.get("plugins") or {}
    timeout = max(15, int(p_cfg.get("download_timeout") or 180))
    opener = _build_opener(cfg)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    dst_file.parent.mkdir(parents=True, exist_ok=True)
    with opener.open(req, timeout=timeout) as resp:
        total_len = int(resp.headers.get("Content-Length") or 0)
        got = 0
        with dst_file.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                if progress_cb and total_len > 0:
                    progress_cb(got, total_len, f"{label} ({got * 100 // total_len}%)")
    if not dst_file.is_file() or dst_file.stat().st_size == 0:
        raise ToolError("download_empty", f"下载文件为空：{dst_file.name}")
    return dst_file


def _plan_bepinex_deploy(
    staging_root: Path,
    downloaded_file: Path,
    bepinex_root: Path,
) -> list[tuple[Path, Path]]:
    """从下载包规划部署到 bepinex_root 的 (src_file, dst_file) 映射。"""
    low_name = downloaded_file.name.lower()
    if low_name.endswith(".dll"):
        # 单 DLL 文件：优先匹配本地已有同名位置，否则放到 plugins/
        rel_hit = _find_existing_dll_rel(bepinex_root, downloaded_file.name)
        target_rel = rel_hit or f"plugins/{downloaded_file.name}"
        return [(downloaded_file, bepinex_root / target_rel)]

    if downloaded_file.suffix.lower() not in ARCHIVE_EXTS:
        raise ToolError("unsupported_asset", f"不支持的插件包格式：{downloaded_file.name}")

    extract_root = staging_root / "extracted"
    extract_root.mkdir(parents=True, exist_ok=True)
    cands = extract_archive(downloaded_file, extract_root)
    if not cands:
        raise ToolError("empty_archive", f"压缩包内没有可用文件：{downloaded_file.name}")

    # 1. 检测包内是否含有 BepInEx/ 子树
    has_bep_tree = any("/bepinex/" in ("/" + c["rel_path"].replace("\\", "/").lower()) for c in cands)
    has_top_pp = any(
        c["rel_path"].replace("\\", "/").lower().lstrip("/").startswith(("plugins/", "patchers/"))
        for c in cands
    )

    plan: list[tuple[Path, Path]] = []
    for c in cands:
        sf = Path(c["path"])
        rel = c["rel_path"].replace("\\", "/").lstrip("/")
        rel_low = rel.lower()

        if has_bep_tree:
            marker = "bepinex/"
            idx = ("/" + rel_low).find("/" + marker)
            if idx < 0:
                continue
            sub_rel = rel[idx + len(marker) :]
        elif has_top_pp:
            sub_rel = rel
        else:
            # 散装插件包：若为 DLL 优先覆盖本地同名位置，其余放到 plugins/<rel>
            if sf.suffix.lower() == ".dll":
                hit = _find_existing_dll_rel(bepinex_root, sf.name)
                sub_rel = hit or f"plugins/{rel}"
            else:
                sub_rel = f"plugins/{rel}"

        sub_rel = sub_rel.lstrip("/")
        if not sub_rel or ".." in Path(sub_rel).parts:
            continue
        dst = bepinex_root / sub_rel
        # 压缩包内路径与本地子目录不一致时（如 HF Patch 归类目录），若本地已存在同名 DLL 则原位覆盖，避免重复安装
        if sf.suffix.lower() == ".dll" and not _existing_file_or_disabled(dst):
            hit = _find_existing_dll_rel(bepinex_root, sf.name)
            if hit:
                dst = bepinex_root / hit
        if not is_subpath(dst, bepinex_root):
            continue
        plan.append((sf, dst))
    return plan


def _existing_file_or_disabled(dst: Path) -> bool:
    """检查目标文件或其 .disabled / .dl_ 禁用变体是否已存在。"""
    if dst.is_file():
        return True
    if dst.suffix.lower() == ".dll":
        if dst.with_name(dst.name + ".disabled").is_file():
            return True
        if dst.with_name(dst.stem + ".dl_").is_file():
            return True
    return False


def _find_existing_dll_rel(bepinex_root: Path, dll_name: str) -> str:
    """在本地 BepInEx/plugins 与 patchers 下查找同名 DLL（含 .disabled / .dl_）的相对路径。"""
    target_low = _normalize_enabled_name(dll_name).lower()
    for sub in ("plugins", "patchers"):
        base = bepinex_root / sub
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            if _normalize_enabled_name(p.name).lower() == target_low:
                return _normalize_enabled_name(p.relative_to(bepinex_root).as_posix())
    return ""


def apply_plugin_update(
    cfg: dict[str, Any],
    repo_slug: str,
    asset_name: str | None = None,
    asset_url: str | None = None,
    allow_downgrade: bool | None = None,
    install_new_files: bool = False,
    progress_cb: ProgressCB | None = None,
    links_path: Path | None = None,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """安全执行插件更新：进程检测 → 精简备份 BepInEx → 下载校验 → 仅更新已有文件（默认）/防降级部署。"""
    slug, _ = _canonicalize_repo_slug(repo_slug)
    if not slug:
        slug, _ = normalize_github_url(repo_slug, strict=True)
    bep_root = resolve_bepinex_root(cfg)
    if not bep_root or not bep_root.is_dir():
        raise ToolError("bepinex_missing", "未配置或未找到 BepInEx 目录，请先在设置中配置游戏路径")

    danger = cfg.get("danger") or {}
    p_cfg = cfg.get("plugins") or {}

    if not danger.get("skip_game_process_check"):
        running = detect_running_processes(p_cfg.get("game_processes") or [])
        if running:
            raise ToolError(
                "game_running",
                f"检测到游戏进程正在运行：{', '.join(running)}。请先关闭游戏再执行插件更新。",
            )

    # 确定要下载的资产
    picked_url = (asset_url or "").strip()
    picked_name = (asset_name or "").strip()
    if not picked_url:
        cache = _load_update_cache(cache_path)
        c_entry = (cache.get("repos") or {}).get(slug)
        if not c_entry or not c_entry.get("assets"):
            if progress_cb:
                progress_cb(0, 100, f"获取 {slug} Release 信息…")
            status, parsed, new_etag, rl = _fetch_repo_latest_release(slug, cfg)
            if status != "ok" or not parsed:
                raise ToolError("release_fetch_failed", (parsed or {}).get("error") or "无法获取 Release 信息")
            c_entry = {**parsed, "etag": new_etag, "checked_at": dt.datetime.now().isoformat(timespec="seconds")}
            cache.setdefault("repos", {})[slug] = c_entry
            if rl:
                cache["rate_limit"] = rl
            _save_update_cache(cache, cache_path)
        assets = c_entry.get("assets") or []
        if not assets:
            raise ToolError("no_release_assets", f"{slug} 最新 Release 中没有可下载的附件")
        chosen = None
        if picked_name:
            chosen = next((a for a in assets if a["name"] == picked_name), None)
        if not chosen:
            supported_assets = [a for a in assets if _is_supported_plugin_asset(str(a.get("name") or ""))]
            if not supported_assets:
                raise ToolError(
                    "unsupported_asset",
                    f"{slug} 最新 Release 仅含不支持的附件格式（仅支持 .zip / .7z / .rar / .dll），请前往 GitHub 手动查看",
                )
            chosen = next((a for a in supported_assets if a.get("recommended")), supported_assets[0])
        picked_url = chosen["url"]
        picked_name = chosen["name"]
    if not picked_name:
        picked_name = Path(urllib.parse.urlparse(picked_url).path).name or "plugin_update.zip"
    if not _is_supported_plugin_asset(picked_name):
        raise ToolError(
            "unsupported_asset",
            f"不支持的插件包格式：{picked_name}（仅支持 .zip / .7z / .rar / .dll）",
        )

    # 1. 更新前先精简备份整个 BepInEx（自动跳过日志与缓存）
    backup_session_path = ""
    backup_stats: dict[str, Any] | None = None
    if not danger.get("skip_pre_update_backup"):
        backup_root = Path(cfg["paths"]["backup_root"])
        safe_tag = slug.replace("/", "_")
        sess = make_backup_session(
            f"bepinex_update_{safe_tag}",
            backup_root,
            meta={
                "kind": "bepinex_snapshot",
                "repo_slug": slug,
                "summary": f"更新 {slug} ({picked_name}) 前的 BepInEx 备份",
            },
        )
        backup_session_path = str(sess)
        backup_stats = backup_directory_filtered(
            bep_root,
            sess / "BepInEx",
            p_cfg.get("bepinex_backup_excludes") or [],
            progress_cb=progress_cb,
        )
        write_backup_meta(
            sess,
            {
                "tag": f"bepinex_update_{safe_tag}",
                "kind": "bepinex_snapshot",
                "repo_slug": slug,
                "summary": f"更新 {slug} ({picked_name}) 前的 BepInEx 备份",
                "backup_stats": backup_stats,
            },
        )

    # 2. 下载并校验资产
    eff_allow_downgrade = bool(
        allow_downgrade if allow_downgrade is not None else danger.get("allow_plugin_downgrade")
    )
    updated_files: list[str] = []
    added_files: list[str] = []
    skipped_new_files: list[str] = []
    skipped_downgrades: list[dict[str, str]] = []
    preserved_configs: list[str] = []

    with tempfile.TemporaryDirectory(prefix="kks_desk_plug_", dir=str(temp_root())) as tmp_s:
        tmp_dir = Path(tmp_s)
        dl_path = tmp_dir / Path(picked_name).name
        if progress_cb:
            progress_cb(0, 100, f"下载 {picked_name}…")
        _download_url_to_file(picked_url, dl_path, cfg, progress_cb=progress_cb, label=f"下载 {picked_name}")

        if progress_cb:
            progress_cb(85, 100, "校验并规划部署文件…")
        plan = _plan_bepinex_deploy(tmp_dir, dl_path, bep_root)
        if not plan:
            raise ToolError("empty_plugin_payload", f"{picked_name} 内未发现可部署到 BepInEx 的文件")

        total = len(plan)
        for idx, (sf, dst) in enumerate(plan, 1):
            rel_str = dst.relative_to(bep_root).as_posix()
            if progress_cb:
                progress_cb(idx, total, f"部署 {idx}/{total}：{rel_str}")

            # 保护用户已有 BepInEx/config/*.cfg
            rel_low = rel_str.lower()
            if rel_low.startswith("config/") and dst.exists():
                preserved_configs.append(rel_str)
                continue

            # 若目标存在 .disabled / .dl_ 变体且当前非禁用文件，保持原禁用状态同步更新
            actual_dst = dst
            if not dst.exists() and dst.suffix.lower() == ".dll":
                dis_cand = dst.with_name(dst.name + ".disabled")
                dl_cand = dst.with_name(dst.stem + ".dl_")
                if dis_cand.exists():
                    actual_dst = dis_cand
                elif dl_cand.exists():
                    actual_dst = dl_cand

            existed = actual_dst.is_file()
            # 默认仅更新本地已有文件，不擅自安装压缩包中未安装的新插件或多余文件
            if not existed and not install_new_files:
                skipped_new_files.append(rel_str)
                continue

            if existed and dst.suffix.lower() == ".dll" and not eff_allow_downgrade:
                old_info = inspect_plugin_dll(actual_dst)
                new_info = inspect_plugin_dll(sf)
                if old_info["version"] and new_info["version"]:
                    if compare_versions(new_info["version"], old_info["version"]) == "downgrade":
                        skipped_downgrades.append({
                            "rel_path": rel_str,
                            "existing_version": old_info["version"],
                            "incoming_version": new_info["version"],
                        })
                        continue

            actual_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sf, actual_dst)
            if actual_dst.stat().st_size != sf.stat().st_size:
                raise ToolError("deploy_verify_failed", f"写入校验失败：{rel_str}")
            if existed:
                updated_files.append(rel_str)
            else:
                added_files.append(rel_str)

    # 记录已安装 Release 收据，避免非标准版本号合集更新后反复提示
    try:
        cache_now = _load_update_cache(cache_path)
        c_entry_now = (cache_now.get("repos") or {}).get(slug) or {}
        installed_tag = str(c_entry_now.get("latest_tag") or c_entry_now.get("latest_version") or "").strip()
        if installed_tag and (updated_files or added_files):
            crc_cache_now = _load_crc_cache(cache_path)
            crc_dirty_rec = False
            dll_crcs: dict[str, int] = {}
            for rel_item in updated_files + added_files:
                if not rel_item.lower().endswith(".dll"):
                    continue
                cand_f = bep_root / rel_item
                if not cand_f.is_file():
                    cand_f = cand_f.with_name(cand_f.name + ".disabled")
                if not cand_f.is_file():
                    cand_f = (bep_root / rel_item).with_suffix(".dl_")
                if cand_f.is_file():
                    _, crc_val, dirty_f = _compute_file_crc32(cand_f, crc_cache_now)
                    crc_dirty_rec = crc_dirty_rec or dirty_f
                    dll_crcs[_normalize_enabled_name(rel_item).lower()] = crc_val
            if crc_dirty_rec:
                _save_crc_cache(crc_cache_now, cache_path)
            with _STATE_LOCK:
                st_data = _load_plugin_state(None, cache_path)
                st_data["installed"][slug] = {
                    "tag": installed_tag,
                    "asset_name": picked_name,
                    "installed_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "dll_crcs": dll_crcs,
                }
                _save_plugin_state(st_data, None, cache_path)
    except Exception:
        pass

    rep_dir = Path(backup_session_path) if backup_session_path else (RUNTIME_DIR / "reports")
    rep_dir.mkdir(parents=True, exist_ok=True)
    rep_path = rep_dir / f"plugin_update_{slug.replace('/', '_')}.json"
    payload = {
        "repo_slug": slug,
        "asset_name": picked_name,
        "asset_url": picked_url,
        "install_new_files": bool(install_new_files),
        "backup_session": backup_session_path,
        "backup_stats": backup_stats,
        "updated_files": updated_files,
        "added_files": added_files,
        "skipped_new_files": skipped_new_files,
        "skipped_downgrades": skipped_downgrades,
        "preserved_configs": preserved_configs,
    }
    rep_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    diagnostics.log_event(
        "plugins",
        logging.INFO,
        f"插件更新完成：{slug} ({picked_name})",
        extra={
            "repo_slug": slug,
            "asset_name": picked_name,
            "install_new_files": bool(install_new_files),
            "updated": len(updated_files),
            "added": len(added_files),
            "skipped_new": len(skipped_new_files),
            "skipped_downgrades": len(skipped_downgrades),
            "preserved_configs": len(preserved_configs),
        },
    )
    return {**payload, "report_path": str(rep_path)}


def toggle_plugin_enabled(cfg: dict[str, Any], rel_path: str, enabled: bool) -> dict[str, Any]:
    """启用或禁用指定插件 DLL（.dll <-> .dll.disabled）。"""
    bep_root = resolve_bepinex_root(cfg)
    if not bep_root or not bep_root.is_dir():
        raise ToolError("bepinex_missing", "未配置或未找到 BepInEx 目录")

    danger = cfg.get("danger") or {}
    if not danger.get("skip_game_process_check"):
        running = detect_running_processes((cfg.get("plugins") or {}).get("game_processes") or [])
        if running:
            raise ToolError("game_running", f"游戏正在运行（{', '.join(running)}），请先关闭游戏再启停插件")

    clean_rel = (rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not clean_rel or ".." in Path(clean_rel).parts:
        raise ToolError("invalid_path", "非法插件路径")
    src = bep_root / clean_rel
    if not is_subpath(src, bep_root) or not src.is_file():
        raise ToolError("plugin_not_found", f"插件文件不存在：{clean_rel}")

    low = src.name.lower()
    if enabled:
        if low.endswith(".dll.disabled"):
            dst = src.with_name(src.name[:-9])
        elif low.endswith(".dl_"):
            dst = src.with_name(src.name[:-4] + ".dll")
        else:
            return {"ok": True, "rel_path": clean_rel, "enabled": True}
    else:
        if _is_plugin_disabled(src.name):
            return {"ok": True, "rel_path": clean_rel, "enabled": False}
        dst = src.with_name(src.name + ".disabled")

    if dst.exists():
        raise ToolError("target_exists", f"目标文件已存在，无法切换状态：{dst.name}")
    src.rename(dst)
    diagnostics.log_event(
        "plugins",
        logging.INFO,
        f"插件状态切换：{'启用' if enabled else '禁用'} {clean_rel}",
        extra={"from": clean_rel, "to": dst.relative_to(bep_root).as_posix(), "enabled": enabled},
    )
    return {
        "ok": True,
        "rel_path": dst.relative_to(bep_root).as_posix(),
        "enabled": enabled,
    }


def fetch_github_release_for_import(repo_or_release_url: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """根据仓库或 Release 链接手动拉取 Release 资产列表，供一键导入选择。"""
    raw = (repo_or_release_url or "").strip()
    tag_match = _GH_TAG_RE.match(raw)
    p_cfg = cfg.get("plugins") or {}
    timeout = max(5, int(p_cfg.get("request_timeout") or 20))
    opener = _build_opener(cfg)

    if tag_match:
        slug, repo_url = normalize_github_url(f"{tag_match.group(1)}/{tag_match.group(2)}", strict=True)
        tag = urllib.parse.unquote(tag_match.group(3))
        api_url = f"https://api.github.com/repos/{slug}/releases/tags/{urllib.parse.quote(tag)}"
        req = urllib.request.Request(api_url, headers=_github_headers(cfg))
        try:
            with opener.open(req, timeout=timeout) as resp:
                rl = _extract_rate_limit(resp.headers)
                rel = json.loads(resp.read().decode("utf-8", errors="replace"))
                norm = _normalize_release_payload(rel, cfg)
                return {"repo_slug": slug, "repo_url": repo_url, "rate_limit": rl, **norm}
        except urllib.error.HTTPError as e:
            raise ToolError("github_fetch_failed", f"拉取 Release 失败 HTTP {e.code}")
        except Exception as e:
            raise ToolError("github_fetch_failed", f"网络错误：{e}")

    slug, repo_url = normalize_github_url(raw, strict=True)
    status, parsed, _etag, rl = _fetch_repo_latest_release(slug, cfg)
    if status != "ok" or not parsed:
        raise ToolError("github_fetch_failed", (parsed or {}).get("error") or "无法拉取该仓库 Release")
    return {"repo_slug": slug, "repo_url": repo_url, "rate_limit": rl, **parsed}


def download_github_asset_to_temp(
    asset_url: str,
    asset_name: str,
    cfg: dict[str, Any],
    progress_cb: ProgressCB | None = None,
) -> Path:
    """将选中的 GitHub Release 资产下载到临时目录供预览导入。"""
    tmp_dir = Path(tempfile.mkdtemp(prefix="kks_gh_imp_", dir=str(temp_root())))
    safe_name = Path(asset_name or "release_asset.zip").name
    if not _is_supported_plugin_asset(safe_name):
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ToolError("unsupported_asset", f"不支持的插件包格式：{safe_name}（仅支持 .zip / .7z / .rar / .dll）")
    return _download_url_to_file(asset_url, tmp_dir / safe_name, cfg, progress_cb=progress_cb, label=f"下载 {safe_name}")
