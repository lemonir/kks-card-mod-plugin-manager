"""KK ↔ KKS 双向转换引擎（实验性离线结构级转换，不覆盖原卡）。"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from kkloader import KoikatuCharaData

from . import diagnostics
from .parsers import inspect_card
from .safety import ToolError, safe_target

HEADERS = {
    "KK": "【KoiKatuChara】".encode("utf-8"),
    "KKS": "【KoiKatuCharaSun】".encode("utf-8"),
}
PARAM_VERSION = {"KK": "0.0.5", "KKS": "0.0.6"}


def _detect_game(kc: KoikatuCharaData) -> str | None:
    h = kc.header or b""
    if b"KoiKatuCharaSun" in h:
        return "KKS"
    if b"KoiKatuChara" in h:
        return "KK"
    return None


def _signature(kc: KoikatuCharaData) -> dict[str, Any]:
    def h(b: bytes | None) -> str:
        return hashlib.sha256(b or b"").hexdigest()

    about = {}
    if hasattr(kc, "About") and kc.About:
        about = {str(k): str(v) for k, v in (kc.About.data or {}).items()}
    return {
        "image": h(kc.image),
        "face_image": h(kc.face_image),
        "blocks": list(kc.blockdata or []),
        "unknown_blocks": list(kc.unknown_blockdata or []),
        "about": about,
    }


def _verify(before: dict[str, Any], after: KoikatuCharaData, target: str) -> dict[str, Any]:
    a = _signature(after)
    diff = [k for k, v in before.items() if a.get(k) != v]
    header_ok = (after.header or b"") == HEADERS[target]
    param = (
        (after["Parameter"].data or {}).get("version")
        if "Parameter" in (after.blockdata or [])
        else None
    )
    version_ok = param == PARAM_VERSION[target]
    if not diff and header_ok and version_ok:
        verdict = "pass"
    elif header_ok and version_ok:
        verdict = "warn"
    else:
        verdict = "fail"
    return {
        "verdict": verdict,
        "header_ok": header_ok,
        "version_ok": version_ok,
        "parameter_version": param,
        "preserved": {
            "image": "image" not in diff,
            "face_image": "face_image" not in diff,
            "blocks": "blocks" not in diff,
            "about": "about" not in diff,
            "unknown_blocks": "unknown_blocks" not in diff,
        },
        "differences": diff,
    }


def preview_convert(paths: list[str], target: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    if target not in ("KK", "KKS"):
        raise ToolError("bad_target", f"目标版本只能是 KK 或 KKS：{target}")
    out: list[dict[str, Any]] = []
    for raw_p in paths:
        p = Path(raw_p)
        if not p.is_file():
            out.append({"path": str(p), "name": p.name, "status": "error", "reason": "文件不存在"})
            continue
        try:
            info = inspect_card(p, cfg, include_deps=False)
            if info["card_type"] not in ("chara_f", "chara_m"):
                out.append({
                    "path": str(p),
                    "name": p.name,
                    "status": "skip",
                    "game": info.get("game", ""),
                    "reason": "仅支持角色卡（当前为 %s）" % info["card_type"],
                })
                continue
            src_game = info["game"]
            if src_game == target:
                out.append({
                    "path": str(p),
                    "name": p.name,
                    "display_name": info["display_name"],
                    "status": "same_game",
                    "game": src_game,
                    "reason": f"已经是 {target} 卡片，无需转换",
                })
            else:
                out.append({
                    "path": str(p),
                    "name": p.name,
                    "display_name": info["display_name"],
                    "status": "ready",
                    "game": src_game,
                    "target": target,
                    "reason": f"可转换：{src_game} → {target}",
                })
        except Exception as e:
            out.append({"path": str(p), "name": p.name, "status": "error", "reason": str(e)})
    return out


def apply_convert(
    paths: list[str],
    target: str,
    output_dir: str | None,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    if target not in ("KK", "KKS"):
        raise ToolError("bad_target", f"目标版本只能是 KK 或 KKS：{target}")
    from .config import RUNTIME_DIR

    out_root = Path(output_dir) if output_dir else (RUNTIME_DIR / "converted" / target)
    out_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for raw_p in paths:
        p = Path(raw_p)
        if not p.is_file():
            results.append({"source": str(p), "name": p.name, "status": "failed", "verdict": "fail", "error": "文件不存在"})
            continue
        try:
            raw = p.read_bytes()
            kc = KoikatuCharaData.load(raw)
            src_game = _detect_game(kc)
            if not src_game:
                raise ToolError("unknown_game", f"无法识别卡片所属游戏：{p.name}")
            if src_game == target:
                results.append({"source": str(p), "name": p.name, "status": "skipped", "verdict": "same_game", "output": ""})
                continue

            before_sig = _signature(kc)
            kc.header = HEADERS[target]
            if "Parameter" in (kc.blockdata or []):
                kc["Parameter"].data["version"] = PARAM_VERSION[target]
            out_bytes = bytes(kc)
            dst = safe_target(out_root, f"{p.stem}__{target}{p.suffix or '.png'}")
            dst.write_bytes(out_bytes)
            reread = KoikatuCharaData.load(dst.read_bytes())
            chk = _verify(before_sig, reread, target)
            results.append({
                "source": str(p),
                "name": p.name,
                "from": src_game,
                "target": target,
                "status": "converted",
                "verdict": chk["verdict"],
                "output": str(dst),
                "check": chk,
            })
        except Exception as e:
            results.append({"source": str(p), "name": p.name, "status": "failed", "verdict": "fail", "error": str(e)})

    out = {
        "target": target,
        "output_dir": str(out_root),
        "converted": sum(1 for r in results if r["status"] == "converted"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "results": results,
    }
    diagnostics.log_event(
        "converter",
        logging.WARNING if out["failed"] else logging.INFO,
        f"卡片转换完成（target={target}）：成功 {out['converted']}，失败 {out['failed']}",
        extra={"target": target, "converted": out["converted"], "failed": out["failed"]},
    )
    return out
