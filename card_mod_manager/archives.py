"""多格式压缩包安全解包：支持 .zip / .7z / .rar 及递归嵌套压缩包，自动探测 UTF-8 / CP932(Shift-JIS) / GB18030。"""
from __future__ import annotations

import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .safety import ToolError, is_subpath

ARCHIVE_EXTS = (".zip", ".7z", ".rar")

_JP_PUNCT = set("【】［］（）「」『』〔〕・ー〜～、。！？")


def _score_decoded_name(text: str, encoding: str) -> int:
    score = 0
    for ch in text:
        o = ord(ch)
        if o < 0x20 or ch == "\ufffd" or (0xE000 <= o <= 0xF8FF):
            score -= 20
        elif encoding == "cp932":
            if (0x3040 <= o <= 0x30FF) or (0xFF66 <= o <= 0xFF9F) or ch in _JP_PUNCT:
                score += 4
            elif 0x4E00 <= o <= 0x9FFF:
                try:
                    ch.encode("euc_jis_2004")
                    score += 1
                except UnicodeEncodeError:
                    score -= 2
        else:
            if 0x4E00 <= o <= 0x9FFF:
                try:
                    ch.encode("gb2312")
                    score += 2
                except UnicodeEncodeError:
                    # cp932 误按 gbk 解码时常落入生僻扩展区
                    score -= 3
            elif (0x3040 <= o <= 0x30FF) or ch in _JP_PUNCT:
                score += 1
    return score


def _detect_zip_encoding(infos: list[zipfile.ZipInfo]) -> str:
    """整包探测非 UTF-8 标志条目的真实编码（UTF-8 / CP932 / GB18030）。"""
    raw_names: list[bytes] = []
    for info in infos:
        if info.flag_bits & 0x800:
            continue
        try:
            raw = info.filename.encode("cp437")
        except UnicodeEncodeError:
            continue
        if any(b >= 0x80 for b in raw):
            raw_names.append(raw)

    if not raw_names:
        return "utf-8"

    utf8_ok = True
    for raw in raw_names:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            utf8_ok = False
            break
    if utf8_ok:
        return "utf-8"

    scores: dict[str, int] = {"cp932": 0, "gb18030": 0}
    has_kana_cp932 = False
    for enc in ("cp932", "gb18030"):
        for raw in raw_names:
            try:
                text = raw.decode(enc)
                scores[enc] += _score_decoded_name(text, enc)
                if enc == "cp932" and any((0x3040 <= ord(c) <= 0x30FF) or (0xFF66 <= ord(c) <= 0xFF9F) for c in text):
                    has_kana_cp932 = True
            except UnicodeDecodeError:
                scores[enc] -= 50

    if scores["cp932"] > scores["gb18030"]:
        return "cp932"
    if scores["cp932"] == scores["gb18030"] and has_kana_cp932:
        return "cp932"
    return "gb18030"


def _decode_zip_name(info: zipfile.ZipInfo, preferred_encoding: str = "gb18030") -> str:
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for enc in (preferred_encoding, "utf-8", "cp932", "gb18030"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return info.filename


def _extract_zip(src: Path, out_dir: Path, max_total_bytes: int) -> None:
    total = 0
    with zipfile.ZipFile(src) as z:
        infos = z.infolist()
        enc = _detect_zip_encoding(infos)
        for info in infos:
            if info.is_dir():
                continue
            rel = _decode_zip_name(info, enc).replace("\\", "/").lstrip("/")
            parts = [p for p in rel.split("/") if p not in ("", ".")]
            if not parts or any(p == ".." for p in parts):
                raise ToolError("zip_slip", f"压缩包内含非法路径：{info.filename}")
            dst = out_dir.joinpath(*parts)
            if not is_subpath(dst, out_dir):
                raise ToolError("zip_slip", f"压缩包路径越界：{info.filename}")
            total += max(0, int(info.file_size))
            if total > max_total_bytes:
                raise ToolError("archive_too_large", f"压缩包解压总大小超限：{src.name}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as fi, dst.open("wb") as fo:
                shutil.copyfileobj(fi, fo, 1 << 20)


def _extract_with_tar(src: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["tar", "-xf", str(src), "-C", str(out_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ToolError("archive_extract_failed", f"解压失败 {src.name}：{err[:300] or f'exit={proc.returncode}'}")


def extract_archive(
    src: Path,
    staging_root: Path,
    depth: int = 0,
    max_depth: int = 3,
    max_total_bytes: int = 4 << 30,
    origin_chain: list[str] | None = None,
    top_group_key: str | None = None,
    top_origin_label: str | None = None,
) -> list[dict[str, Any]]:
    """递归解包到独立暂存子目录（防止跨目录/跨包同名互相覆盖），返回叶文件列表。"""
    if not src.is_file():
        raise ToolError("archive_missing", f"压缩包不存在：{src}")
    if depth > max_depth:
        return []

    out_dir = staging_root / f"arc_{depth}_{uuid.uuid4().hex[:8]}"
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower()
    chain = list(origin_chain or []) + [src.name]
    cur_group_key = f"arc:{uuid.uuid4().hex[:10]}"
    top_key = top_group_key or cur_group_key
    top_label = top_origin_label or src.name

    if ext == ".zip":
        _extract_zip(src, out_dir, max_total_bytes=max_total_bytes)
    elif ext in (".7z", ".rar"):
        _extract_with_tar(src, out_dir)
    else:
        raise ToolError("unsupported_archive", f"不支持的压缩格式：{src.name}")

    leaves: list[dict[str, Any]] = []
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix.lower() in ARCHIVE_EXTS and depth < max_depth:
            leaves.extend(
                extract_archive(
                    p,
                    staging_root,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_total_bytes=max_total_bytes,
                    origin_chain=chain,
                    top_group_key=top_key,
                    top_origin_label=top_label,
                )
            )
            continue
        rel = p.relative_to(out_dir).as_posix()
        leaves.append({
            "path": p,
            "rel_path": rel,
            "origin_archive": src.name,
            "origin_chain": " / ".join(chain),
            "archive_group": cur_group_key,
            "top_archive_group": top_key,
            "origin_group": top_key,
            "origin_label": top_label,
            "origin_kind": "archive",
            "origin_source_path": str(src),
        })
    return leaves
