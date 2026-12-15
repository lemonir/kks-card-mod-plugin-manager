"""安全文件操作层：永不覆盖、先备份再移动/隔离、内容指纹与路径校验。"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import shutil
from pathlib import Path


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


def make_backup_session(tag: str, backup_root: Path) -> Path:
    """在 backup_root 下创建本次操作的隔离/备份会话目录。"""
    now = dt.datetime.now()
    safe_tag = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in tag)
    base_name = f"{now:%Y-%m-%d}_CardModManager_{safe_tag}_{now:%H%M%S}"
    session = Path(backup_root) / base_name
    i = 1
    while session.exists():
        session = Path(backup_root) / f"{base_name}_{i}"
        i += 1
    (session / "backup").mkdir(parents=True, exist_ok=True)
    (session / "quarantine").mkdir(parents=True, exist_ok=True)
    return session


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
