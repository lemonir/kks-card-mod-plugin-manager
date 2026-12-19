#!/usr/bin/env python3
"""Capture clean, privacy-safe light & dark UI screenshots using synthetic demo data.

Uses an isolated temporary KKS library (zero personal cards or paths) and headless
Microsoft Edge to capture the 4 README preview screenshots into assets/screenshots/.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / "assets" / "screenshots"


def _find_edge() -> Path:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    found = shutil.which("msedge")
    if found:
        return Path(found)
    raise SystemExit("ERROR: Microsoft Edge executable not found.")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for fp in candidates:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _make_editorial_cover(
    path: Path,
    title: str,
    subtitle: str,
    tag: str,
    palette: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
) -> bytes:
    """Render a tasteful synthetic portrait card PNG (252x352)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 252, 352
    c_top, c_bot, accent = palette
    img = Image.new("RGB", (w, h), c_top)
    draw = ImageDraw.Draw(img)

    # Vertical gradient
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(c_top[0] * (1 - t) + c_bot[0] * t)
        g = int(c_top[1] * (1 - t) + c_bot[1] * t)
        b = int(c_top[2] * (1 - t) + c_bot[2] * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    # Shift motif slightly upward to leave crisp room for tag below
    draw.ellipse([w // 2 - 70, 34, w // 2 + 70, 174], outline=accent, width=2)
    draw.ellipse([w // 2 - 46, 58, w // 2 + 46, 150], fill=(accent[0], accent[1], accent[2]))
    draw.ellipse([w // 2 - 26, 78, w // 2 + 26, 130], fill=c_top)
    draw.line([(28, 198), (w - 28, 198)], fill=accent, width=1)

    # Outer editorial border
    draw.rectangle([10, 10, w - 11, h - 11], outline=accent, width=1)

    # Text contrast based on background luminance
    lum = 0.299 * c_bot[0] + 0.587 * c_bot[1] + 0.114 * c_bot[2]
    fg = (28, 24, 21) if lum > 135 else (244, 239, 230)
    fg_sub = (92, 82, 74) if lum > 135 else (196, 186, 172)

    f_tag = _load_font(12, bold=True)
    f_title = _load_font(20, bold=True)
    f_sub = _load_font(13, bold=False)

    # Move tag below top-left corner so Gallery's KKS badge never overlaps artwork text
    draw.text((24, 210), tag, fill=accent if lum <= 135 else (130, 56, 40), font=f_tag)
    draw.text((24, 238), title, fill=fg, font=f_title)
    draw.text((24, 272), subtitle, fill=fg_sub, font=f_sub)
    draw.text((24, 314), "KKS STUDIO DESK · DEMO", fill=fg_sub, font=_load_font(10))

    img.save(path, format="PNG")
    return path.read_bytes()


def _seed_demo_library(tmp: Path) -> tuple[dict[str, Any], Path]:
    from card_mod_manager.index_db import IndexDB

    game_root = tmp / "KKS_Demo"
    chara_f = game_root / "UserData" / "chara" / "female"
    chara_m = game_root / "UserData" / "chara" / "male"
    coord_dir = game_root / "UserData" / "coordinate"
    scene_dir = game_root / "UserData" / "studio" / "scene"
    mods_root = game_root / "mods"
    mods_target = mods_root / "MyMods" / "chara"
    bepinex_root = game_root / "BepInEx"
    plugins_dir = bepinex_root / "plugins"
    backup_root = tmp / "KKS_Demo_Backup"
    runtime_dir = tmp / "runtime"
    # Use a privacy-safe placeholder path for screenshot display
    cfg_display_backup = r"D:\Games\KKS_Backup"

    for d in (chara_f, chara_m, coord_dir, scene_dir, mods_target, plugins_dir, backup_root, runtime_dir):
        d.mkdir(parents=True, exist_ok=True)

    cfg: dict[str, Any] = {
        "paths": {
            "game_root": str(game_root),
            "chara_female_dir": str(chara_f),
            "chara_male_dir": str(chara_m),
            "coordinate_dir": str(coord_dir),
            "scene_dir": str(scene_dir),
            "mods_root": str(mods_root),
            "mods_import_target": str(mods_target),
            "bepinex_root": str(bepinex_root),
            "backup_root": cfg_display_backup,
        },
        "authors": {
            "fallback_dir": "_未分类",
            "aliases": {},
            "invalid_values": ["test", "temp"],
            "max_author_len": 80,
        },
        "sources": [],
        "download": {"deadline": 60, "timeout": 15, "max_bytes": 104857600, "retries": 1, "workers": 2, "match_policy": "guid"},
        "safety": {"never_overwrite": True},
        "plugins": {
            "github_token": "",
            "http_proxy": "",
            "request_timeout": 20,
            "download_timeout": 120,
            "include_prerelease": False,
            "preferred_asset_keywords": ["KKS", "KoikatsuSunshine", "Sunshine"],
            "exclude_asset_keywords": ["KK_", "EC_", "HS2", "AI_", "PH_"],
            "bepinex_backup_excludes": ["*.log", "*.tmp", "cache/"],
            "game_processes": ["KoikatsuSunshine.exe", "CharaStudio.exe"],
        },
        "backups": {"auto_cleanup_enabled": True, "auto_cleanup_on_startup": False, "retention_days": 30},
        "danger": {
            "permanent_delete_backups": False,
            "allow_plugin_downgrade": False,
            "skip_game_process_check": True,
            "skip_pre_update_backup": False,
            "allow_clean_external_backups": False,
        },
        "ui": {"theme": "light", "language": "zh-CN", "include_scenes_in_missing": False, "include_scenes_in_gallery": True},
        "debug": {"enabled": False, "log_level": "INFO", "log_http_requests": False, "log_frontend_events": False, "capture_console": False},
    }

    db_path = runtime_dir / "index.sqlite"
    db = IndexDB(db_path)

    palettes = [
        ((244, 236, 224), (226, 206, 182), (166, 61, 43)),
        ((232, 238, 242), (192, 210, 220), (54, 98, 128)),
        ((46, 52, 64), (28, 32, 42), (210, 160, 108)),
        ((238, 228, 232), (214, 190, 200), (128, 62, 86)),
        ((228, 236, 228), (190, 210, 194), (62, 108, 78)),
        ((58, 48, 52), (34, 28, 32), (214, 118, 106)),
    ]

    # Seed synthetic mods (including KKSUTS vs legacy KKUTS shader conflict)
    mods_spec = [
        ("KKSUTS.zipmod", "KKSUTS", "KKSUTS Native Shader", "Haru", "1.0.2", "KKS", 1, "2019.4.9f1", ["KKUTS", "KKUTS_Outline", "KKUTS_Hair"]),
        ("[Legacy] KKUTS v2.3.zipmod", "KKUTS", "KKUTS Legacy Shader", "LegacyPack", "2.3.0", "KK", 1, "5.6.2f1", ["KKUTS", "KKUTS_Outline"]),
        ("[Atelier] 月祈兔.zipmod", "atelier.yueqitu", "YueQiTu_Set", "Atelier", "1.2", "KKS", 1, "2019.4.9f1", []),
        ("[Atelier] 星澜礼服.zipmod", "atelier.xinglan", "星澜晚礼服", "Atelier", "1.0", "KKS", 1, "2019.4.9f1", []),
        ("[Street] 绯樱制服.zipmod", "street.sakura", "绯樱水手服", "StreetLab", "1.4", "KKS", 1, "2019.4.9f1", []),
        ("[Common] Nails Accessories v1.0.zipmod", "common.nails", "Nails Pack", "StudioBase", "1.0", "KKS", 1, "2019.4.9f1", []),
        ("[Studio] 暮影披肩.zipmod", "studio.cloak", "暮影披肩", "Nocturne", "1.1", "KKS", 1, "2019.4.9f1", []),
        ("[Studio] 琉璃长靴.zipmod", "studio.boots", "琉璃长靴", "Nocturne", "1.0", "KKS", 1, "2019.4.9f1", []),
    ]
    now_ns = time.time_ns()
    with db._connect() as conn:
        for idx, (fname, guid, mname, author, ver, game, loadable, unity_ver, shaders) in enumerate(mods_spec):
            mp = mods_target / author / fname
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_bytes(b"DEMOZIP" + fname.encode("utf-8"))
            sz = mp.stat().st_size
            conn.execute(
                """
                INSERT OR REPLACE INTO mods
                (path, name, size, mtime_ns, guid, guid_lower, version, mod_name, author, game, kks_loadable, unity_version, parse_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '')
                """,
                (str(mp.resolve()), fname, sz, now_ns - idx * 1000, guid, guid.lower(), ver, mname, author, game, loadable, unity_ver),
            )
            for sh in shaders:
                conn.execute(
                    "INSERT OR REPLACE INTO mod_shaders (mod_path, shader_name, shader_lower) VALUES (?, ?, ?)",
                    (str(mp.resolve()), sh, sh.lower()),
                )

        # Seed synthetic female character cards for Gallery
        chara_spec = [
            ("Aoi_Spring.png", "葵 · 春日校服", "Atelier", "Atelier", ["atelier.xinglan"]),
            ("Sora_Nocturne.png", "空 · 暮夜礼服", "Nocturne", "Nocturne", ["studio.cloak", "studio.boots"]),
            ("Hina_Sakura.png", "雏 · 绯樱制服", "StreetLab", "StreetLab", ["street.sakura"]),
            ("Ren_Velvet.png", "莲 · 丝绒印象", "Atelier", "Atelier", ["atelier.yueqitu"]),
            ("Mio_Morning.png", "澪 · 晨雾针织", "Kiri", "Kiri", ["common.nails"]),
            ("Yui_Marine.png", "结衣 · 海风", "Nocturne", "Nocturne", ["atelier.xinglan"]),
            ("Kana_Rose.png", "奏 · 玫瑰书房", "Atelier", "Atelier", ["studio.cloak"]),
            ("Natsu_Summer.png", "夏 · 琥珀假期", "StreetLab", "StreetLab", ["street.sakura", "missing.demo.pack"]),
        ]
        for idx, (fname, disp, author, folder, deps) in enumerate(chara_spec):
            cp = chara_f / folder / fname
            raw = _make_editorial_cover(cp, disp.split(" · ")[0], disp.split(" · ")[1], f"CHARA · {author.upper()}", palettes[idx % len(palettes)])
            rp = str(cp.resolve())
            conn.execute(
                """
                INSERT OR REPLACE INTO cards
                (path, name, size, mtime_ns, card_type, game, display_name, author, author_source, folder_name, payload_sha256, mod_count, parse_error)
                VALUES (?, ?, ?, ?, 'chara_f', 'KKS', ?, ?, 'marco', ?, ?, ?, '')
                """,
                (rp, fname, len(raw), now_ns - idx * 5000, disp, author, folder, f"demo_cf_{idx}", len(deps)),
            )
            for g in deps:
                conn.execute("INSERT OR REPLACE INTO card_deps (card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)", (rp, g, g.lower()))

        # Seed synthetic coordinate cards (demonstrating real disk subdirs + all 3 rename tiers)
        coord_spec = [
            ("Atelier/KKCoordeF_20261205143748.png", "KKCoordeF_20261205143748", "Atelier", ["atelier.yueqitu"]),
            ("Atelier/KKCoordeF_20261205144012.png", "星澜晚礼服", "Atelier", ["atelier.xinglan"]),
            ("Streetwear/KKCoordeF_20261206091234.png", "KKCoordeF_20261206091234", "StreetLab", ["street.sakura", "common.nails"]),
            ("Studio/Evening/KKCoordeF_20261207221509.png", "", "Nocturne", ["studio.cloak", "studio.boots"]),
            ("KKCoordeF_20261208100511.png", "晨光针织套装", "_未分类", []),
            ("Atelier/KKCoordeF_20261209153022.png", "KKCoordeF_20261209153022", "Atelier", ["atelier.yueqitu"]),
        ]
        for idx, (rel, disp, author, deps) in enumerate(coord_spec):
            cp = coord_dir / rel
            sub_lbl = Path(rel).parent.name if Path(rel).parent.name else "ROOT"
            title_lbl = disp if disp and not disp.startswith("KKCoordeF_") else f"Coord #{idx + 1}"
            raw = _make_editorial_cover(cp, title_lbl, f"Folder: {sub_lbl}", "COORDINATE", palettes[(idx + 2) % len(palettes)])
            rp = str(cp.resolve())
            conn.execute(
                """
                INSERT OR REPLACE INTO cards
                (path, name, size, mtime_ns, card_type, game, display_name, author, author_source, folder_name, payload_sha256, mod_count, parse_error)
                VALUES (?, ?, ?, ?, 'coordinate', 'KKS', ?, ?, '', '_未分类', ?, ?, '')
                """,
                (rp, cp.name, len(raw), now_ns - idx * 3000, disp, author, f"demo_co_{idx}", len(deps)),
            )
            for g in deps:
                conn.execute("INSERT OR REPLACE INTO card_deps (card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)", (rp, g, g.lower()))

        conn.commit()

    # Seed minimal synthetic BepInEx plugin files matching plugin_catalog.json
    plugin_files = [
        "KKS_MaterialEditor.dll",
        "KKS_BepisPlugins/KKS_Sideloader.dll",
        "KKS_BepisPlugins/KKS_ExtensibleSaveFormat.dll",
        "KKS_BepisPlugins/KKS_SliderUnlocker.dll",
        "KKS_Timeline.dll",
        "KKS_StudioSceneLoadedSound.dll",
        "KKS_QuickAccessBox.dll",
        "KKS_CrossFader.dll",
    ]
    for pf in plugin_files:
        p = plugins_dir / pf
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"MZ" + b"\x00" * 62)

    return cfg, db_path


def _capture_page(edge: Path, url: str, out_path: Path, user_data_dir: Path) -> None:
    tmp_shot = user_data_dir / f"shot_{out_path.stem}.png"
    cmd = [
        str(edge),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-scrollbars",
        f"--user-data-dir={user_data_dir}",
        "--window-size=1360,860",
        "--force-device-scale-factor=1.5",
        "--force-prefers-reduced-motion",
        "--virtual-time-budget=9000",
        f"--screenshot={tmp_shot}",
        url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if res.returncode != 0 or not tmp_shot.is_file():
        raise RuntimeError(f"Edge screenshot failed ({res.returncode}): {res.stderr[-500:]}")

    with Image.open(tmp_shot) as im:
        im = im.convert("RGB")
        if im.width > 1440:
            new_h = int(round(im.height * (1440 / im.width)))
            im = im.resize((1440, new_h), Image.Resampling.LANCZOS)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_path, format="PNG", optimize=True)
    size_kb = out_path.stat().st_size / 1024
    print(f"[ok] {out_path.relative_to(ROOT)} ({size_kb:.1f} KiB)")


def main() -> int:
    import uvicorn
    import card_mod_manager.server as srv
    from card_mod_manager.index_db import IndexDB

    edge = _find_edge()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="kks_desk_demo_", ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        cfg, db_path = _seed_demo_library(tmp)
        demo_db = IndexDB(db_path)

        orig_load_config = srv.load_config
        orig_index_db = srv.IndexDB
        orig_sync_mods = demo_db.sync_mods
        srv.load_config = lambda *a, **kw: cfg
        srv.IndexDB = lambda *a, **kw: demo_db
        # Keep pre-seeded synthetic mod_shaders rows intact (fake zipmod bytes are not real zips)
        demo_db.sync_mods = lambda *a, **kw: {"total": 8, "updated": 0, "removed": 0}

        import card_mod_manager.organizer as org_mod
        orig_preview_dedup = org_mod.preview_dedup
        tmp_prefix = str((tmp / "KKS_Demo").resolve())

        def _sanitized_preview_dedup(*a: Any, **kw: Any) -> dict[str, Any]:
            res = orig_preview_dedup(*a, **kw)
            for grp in res.get("groups") or []:
                for item in grp.get("items") or []:
                    if isinstance(item.get("path"), str) and item["path"].startswith(tmp_prefix):
                        item["path"] = r"D:\Games\Koikatsu Sunshine" + item["path"][len(tmp_prefix):]
            return res

        org_mod.preview_dedup = _sanitized_preview_dedup

        try:
            app = srv.create_app()
            port = _find_free_port()
            uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
            server = uvicorn.Server(uv_cfg)
            th = threading.Thread(target=server.run, daemon=True)
            th.start()

            deadline = time.time() + 10
            while not server.started and time.time() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Demo server failed to start.")

            base = f"http://127.0.0.1:{port}"
            shots = [
                ("gallery-light.png", f"{base}/?view=gallery&theme=light&lang=zh-CN"),
                ("rename-dark.png", f"{base}/?view=organize&tab=rename&autoscan=1&theme=dark&lang=zh-CN"),
                ("shader-dedup-light.png", f"{base}/?view=organize&tab=dedup&strategy=shader_conflict&autoscan=1&theme=light&lang=zh-CN"),
                ("plugins-dark.png", f"{base}/?view=plugins&theme=dark&lang=zh-CN"),
            ]
            for idx, (fname, url) in enumerate(shots):
                udir = tmp / f"edge_profile_{idx}"
                udir.mkdir(parents=True, exist_ok=True)
                _capture_page(edge, url, OUT_DIR / fname, udir)

            server.should_exit = True
            th.join(timeout=5)
        finally:
            org_mod.preview_dedup = orig_preview_dedup
            demo_db.sync_mods = orig_sync_mods
            srv.load_config = orig_load_config
            srv.IndexDB = orig_index_db
            try:
                demo_db.close()
            except Exception:
                pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
