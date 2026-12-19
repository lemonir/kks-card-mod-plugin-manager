"""统一解析层：角色卡（女/男）、服装卡（含尾部 KKEx）、场景卡、zipmod 与版本对比。"""
from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import msgpack

from .author_matcher import match_existing_author
from .config import VENDOR_KKTOOLS
from .safety import ToolError

if str(VENDOR_KKTOOLS) not in sys.path:
    sys.path.insert(0, str(VENDOR_KKTOOLS))

from kktools_core import kk_card, scene_card  # noqa: E402

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
FILENAME_AUTHOR_RE = re.compile(r"^\s*[\[(【［（「『〔]([^\]\)】］）」』〕]{1,60})[\])】］）」』〕]")
INVALID_AUTHORS = {
    "", "-", "unknown", "[unknown]", "anonymous", "n/a", "none",
    "null", "undefined", "作者", "未知", "无", "unbekannt",
    "不明", "名無し", "ななし", "匿名", "作者不明", "未設定",
    "なし", "無し", "無名", "noname", "no name", "nobody", "default",
}

AUTHOR_KEY_HINTS = ("marco.authordata", "authordata", "author")
UAR_KEY_HINTS = ("universalautoresolver", "autoresolver")

_BRACKET_PAIRS = (
    ("[", "]"),
    ("(", ")"),
    ("【", "】"),
    ("［", "］"),
    ("（", "）"),
    ("「", "」"),
    ("『", "』"),
    ("〔", "〕"),
)
_TRAILING_BRACKET_PAIRS = (("[", "]"), ("【", "】"), ("［", "］"))
_STRIP_BRACKETS = "[](){}<>【】［］（）「」『』〔〕 \t\u3000\r\n"
_NON_AUTHOR_TAGS = {
    "kk", "kks", "kk/kks", "kks/kk", "koikatu", "koikatsu", "koikatsusunshine",
    "sunshine", "mod", "mods", "zipmod", "chara", "characard", "card", "cards",
    "coord", "coordinate", "clothes", "scene", "studio", "free", "public",
    "patreon", "fanbox", "fantia", "pixiv", "booth", "oc", "original",
    "nsfw", "sfw", "r18", "r-18", "wip", "new", "update", "updated", "fix",
    "fixed", "lite", "full", "pack", "collection", "set",
    "配布", "キャラ配布", "衣装配布", "カード配布", "無料", "無償", "限定",
    "支援者限定", "キャラ", "キャラカード", "衣装", "コーデ", "シーン",
    "コイカツ", "コイカツサンシャイン", "恋活", "恋活sunshine",
    "角色", "角色卡", "服装", "服装卡", "场景", "场景卡",
    "合集", "整合", "整合包", "免费", "全年龄", "禁止二配", "二配禁止",
}
_VER_TAG_RE = re.compile(r"^v(?:er\.?)?\s*\d+(?:\.\d+)*[a-z]?$", re.IGNORECASE)
_NUM_TAG_RE = re.compile(r"^#?\d+(?:[-_./]\d+)*$")
_BY_AUTHOR_RE = re.compile(
    r"(?:^|[\s_./\-])(?:by|作[:：]|作者[:：_])\s*([^\s\\/:*?\"<>|\[\]()【】（）]{1,40})",
    re.IGNORECASE,
)


def _strip_known_ext(name: str) -> str:
    s = Path(str(name or "")).name
    low = s.lower()
    for ext in (".zipmod.xltd", ".zipmod_", ".zipmod", ".png", ".jpg", ".jpeg", ".zip", ".7z", ".rar"):
        if low.endswith(ext):
            return s[: -len(ext)]
    return s


def _is_non_author_tag(s: str) -> bool:
    t = str(s or "").strip(_STRIP_BRACKETS).strip()
    if not t:
        return True
    low = t.lower()
    if low in INVALID_AUTHORS or low in _NON_AUTHOR_TAGS:
        return True
    if _VER_TAG_RE.match(t) or _NUM_TAG_RE.match(t) or UUID_RE.match(t):
        return True
    return False


def extract_author_from_name(name: str) -> str | None:
    """从文件名/压缩包名中提取作者（支持中英日全角括号、跳过前置标签及 by/作： 写法）。"""
    stem = _strip_known_ext(name).strip()
    if not stem:
        return None

    # 1. 连续解析开头成对括号（支持 [[Frankme]]、跳过 [KKS]【配布】 等非作者标签）
    rest = stem
    while rest:
        rest = rest.lstrip()
        matched_pair = None
        for op, cl in _BRACKET_PAIRS:
            if rest.startswith(op):
                end_idx = rest.find(cl, len(op))
                if end_idx > len(op):
                    matched_pair = (op, cl, end_idx)
                    break
        if not matched_pair:
            break
        op, cl, end_idx = matched_pair
        inner = rest[len(op):end_idx].strip(_STRIP_BRACKETS)
        rest = rest[end_idx + len(cl):]
        if inner and not _is_non_author_tag(inner) and len(inner) <= 60:
            return inner

    # 2. 检查 by / 作： / 作者：
    m_by = _BY_AUTHOR_RE.search(stem)
    if m_by:
        cand = m_by.group(1).strip(_STRIP_BRACKETS)
        if cand and not _is_non_author_tag(cand):
            return cand

    # 3. 结尾方括号/黑括号（避免把末尾 (OC)/(Patreon) 误判为作者）
    tail = stem.rstrip()
    for op, cl in _TRAILING_BRACKET_PAIRS:
        if tail.endswith(cl):
            start_idx = tail.rfind(op, 0, len(tail) - len(cl))
            if start_idx >= 0:
                inner = tail[start_idx + len(op) : len(tail) - len(cl)].strip(_STRIP_BRACKETS)
                if inner and not _is_non_author_tag(inner) and len(inner) <= 60:
                    return inner

    return None


def _lz4_decompress_block(src: bytes, max_output: int = 16 * 1024 * 1024) -> bytes:
    """纯 Python LZ4 raw block 解压（带长度与越界保护）。"""
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while i < n:
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        if i + lit_len > n or len(out) + lit_len > max_output:
            return b""
        out.extend(src[i : i + lit_len])
        i += lit_len
        if i >= n:
            break
        if i + 2 > n:
            return b""
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            return b""
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while i < n:
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        if len(out) + match_len > max_output:
            return b""
        start = len(out) - offset
        for j in range(match_len):
            out.append(out[start + j])
    return bytes(out)


def _unpack_msgpack_ext(ext: msgpack.ExtType) -> Any:
    """解包 MessagePack-CSharp LZ4Block (code=99) 与 LZ4BlockArray (code=98)。"""
    try:
        if ext.code == 99:
            u = msgpack.Unpacker(raw=False, strict_map_key=False)
            u.feed(ext.data)
            orig_len = next(u)
            if not isinstance(orig_len, int) or orig_len < 0 or orig_len > 16 * 1024 * 1024:
                return None
            raw = _lz4_decompress_block(ext.data[u.tell():], max_output=max(orig_len, 1))
            if not raw:
                return None
            return msgpack.unpackb(raw, raw=False, strict_map_key=False)
        if ext.code == 98:
            u = msgpack.Unpacker(raw=False, strict_map_key=False)
            u.feed(ext.data)
            lengths = next(u)
            if not isinstance(lengths, list):
                return None
            chunks: list[bytes] = []
            for block_len in lengths:
                block = next(u)
                if not isinstance(block, (bytes, bytearray)) or not isinstance(block_len, int) or block_len < 0:
                    return None
                dec = _lz4_decompress_block(bytes(block), max_output=max(block_len, 1))
                if not dec:
                    return None
                chunks.append(dec)
            return msgpack.unpackb(b"".join(chunks), raw=False, strict_map_key=False)
    except Exception:
        return None
    return ext


def _deep_unpack(obj: Any, depth: int = 0) -> Any:
    """递归解包 KKEx 中嵌套的 msgpack bytes 与 MessagePack-CSharp LZ4 ExtType。"""
    if depth > 8:
        return obj
    if isinstance(obj, msgpack.ExtType):
        unpacked = _unpack_msgpack_ext(obj)
        if unpacked is obj or unpacked is None:
            return unpacked
        return _deep_unpack(unpacked, depth + 1)
    if isinstance(obj, (bytes, bytearray)):
        try:
            unpacked = msgpack.unpackb(bytes(obj), raw=False, strict_map_key=False)
            return _deep_unpack(unpacked, depth + 1)
        except Exception:
            return None
    if isinstance(obj, dict):
        return {str(k): _deep_unpack(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_deep_unpack(v, depth + 1) for v in obj]
    return obj


def _extract_creatornames(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > 10:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("_creatornames", "creatornames"):
                vals = v if isinstance(v, list) else [v]
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        out.append(item.strip())
            else:
                _extract_creatornames(v, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _extract_creatornames(v, out, depth + 1)


def _extract_from_kkex(kkex: dict | None) -> tuple[list[tuple[str, str]], list[str]]:
    """从 KKEx 字典提取 (作者候选列表, UAR ModID 列表)。"""
    authors: list[tuple[str, str]] = []
    card_info_authors: list[str] = []
    mod_ids: set[str] = set()
    if not isinstance(kkex, dict):
        return authors, []

    def walk_mods(o: Any, depth: int = 0) -> None:
        if depth > 10:
            return
        if isinstance(o, msgpack.ExtType):
            walk_mods(_deep_unpack(o), depth + 1)
        elif isinstance(o, (bytes, bytearray)):
            walk_mods(_deep_unpack(o), depth + 1)
        elif isinstance(o, dict):
            for k, v in o.items():
                if str(k).lower() in ("modid", "guid", "modguid") and isinstance(v, str) and v.strip():
                    mod_ids.add(v.strip())
                else:
                    walk_mods(v, depth + 1)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk_mods(v, depth + 1)

    for key, val in kkex.items():
        kl = str(key).lower()
        if any(h in kl for h in AUTHOR_KEY_HINTS):
            blob = _deep_unpack(val)
            found: list[str] = []
            if isinstance(blob, list):
                for item in blob:
                    if isinstance(item, dict):
                        for k, v in item.items():
                            if "author" in str(k).lower():
                                vals = v if isinstance(v, list) else [v]
                                found.extend(x for x in vals if isinstance(x, str))
            elif isinstance(blob, dict):
                for k, v in blob.items():
                    if "author" in str(k).lower() and isinstance(v, str):
                        found.append(v)
            for name in found:
                if name.strip():
                    authors.append((name.strip(), "authordata"))
        if "additional_card_info" in kl:
            blob = _deep_unpack(val)
            _extract_creatornames(blob, card_info_authors)
        if any(h in kl for h in UAR_KEY_HINTS):
            walk_mods(val)

    if card_info_authors:
        for cname, _cnt in Counter(card_info_authors).most_common():
            authors.append((cname, "card_info"))

    return authors, sorted(mod_ids)


def sanitize_folder_name(name: str, max_len: int = 80) -> str:
    s = str(name or "").strip().strip(_STRIP_BRACKETS)
    s = BAD_CHARS.sub("_", s)
    s = re.sub(r"_+", "_", s).strip(" ._")
    return (s[:max_len] or "_")


def _sanitize_fallback_dir(name: str) -> str:
    """规范兜底目录名，保留用户配置的前导 '_'（如 _未分类）。"""
    raw = str(name or "").strip()
    prefix = "_" if raw.startswith("_") else ""
    cleaned = sanitize_folder_name(raw.lstrip("_"))
    if not cleaned or cleaned == "_":
        return "_未分类"
    return f"{prefix}{cleaned}"


def resolve_author_folder(
    candidates: list[tuple[str, str]],
    cfg: dict[str, Any],
    existing_map: dict[str, str] | None = None,
) -> tuple[str, str | None, str]:
    """从候选列表选出规范作者目录名 → (folder_name, raw_author, source)。"""
    ac = cfg.get("authors", {})
    fallback = _sanitize_fallback_dir(ac.get("fallback_dir", "_未分类"))
    max_len = int(ac.get("max_author_len", 80))
    invalid = INVALID_AUTHORS | {str(x).strip().lower() for x in ac.get("invalid_values", [])}
    aliases = {str(k).strip().lower(): str(v).strip() for k, v in (ac.get("aliases") or {}).items()}

    for raw, source in candidates:
        s = str(raw or "").strip().strip(_STRIP_BRACKETS)
        if not s:
            continue
        low = s.lower()
        if low in invalid or UUID_RE.match(s) or len(s) > max_len:
            continue
        mapped = aliases.get(low, s)
        cleaned = sanitize_folder_name(mapped, max_len=max_len)
        if not cleaned or cleaned == "_" or cleaned.lower() in invalid:
            continue
        if existing_map:
            matched, _cross = match_existing_author(cleaned, existing_map)
            if matched:
                cleaned = matched
        return cleaned, str(raw).strip(), source

    return fallback, None, "unclassified"


def parse_coordinate_bytes(data: bytes, thumb_len: int) -> dict[str, Any]:
    """解析服装卡（【KoiKatuClothes】/【KoiKatuClothesSun】）及尾部 KKEx 扩展块。"""
    r = kk_card._Reader(data)
    r.pos = thumb_len
    _product_no = r.read_int32()
    marker = r.read_cs_string()
    version = r.read_cs_string()
    coord_name = r.read_cs_string()
    body_len = r.read_int32()
    if body_len < 0:
        raise ToolError("coordinate_invalid", "服装卡数据长度异常")
    r.read(body_len)

    authors: list[tuple[str, str]] = []
    mod_ids: list[str] = []

    if r.pos < len(data):
        try:
            tag = r.read_cs_string()
            if tag == "KKEx" and r.pos + 8 <= len(data):
                _kkex_ver = r.read_int32()
                kkex_len = r.read_int32()
                if 0 < kkex_len <= len(data) - r.pos:
                    kkex_raw = r.read(kkex_len)
                    kkex_obj = msgpack.unpackb(kkex_raw, raw=False, strict_map_key=False)
                    authors, mod_ids = _extract_from_kkex(kkex_obj)
        except Exception:
            # 旧版服装卡可能无 KKEx 或格式截断，不影响服装卡本体识别
            pass

    game = kk_card.COORDINATE_MARKERS.get(marker, ("KK", "服装卡"))[0]
    return {
        "marker": marker,
        "version": version,
        "game": game,
        "display_name": coord_name.strip(),
        "authors": authors,
        "mod_ids": mod_ids,
    }


_UAR_SIG = b"com.bepis.sideloader.universalautoresolver"


def _walk_mod_ids(obj: Any, out: set[str], depth: int = 0) -> None:
    if depth > 10:
        return
    if isinstance(obj, msgpack.ExtType):
        _walk_mod_ids(_deep_unpack(obj), out, depth + 1)
    elif isinstance(obj, (bytes, bytearray)):
        _walk_mod_ids(_deep_unpack(obj), out, depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in ("modid", "guid", "modguid") and isinstance(v, str) and v.strip():
                out.add(v.strip())
            else:
                _walk_mod_ids(v, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _walk_mod_ids(v, out, depth + 1)


def extract_all_scene_mod_ids(raw: bytes) -> list[str]:
    """扫描场景卡全部 UAR 块（内嵌角色 + Studio 场景道具/地图）并合并角色卡提取兜底。"""
    mod_ids: set[str] = set()
    sig_len = len(_UAR_SIG)
    n = len(raw)

    pos = -1
    while True:
        pos = raw.find(_UAR_SIG, pos + 1)
        if pos < 0:
            break
        start = pos + sig_len
        next_pos = raw.find(_UAR_SIG, start)
        end = min(next_pos if next_pos > start else n, start + 8 * 1024 * 1024)
        up = msgpack.Unpacker(raw=False, strict_map_key=False)
        up.feed(raw[start:end])
        try:
            val = next(iter(up))
            _walk_mod_ids(val, mod_ids)
        except Exception:
            pass

    try:
        for card in scene_card.find_embedded_characters(raw):
            for gid in kk_card.extract_mod_ids(card):
                if isinstance(gid, str) and gid.strip():
                    mod_ids.add(gid.strip())
    except Exception:
        pass

    return sorted(mod_ids)


def inspect_card(
    path: Path,
    cfg: dict[str, Any],
    include_deps: bool = True,
    hint_author: str | None = None,
    existing_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """统一读取并解析角色卡（女/男）、服装卡、场景卡，普通图片返回 card_type='other'。"""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise ToolError("card_io_error", f"读取文件失败：{path.name} ({e})")

    size = len(raw)
    if raw[:8] != kk_card.PNG_SIGNATURE:
        return {"path": str(path), "name": path.name, "size": size, "card_type": "other", "parse_error": None}
    try:
        thumb_len = kk_card.png_data_length(raw, 0)
    except kk_card.KKCardError:
        return {"path": str(path), "name": path.name, "size": size, "card_type": "other", "parse_error": None}

    tail = raw[thumb_len:]
    if len(tail) < 8:
        return {"path": str(path), "name": path.name, "size": size, "card_type": "other", "parse_error": None}

    # 精确跳过首张缩略图 PNG 后计算有效载荷哈希，避免 rfind(IEND) 误落到脸图内
    payload_sha256 = hashlib.sha256(tail).hexdigest()
    marker, _pn = kk_card.peek_header(raw)

    candidates: list[tuple[str, str]] = []
    mod_ids: list[str] = []
    display_name = path.stem
    game = "?"
    card_type = "other"
    parse_error = None

    if marker in kk_card.KNOWN_MARKERS:
        game = kk_card.KNOWN_MARKERS[marker][0]
        try:
            from kkloader import KoikatuCharaData

            kc = KoikatuCharaData.load(raw)
            param = (kc["Parameter"].data or {}) if "Parameter" in (kc.blockdata or []) else {}
            sex = param.get("sex", 1)
            card_type = "chara_m" if sex == 0 else "chara_f"
            ln = (param.get("lastname") or "").strip()
            fn = (param.get("firstname") or "").strip()
            nn = (param.get("nickname") or "").strip()
            display_name = (f"{ln}{fn}").strip() or nn or path.stem

            if "KKEx" in (kc.blockdata or []):
                kkex_authors, mod_ids = _extract_from_kkex(kc["KKEx"].data)
                candidates.extend(kkex_authors)
            if hasattr(kc, "About") and kc.About and isinstance(kc.About.data, dict):
                uid = kc.About.data.get("userID") or kc.About.data.get("userid")
                if uid:
                    candidates.append((str(uid), "about_userid"))
        except Exception as e:
            parse_error = f"chara_parse_error: {e}"
            card_type = "chara_f"

    elif marker in kk_card.COORDINATE_MARKERS:
        card_type = "coordinate"
        try:
            cinfo = parse_coordinate_bytes(raw, thumb_len)
            game = cinfo["game"]
            display_name = cinfo["display_name"] or path.stem
            candidates.extend(cinfo["authors"])
            mod_ids = cinfo["mod_ids"]
        except Exception as e:
            parse_error = f"coordinate_parse_error: {e}"
            game = kk_card.COORDINATE_MARKERS[marker][0]

    elif b"KStudio" in tail or b"KoiKatuChara" in tail or b"KoiKatuCharaSun" in tail:
        card_type = "scene"
        game = "KKS" if b"KoiKatuCharaSun" in tail else ("KK" if b"KoiKatuChara" in tail else "KKS")
        if include_deps:
            try:
                mod_ids = extract_all_scene_mod_ids(raw)
            except Exception:
                mod_ids = []
    else:
        return {"path": str(path), "name": path.name, "size": size, "card_type": "other", "parse_error": None}

    # 文件名 [作者] / 【作者】 与外部传入的父目录/压缩包作者兜底
    fname_author = extract_author_from_name(path.name)
    if fname_author:
        candidates.append((fname_author, "filename"))
    if hint_author:
        candidates.append((hint_author, "archive_hint"))

    folder_name, author_raw, author_src = resolve_author_folder(candidates, cfg, existing_map=existing_map)
    return {
        "path": str(path),
        "name": path.name,
        "size": size,
        "card_type": card_type,
        "game": game,
        "display_name": display_name,
        "author": author_raw or "",
        "author_source": author_src,
        "folder_name": folder_name,
        "payload_sha256": payload_sha256,
        "mod_ids": mod_ids if include_deps else [],
        "mod_count": len(mod_ids) if include_deps else 0,
        "parse_error": parse_error,
    }


def _encode_map_header(count: int) -> bytes:
    if count <= 15:
        return bytes([0x80 | count])
    if count <= 0xFFFF:
        return b"\xde" + struct.pack(">H", count)
    return b"\xdf" + struct.pack(">I", count)


def upsert_msgpack_map_raw(raw_map: bytes, key: str, val_bytes: bytes) -> bytes:
    """字节级修补 msgpack map：新增或替换指定 key，其余全部插件字节原样保留。"""
    n, p = kk_card._read_map_header(raw_map, 0)
    entries: list[tuple[bytes, bytes]] = []
    replaced = False
    for _ in range(n):
        k_start = p
        p = kk_card._skip_msgpack(raw_map, p)
        k_bytes = raw_map[k_start:p]
        v_start = p
        p = kk_card._skip_msgpack(raw_map, p)
        v_bytes = raw_map[v_start:p]
        k_obj = msgpack.unpackb(k_bytes, raw=False, strict_map_key=False)
        if k_obj == key:
            entries.append((k_bytes, val_bytes))
            replaced = True
        else:
            entries.append((k_bytes, v_bytes))
    if not replaced:
        entries.append((msgpack.packb(key, use_bin_type=True), val_bytes))
    out = bytearray(_encode_map_header(len(entries)))
    for kb, vb in entries:
        out += kb
        out += vb
    return bytes(out)


def write_card_author_data(path: Path, author: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """无损写入卡片内 KKEx['marco.authordata']，写后立即回读校验后原子替换。"""
    raw = path.read_bytes()
    orig = inspect_card(path, cfg, include_deps=True)
    ctype = orig.get("card_type")
    if ctype == "scene":
        return {"written": False, "reason": "scene_unsupported"}
    if ctype not in ("chara_f", "chara_m", "coordinate"):
        raise ToolError("unsupported_card", f"不支持写入作者的卡片类型：{ctype}")

    authors_blob = msgpack.packb([author], use_bin_type=True)
    entry_val = msgpack.packb([1, {"Authors": authors_blob}], use_bin_type=True)

    if ctype in ("chara_f", "chara_m"):
        card = kk_card.KoikatuCard.from_bytes(raw)
        if "KKEx" in card.blocks:
            new_kkex = upsert_msgpack_map_raw(card.blocks["KKEx"], "marco.authordata", entry_val)
        else:
            new_kkex = msgpack.packb({"marco.authordata": [1, {"Authors": authors_blob}]}, use_bin_type=True)
            tail_pos = len(card._data_blob)
            card.block_order.append(kk_card.BlockInfo("KKEx", "0.0.0", tail_pos, len(new_kkex)))
        card.blocks["KKEx"] = new_kkex
        card._dirty = True
        new_bytes = card.to_bytes()
    else:
        thumb_len = kk_card.png_data_length(raw, 0)
        r = kk_card._Reader(raw)
        r.pos = thumb_len
        r.read_int32()
        r.read_cs_string()
        r.read_cs_string()
        r.read_cs_string()
        body_len = r.read_int32()
        if body_len < 0:
            raise ToolError("coordinate_invalid", "服装卡数据长度异常")
        r.read(body_len)
        kkex_start = r.pos
        kkex_ver = 3
        old_kkex_raw = b""
        if r.pos < len(raw):
            tag = r.read_cs_string()
            if tag == "KKEx" and r.pos + 8 <= len(raw):
                kkex_ver = r.read_int32()
                kkex_len = r.read_int32()
                if 0 < kkex_len <= len(raw) - r.pos:
                    old_kkex_raw = r.read(kkex_len)
            else:
                kkex_start = len(raw)
        if old_kkex_raw:
            new_kkex = upsert_msgpack_map_raw(old_kkex_raw, "marco.authordata", entry_val)
        else:
            new_kkex = msgpack.packb({"marco.authordata": [1, {"Authors": authors_blob}]}, use_bin_type=True)
        new_bytes = (
            raw[:kkex_start]
            + kk_card.write_cs_string("KKEx")
            + struct.pack("<ii", kkex_ver, len(new_kkex))
            + new_kkex
        )

    tmp = path.with_name(path.name + ".cmm_tmp")
    try:
        tmp.write_bytes(new_bytes)
        if ctype in ("chara_f", "chara_m"):
            from kkloader import KoikatuCharaData

            KoikatuCharaData.load(new_bytes)
        check = inspect_card(tmp, cfg, include_deps=True)
        if check.get("parse_error"):
            raise ToolError("card_verify_failed", f"写回校验失败：{check['parse_error']}")
        if check.get("card_type") != ctype or set(check.get("mod_ids", [])) != set(orig.get("mod_ids", [])):
            raise ToolError("card_verify_failed", "写回校验失败：卡片类型或 Mod 依赖不一致")
        if check.get("author") != author:
            raise ToolError("card_verify_failed", f"写回校验失败：作者回读不匹配（{check.get('author')}）")
        os.replace(tmp, path)
        return {
            "written": True,
            "payload_sha256": check.get("payload_sha256", ""),
            "author_source": check.get("author_source", "authordata"),
        }
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def read_thumbnail_bytes(path: Path) -> bytes | None:
    """流式只读卡片开头缩略图 PNG（到首个 IEND 即停）。"""
    try:
        with path.open("rb") as f:
            return kk_card._read_first_png_stream(f)
    except OSError:
        return None


_THUMB_PRUNE_COUNTER = 0


def read_thumbnail_resized(path: Path, width: int, cache_dir: Path) -> tuple[bytes, str] | None:
    """按需生成并落盘轻量 WebP/JPEG 缩略图，大幅降低画廊带宽与低配机显存开销。"""
    global _THUMB_PRUNE_COUNTER
    try:
        st = path.stat()
    except OSError:
        return None
    w = max(96, min(1200, int(width)))
    key_raw = f"{os.path.normcase(str(path))}|{st.st_mtime_ns}|{st.st_size}|{w}".encode("utf-8", errors="ignore")
    digest = hashlib.sha1(key_raw).hexdigest()
    webp_path = cache_dir / f"{digest}.webp"
    jpg_path = cache_dir / f"{digest}.jpg"
    if webp_path.is_file():
        try:
            return webp_path.read_bytes(), "image/webp"
        except OSError:
            pass
    if jpg_path.is_file():
        try:
            return jpg_path.read_bytes(), "image/jpeg"
        except OSError:
            pass

    raw = read_thumbnail_bytes(path)
    if not raw:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.width > w:
                nh = max(1, int(round(img.height * (w / float(img.width)))))
                img = img.resize((w, nh), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            fmt = "WEBP"
            media = "image/webp"
            target = webp_path
            try:
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGB")
                img.save(out_buf, format="WEBP", quality=80, method=4)
            except Exception:
                out_buf = io.BytesIO()
                fmt = "JPEG"
                media = "image/jpeg"
                target = jpg_path
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(out_buf, format=fmt, quality=82, optimize=True)
            data = out_buf.getvalue()
    except Exception:
        return raw, "image/png"

    tmp = target.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, target)
        _THUMB_PRUNE_COUNTER += 1
        if _THUMB_PRUNE_COUNTER % 200 == 0:
            entries: list[tuple[float, Path]] = []
            with os.scandir(cache_dir) as it:
                for e in it:
                    if e.is_file() and (e.name.endswith(".webp") or e.name.endswith(".jpg")):
                        try:
                            entries.append((e.stat().st_mtime, Path(e.path)))
                        except OSError:
                            pass
            if len(entries) > 4000:
                entries.sort(key=lambda x: x[0])
                for _, old_p in entries[: len(entries) - 3200]:
                    try:
                        old_p.unlink(missing_ok=True)
                    except OSError:
                        pass
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return data, media


_UNITY_VER_RE = re.compile(rb"\d+\.\d+\.\d+[a-z]\d+")


def _unity_ver_key(ver: str) -> tuple[int, int, int]:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", ver or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _sniff_unity_version(zf: zipfile.ZipFile, bundle_hints: list[str]) -> str:
    """仅对含 MaterialEditor 着色器声明的包嗅探 .unity3d 头部 Unity 引擎版本。"""
    u3d_entries = [n for n in zf.namelist() if n.lower().endswith(".unity3d")]
    if not u3d_entries:
        return ""
    norm_map = {n.replace("\\", "/").lower(): n for n in u3d_entries}
    candidates: list[str] = []
    seen: set[str] = set()
    for hint in bundle_hints:
        hnorm = hint.replace("\\", "/").strip().lstrip("/").lower()
        if not hnorm:
            continue
        for key in (hnorm, f"abdata/{hnorm}"):
            matched = norm_map.get(key)
            if matched and matched not in seen:
                seen.add(matched)
                candidates.append(matched)
                break
        if len(candidates) >= 3:
            break
    if not candidates:
        candidates = u3d_entries[:3]
    found_vers: list[str] = []
    for entry in candidates:
        try:
            with zf.open(entry, "r") as fh:
                hdr = fh.read(128)
            for raw_v in _UNITY_VER_RE.findall(hdr):
                found_vers.append(raw_v.decode("ascii", errors="ignore"))
        except Exception:
            continue
    if not found_vers:
        return ""
    return max(found_vers, key=_unity_ver_key)


def read_zipmod_manifest(path: Path, verify_zip: bool = False) -> dict[str, Any]:
    """解析 zipmod 内 manifest.xml（读取全部 <game> 标签与 MaterialEditor 着色器声明），可选执行 CRC 校验。"""
    shaders: list[str] = []
    bundle_hints: list[str] = []
    unity_version = ""
    try:
        with zipfile.ZipFile(path) as z:
            if verify_zip:
                bad = z.testzip()
                if bad:
                    raise ToolError("zip_corrupt", f"压缩包损坏条目：{bad}")
            names = [n for n in z.namelist() if n.lower().endswith("manifest.xml")]
            if not names:
                raise ToolError("manifest_missing", f"包内缺少 manifest.xml：{path.name}")
            raw = z.read(sorted(names, key=len)[0])
            try:
                root = ET.fromstring(raw.decode("utf-8-sig", errors="replace").lstrip("\ufeff"))
            except Exception as e:
                raise ToolError("manifest_invalid", f"manifest.xml 解析失败：{path.name} ({e})")

            seen_shaders: set[str] = set()
            for tag in ("MaterialEditor", "KKS_MaterialEditor"):
                for me_node in root.findall(tag):
                    for s_node in me_node.findall("Shader"):
                        sname = (s_node.attrib.get("Name") or "").strip()
                        if sname and sname.lower() not in seen_shaders:
                            seen_shaders.add(sname.lower())
                            shaders.append(sname)
                        ab = (s_node.attrib.get("AssetBundle") or "").strip()
                        if ab and not ab.startswith("Resources.") and ab not in bundle_hints:
                            bundle_hints.append(ab)
            if shaders:
                unity_version = _sniff_unity_version(z, bundle_hints)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError("zip_invalid", f"无法作为 zip 读取：{path.name} ({e})")

    def child(tag: str) -> str:
        node = root.find(tag)
        return (node.text or "").strip() if node is not None else ""

    games: list[str] = []
    seen_games: set[str] = set()
    for gnode in root.findall("game"):
        gv = (gnode.text or "").strip()
        if gv and gv.lower() not in seen_games:
            seen_games.add(gv.lower())
            games.append(gv)

    migration_guids: list[str] = []
    seen_mig: set[str] = set()
    for mblock in list(root.findall("migrationInfo")) + list(root.findall("migration-info")):
        for info in mblock.findall("info"):
            mtype = (info.attrib.get("migrationType") or info.attrib.get("migration-type") or "").strip().lower()
            if mtype == "stripall":
                continue
            gold = (info.attrib.get("guidOld") or info.attrib.get("guid-old") or "").strip()
            if gold and gold.lower() not in seen_mig:
                seen_mig.add(gold.lower())
                migration_guids.append(gold)

    return {
        "guid": child("guid"),
        "name": child("name"),
        "version": child("version"),
        "author": child("author"),
        "game": ", ".join(games),
        "games": games,
        "website": child("website"),
        "description": child("description"),
        "migration_guids": migration_guids,
        "shaders": shaders,
        "unity_version": unity_version,
    }


KKS_GAME_NAMES = frozenset({"koikatsu sunshine", "koikatu sunshine", "コイカツ sunshine"})


def parse_game_list(game_val: list[str] | tuple[str, ...] | str | None) -> list[str]:
    """将 <game> 列表或逗号/竖线分隔串规范化为保序去重列表。"""
    if game_val is None:
        return []
    raw_items = list(game_val) if isinstance(game_val, (list, tuple)) else re.split(r"[,|]+", str(game_val))
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        g = str(item or "").strip()
        if g and g.lower() not in seen:
            seen.add(g.lower())
            out.append(g)
    return out


def is_kks_loadable(
    games: list[str] | tuple[str, ...] | str | None,
    filename: str = "",
    parse_error: str = "",
) -> bool:
    """判断 zipmod 是否会被 KKS 版 Sideloader 加载。"""
    if parse_error:
        return False
    if (filename or "").lower().endswith(".zipmod_"):
        return False
    game_list = parse_game_list(games)
    if not game_list:
        return True
    return any(g.lower() in KKS_GAME_NAMES for g in game_list)


def inspect_zipmod(
    path: Path,
    cfg: dict[str, Any],
    verify_zip: bool = False,
    existing_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """解析单个 zipmod 并计算归档作者目录。"""
    size = path.stat().st_size if path.exists() else 0
    try:
        mf = read_zipmod_manifest(path, verify_zip=verify_zip)
        err = None
    except ToolError as e:
        mf = {}
        err = f"{e.code}: {e.message}"

    candidates: list[tuple[str, str]] = []
    if mf.get("author"):
        candidates.append((mf["author"], "manifest"))
    fname_author = extract_author_from_name(path.name)
    if fname_author:
        candidates.append((fname_author, "filename"))

    folder_name, author_raw, author_src = resolve_author_folder(candidates, cfg, existing_map=existing_map)
    guid = (mf.get("guid") or "").strip()
    games = mf.get("games") or parse_game_list(mf.get("game", ""))
    return {
        "path": str(path),
        "name": path.name,
        "size": size,
        "guid": guid,
        "guid_lower": guid.lower(),
        "version": (mf.get("version") or "").strip(),
        "mod_name": (mf.get("name") or "").strip(),
        "author": author_raw or (mf.get("author") or "").strip(),
        "author_source": author_src,
        "folder_name": folder_name,
        "game": (mf.get("game") or "").strip(),
        "games": games,
        "migration_guids": mf.get("migration_guids") or [],
        "shaders": mf.get("shaders") or [],
        "unity_version": (mf.get("unity_version") or "").strip(),
        "kks_loadable": is_kks_loadable(games, path.name, err or ""),
        "parse_error": err,
    }


def _ver_tuple(v: str) -> tuple[int, ...] | None:
    s = (v or "").strip().lstrip("vVrR")
    if not s:
        return None
    parts = re.findall(r"\d+", s)
    if not parts:
        return None
    return tuple(int(p) for p in parts)


def compare_versions(v_new: str, v_old: str) -> str:
    """比较版本号：返回 upgrade / downgrade / same / changed。"""
    a, b = _ver_tuple(v_new), _ver_tuple(v_old)
    if a is not None and b is not None:
        # 补齐长度比较，如 1.2 vs 1.2.0 视为相同
        n = max(len(a), len(b))
        pa = a + (0,) * (n - len(a))
        pb = b + (0,) * (n - len(b))
        if pa > pb:
            return "upgrade"
        if pa < pb:
            return "downgrade"
        return "same"
    if (v_new or "").strip() == (v_old or "").strip():
        return "same"
    return "changed"
