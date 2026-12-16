"""纯 KK zipmod 兼容修复工具：扫描被 KKS Sideloader 跳过的纯 KK 包，先备份再补齐 <game>Koikatsu Sunshine</game>。"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import diagnostics
from .config import load_config
from .index_db import IndexDB
from .parsers import is_kks_loadable, read_zipmod_manifest
from .safety import ToolError, backup_file, is_subpath, make_backup_session

ProgressCB = Callable[[int, int, str], None]

_CLOSING_MANIFEST_RE = re.compile(r"</manifest\s*>", re.IGNORECASE)
_RISK_ORDER = {"safe": 0, "caution": 1, "conflict": 2}


def classify_kk_risk(
    path: Path,
    guid: str,
    namelist: list[str],
    has_kks_sibling: bool,
) -> tuple[str, str]:
    """评估纯 KK 包补齐 KKS 标签的风险等级。"""
    if has_kks_sibling:
        return ("conflict", "本地已有同 GUID 的 KKS 兼容版本，补标会导致 Sideloader 重复 GUID 冲突")

    path_low = str(path).lower()
    name_low = path.name.lower()
    guid_low = (guid or "").strip().lower()
    entries = [n.replace("\\", "/").lower() for n in namelist]

    if (
        "betterpenetration" in path_low
        or guid_low.startswith(("bp.uncensor", "uncensor.", "bp.sac"))
        or "[penis]" in name_low
        or any("uncensor" in e for e in entries)
    ):
        return ("caution", "BetterPenetration / 身体去码包（KKS 通常需专用版本，强行启用可能冲突或模型异常）")
    if any(e.startswith("abdata/h/") for e in entries):
        return ("caution", "包含 KK H 场景/动画资产 (abdata/h/)，在 KKS 中可能不兼容")
    if any(e.startswith("abdata/map/") for e in entries):
        return ("caution", "包含 KK 地图资产 (abdata/map/)，在 KKS 中可能不兼容")
    return ("safe", "常规角色/服装/头模/Studio 道具包，可安全补齐 KKS 标签")


def add_kks_game_to_manifest_bytes(raw: bytes) -> tuple[bytes, bool]:
    """向 manifest.xml 最小化插入 <game>Koikatsu Sunshine</game>（保留原注释与格式，幂等）。"""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        root = ET.fromstring(text.lstrip("\ufeff"))
    except Exception as e:
        raise ToolError("manifest_invalid", f"manifest.xml 解析失败：{e}")

    games = [(g.text or "").strip() for g in root.findall("game") if (g.text or "").strip()]
    if is_kks_loadable(games):
        return raw, False

    matches = list(_CLOSING_MANIFEST_RE.finditer(text))
    if not matches:
        raise ToolError("manifest_patch_failed", "manifest.xml 缺少 </manifest> 结束标签")
    last = matches[-1]
    prefix = text[: last.start()]
    suffix = text[last.start() :]
    sep = "" if prefix.endswith("\n") else "\n"
    patched_text = f"{prefix}{sep}  <game>Koikatsu Sunshine</game>\n{suffix}"

    try:
        vroot = ET.fromstring(patched_text.lstrip("\ufeff"))
    except Exception as e:
        raise ToolError("manifest_patch_failed", f"改写后 XML 校验失败：{e}")

    vgames = [(g.text or "").strip() for g in vroot.findall("game") if (g.text or "").strip()]
    if not is_kks_loadable(vgames):
        raise ToolError("manifest_patch_failed", "改写后仍不满足 KKS 加载条件")

    out = patched_text.encode("utf-8")
    if has_bom:
        out = b"\xef\xbb\xbf" + out
    return out, True


def patch_zipmod_for_kks(
    src: Path,
    session_root: Path,
    verify_crc: bool = True,
) -> dict[str, Any]:
    """先全量备份，再在临时文件中补齐 manifest.xml 的 KKS 标签并校验后原子替换。"""
    if not src.is_file():
        raise ToolError("source_missing", f"文件不存在：{src}")

    try:
        with zipfile.ZipFile(src, "r") as z:
            infos = z.infolist()
            mnames = [i.filename for i in infos if i.filename.lower().endswith("manifest.xml")]
            if not mnames:
                raise ToolError("manifest_missing", f"包内缺少 manifest.xml：{src.name}")
            mtarget = sorted(mnames, key=len)[0]
            old_manifest = z.read(mtarget)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError("zip_invalid", f"无法读取压缩包：{src.name} ({e})")

    new_manifest, changed = add_kks_game_to_manifest_bytes(old_manifest)
    if not changed:
        mf = read_zipmod_manifest(src, verify_zip=False)
        return {
            "path": str(src),
            "name": src.name,
            "status": "already_compatible",
            "guid": mf["guid"],
            "games": mf["games"],
        }

    bk = backup_file(src, session_root)
    tmp = src.with_name(f"{src.name}.cmm_tmp")
    try:
        with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(tmp, "w") as zout:
            zout.comment = zin.comment
            for zi in zin.infolist():
                new_zi = zipfile.ZipInfo(filename=zi.filename, date_time=zi.date_time)
                new_zi.compress_type = zi.compress_type
                new_zi.external_attr = zi.external_attr
                new_zi.create_system = zi.create_system
                new_zi.comment = zi.comment
                # writestr 会重算大小与 CRC，清除 data descriptor 标记位避免不一致
                new_zi.flag_bits = zi.flag_bits & ~0x8
                if zi.is_dir():
                    zout.writestr(new_zi, b"")
                elif zi.filename == mtarget:
                    zout.writestr(new_zi, new_manifest)
                else:
                    zout.writestr(new_zi, zin.read(zi.filename))

        mf = read_zipmod_manifest(tmp, verify_zip=verify_crc)
        with zipfile.ZipFile(tmp, "r") as zchk:
            if len(zchk.infolist()) != len(infos):
                raise ToolError("zip_verify_failed", f"写入后条目数不一致：{src.name}")
        if not is_kks_loadable(mf["games"], src.name):
            raise ToolError("manifest_patch_failed", f"写入后 KKS 兼容校验失败：{src.name}")

        try:
            os.replace(tmp, src)
        except PermissionError as e:
            raise ToolError(
                "file_locked",
                f"文件被占用，请先关闭 KKS / CharaStudio 后重试：{src.name} ({e})",
            )
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

    return {
        "path": str(src),
        "name": src.name,
        "status": "patched",
        "backup": str(bk),
        "guid": mf["guid"],
        "games": mf["games"],
    }


def _read_zip_namelist(path_str: str) -> list[str]:
    try:
        with zipfile.ZipFile(path_str, "r") as z:
            return z.namelist()
    except Exception:
        return []


def preview_kk_compat(
    cfg: dict[str, Any],
    db: IndexDB,
    include_disabled: bool = False,
    refresh: bool = True,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """扫描库中会被 KKS Sideloader 跳过的纯 KK 包并评估风险与影响卡数。"""
    if refresh:
        if progress_cb:
            progress_cb(0, 1, "正在同步 zipmod 索引…")
        db.sync_mods(cfg)

    mods_root_raw = str(cfg["paths"].get("mods_root") or "").strip()
    if not mods_root_raw:
        return {
            "summary": {"total": 0, "safe": 0, "risky": 0, "conflict": 0, "disabled": 0},
            "items": [],
        }
    mods_root = Path(mods_root_raw)
    with db._connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT path, name, size, guid, guid_lower, version, author, game "
                "FROM mods WHERE kks_loadable = 0 AND parse_error = ''"
            )
        ]
        kks_guids = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT guid_lower FROM mods "
                "WHERE guid_lower != '' AND kks_loadable = 1 AND parse_error = ''"
            )
        }
        cand_gls = sorted({r["guid_lower"] for r in rows if r["guid_lower"]})
        dep_stats: dict[str, tuple[int, list[str]]] = {}
        for i in range(0, len(cand_gls), 800):
            chunk = cand_gls[i : i + 800]
            ph = ",".join("?" for _ in chunk)
            for dr in conn.execute(
                f"""
                SELECT d.mod_guid_lower AS gl,
                       COUNT(DISTINCT d.card_path) AS cnt,
                       GROUP_CONCAT(DISTINCT c.name) AS samples
                FROM card_deps d
                JOIN cards c ON c.path = d.card_path
                WHERE d.mod_guid_lower IN ({ph})
                GROUP BY d.mod_guid_lower
                """,
                chunk,
            ):
                slist = [s for s in (dr["samples"] or "").split(",") if s][:3]
                dep_stats[dr["gl"]] = (dr["cnt"], slist)

    candidates = [
        r for r in rows
        if (include_disabled or not r["name"].lower().endswith(".zipmod_"))
        and r["game"].strip() != ""
        and Path(r["path"]).is_file()
    ]

    total = len(candidates)
    namelists: dict[str, list[str]] = {}
    if total:
        if progress_cb:
            progress_cb(0, total, f"正在检查 {total} 个纯 KK 包内部资产…")
        with ThreadPoolExecutor(max_workers=8) as ex:
            for idx, (pstr, nlist) in enumerate(
                ex.map(lambda r: (r["path"], _read_zip_namelist(r["path"])), candidates),
                1,
            ):
                namelists[pstr] = nlist
                if progress_cb and (idx % 40 == 0 or idx == total):
                    progress_cb(idx, total, f"分析纯 KK 包 {idx}/{total}")

    items: list[dict[str, Any]] = []
    safe_cnt = caution_cnt = conflict_cnt = ref_mods = 0
    for r in candidates:
        p = Path(r["path"])
        gl = r["guid_lower"]
        has_sib = bool(gl and gl in kks_guids)
        risk, risk_reason = classify_kk_risk(p, r["guid"], namelists.get(r["path"], []), has_sib)
        if risk == "safe":
            safe_cnt += 1
        elif risk == "caution":
            caution_cnt += 1
        else:
            conflict_cnt += 1

        card_count, sample_cards = dep_stats.get(gl, (0, []))
        if card_count > 0:
            ref_mods += 1
        try:
            rel_path = str(p.relative_to(mods_root))
        except ValueError:
            rel_path = str(p)

        items.append({
            "path": r["path"],
            "rel_path": rel_path,
            "name": r["name"],
            "size": r["size"],
            "guid": r["guid"],
            "version": r["version"],
            "author": r["author"],
            "game": r["game"],
            "card_count": card_count,
            "sample_cards": sample_cards,
            "risk": risk,
            "risk_reason": risk_reason,
            "default_selected": risk == "safe",
        })

    items.sort(
        key=lambda x: (
            0 if x["card_count"] > 0 else 1,
            -x["card_count"],
            _RISK_ORDER.get(x["risk"], 9),
            x["rel_path"].casefold(),
        )
    )
    return {
        "summary": {
            "total": len(items),
            "safe": safe_cnt,
            "caution": caution_cnt,
            "conflict": conflict_cnt,
            "referenced_mods": ref_mods,
            "affected_cards_sum": sum(x["card_count"] for x in items),
        },
        "items": items,
    }


def apply_kk_compat(
    paths: list[str],
    cfg: dict[str, Any],
    db: IndexDB,
    verify_crc: bool = True,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """批量将选中的纯 KK 包补齐 KKS 兼容标签（先全量备份，单文件异常不中断整批）。"""
    cleaned: list[str] = []
    seen: set[str] = set()
    for p in paths:
        s = str(p or "").strip()
        if not s:
            continue
        nk = os.path.normcase(os.path.abspath(s))
        if nk not in seen:
            seen.add(nk)
            cleaned.append(s)

    if not cleaned:
        raise ToolError("empty_selection", "未选择任何待修复的纯 KK zipmod")

    mods_root_raw = str(cfg["paths"].get("mods_root") or "").strip()
    if not mods_root_raw:
        raise ToolError("mods_root_not_configured", "请先在设置中配置 mods 根目录")
    mods_root = Path(mods_root_raw)
    for raw_p in cleaned:
        p = Path(raw_p)
        if not p.is_file():
            raise ToolError("source_missing", f"待修复文件不存在：{raw_p}")
        if not is_subpath(p, mods_root):
            raise ToolError("outside_mods_root", f"安全限制：仅允许修改 mods 目录内的包：{raw_p}")

    session_root = make_backup_session("kk_compat", Path(cfg["paths"]["backup_root"]))
    patched: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    total = len(cleaned)
    for idx, raw_p in enumerate(cleaned, 1):
        src = Path(raw_p)
        if progress_cb:
            progress_cb(idx - 1, total, f"正在修复 ({idx}/{total})：{src.name}")
        try:
            res = patch_zipmod_for_kks(src, session_root, verify_crc=verify_crc)
            if res["status"] == "patched":
                db.upsert_mod(src, cfg)
                patched.append(res)
            else:
                skipped.append(res)
        except ToolError as e:
            failed.append({"path": str(src), "name": src.name, "code": e.code, "error": e.message})
        except Exception as e:
            failed.append({"path": str(src), "name": src.name, "code": "unexpected_error", "error": str(e)})

    if progress_cb:
        progress_cb(total, total, f"修复完成：成功 {len(patched)}，跳过 {len(skipped)}，失败 {len(failed)}")

    report = {
        "patched_count": len(patched),
        "skipped_count": len(skipped),
        "failed_count": len(failed),
        "patched": patched,
        "skipped": skipped,
        "failed": failed,
        "backup_session": str(session_root),
        "restart_hint": "请重启 Koikatsu Sunshine / CharaStudio 以重新加载已修复的 zipmod。",
    }
    (session_root / "kk_compat_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    diagnostics.log_event(
        "kk_compat",
        logging.WARNING if failed else logging.INFO,
        f"纯 KK 兼容修复完成：成功 {len(patched)}，跳过 {len(skipped)}，失败 {len(failed)}",
        extra={"patched": len(patched), "skipped": len(skipped), "failed": len(failed)},
    )
    return report


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m card_mod_manager.kk_compat",
        description="扫描并修复被 KKS Sideloader 跳过的纯 KK zipmod（先全量备份，再补齐 <game>Koikatsu Sunshine</game>）。",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--scan", action="store_true", help="只读扫描并展示纯 KK 包清单（默认）")
    mode.add_argument("--apply", action="store_true", help="执行修复（默认仅修复 safe 安全项）")
    ap.add_argument("--include-risky", action="store_true", help="与 --apply 联用，连同 caution 风险项一起修复（仍跳过 conflict）")
    ap.add_argument("--include-disabled", action="store_true", help="扫描时包含已禁用的 .zipmod_ 文件")
    ap.add_argument("--paths", nargs="+", help="仅修复指定的 zipmod 路径（可多个）")
    ap.add_argument("--config", help="自定义 config.json 路径（默认使用项目配置）")
    ap.add_argument("--db", help="自定义 SQLite 索引路径（默认使用 runtime/index.sqlite）")
    ap.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = _build_arg_parser()
    args = ap.parse_args(argv)
    try:
        cfg_path = Path(args.config) if args.config else None
        if cfg_path is not None and not cfg_path.is_file():
            raise ToolError("config_missing", f"配置文件不存在：{cfg_path}")
        cfg = load_config(cfg_path)
        db = IndexDB(Path(args.db) if args.db else None)

        if args.apply:
            if args.paths:
                target_paths = list(args.paths)
            else:
                prev = preview_kk_compat(cfg, db, include_disabled=args.include_disabled, refresh=True)
                allowed_risks = {"safe", "caution"} if args.include_risky else {"safe"}
                target_paths = [it["path"] for it in prev["items"] if it["risk"] in allowed_risks]
            if not target_paths:
                out = {
                    "patched_count": 0,
                    "skipped_count": 0,
                    "failed_count": 0,
                    "patched": [],
                    "skipped": [],
                    "failed": [],
                    "backup_session": "",
                    "restart_hint": "没有符合条件的待修复纯 KK 包。",
                }
            else:
                out = apply_kk_compat(target_paths, cfg, db)
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(
                    f"修复完成：成功 {out['patched_count']}，跳过 {out['skipped_count']}，失败 {out['failed_count']}"
                )
                if out["backup_session"]:
                    print(f"备份目录：{out['backup_session']}")
                for f in out["failed"]:
                    print(f"  [失败] {f['name']}: {f['error']}", file=sys.stderr)
                print(out["restart_hint"])
            return 1 if out["failed_count"] > 0 else 0

        # 默认 --scan
        prev = preview_kk_compat(cfg, db, include_disabled=args.include_disabled, refresh=True)
        if args.json:
            print(json.dumps(prev, ensure_ascii=False, indent=2))
        else:
            s = prev["summary"]
            print(
                f"纯 KK 包扫描：共 {s['total']} 个（安全 {s['safe']} / 谨慎 {s['caution']} / 冲突 {s['conflict']}），"
                f"其中 {s['referenced_mods']} 个被本地卡片引用"
            )
            for it in prev["items"][:30]:
                ref = f" [引用:{it['card_count']}卡]" if it["card_count"] else ""
                print(f"  [{it['risk']:8s}]{ref} {it['rel_path']} (guid={it['guid']})")
            if len(prev["items"]) > 30:
                print(f"  ... 其余 {len(prev['items']) - 30} 项可加 --json 查看")
        return 0
    except ToolError as e:
        print(f"错误 [{e.code}]：{e.message}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"未预期错误：{e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
