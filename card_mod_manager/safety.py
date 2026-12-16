"""安全文件操作层：永不覆盖、先备份再移动/隔离、内容指纹与路径校验。"""
from __future__ import annotations

import csv
import ctypes
import datetime as dt
import fnmatch
import hashlib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable


class ToolError(Exception):
    """面向用户的稳定错误码异常。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def content_hash(path: Path, method: str = "sample3") -> str:
    """计算文件内容指纹（size + full 或首/中/尾 3x1MB 采样 sha256）。"""
    size = path.stat().st_size
    h = hashlib.sha256(str(size).encode("ascii"))
    with path.open("rb") as f:
        if method == "full":
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        else:
            chunk = 1 << 20
            offsets = (0, max(0, size // 2 - chunk // 2), max(0, size - chunk))
            for off in offsets:
                f.seek(off)
                h.update(f.read(chunk))
    return h.hexdigest()


def is_subpath(child: Path, parent: Path) -> bool:
    """判断 child 是否位于 parent 目录之内（Windows 大小写不敏感）。"""
    try:
        c = os.path.normcase(str(child.resolve()))
        p = os.path.normcase(str(parent.resolve()))
        return c == p or c.startswith(p.rstrip("\\/") + os.sep)
    except OSError:
        return False


BACKUP_META_NAME = ".cmm_backup.json"


def write_backup_meta(session_root: Path, meta: dict[str, Any]) -> Path:
    """在备份会话目录写入 .cmm_backup.json 元数据。"""
    session_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "managed": True,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        "pinned": False,
        **meta,
    }
    meta_path = session_root / BACKUP_META_NAME
    meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta_path


def read_backup_meta(session_root: Path) -> dict[str, Any] | None:
    """安全读取备份目录内的 .cmm_backup.json；不存在或损坏返回 None。"""
    meta_path = session_root / BACKUP_META_NAME
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def make_backup_session(
    tag: str,
    backup_root: Path,
    meta: dict[str, Any] | None = None,
) -> Path:
    """在 backup_root 下创建本次操作的隔离/备份会话目录。"""
    now = dt.datetime.now()
    safe_tag = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in tag)
    base_name = f"{now:%Y-%m-%d}_KKSStudioDesk_{safe_tag}_{now:%H%M%S}"
    session = Path(backup_root) / base_name
    i = 1
    while session.exists():
        session = Path(backup_root) / f"{base_name}_{i}"
        i += 1
    (session / "backup").mkdir(parents=True, exist_ok=True)
    (session / "quarantine").mkdir(parents=True, exist_ok=True)
    base_meta: dict[str, Any] = {
        "tag": tag,
        "kind": "quarantine_files",
        "pinned": False,
        "created_at": now.isoformat(timespec="seconds"),
    }
    if meta:
        base_meta.update(meta)
    write_backup_meta(session, base_meta)
    return session


def _match_dir_exclude(rel_dir_posix: str, dir_name: str, dir_patterns: list[str]) -> bool:
    rel_low = rel_dir_posix.lower().strip("/")
    name_low = dir_name.lower()
    for pat in dir_patterns:
        p = pat.strip().rstrip("/\\").lower()
        if not p:
            continue
        if fnmatch.fnmatch(name_low, p) or fnmatch.fnmatch(rel_low, p) or fnmatch.fnmatch(rel_low, f"*/{p}"):
            return True
    return False


def _match_file_exclude(rel_file_posix: str, file_name: str, file_patterns: list[str]) -> bool:
    rel_low = rel_file_posix.lower().lstrip("/")
    name_low = file_name.lower()
    for pat in file_patterns:
        p = pat.strip().lower()
        if not p:
            continue
        if fnmatch.fnmatch(name_low, p) or fnmatch.fnmatch(rel_low, p):
            return True
    return False


def _dir_size_and_count(root: Path) -> tuple[int, int]:
    files = 0
    total = 0
    for cur, _dirs, fnames in os.walk(root):
        cp = Path(cur)
        for fn in fnames:
            try:
                total += (cp / fn).stat().st_size
                files += 1
            except OSError:
                pass
    return files, total


def backup_directory_filtered(
    src_dir: Path,
    dst_dir: Path,
    exclude_patterns: list[str] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """按排除规则递归备份目录（跳过 log/cache 等垃圾文件），写后校验字节数。"""
    src_dir = Path(src_dir)
    dst_dir = Path(dst_dir)
    if not src_dir.is_dir():
        raise ToolError("source_missing", f"待备份目录不存在：{src_dir}")

    patterns = [str(x).strip() for x in (exclude_patterns or []) if str(x).strip()]
    dir_pats = [p for p in patterns if p.endswith(("/", "\\"))]
    file_pats = [p for p in patterns if not p.endswith(("/", "\\"))]

    to_copy: list[tuple[Path, Path]] = []
    excluded_files = 0
    excluded_dirs = 0
    excluded_bytes = 0

    for cur_root, dirs, files in os.walk(src_dir):
        cur_path = Path(cur_root)
        rel_root = cur_path.relative_to(src_dir)
        kept_dirs: list[str] = []
        for d in dirs:
            rel_d = (rel_root / d).as_posix() if str(rel_root) != "." else d
            if _match_dir_exclude(rel_d, d, dir_pats):
                excluded_dirs += 1
                fc, fb = _dir_size_and_count(cur_path / d)
                excluded_files += fc
                excluded_bytes += fb
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fn in files:
            src_f = cur_path / fn
            rel_f = (rel_root / fn).as_posix() if str(rel_root) != "." else fn
            if _match_file_exclude(rel_f, fn, file_pats):
                excluded_files += 1
                try:
                    excluded_bytes += src_f.stat().st_size
                except OSError:
                    pass
                continue
            to_copy.append((src_f, dst_dir / rel_root / fn))

    dst_dir.mkdir(parents=True, exist_ok=True)
    copied_files = 0
    copied_bytes = 0
    total = max(len(to_copy), 1)
    for idx, (sf, df) in enumerate(to_copy, 1):
        if progress_cb and (idx == 1 or idx % 40 == 0 or idx == len(to_copy)):
            progress_cb(idx, total, f"备份 BepInEx：{idx}/{len(to_copy)} ({sf.name})")
        df.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sf, df)
        sz = sf.stat().st_size
        if df.stat().st_size != sz:
            raise ToolError("backup_verify_failed", f"备份校验失败：{sf}")
        copied_files += 1
        copied_bytes += sz

    return {
        "src": str(src_dir),
        "dst": str(dst_dir),
        "copied_files": copied_files,
        "copied_bytes": copied_bytes,
        "excluded_files": excluded_files,
        "excluded_dirs": excluded_dirs,
        "excluded_bytes": excluded_bytes,
        "exclude_patterns": patterns,
    }


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", ctypes.c_bool),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def move_to_trash(path: Path) -> bool:
    """将文件或目录安全移入 Windows 回收站（SHFileOperationW）。"""
    target = Path(path).resolve()
    if not target.exists():
        return False
    if os.name != "nt":
        raise ToolError("trash_unsupported", f"当前系统不支持回收站 API：{os.name}")

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = str(target) + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None

    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if res != 0 or op.fAnyOperationsAborted or target.exists():
        raise ToolError("trash_failed", f"移入回收站失败（错误码 {res}）：{target}")
    return True


def detect_running_processes(names: list[str]) -> list[str]:
    """检测指定进程名是否正在运行（Windows tasklist）。"""
    targets = {n.strip().lower(): n.strip() for n in (names or []) if n and n.strip()}
    if not targets or os.name != "nt":
        return []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=flags,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    found: set[str] = set()
    for row in csv.reader(io.StringIO(proc.stdout)):
        if not row:
            continue
        img = row[0].strip().lower()
        if img in targets:
            found.add(targets[img])
    return sorted(found)


def safe_target(
    directory: Path,
    filename: str,
    reserved: set[Path] | None = None,
    create_dir: bool = False,
) -> Path:
    """返回绝不覆盖已有文件的目标路径；冲突时自动追加 (1)、(2)...。默认只读计算，不提前建目录。"""
    if create_dir:
        directory.mkdir(parents=True, exist_ok=True)
    res = {os.path.normcase(str(p)) for p in (reserved or set())}
    cand = directory / filename
    if not cand.exists() and os.path.normcase(str(cand)) not in res:
        return cand
    stem, suffix = cand.stem, cand.suffix
    for i in range(1, 10000):
        alt = directory / f"{stem} ({i}){suffix}"
        if not alt.exists() and os.path.normcase(str(alt)) not in res:
            return alt
    raise ToolError("no_free_name", f"冲突过多，无法分配新文件名：{filename}")


def backup_file(src: Path, session_root: Path) -> Path:
    """将 src 全量备份到 session_root/backup/（扁平化路径防超长）。"""
    if not src.is_file():
        raise ToolError("source_missing", f"待备份文件不存在：{src}")
    parts = [str(p).replace(":", "").strip("\\/") for p in src.parts if str(p).strip("\\/")]
    flat = "__".join(parts)[-140:]
    dst = safe_target(session_root / "backup", flat, create_dir=True)
    shutil.copy2(src, dst)
    if dst.stat().st_size != src.stat().st_size:
        raise ToolError("backup_verify_failed", f"备份校验失败：{src}")
    return dst


def backup_and_quarantine(src: Path, session_root: Path, reason: str) -> dict:
    """先全量备份，再移入隔离区（绝不直接删除）。"""
    bk = backup_file(src, session_root)
    dst = safe_target(session_root / "quarantine", src.name, create_dir=True)
    expected_size = src.stat().st_size
    shutil.move(str(src), str(dst))
    if src.exists() or not dst.is_file() or dst.stat().st_size != expected_size:
        raise ToolError("quarantine_verify_failed", f"隔离校验失败：{src}")
    return {
        "source": str(src),
        "backup": str(bk),
        "quarantined": str(dst),
        "reason": reason,
    }


def safe_copy(src: Path, dst: Path, verify_size: bool = True) -> Path:
    """安全复制：目标存在时拒绝覆盖，写后校验字节数。"""
    if dst.exists():
        raise ToolError("target_exists", f"目标文件已存在，拒绝覆盖：{dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    if verify_size and dst.stat().st_size != src.stat().st_size:
        dst.unlink(missing_ok=True)
        raise ToolError("copy_size_mismatch", f"复制后大小不一致：{dst}")
    return dst


def safe_move(src: Path, dst: Path, session_root: Path) -> dict:
    """安全移动：先备份，再移位，目标存在时拒绝覆盖。"""
    if dst.exists():
        raise ToolError("target_exists", f"目标文件已存在，拒绝覆盖：{dst}")
    bk = backup_file(src, session_root)
    dst.parent.mkdir(parents=True, exist_ok=True)
    expected_size = src.stat().st_size
    shutil.move(str(src), str(dst))
    if src.exists() or not dst.is_file() or dst.stat().st_size != expected_size:
        raise ToolError("move_verify_failed", f"移动校验失败：{dst}")
    return {"source": str(src), "destination": str(dst), "backup": str(bk)}
