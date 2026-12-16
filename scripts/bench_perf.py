#!/usr/bin/env python3
"""Read-only performance benchmark for card_mod_manager.

Safety guarantees:
- Never writes to the configured Koikatsu game directory, user cards, mods,
  plugins or BepInEx files.
- In real mode, runtime/index.sqlite is opened read-only and copied into a
  temporary directory; all benchmark queries run against that working copy.
- Plugin scan / FastAPI benchmark caches, logs and staged configs are redirected
  to temporary storage as well.
- Use ``--synthetic`` to generate a disposable temporary dataset.

Usage:
    python scripts/bench_perf.py
    python scripts/bench_perf.py --synthetic
    python scripts/bench_perf.py --synthetic --json
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_config_readonly() -> dict[str, Any]:
    """Load the real config without creating/writing config.json."""
    from card_mod_manager.config import CONFIG_PATH, DEFAULT_CONFIG, deep_merge

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.is_file():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                cfg = deep_merge(DEFAULT_CONFIG, raw)
    except Exception:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
    return cfg


def _copy_sqlite_readonly(src: Path, dst: Path) -> None:
    """Copy a live SQLite database into dst without writing to src."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_uri = src.resolve().as_uri() + "?mode=ro"
    try:
        src_conn = sqlite3.connect(src_uri, uri=True, timeout=30)
        try:
            dst_conn = sqlite3.connect(str(dst))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
    except Exception:
        shutil.copy2(src, dst)
        for suffix in ("-wal", "-shm"):
            extra = Path(str(src) + suffix)
            if extra.is_file():
                shutil.copy2(extra, Path(str(dst) + suffix))


def _png_bytes(width: int = 512, height: int = 512) -> bytes:
    """Create a deterministic RGB PNG using only the standard library."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type 0
        for x in range(width):
            rows.append((x * 3 + y) & 0xFF)
            rows.append((x + y * 2) & 0xFF)
            rows.append((x * 2 + y * 3) & 0xFF)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _time_call(fn: Callable[[], Any], repeat: int = 1) -> tuple[float, Any]:
    """Run fn `repeat` times; return (best_ms, last_result)."""
    best_ms = float("inf")
    result: Any = None
    for _ in range(max(1, repeat)):
        t0 = time.perf_counter()
        result = fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if elapsed_ms < best_ms:
            best_ms = elapsed_ms
    return best_ms, result


# ---------------------------------------------------------------------------
# Synthetic dataset
# ---------------------------------------------------------------------------

def _fake_dll_bytes(seed: int, library: bool = False) -> bytes:
    """Build a tiny PE-like DLL blob that exercises BepInEx metadata parsing."""
    blob = bytearray(b"MZ" + b"\x00" * 62)
    if library:
        blob += bytes(((seed * 17 + i) % 256) for i in range(256))
        return bytes(blob)
    version = f"1.{seed % 10}.{seed % 100}"
    blob += b"BaseUnityPlugin\x00BepInPlugin\x00BepInEx.Bootstrap\x00"
    blob += (
        "FileVersion\x00".encode("utf-16-le")
        + b"\x00\x00"
        + (version + "\x00").encode("utf-16-le")
        + b"\x00\x00"
    )
    blob += f"https://github.com/bench/pack-{seed % 12}\x00".encode("ascii")
    blob += bytes(((seed * 31 + i * 17) % 256) for i in range(512))
    return bytes(blob)


def _build_synthetic_dataset(tmp: Path) -> dict[str, Any]:
    from card_mod_manager.config import DEFAULT_CONFIG
    from card_mod_manager.index_db import IndexDB

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    game = tmp / "game"
    female = game / "UserData" / "chara" / "female"
    male = game / "UserData" / "chara" / "male"
    coord = game / "UserData" / "coordinate"
    scene = game / "UserData" / "studio" / "scene"
    mods_root = game / "mods"
    import_target = mods_root / "MyMods" / "chara"
    bepinex = game / "BepInEx"
    backup = tmp / "backup"
    for directory in (
        female,
        male,
        coord,
        scene,
        import_target,
        backup,
        bepinex / "plugins",
        bepinex / "patchers",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    paths = cfg["paths"]
    paths["game_root"] = str(game)
    paths["chara_female_dir"] = str(female)
    paths["chara_male_dir"] = str(male)
    paths["coordinate_dir"] = str(coord)
    paths["scene_dir"] = str(scene)
    paths["mods_root"] = str(mods_root)
    paths["mods_import_target"] = str(import_target)
    paths["bepinex_root"] = str(bepinex)
    paths["backup_root"] = str(backup)

    # Synthetic thumbnail/card file inside an allowed chara directory
    sample_card = female / "[BenchAuthor] Sample Card.png"
    sample_card.write_bytes(_png_bytes(512, 512))

    db_path = tmp / "index.sqlite"
    IndexDB(db_path)  # creates schema

    now_ns = time.time_ns()
    conn = sqlite3.connect(str(db_path))
    try:
        mods_rows: list[tuple[Any, ...]] = []
        usable_guids: list[str] = []
        for i in range(360):
            guid = f"bench.mod.{i:05d}"
            kks_loadable = 0 if i % 23 == 0 else 1
            parse_error = "corrupt manifest" if i % 41 == 0 else ""
            if i < 300:
                usable_guids.append(guid)
            mod_path = mods_root / f"author_{i % 12}" / f"{guid}.zipmod"
            mods_rows.append(
                (
                    str(mod_path),
                    mod_path.name,
                    4096 + i,
                    now_ns - i * 1000,
                    guid,
                    guid.lower(),
                    f"1.{i % 9}.0",
                    f"Bench Mod {i}",
                    f"Author {i % 12}",
                    "KKS",
                    kks_loadable,
                    "",
                    "global",
                    parse_error,
                )
            )
        conn.executemany(
            """
            INSERT OR REPLACE INTO mods(
                path, name, size, mtime_ns, guid, guid_lower, version, mod_name,
                author, game, kks_loadable, content_hash, scope, parse_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            mods_rows,
        )

        cards_rows: list[tuple[Any, ...]] = []
        deps_rows: list[tuple[str, str, str]] = []
        card_specs = (
            ("chara_f", female, 420),
            ("chara_m", male, 80),
            ("coordinate", coord, 80),
            ("scene", scene, 160),
        )
        card_idx = 0
        for card_type, base_dir, count in card_specs:
            for j in range(count):
                cid = card_idx
                card_idx += 1
                author = f"Author {cid % 12}"
                folder = f"[{author}] Studio"
                if card_type == "chara_f" and j == 0:
                    card_path = str(sample_card)
                else:
                    card_path = str(
                        base_dir / folder / f"card_{card_type}_{j:04d}.png"
                    )
                display_name = f"{card_type} card {j:04d}"
                cards_rows.append(
                    (
                        card_path,
                        Path(card_path).name,
                        12000 + (cid * 37) % 9000,
                        now_ns - cid * 100_000_000,
                        card_type,
                        "KKS",
                        display_name,
                        author,
                        "authordata",
                        folder,
                        f"{cid:064x}"[-64:],
                        5,
                        "",
                    )
                )
                for k in range(5):
                    if j % 4 == 0 and k >= 2:
                        guid = f"bench.missing.{(cid * 3 + k) % 60:03d}"
                    else:
                        guid = usable_guids[(cid * 7 + k * 13) % len(usable_guids)]
                    deps_rows.append((card_path, guid, guid.lower()))
        conn.executemany(
            """
            INSERT OR REPLACE INTO cards(
                path, name, size, mtime_ns, card_type, game, display_name,
                author, author_source, folder_name, payload_sha256, mod_count,
                parse_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            cards_rows,
        )
        seen_pairs: set[tuple[str, str]] = set()
        unique_deps: list[tuple[str, str, str]] = []
        for card_path, guid, guid_lower in deps_rows:
            pair = (card_path, guid_lower)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                unique_deps.append((card_path, guid, guid_lower))
        conn.executemany(
            "INSERT OR IGNORE INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
            unique_deps,
        )
        conn.commit()
    finally:
        conn.close()

    # Synthetic BepInEx plugin tree for scan_local_plugins
    plugins_dir = bepinex / "plugins"
    (plugins_dir / "0Harmony.dll").write_bytes(_fake_dll_bytes(999, library=True))
    (plugins_dir / "Newtonsoft.Json.dll").write_bytes(
        _fake_dll_bytes(998, library=True)
    )
    for i in range(50):
        subdir = plugins_dir / f"Pack{i % 5}"
        subdir.mkdir(parents=True, exist_ok=True)
        name = f"BenchPlugin{i:02d}.dll"
        if i % 9 == 0:
            name += ".disabled"
        elif i % 11 == 0:
            name = name[:-4] + ".dl_"
        (subdir / name).write_bytes(_fake_dll_bytes(i))
    patchers_dir = bepinex / "patchers"
    patchers_dir.mkdir(parents=True, exist_ok=True)
    (patchers_dir / "BenchPatcher.dll").write_bytes(_fake_dll_bytes(777))

    cache_dir = tmp / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "plugin_updates.json"
    links_path = tmp / "plugin_links.json"

    return {
        "db_path": db_path,
        "db": None,  # initialized after index copy creation
        "cfg": cfg,
        "app_cfg": copy.deepcopy(cfg),
        "sample_card": sample_card,
        "cache_file": cache_file,
        "cache_dir": cache_dir,
        "links_path": links_path,
        "description": "synthetic temporary dataset",
        "source_db": None,
    }


# ---------------------------------------------------------------------------
# Real dataset (read-only source, temp working copy)
# ---------------------------------------------------------------------------

def _find_real_sample_card(db: Any, cfg: dict[str, Any]) -> Path | None:
    from card_mod_manager.safety import is_subpath

    paths_cfg = cfg.get("paths") or {}
    roots: list[Path] = []
    for key in (
        "chara_female_dir",
        "chara_male_dir",
        "coordinate_dir",
        "scene_dir",
        "game_root",
    ):
        raw = str(paths_cfg.get(key) or "").strip()
        if raw:
            roots.append(Path(raw))
    if not roots:
        return None
    try:
        conn = sqlite3.connect(str(db.db_path))
        try:
            rows = conn.execute(
                """
                SELECT path FROM cards
                ORDER BY CASE WHEN card_type = 'chara_f' THEN 0 ELSE 1 END,
                         mtime_ns DESC
                LIMIT 500
                """
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return None
    for (raw_path,) in rows:
        candidate = Path(str(raw_path))
        try:
            if not candidate.is_file():
                continue
        except OSError:
            continue
        if any(is_subpath(candidate, root) for root in roots):
            return candidate
    return None


def _build_real_dataset(tmp: Path, src_db: Path) -> dict[str, Any]:
    from card_mod_manager.config import PLUGIN_LINKS_PATH, RUNTIME_DIR
    from card_mod_manager.index_db import IndexDB

    cfg = _read_config_readonly()
    db_copy = tmp / "index.sqlite"
    _copy_sqlite_readonly(src_db, db_copy)

    cache_dir = tmp / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Copy read-only caches/state into temp so plugin scan reads realistic data
    # while all cache writes remain confined to the temp directory.
    cache_sources = {
        RUNTIME_DIR / "cache" / "plugin_updates.json": cache_dir / "plugin_updates.json",
        RUNTIME_DIR / "cache" / "plugin_crc_cache.json": cache_dir / "plugin_crc_cache.json",
        RUNTIME_DIR / "plugin_state.json": cache_dir / "plugin_state.json",
    }
    for src, dst in cache_sources.items():
        if src.is_file():
            shutil.copy2(src, dst)
    cache_file = cache_dir / "plugin_updates.json"
    links_path = (
        PLUGIN_LINKS_PATH
        if PLUGIN_LINKS_PATH.is_file()
        else cache_dir / "plugin_links.json"
    )

    db = IndexDB(db_copy)
    app_cfg = copy.deepcopy(cfg)
    sample_card = _find_real_sample_card(db, cfg)
    note = ""
    if sample_card is None:
        fallback_dir = tmp / "thumb_fallback"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        sample_card = fallback_dir / "[Bench] Sample Card.png"
        sample_card.write_bytes(_png_bytes(512, 512))
        app_cfg["paths"]["chara_female_dir"] = str(fallback_dir)
        note = "no real card under configured paths; used temp synthetic card"

    return {
        "db_path": db_copy,
        "db": db,
        "cfg": cfg,
        "app_cfg": app_cfg,
        "sample_card": sample_card,
        "cache_file": cache_file,
        "cache_dir": cache_dir,
        "links_path": links_path,
        "description": f"working copy of {src_db.as_posix()} (source opened read-only)",
        "source_db": src_db,
        "sample_note": note,
    }


# ---------------------------------------------------------------------------
# Benchmarks
# ---------------------------------------------------------------------------

def _bench_import_deps() -> dict[str, Any]:
    code = (
        "import json, time\n"
        "t0 = time.perf_counter()\n"
        "import fastapi, uvicorn\n"
        "import card_mod_manager.server\n"
        "print(json.dumps({'ms': (time.perf_counter() - t0) * 1000.0}))\n"
    )
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except Exception as exc:
        return {"ms": None, "notes": f"subprocess failed: {exc}"}
    wall_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode == 0 and proc.stdout.strip():
        line = proc.stdout.strip().splitlines()[-1]
        try:
            data = json.loads(line)
            return {
                "ms": float(data["ms"]),
                "notes": f"fresh subprocess import (wall {wall_ms:.1f} ms)",
            }
        except Exception:
            pass
    err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
    return {"ms": None, "notes": f"error: {err[:300]}"}


def _bench_thumb(
    dataset: dict[str, Any],
    tmp: Path,
    add_row: Callable[..., None],
) -> dict[str, Any]:
    from fastapi.testclient import TestClient
    from card_mod_manager.server import create_app

    app_cfg_path = tmp / "app_config.json"
    app_cfg_path.write_text(
        json.dumps(dataset["app_cfg"], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    app = create_app(
        cfg_path=app_cfg_path,
        db=dataset["db"],
        manual_links_path=tmp / "manual_links.json",
        run_startup_cleanup=False,
        plugin_links_path=dataset["links_path"],
        plugin_cache_path=dataset["cache_file"],
        logs_dir=tmp / "logs",
    )
    sample = str(dataset["sample_card"])
    thumb_info: dict[str, Any] = {"path": sample}

    with TestClient(app) as client:
        t0 = time.perf_counter()
        raw_resp = client.get("/api/thumb", params={"path": sample})
        raw_ms = (time.perf_counter() - t0) * 1000.0
        raw_info: dict[str, Any] = {
            "status": raw_resp.status_code,
            "ms": round(raw_ms, 3),
            "bytes": len(raw_resp.content),
        }
        if raw_resp.status_code == 200:
            raw_info["content_type"] = raw_resp.headers.get("content-type", "")
            raw_info["cache_control"] = raw_resp.headers.get("cache-control", "")
            etag = raw_resp.headers.get("etag")
            if etag:
                raw_info["etag"] = etag
        thumb_info["raw"] = raw_info
        raw_notes = f"status={raw_resp.status_code}"
        if raw_resp.status_code != 200:
            raw_notes += " " + raw_resp.text[:160].replace("\n", " ")
        add_row(
            "/api/thumb (raw original)",
            ms=raw_info["ms"],
            items=None,
            bytes_=raw_info["bytes"],
            notes_text=raw_notes,
        )

        # Optional ?w=320 path (server may ignore unknown query params for now)
        t0 = time.perf_counter()
        w_resp = client.get("/api/thumb", params={"path": sample, "w": 320})
        w_ms = (time.perf_counter() - t0) * 1000.0
        w_info: dict[str, Any] = {
            "requested_width": 320,
            "status": w_resp.status_code,
            "ms": round(w_ms, 3),
            "bytes": len(w_resp.content),
        }
        if w_resp.status_code == 200:
            supported = (
                raw_resp.status_code == 200
                and (
                    w_resp.content != raw_resp.content
                    or w_resp.headers.get("content-type", "")
                    != raw_resp.headers.get("content-type", "")
                )
            )
            w_info["supported"] = bool(supported)
            w_info["note"] = (
                "resized response differs from original"
                if supported
                else "?w=320 accepted but original bytes returned (resize not implemented yet)"
            )
        else:
            w_info["supported"] = False
            w_info["note"] = f"?w=320 returned HTTP {w_resp.status_code}"
        thumb_info["w320"] = w_info
        add_row(
            "/api/thumb (?w=320)",
            ms=w_info["ms"],
            items=None,
            bytes_=w_info["bytes"],
            notes_text=f"status={w_resp.status_code}; {w_info['note']}",
        )

        # Second request for 304 check (conditional if ETag is present)
        cond_headers: dict[str, str] = {}
        if raw_resp.headers.get("etag"):
            cond_headers["If-None-Match"] = raw_resp.headers["etag"]
        t0 = time.perf_counter()
        second_resp = client.get(
            "/api/thumb",
            params={"path": sample},
            headers=cond_headers or None,
        )
        second_ms = (time.perf_counter() - t0) * 1000.0
        got_304 = second_resp.status_code == 304
        second_info: dict[str, Any] = {
            "status": second_resp.status_code,
            "ms": round(second_ms, 3),
            "bytes": len(second_resp.content),
            "conditional": bool(cond_headers),
            "got_304": got_304,
        }
        thumb_info["second_request"] = second_info
        add_row(
            "/api/thumb (2nd request, 304 check)",
            ms=second_info["ms"],
            items=None,
            bytes_=second_info["bytes"],
            notes_text=(
                f"status={second_resp.status_code}; "
                f"{'304 Not Modified' if got_304 else 'no 304'}; "
                f"conditional={'yes' if cond_headers else 'no ETag'}"
            ),
        )

    return thumb_info


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _fmt_cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _render_markdown(
    mode: str,
    dataset: dict[str, Any],
    rows: list[dict[str, Any]],
    notes: list[str],
) -> str:
    lines = [
        "# KKS Studio Desk performance benchmark",
        "",
        f"- Mode: `{mode}` — {dataset.get('description', '')}",
        f"- Working database: `{dataset['db_path'].as_posix()}`",
    ]
    for note in notes:
        lines.append(f"- Note: {note}")
    lines.extend(
        [
            "",
            "| Benchmark | ms | Items | Bytes | Notes |",
            "|---|---:|---:|---:|---|",
        ]
    )
    for row in rows:
        lines.append(
            "| {name} | {ms} | {items} | {bytes} | {notes} |".format(
                name=_fmt_cell(row.get("name")),
                ms=_fmt_cell(row.get("ms")),
                items=_fmt_cell(row.get("items")),
                bytes=_fmt_cell(row.get("bytes")),
                notes=_fmt_cell(row.get("notes")),
            )
        )
    lines.append("")
    lines.append("DB query timings use the best of repeated runs.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only performance benchmark for card_mod_manager."
    )
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Use a temporary synthetic dataset instead of the real runtime/index.sqlite",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON instead of a Markdown table",
    )
    args = parser.parse_args(argv)

    rows: list[dict[str, Any]] = []
    notes: list[str] = []

    def add_row(
        name: str,
        ms: float | None,
        items: int | None = None,
        bytes_: int | None = None,
        notes_text: str = "",
        **extra: Any,
    ) -> None:
        row: dict[str, Any] = {
            "name": name,
            "ms": round(ms, 3) if isinstance(ms, (int, float)) else None,
            "items": items,
            "bytes": bytes_,
            "notes": notes_text,
        }
        row.update(extra)
        rows.append(row)

    # Measure fresh-subprocess imports before loading project modules in-process.
    import_res = _bench_import_deps()
    add_row(
        "import_deps (fresh subprocess)",
        ms=import_res.get("ms"),
        items=None,
        bytes_=None,
        notes_text=import_res.get("notes", ""),
    )

    tmp_cm = tempfile.TemporaryDirectory(
        prefix="kks_bench_", ignore_cleanup_errors=True
    )
    tmp = Path(tmp_cm.name)
    try:
        from card_mod_manager import plugins
        from card_mod_manager.config import RUNTIME_DIR

        if args.synthetic:
            mode = "synthetic"
            dataset = _build_synthetic_dataset(tmp)
        else:
            real_db = RUNTIME_DIR / "index.sqlite"
            if real_db.is_file():
                mode = "real"
                dataset = _build_real_dataset(tmp, real_db)
            else:
                mode = "synthetic"
                dataset = _build_synthetic_dataset(tmp)
                notes.append(
                    f"real index not found at {real_db.as_posix()}; "
                    "fell back to temporary synthetic dataset"
                )
        if dataset.get("sample_note"):
            notes.append(dataset["sample_note"])

        if dataset["db"] is None:
            from card_mod_manager.index_db import IndexDB

            dataset["db"] = IndexDB(dataset["db_path"])
        db = dataset["db"]
        cfg = dataset["cfg"]

        # db.get_stats()
        stats_ms, stats = _time_call(db.get_stats, repeat=5)
        total_cards = (
            stats.get("chara_f", 0)
            + stats.get("chara_m", 0)
            + stats.get("coordinate", 0)
            + stats.get("scene", 0)
        )
        add_row(
            "db.get_stats()",
            ms=stats_ms,
            items=stats.get("mods_total", 0) + total_cards,
            notes_text=(
                f"mods={stats.get('mods_total', 0)}, chara_f={stats.get('chara_f', 0)}, "
                f"chara_m={stats.get('chara_m', 0)}, coordinate={stats.get('coordinate', 0)}, "
                f"scene={stats.get('scene', 0)}"
            ),
        )

        # db.query_gallery chara_f
        gal_f_ms, gal_f = _time_call(
            lambda: db.query_gallery(
                card_type="chara_f", page=1, page_size=48
            ),
            repeat=3,
        )
        add_row(
            'db.query_gallery(card_type="chara_f", page=1, page_size=48)',
            ms=gal_f_ms,
            items=gal_f.get("total", 0),
            notes_text=(
                f"returned {len(gal_f.get('items') or [])} of "
                f"{gal_f.get('total', 0)}"
            ),
        )

        # db.query_gallery scene missing desc
        gal_s_ms, gal_s = _time_call(
            lambda: db.query_gallery(
                card_type="scene",
                missing_only=True,
                sort="missing_desc",
                page=1,
                page_size=48,
            ),
            repeat=3,
        )
        add_row(
            'db.query_gallery(card_type="scene", missing_only=True, '
            'sort="missing_desc", page=1, page_size=48)',
            ms=gal_s_ms,
            items=gal_s.get("total", 0),
            notes_text=(
                f"returned {len(gal_s.get('items') or [])} of "
                f"{gal_s.get('total', 0)} missing scene cards"
            ),
        )

        # db.query_missing_mods()
        miss_ms, miss_res = _time_call(db.query_missing_mods, repeat=3)
        miss_summary = miss_res.get("summary") or {}
        add_row(
            "db.query_missing_mods()",
            ms=miss_ms,
            items=miss_summary.get("missing_total", 0),
            notes_text=(
                f"cards_total={miss_summary.get('cards_total', 0)}, "
                f"referenced={miss_summary.get('referenced', 0)}, "
                f"present={miss_summary.get('present', 0)}, "
                f"kk_skipped={miss_summary.get('kk_skipped_total', 0)}, "
                f"disabled={miss_summary.get('disabled_total', 0)}"
            ),
        )

        # plugins.scan_local_plugins: cold + warm (all cache writes redirected to temp)
        scan_kwargs = {
            "include_libs": False,
            "links_path": dataset["links_path"],
            "cache_path": dataset["cache_file"],
        }
        cold_ms, cold_scan = _time_call(
            lambda: plugins.scan_local_plugins(cfg, **scan_kwargs), repeat=1
        )
        cold_summary = cold_scan.get("summary") or {}
        add_row(
            "plugins.scan_local_plugins (1st cold)",
            ms=cold_ms,
            items=cold_summary.get("total_dlls", 0),
            notes_text=(
                f"bepinex_exists={cold_scan.get('bepinex_exists')}, "
                f"repo_count={cold_summary.get('repo_count', 0)}, "
                f"library_dlls={cold_summary.get('library_dlls', 0)}, "
                f"linked_dlls={cold_summary.get('linked_dlls', 0)}"
            ),
        )
        warm_ms, warm_scan = _time_call(
            lambda: plugins.scan_local_plugins(cfg, **scan_kwargs), repeat=1
        )
        warm_summary = warm_scan.get("summary") or {}
        add_row(
            "plugins.scan_local_plugins (2nd warm)",
            ms=warm_ms,
            items=warm_summary.get("total_dlls", 0),
            notes_text=(
                f"bepinex_exists={warm_scan.get('bepinex_exists')}, "
                f"repo_count={warm_summary.get('repo_count', 0)}, "
                f"library_dlls={warm_summary.get('library_dlls', 0)}, "
                f"linked_dlls={warm_summary.get('linked_dlls', 0)}"
            ),
        )

        # /api/thumb via FastAPI TestClient
        thumb_info: dict[str, Any] | None = None
        try:
            thumb_info = _bench_thumb(dataset, tmp, add_row)
        except Exception as exc:
            add_row(
                "/api/thumb",
                ms=None,
                items=None,
                bytes_=None,
                notes_text=f"skipped/error: {type(exc).__name__}: {exc}",
            )
            notes.append(f"/api/thumb benchmark error: {exc}")

        dataset_summary = {
            "mode": mode,
            "description": dataset.get("description", ""),
            "db_path": dataset["db_path"].as_posix(),
            "sample_card": str(dataset["sample_card"]),
            "stats": stats,
            "plugin_scan_summary": cold_summary,
        }

        if args.json:
            payload = {
                "mode": mode,
                "synthetic": mode == "synthetic",
                "dataset": dataset_summary,
                "benchmarks": rows,
                "thumb": thumb_info,
                "notes": notes,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            print(_render_markdown(mode, dataset, rows, notes))
        return 0
    finally:
        tmp_cm.cleanup()


if __name__ == "__main__":
    sys.exit(main())
