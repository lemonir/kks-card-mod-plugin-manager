"""统一 SQLite WAL 增量索引：支撑万级 zipmod / 卡片秒级同步、画廊分页、查重与缺失诊断。"""
from __future__ import annotations

import copy
import datetime as dt
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .config import RUNTIME_DIR
from .coord_renamer import build_coord_mod_freq, infer_coord_name, is_meaningful_coord_name
from .parsers import inspect_card, inspect_zipmod, resolve_author_folder, write_card_author_data
from .safety import ToolError, backup_file, content_hash, is_subpath, make_backup_session, safe_move, safe_target

ProgressCB = Callable[[int, int, str], None]
MODS_SCHEMA_VERSION = "3"
SCENE_PARSER_VERSION = "2"


def _valid_dir(raw: str | None) -> Path | None:
    s = str(raw or "").strip()
    return Path(s) if s else None

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mods (
    path TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    guid TEXT NOT NULL DEFAULT '',
    guid_lower TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    mod_name TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    game TEXT NOT NULL DEFAULT '',
    kks_loadable INTEGER NOT NULL DEFAULT 1,
    unity_version TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'global',
    parse_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mods_guid_lower ON mods(guid_lower);
CREATE INDEX IF NOT EXISTS idx_mods_size ON mods(size);

CREATE TABLE IF NOT EXISTS mod_shaders (
    mod_path TEXT NOT NULL,
    shader_name TEXT NOT NULL,
    shader_lower TEXT NOT NULL,
    PRIMARY KEY (mod_path, shader_lower)
);
CREATE INDEX IF NOT EXISTS idx_mod_shaders_lower ON mod_shaders(shader_lower);

CREATE TABLE IF NOT EXISTS cards (
    path TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    card_type TEXT NOT NULL,
    game TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    author_source TEXT NOT NULL DEFAULT '',
    folder_name TEXT NOT NULL DEFAULT '',
    payload_sha256 TEXT NOT NULL DEFAULT '',
    mod_count INTEGER NOT NULL DEFAULT 0,
    parse_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cards_type ON cards(card_type);
CREATE INDEX IF NOT EXISTS idx_cards_sha ON cards(payload_sha256);
CREATE INDEX IF NOT EXISTS idx_cards_author ON cards(folder_name);

CREATE TABLE IF NOT EXISTS card_deps (
    card_path TEXT NOT NULL,
    mod_guid TEXT NOT NULL,
    mod_guid_lower TEXT NOT NULL,
    PRIMARY KEY (card_path, mod_guid_lower)
);
CREATE INDEX IF NOT EXISTS idx_deps_guid_lower ON card_deps(mod_guid_lower);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manual_authors (
    card_key TEXT PRIMARY KEY,
    author TEXT NOT NULL,
    folder_name TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _scan_files(roots: list[Path], exts: tuple[str, ...]) -> list[tuple[str, int, int]]:
    """使用 os.scandir 递归收集 (resolved_path, size, mtime_ns)，去重且高性能。"""
    results: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    stack: list[Path] = [Path(r) for r in roots if Path(r).is_dir()]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            low = entry.name.lower()
                            if any(low.endswith(e) for e in exts):
                                rp = str(Path(entry.path).resolve())
                                rk = os.path.normcase(rp)
                                if rk not in seen:
                                    seen.add(rk)
                                    st = entry.stat(follow_symlinks=False)
                                    results.append((rp, st.st_size, st.st_mtime_ns))
                    except OSError:
                        continue
        except OSError:
            continue
    return results


class IndexDB:
    """线程安全的 SQLite 增量索引封装。"""

    def __init__(self, db_path: Path | None = None):
        self.db_path = Path(db_path) if db_path else (RUNTIME_DIR / "index.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._write_seq = 0
        self._query_cache: dict[str, Any] = {"key": None, "card_miss": {}, "missing_mods": {}}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-16384")
        conn.execute("PRAGMA mmap_size=67108864")
        conn.execute("PRAGMA busy_timeout=5000")
        self._local.conn = conn
        with self._lock:
            self._conns.append(conn)
        return conn

    def close(self) -> None:
        """关闭本实例持有的全部 SQLite 连接。"""
        with self._lock:
            for c in self._conns:
                try:
                    c.close()
                except Exception:
                    pass
            self._conns.clear()
        self._local = threading.local()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA_SQL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(mods)")}
            if "kks_loadable" not in cols:
                conn.execute("ALTER TABLE mods ADD COLUMN kks_loadable INTEGER NOT NULL DEFAULT 1")
            if "unity_version" not in cols:
                conn.execute("ALTER TABLE mods ADD COLUMN unity_version TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mods_kks ON mods(kks_loadable)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mods_guid_active ON mods(guid_lower, kks_loadable, parse_error)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mods_active_guid ON mods(kks_loadable, parse_error, guid_lower)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mod_shaders (
                    mod_path TEXT NOT NULL,
                    shader_name TEXT NOT NULL,
                    shader_lower TEXT NOT NULL,
                    PRIMARY KEY (mod_path, shader_lower)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mod_shaders_lower ON mod_shaders(shader_lower)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cards_type_mtime ON cards(card_type, mtime_ns DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cards_type_folder_mtime ON cards(card_type, folder_name, mtime_ns DESC)")
            conn.commit()

    def _bump_write_seq(self) -> None:
        with self._lock:
            self._write_seq += 1
            self._query_cache = {"key": None, "card_miss": {}, "missing_mods": {}}

    def _cache_version(self, conn: sqlite3.Connection) -> tuple[int, int]:
        dv = int(conn.execute("PRAGMA data_version").fetchone()[0])
        return (self._write_seq, dv)

    def _get_card_missing_map(self, conn: sqlite3.Connection, card_type: str) -> dict[str, int]:
        ver = self._cache_version(conn)
        with self._lock:
            if self._query_cache["key"] != ver:
                self._query_cache = {"key": ver, "card_miss": {}, "missing_mods": {}}
            cached = self._query_cache["card_miss"].get(card_type)
            if cached is not None:
                return cached
        miss_map = {
            r[0]: int(r[1])
            for r in conn.execute(
                """
                SELECT d.card_path, COUNT(*) AS mc
                FROM card_deps d
                JOIN cards c ON c.path = d.card_path
                WHERE c.card_type = ?
                  AND d.mod_guid_lower != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM mods m
                      WHERE m.guid_lower = d.mod_guid_lower
                        AND m.kks_loadable = 1
                        AND m.parse_error = ''
                  )
                GROUP BY d.card_path
                """,
                (card_type,),
            )
        }
        with self._lock:
            if self._query_cache["key"] == ver:
                self._query_cache["card_miss"][card_type] = miss_map
        return miss_map

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def get_meta(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def _load_manual_authors(self, conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
        return {
            r["card_key"]: (r["author"], r["folder_name"])
            for r in conn.execute("SELECT card_key, author, folder_name FROM manual_authors")
        }

    # -------------------- 增量同步：zipmod --------------------

    def sync_mods(self, cfg: dict[str, Any], progress_cb: ProgressCB | None = None) -> dict[str, int]:
        paths_cfg = cfg["paths"]
        mods_root = _valid_dir(paths_cfg.get("mods_root"))
        lib_target = _valid_dir(paths_cfg.get("mods_import_target"))
        found = _scan_files([mods_root], (".zipmod", ".zipmod_", ".zip")) if mods_root else []
        found_map = {p: (sz, mt) for p, sz, mt in found}
        force_rescan = self.get_meta("mods_schema_version") != MODS_SCHEMA_VERSION

        with self._connect() as conn:
            existing = {
                r["path"]: (r["size"], r["mtime_ns"])
                for r in conn.execute("SELECT path, size, mtime_ns FROM mods")
            }

        removed = [p for p in existing if p not in found_map]
        if force_rescan:
            changed = list(found)
        else:
            changed = [(p, sz, mt) for p, (sz, mt) in found_map.items() if existing.get(p) != (sz, mt)]

        total = len(changed)
        if progress_cb:
            progress_cb(0, max(total, 1), f"发现 {len(found)} 个 zipmod，需更新 {total} 个")

        updated_total = 0
        chunk_size = 256
        if removed:
            with self._lock, self._connect() as conn:
                rm_params = [(p,) for p in removed]
                conn.executemany("DELETE FROM mods WHERE path=?", rm_params)
                conn.executemany("DELETE FROM mod_shaders WHERE mod_path=?", rm_params)
                conn.commit()

        if changed:
            def _parse_one(item: tuple[str, int, int]) -> tuple[tuple[Any, ...], list[tuple[str, str, str]]]:
                rp, sz, mt = item
                p = Path(rp)
                info = inspect_zipmod(p, cfg, verify_zip=False)
                scope = "library" if (lib_target and is_subpath(p, lib_target)) else "global"
                shader_rows: list[tuple[str, str, str]] = []
                for sname in info.get("shaders") or []:
                    s_clean = str(sname or "").strip()
                    if s_clean:
                        shader_rows.append((rp, s_clean, s_clean.lower()))
                mod_row = (
                    rp, p.name, sz, mt,
                    info["guid"], info["guid_lower"], info["version"], info["mod_name"],
                    info["author"], info["game"], 1 if info.get("kks_loadable", True) else 0,
                    info.get("unity_version") or "", "", scope, info["parse_error"] or "",
                )
                return mod_row, shader_rows

            upsert_sql = """
                INSERT INTO mods(path, name, size, mtime_ns, guid, guid_lower, version,
                                 mod_name, author, game, kks_loadable, unity_version,
                                 content_hash, scope, parse_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name, size=excluded.size, mtime_ns=excluded.mtime_ns,
                    guid=excluded.guid, guid_lower=excluded.guid_lower, version=excluded.version,
                    mod_name=excluded.mod_name, author=excluded.author, game=excluded.game,
                    kks_loadable=excluded.kks_loadable, unity_version=excluded.unity_version,
                    content_hash=excluded.content_hash, scope=excluded.scope,
                    parse_error=excluded.parse_error
            """
            done_cnt = 0
            with ThreadPoolExecutor(max_workers=3) as ex:
                for start in range(0, total, chunk_size):
                    batch = changed[start : start + chunk_size]
                    parsed_chunk: list[tuple[Any, ...]] = []
                    del_shader_paths: list[tuple[str]] = []
                    shader_chunk: list[tuple[str, str, str]] = []
                    for mod_row, shader_rows in ex.map(_parse_one, batch):
                        parsed_chunk.append(mod_row)
                        del_shader_paths.append((mod_row[0],))
                        if shader_rows:
                            shader_chunk.extend(shader_rows)
                        done_cnt += 1
                        if done_cnt % 20 == 0:
                            time.sleep(0)
                        if progress_cb and (done_cnt % 50 == 0 or done_cnt == total):
                            progress_cb(done_cnt, total, f"索引 zipmod {done_cnt}/{total}")
                    if parsed_chunk:
                        with self._lock, self._connect() as conn:
                            conn.executemany(upsert_sql, parsed_chunk)
                            conn.executemany("DELETE FROM mod_shaders WHERE mod_path=?", del_shader_paths)
                            if shader_chunk:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO mod_shaders(mod_path, shader_name, shader_lower) VALUES (?, ?, ?)",
                                    shader_chunk,
                                )
                            conn.commit()
                        updated_total += len(parsed_chunk)

        with self._lock, self._connect() as conn:
            self._set_meta(conn, "mods_schema_version", MODS_SCHEMA_VERSION)
            self._set_meta(conn, "last_mods_sync", dt.datetime.now().isoformat(timespec="seconds"))
            conn.commit()
        self._bump_write_seq()

        return {"total": len(found), "updated": updated_total, "removed": len(removed)}

    # -------------------- 增量同步：卡片 --------------------

    def sync_cards(
        self,
        cfg: dict[str, Any],
        include_scenes: bool = False,
        progress_cb: ProgressCB | None = None,
    ) -> dict[str, int]:
        paths_cfg = cfg["paths"]
        keys = ["chara_female_dir", "chara_male_dir", "coordinate_dir"]
        if include_scenes:
            keys.append("scene_dir")
        roots = [d for k in keys if (d := _valid_dir(paths_cfg.get(k))) is not None]

        found = _scan_files(roots, (".png",))
        found_map = {p: (sz, mt) for p, sz, mt in found}

        force_rescan_scenes = include_scenes and (self.get_meta("scene_parser_version") != SCENE_PARSER_VERSION)

        with self._connect() as conn:
            manual_map = self._load_manual_authors(conn)
            if include_scenes:
                existing_rows = list(conn.execute("SELECT path, size, mtime_ns, card_type FROM cards"))
                existing = {
                    r["path"]: (r["size"], r["mtime_ns"])
                    for r in existing_rows
                    if not (force_rescan_scenes and r["card_type"] == "scene")
                }
                removed = [r["path"] for r in existing_rows if r["path"] not in found_map]
            else:
                existing = {
                    r["path"]: (r["size"], r["mtime_ns"])
                    for r in conn.execute("SELECT path, size, mtime_ns, card_type FROM cards")
                    if r["card_type"] != "scene"
                }
                removed = [p for p in existing if p not in found_map]

        changed = [(p, sz, mt) for p, (sz, mt) in found_map.items() if existing.get(p) != (sz, mt)]
        total = len(changed)
        if progress_cb:
            progress_cb(0, max(total, 1), f"发现 {len(found)} 张卡片，需更新 {total} 张")

        updated_total = 0
        chunk_size = 256
        if removed:
            with self._lock, self._connect() as conn:
                conn.executemany("DELETE FROM cards WHERE path=?", [(p,) for p in removed])
                conn.executemany("DELETE FROM card_deps WHERE card_path=?", [(p,) for p in removed])
                conn.commit()

        if changed:
            def _parse_card(item: tuple[str, int, int]) -> tuple[str, tuple[Any, ...], list[tuple[str, str, str]]]:
                rp, sz, mt = item
                p = Path(rp)
                info = inspect_card(p, cfg, include_deps=True)
                # 若文件已在库内某个作者文件夹里，画廊作者优先尊重当前目录或卡内作者
                folder = p.parent.name if p.parent else info["folder_name"]
                sha = info.get("payload_sha256", "")
                author_val = info.get("author", "")
                author_src = info.get("author_source", "")
                folder_val = info.get("folder_name") or folder
                m_override = (sha and manual_map.get(sha)) or manual_map.get(os.path.normcase(rp))
                if m_override:
                    author_val, folder_val = m_override
                    author_src = "manual"
                crow = (
                    rp, p.name, sz, mt,
                    info["card_type"], info.get("game", ""), info.get("display_name", p.stem),
                    author_val, author_src,
                    folder_val,
                    sha,
                    len(info.get("mod_ids", [])),
                    info.get("parse_error") or "",
                )
                drows = [(rp, g, g.lower()) for g in info.get("mod_ids", []) if g.strip()]
                return rp, crow, drows

            upsert_card_sql = """
                INSERT INTO cards(path, name, size, mtime_ns, card_type, game, display_name,
                                  author, author_source, folder_name, payload_sha256, mod_count, parse_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name, size=excluded.size, mtime_ns=excluded.mtime_ns,
                    card_type=excluded.card_type, game=excluded.game,
                    display_name=excluded.display_name, author=excluded.author,
                    author_source=excluded.author_source, folder_name=excluded.folder_name,
                    payload_sha256=excluded.payload_sha256, mod_count=excluded.mod_count,
                    parse_error=excluded.parse_error
            """
            done_cnt = 0
            with ThreadPoolExecutor(max_workers=3) as ex:
                for start in range(0, total, chunk_size):
                    batch = changed[start : start + chunk_size]
                    updated_paths: list[tuple[str]] = []
                    card_rows: list[tuple[Any, ...]] = []
                    dep_rows: list[tuple[str, str, str]] = []
                    for rp, crow, drows in ex.map(_parse_card, batch):
                        updated_paths.append((rp,))
                        card_rows.append(crow)
                        dep_rows.extend(drows)
                        done_cnt += 1
                        if done_cnt % 10 == 0:
                            time.sleep(0)
                        if progress_cb and (done_cnt % 40 == 0 or done_cnt == total):
                            progress_cb(done_cnt, total, f"索引卡片 {done_cnt}/{total}")
                    if updated_paths:
                        with self._lock, self._connect() as conn:
                            conn.executemany("DELETE FROM card_deps WHERE card_path=?", updated_paths)
                            conn.executemany(upsert_card_sql, card_rows)
                            if dep_rows:
                                conn.executemany(
                                    "INSERT OR IGNORE INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
                                    dep_rows,
                                )
                            conn.commit()
                        updated_total += len(card_rows)

        with self._lock, self._connect() as conn:
            if include_scenes:
                self._set_meta(conn, "scene_parser_version", SCENE_PARSER_VERSION)
            self._set_meta(conn, "last_cards_sync", dt.datetime.now().isoformat(timespec="seconds"))
            conn.commit()
        self._bump_write_seq()

        return {"total": len(found), "updated": updated_total, "removed": len(removed)}

    # -------------------- 单条实时变更 --------------------

    def upsert_mod(self, path: Path, cfg: dict[str, Any]) -> None:
        rp = str(path.resolve())
        st = path.stat()
        info = inspect_zipmod(path, cfg, verify_zip=False)
        lib_target = _valid_dir(cfg["paths"].get("mods_import_target"))
        scope = "library" if (lib_target and is_subpath(path, lib_target)) else "global"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mods(path, name, size, mtime_ns, guid, guid_lower, version,
                                 mod_name, author, game, kks_loadable, unity_version,
                                 content_hash, scope, parse_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name, size=excluded.size, mtime_ns=excluded.mtime_ns,
                    guid=excluded.guid, guid_lower=excluded.guid_lower, version=excluded.version,
                    mod_name=excluded.mod_name, author=excluded.author, game=excluded.game,
                    kks_loadable=excluded.kks_loadable, unity_version=excluded.unity_version,
                    content_hash=excluded.content_hash, scope=excluded.scope,
                    parse_error=excluded.parse_error
                """,
                (
                    rp, path.name, st.st_size, st.st_mtime_ns,
                    info["guid"], info["guid_lower"], info["version"], info["mod_name"],
                    info["author"], info["game"], 1 if info.get("kks_loadable", True) else 0,
                    info.get("unity_version") or "", "", scope, info["parse_error"] or "",
                ),
            )
            conn.execute("DELETE FROM mod_shaders WHERE mod_path=?", (rp,))
            shader_rows = [
                (rp, str(sn).strip(), str(sn).strip().lower())
                for sn in (info.get("shaders") or [])
                if str(sn or "").strip()
            ]
            if shader_rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO mod_shaders(mod_path, shader_name, shader_lower) VALUES (?, ?, ?)",
                    shader_rows,
                )
            conn.commit()
        self._bump_write_seq()

    def delete_mod(self, path: Path | str) -> None:
        rp = str(Path(path).resolve()) if Path(path).exists() else str(path)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM mods WHERE path=? OR path=?", (str(path), rp))
            conn.execute("DELETE FROM mod_shaders WHERE mod_path=? OR mod_path=?", (str(path), rp))
            conn.commit()
        self._bump_write_seq()

    def lookup_mods_by_shaders(
        self,
        shader_names: list[str],
        exclude_guid_lower: str = "",
    ) -> dict[str, list[dict[str, Any]]]:
        """按 shader 名（忽略大小写）查询活跃库内已注册同名着色器的 zipmod，可排除同 GUID。"""
        lowers = sorted({str(s or "").strip().lower() for s in shader_names if str(s or "").strip()})
        if not lowers:
            return {}
        ex_gl = (exclude_guid_lower or "").strip().lower()
        out: dict[str, list[dict[str, Any]]] = {}
        with self._connect() as conn:
            for i in range(0, len(lowers), 400):
                chunk = lowers[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                sql = f"""
                    SELECT ms.shader_lower, ms.shader_name,
                           m.path, m.name, m.guid, m.guid_lower, m.version, m.unity_version, m.game
                    FROM mod_shaders ms
                    JOIN mods m ON m.path = ms.mod_path
                    WHERE ms.shader_lower IN ({ph})
                      AND m.kks_loadable = 1
                      AND m.parse_error = ''
                """
                params: list[Any] = list(chunk)
                if ex_gl:
                    sql += " AND m.guid_lower != ?"
                    params.append(ex_gl)
                for r in conn.execute(sql, params):
                    out.setdefault(r["shader_lower"], []).append(
                        {
                            "path": r["path"],
                            "name": r["name"],
                            "guid": r["guid"],
                            "guid_lower": r["guid_lower"],
                            "version": r["version"],
                            "unity_version": r["unity_version"],
                            "game": r["game"],
                            "shader_name": r["shader_name"],
                        }
                    )
        return out

    def list_active_mod_shaders(self) -> list[dict[str, Any]]:
        """返回所有活跃 zipmod 的着色器声明映射，供着色器冲突扫描使用。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ms.mod_path, ms.shader_name, ms.shader_lower,
                       m.name, m.size, m.mtime_ns, m.guid, m.guid_lower,
                       m.version, m.mod_name, m.author, m.game, m.kks_loadable,
                       m.unity_version, m.parse_error
                FROM mod_shaders ms
                JOIN mods m ON m.path = ms.mod_path
                WHERE m.kks_loadable = 1 AND m.parse_error = ''
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def list_mod_filename_guids(self) -> list[tuple[str, str]]:
        """返回已索引 zipmod 的 (文件名, GUID) 列表，供下载前去误匹配使用。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT name, guid FROM mods WHERE guid IS NOT NULL AND guid <> ''").fetchall()
        return [(str(r[0]), str(r[1])) for r in rows]

    def upsert_card(self, path: Path, cfg: dict[str, Any]) -> None:
        rp = str(path.resolve())
        st = path.stat()
        info = inspect_card(path, cfg, include_deps=True)
        with self._lock, self._connect() as conn:
            manual_map = self._load_manual_authors(conn)
            sha = info.get("payload_sha256", "")
            author_val = info.get("author", "")
            author_src = info.get("author_source", "")
            folder_val = info.get("folder_name", "_未分类")
            m_override = (sha and manual_map.get(sha)) or manual_map.get(os.path.normcase(rp))
            if m_override:
                author_val, folder_val = m_override
                author_src = "manual"
            conn.execute("DELETE FROM card_deps WHERE card_path=?", (rp,))
            conn.execute(
                """
                INSERT INTO cards(path, name, size, mtime_ns, card_type, game, display_name,
                                  author, author_source, folder_name, payload_sha256, mod_count, parse_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name, size=excluded.size, mtime_ns=excluded.mtime_ns,
                    card_type=excluded.card_type, game=excluded.game,
                    display_name=excluded.display_name, author=excluded.author,
                    author_source=excluded.author_source, folder_name=excluded.folder_name,
                    payload_sha256=excluded.payload_sha256, mod_count=excluded.mod_count,
                    parse_error=excluded.parse_error
                """,
                (
                    rp, path.name, st.st_size, st.st_mtime_ns,
                    info["card_type"], info.get("game", ""), info.get("display_name", path.stem),
                    author_val, author_src,
                    folder_val, sha,
                    len(info.get("mod_ids", [])), info.get("parse_error") or "",
                ),
            )
            drows = [(rp, g, g.lower()) for g in info.get("mod_ids", []) if g.strip()]
            if drows:
                conn.executemany(
                    "INSERT OR IGNORE INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
                    drows,
                )
            conn.commit()
        self._bump_write_seq()

    def delete_card(self, path: Path | str) -> None:
        rp = str(Path(path).resolve()) if Path(path).exists() else str(path)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM cards WHERE path=? OR path=?", (str(path), rp))
            conn.execute("DELETE FROM card_deps WHERE card_path=? OR card_path=?", (str(path), rp))
            conn.commit()
        self._bump_write_seq()

    def rename_card_path(self, old_path: Path | str, new_path: Path | str) -> None:
        old_s = str(old_path)
        old_rp = str(Path(old_path).resolve())
        new_p = Path(new_path)
        new_rp = str(new_p.resolve())
        new_name = new_p.name
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE cards SET path=?, name=? WHERE path=? OR path=?",
                (new_rp, new_name, old_s, old_rp),
            )
            conn.execute(
                "UPDATE card_deps SET card_path=? WHERE card_path=? OR card_path=?",
                (new_rp, old_s, old_rp),
            )
            conn.execute(
                "UPDATE manual_authors SET card_key=? WHERE card_key=? OR card_key=?",
                (new_rp, old_s, old_rp),
            )
            conn.commit()
        self._bump_write_seq()

    def set_cards_author(
        self,
        paths: list[str],
        author: str,
        cfg: dict[str, Any],
        move_to_folder: bool = True,
        target_dir: str = "",
        write_to_card: bool = False,
    ) -> dict[str, Any]:
        """为卡片补充/修改作者名并持久化到 manual_authors；可选先备份移入作者目录及写入卡内 KKEx。"""
        raw_author = (author or "").strip()
        if not raw_author:
            raise ToolError("invalid_author", "请输入有效的作者名")
        if not paths:
            raise ToolError("nothing_selected", "未选择任何卡片")

        pc = cfg["paths"]
        lib_roots = [
            d
            for k in ("chara_female_dir", "chara_male_dir", "coordinate_dir", "scene_dir")
            if (d := _valid_dir(pc.get(k))) is not None
        ]
        game_root = _valid_dir(pc.get("game_root"))
        explicit_dst = Path(target_dir) if target_dir and Path(target_dir).is_dir() else None

        existing_map: dict[str, str] = {}
        if explicit_dst:
            em, _ = self.list_existing_authors(explicit_dst)
            existing_map.update(em)
        for lr in lib_roots:
            if lr.is_dir():
                em, _ = self.list_existing_authors(lr)
                for k, v in em.items():
                    existing_map.setdefault(k, v)

        folder_name, author_raw, author_src = resolve_author_folder(
            [(raw_author, "manual")], cfg, existing_map=existing_map
        )
        if author_src == "unclassified" or not author_raw:
            raise ToolError("invalid_author", f"作者名无效或属于系统保留词：{raw_author}")

        session: Path | None = None
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        updated: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        written_count = 0
        skipped_write_count = 0

        db_pending: list[dict[str, Any]] = []
        for raw_p in paths:
            src = Path(raw_p)
            try:
                if not src.is_file():
                    raise ToolError("file_missing", f"文件不存在：{src}")
                if not (any(is_subpath(src, lr) for lr in lib_roots) or (game_root and is_subpath(src, game_root))):
                    raise ToolError("path_outside_scope", f"拒绝修改游戏库之外的文件：{src}")

                old_rp = str(src.resolve())
                new_path = src
                backed_up = False
                if move_to_folder:
                    lib_root = explicit_dst or next((lr for lr in lib_roots if is_subpath(src, lr)), src.parent)
                    intended = lib_root / folder_name / src.name
                    if os.path.normcase(str(intended.resolve())) != os.path.normcase(old_rp):
                        if session is None:
                            session = make_backup_session("set_author", Path(pc["backup_root"]))
                        dst = safe_target(lib_root / folder_name, src.name)
                        safe_move(src, dst, session)
                        new_path = dst
                        backed_up = True

                written_to_card = False
                write_note = ""
                new_sha = ""
                new_author_src = "manual"
                if write_to_card:
                    if not backed_up:
                        if session is None:
                            session = make_backup_session("set_author", Path(pc["backup_root"]))
                        backup_file(new_path, session)
                    wres = write_card_author_data(new_path, author_raw, cfg)
                    if wres.get("written"):
                        written_to_card = True
                        written_count += 1
                        new_sha = wres.get("payload_sha256", "")
                        new_author_src = wres.get("author_source", "authordata")
                    else:
                        skipped_write_count += 1
                        write_note = wres.get("reason", "skipped")

                new_rp = str(new_path.resolve())
                st = new_path.stat()
                db_pending.append({
                    "src_str": str(src),
                    "old_rp": old_rp,
                    "new_path": new_path,
                    "new_rp": new_rp,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "new_sha": new_sha,
                    "new_author_src": new_author_src,
                    "written_to_card": written_to_card,
                    "write_note": write_note,
                })
            except Exception as e:
                failed.append({"path": str(src), "error": str(e)})

        if db_pending:
            with self._lock, self._connect() as conn:
                for item in db_pending:
                    try:
                        old_rp = item["old_rp"]
                        src_str = item["src_str"]
                        new_path = item["new_path"]
                        new_rp = item["new_rp"]
                        new_sha = item["new_sha"]
                        new_author_src = item["new_author_src"]
                        row = conn.execute(
                            "SELECT payload_sha256 FROM cards WHERE path=? OR path=?",
                            (old_rp, src_str),
                        ).fetchone()
                        sha = new_sha or (row["payload_sha256"] if row else "")
                        if not row:
                            info = inspect_card(new_path, cfg, include_deps=True)
                            sha = new_sha or info.get("payload_sha256", "")
                            conn.execute(
                                """
                                INSERT INTO cards(path, name, size, mtime_ns, card_type, game, display_name,
                                                  author, author_source, folder_name, payload_sha256, mod_count, parse_error)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    new_rp, new_path.name, item["size"], item["mtime_ns"],
                                    info["card_type"], info.get("game", ""), info.get("display_name", new_path.stem),
                                    author_raw, new_author_src, folder_name, sha,
                                    len(info.get("mod_ids", [])), info.get("parse_error") or "",
                                ),
                            )
                            drows = [(new_rp, g, g.lower()) for g in info.get("mod_ids", []) if g.strip()]
                            if drows:
                                conn.executemany(
                                    "INSERT OR IGNORE INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
                                    drows,
                                )
                        else:
                            conn.execute(
                                """
                                UPDATE cards
                                SET path=?, name=?, size=?, mtime_ns=?, author=?, author_source=?, folder_name=?, payload_sha256=?
                                WHERE path=? OR path=?
                                """,
                                (
                                    new_rp, new_path.name, item["size"], item["mtime_ns"],
                                    author_raw, new_author_src, folder_name, sha, old_rp, src_str,
                                ),
                            )
                            if new_rp != old_rp:
                                conn.execute("UPDATE card_deps SET card_path=? WHERE card_path=?", (new_rp, old_rp))

                        keys = [os.path.normcase(new_rp)]
                        if sha:
                            keys.append(sha)
                        for ck in keys:
                            conn.execute(
                                """
                                INSERT INTO manual_authors(card_key, author, folder_name, updated_at)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(card_key) DO UPDATE SET
                                    author=excluded.author, folder_name=excluded.folder_name, updated_at=excluded.updated_at
                                """,
                                (ck, author_raw, folder_name, now_iso),
                            )
                        updated.append({
                            "old_path": old_rp,
                            "path": new_rp,
                            "author": author_raw,
                            "folder": folder_name,
                            "written_to_card": item["written_to_card"],
                            "write_note": item["write_note"],
                        })
                    except Exception as e:
                        failed.append({"path": item["src_str"], "error": str(e)})
                conn.commit()
            self._bump_write_seq()

        return {
            "updated": updated,
            "failed": failed,
            "author": author_raw,
            "folder": folder_name,
            "written_count": written_count,
            "skipped_write_count": skipped_write_count,
            "backup_session": str(session) if session else "",
            "stats": self.get_stats(),
        }

    # -------------------- 查询接口 --------------------

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            mod_cnt = conn.execute("SELECT COUNT(*) FROM mods").fetchone()[0]
            guid_cnt = conn.execute("SELECT COUNT(DISTINCT guid_lower) FROM mods WHERE guid_lower != ''").fetchone()[0]
            by_type = {
                r["card_type"]: r["c"]
                for r in conn.execute("SELECT card_type, COUNT(*) AS c FROM cards GROUP BY card_type")
            }
            meta_map = {
                r["key"]: r["value"]
                for r in conn.execute(
                    "SELECT key, value FROM meta WHERE key IN ('last_mods_sync', 'last_cards_sync')"
                )
            }
        return {
            "mods_total": mod_cnt,
            "mods_unique_guids": guid_cnt,
            "chara_f": by_type.get("chara_f", 0),
            "chara_m": by_type.get("chara_m", 0),
            "coordinate": by_type.get("coordinate", 0),
            "scene": by_type.get("scene", 0),
            "last_mods_sync": meta_map.get("last_mods_sync", ""),
            "last_cards_sync": meta_map.get("last_cards_sync", ""),
        }

    def all_installed_guids_lower(self) -> set[str]:
        with self._connect() as conn:
            return {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT guid_lower FROM mods WHERE guid_lower != '' AND kks_loadable = 1 AND parse_error = ''"
                )
            }

    def lookup_mod_by_guid(self, guid: str) -> list[dict[str, Any]]:
        gl = (guid or "").strip().lower()
        if not gl:
            return []
        with self._connect() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM mods WHERE guid_lower=?", (gl,))
            ]

    def lookup_mods_by_size(self, size: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM mods WHERE size=?", (size,))]

    def lookup_card_by_sha(self, sha: str) -> list[dict[str, Any]]:
        if not sha:
            return []
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM cards WHERE payload_sha256=?", (sha,))]

    def get_or_compute_mod_hash(self, path: str, method: str = "sample3") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT content_hash FROM mods WHERE path=?", (path,)).fetchone()
            if row and row["content_hash"]:
                return row["content_hash"]
        h = content_hash(Path(path), method=method)
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE mods SET content_hash=? WHERE path=?", (h, path))
            conn.commit()
        return h

    def list_existing_authors(self, target_dir: Path) -> tuple[dict[str, str], list[str]]:
        """扫描目标库一级作者子目录，返回 (casefold->实际目录名, 排序列表)。"""
        mapping: dict[str, str] = {}
        if target_dir.is_dir():
            try:
                for d in target_dir.iterdir():
                    if d.is_dir():
                        mapping.setdefault(d.name.casefold(), d.name)
            except OSError:
                pass
        return mapping, sorted(mapping.values(), key=str.casefold)

    def query_gallery(
        self,
        card_type: str = "chara_f",
        author: str = "",
        q: str = "",
        missing_only: bool = False,
        sort: str = "mtime_desc",
        page: int = 1,
        page_size: int = 60,
    ) -> dict[str, Any]:
        where = ["c.card_type = ?"]
        params: list[Any] = [card_type]
        if author:
            where.append("c.folder_name = ?")
            params.append(author)
        if q:
            like = f"%{q.strip()}%"
            if card_type == "coordinate":
                where.append(
                    "(c.name LIKE ? OR c.display_name LIKE ? OR c.author LIKE ? OR c.folder_name LIKE ? "
                    "OR EXISTS ("
                    "    SELECT 1 FROM card_deps cd "
                    "    JOIN mods m ON m.guid_lower = cd.mod_guid_lower "
                    "    WHERE cd.card_path = c.path AND (m.mod_name LIKE ? OR m.name LIKE ?)"
                    "))"
                )
                params.extend([like, like, like, like, like, like])
            else:
                where.append("(c.name LIKE ? OR c.display_name LIKE ? OR c.author LIKE ? OR c.folder_name LIKE ?)")
                params.extend([like, like, like, like])

        order_map = {
            "mtime_desc": "c.mtime_ns DESC",
            "name_asc": "c.display_name COLLATE NOCASE ASC",
            "missing_desc": "c.mtime_ns DESC",
        }
        order_sql = order_map.get(sort, "c.mtime_ns DESC")
        where_sql = " AND ".join(where)
        offset = max(0, (page - 1) * page_size)

        with self._connect() as conn:
            authors = [
                {"name": r["folder_name"], "count": r["cnt"]}
                for r in conn.execute(
                    "SELECT folder_name, COUNT(*) AS cnt FROM cards WHERE card_type=? "
                    "GROUP BY folder_name ORDER BY cnt DESC, folder_name COLLATE NOCASE ASC",
                    (card_type,),
                )
            ]

            if not missing_only and sort != "missing_desc":
                total = conn.execute(f"SELECT COUNT(*) FROM cards c WHERE {where_sql}", params).fetchone()[0]
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT c.* FROM cards c WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                        params + [page_size, offset],
                    )
                ]
                if rows:
                    cpaths = [r["path"] for r in rows]
                    ph = ",".join("?" for _ in cpaths)
                    miss_map = {
                        r[0]: r[1]
                        for r in conn.execute(
                            f"""
                            SELECT d.card_path, COUNT(*) AS mc
                            FROM card_deps d
                            WHERE d.card_path IN ({ph})
                              AND d.mod_guid_lower != ''
                              AND NOT EXISTS (
                                  SELECT 1 FROM mods m
                                  WHERE m.guid_lower = d.mod_guid_lower
                                    AND m.kks_loadable = 1
                                    AND m.parse_error = ''
                              )
                            GROUP BY d.card_path
                            """,
                            cpaths,
                        )
                    }
                    for r in rows:
                        r["missing_count"] = miss_map.get(r["path"], 0)
            elif missing_only:
                miss_map = self._get_card_missing_map(conn, card_type)
                if not miss_map:
                    total = 0
                    rows = []
                else:
                    mpaths = list(miss_map.keys())
                    fetched: list[dict[str, Any]] = []
                    for i in range(0, len(mpaths), 800):
                        chunk = mpaths[i : i + 800]
                        ph = ",".join("?" for _ in chunk)
                        for r in conn.execute(
                            f"SELECT c.* FROM cards c WHERE {where_sql} AND c.path IN ({ph})",
                            params + chunk,
                        ):
                            d = dict(r)
                            d["missing_count"] = miss_map.get(d["path"], 0)
                            fetched.append(d)
                    if sort == "missing_desc":
                        fetched.sort(key=lambda r: (-r["missing_count"], -r["mtime_ns"]))
                    elif sort == "name_asc":
                        fetched.sort(key=lambda r: (r["display_name"] or "").casefold())
                    else:
                        fetched.sort(key=lambda r: -r["mtime_ns"])
                    total = len(fetched)
                    rows = fetched[offset : offset + page_size]
            else:
                miss_map = self._get_card_missing_map(conn, card_type)
                all_rows = [
                    dict(r)
                    for r in conn.execute(f"SELECT c.* FROM cards c WHERE {where_sql}", params)
                ]
                for r in all_rows:
                    r["missing_count"] = miss_map.get(r["path"], 0)
                all_rows.sort(key=lambda r: (-r["missing_count"], -r["mtime_ns"]))
                total = len(all_rows)
                rows = all_rows[offset : offset + page_size]

            if card_type == "coordinate" and rows:
                need_infer = [r for r in rows if not is_meaningful_coord_name(r.get("display_name"))]
                if need_infer:
                    mod_freq = build_coord_mod_freq(conn)
                    npaths = [r["path"] for r in need_infer]
                    ph = ",".join("?" for _ in npaths)
                    deps_by_c: dict[str, list[str]] = {}
                    need_gls: set[str] = set()
                    for dr in conn.execute(
                        f"SELECT card_path, mod_guid_lower FROM card_deps WHERE card_path IN ({ph}) AND mod_guid_lower != ''",
                        npaths,
                    ).fetchall():
                        deps_by_c.setdefault(dr[0], []).append(dr[1])
                        need_gls.add(dr[1])
                    mods_map: dict[str, dict[str, Any]] = {}
                    gl_list = list(need_gls)
                    for i in range(0, len(gl_list), 800):
                        chunk = gl_list[i : i + 800]
                        mph = ",".join("?" for _ in chunk)
                        for mr in conn.execute(
                            f"SELECT guid, guid_lower, mod_name, name, author, kks_loadable FROM mods WHERE guid_lower IN ({mph})",
                            chunk,
                        ).fetchall():
                            md = dict(mr)
                            prev = mods_map.get(md["guid_lower"])
                            if prev is None or (prev.get("kks_loadable") != 1 and md.get("kks_loadable") == 1):
                                mods_map[md["guid_lower"]] = md
                    for r in need_infer:
                        dgls = deps_by_c.get(r["path"], [])
                        rmods = [mods_map[gl] for gl in dgls if gl in mods_map]
                        inf = infer_coord_name(r, rmods, len(dgls), mod_freq)
                        r["inferred_name"] = inf["suggested_name"]
                        r["inferred_tier"] = inf["tier"]
                        r["effective_name"] = inf["suggested_name"] or r.get("display_name") or r.get("name")
                for r in rows:
                    if "effective_name" not in r:
                        r["inferred_name"] = ""
                        r["inferred_tier"] = "internal"
                        r["effective_name"] = r.get("display_name") or r.get("name")

        return {"total": total, "page": page, "page_size": page_size, "items": rows, "authors": authors}

    def get_card_detail(self, card_path: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            card = conn.execute("SELECT * FROM cards WHERE path=?", (card_path,)).fetchone()
            if not card:
                return None
            dep_rows = conn.execute(
                "SELECT mod_guid, mod_guid_lower FROM card_deps WHERE card_path = ? ORDER BY mod_guid ASC",
                (card_path,),
            ).fetchall()
            gl_list = [r["mod_guid_lower"] for r in dep_rows if r["mod_guid_lower"]]
            mods_by_gl: dict[str, list[dict[str, Any]]] = {}
            if gl_list:
                ph = ",".join("?" for _ in gl_list)
                for mr in conn.execute(
                    f"SELECT path, name, mod_name, author, guid, game, kks_loadable, parse_error, guid_lower FROM mods WHERE guid_lower IN ({ph})",
                    gl_list,
                ):
                    mods_by_gl.setdefault(mr["guid_lower"], []).append(dict(mr))
            coord_inf: dict[str, Any] | None = None
            if card["card_type"] == "coordinate":
                mod_freq = build_coord_mod_freq(conn)
                resolved_list: list[dict[str, Any]] = []
                for gl in gl_list:
                    cands = mods_by_gl.get(gl) or []
                    if not cands:
                        continue
                    best = next((m for m in cands if m["kks_loadable"] == 1 and not m["parse_error"]), cands[0])
                    resolved_list.append(best)
                coord_inf = infer_coord_name(dict(card), resolved_list, len(gl_list), mod_freq)

        deps_out: list[dict[str, Any]] = []
        for dr in dep_rows:
            gl = dr["mod_guid_lower"]
            matches = mods_by_gl.get(gl, [])
            active = [m for m in matches if m["kks_loadable"] == 1 and not m["parse_error"]]
            kk_only = [
                m for m in matches
                if not m["name"].lower().endswith(".zipmod_") and m["kks_loadable"] == 0 and not m["parse_error"]
            ]
            disabled = [m for m in matches if m["name"].lower().endswith(".zipmod_")]
            if active:
                status = "installed"
            elif kk_only:
                status = "kk_skipped"
            elif disabled:
                status = "disabled"
            else:
                status = "missing"
            games = ", ".join(dict.fromkeys(m["game"] for m in matches if m.get("game")))
            deps_out.append({
                "guid": dr["mod_guid"],
                "installed": status == "installed",
                "status": status,
                "games": games,
                "mod_paths": [m["path"] for m in matches],
            })
        status_rank = {"missing": 0, "kk_skipped": 1, "disabled": 2, "installed": 3}
        deps_out.sort(key=lambda d: (status_rank.get(d["status"], 9), d["guid"].lower()))
        out = dict(card)
        out["deps"] = deps_out
        if coord_inf is not None:
            out["inferred_name"] = coord_inf["suggested_name"]
            out["inferred_tier"] = coord_inf["tier"]
            out["inferred_candidates"] = coord_inf["candidates"]
        return out

    def query_missing_mods(
        self,
        card_types: list[str] | None = None,
        path_prefix: str = "",
    ) -> dict[str, Any]:
        types = card_types or ["chara_f", "chara_m", "coordinate"]
        placeholders = ",".join("?" for _ in types)
        where = [f"c.card_type IN ({placeholders})"]
        params: list[Any] = list(types)
        if path_prefix:
            where.append("c.path LIKE ?")
            params.append(f"{path_prefix}%")
        where_sql = " AND ".join(where)

        cache_k = (tuple(types), path_prefix)
        with self._connect() as conn:
            ver = self._cache_version(conn)
            with self._lock:
                if self._query_cache["key"] != ver:
                    self._query_cache = {"key": ver, "card_miss": {}, "missing_mods": {}}
                cached_mm = self._query_cache["missing_mods"].get(cache_k)
                if cached_mm is not None:
                    return copy.deepcopy(cached_mm)
            cards_total = conn.execute(
                f"SELECT COUNT(*) FROM cards c WHERE {where_sql}", params
            ).fetchone()[0]
            referenced = conn.execute(
                f"""
                SELECT COUNT(DISTINCT d.mod_guid_lower)
                FROM card_deps d
                JOIN cards c ON c.path = d.card_path
                WHERE {where_sql} AND d.mod_guid_lower != ''
                """,
                params,
            ).fetchone()[0]
            miss_agg: dict[str, dict[str, Any]] = {}
            for guid, gl, cpath, cname in conn.execute(
                f"""
                SELECT d.mod_guid, d.mod_guid_lower, d.card_path, c.name
                FROM card_deps d
                JOIN cards c ON c.path = d.card_path
                WHERE {where_sql}
                  AND d.mod_guid_lower != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM mods m
                      WHERE m.guid_lower = d.mod_guid_lower
                        AND m.kks_loadable = 1
                        AND m.parse_error = ''
                  )
                """,
                params,
            ):
                entry = miss_agg.get(gl)
                if entry is None:
                    miss_agg[gl] = {
                        "guid": guid,
                        "guid_lower": gl,
                        "cards": {cpath},
                        "samples": [cname] if cname else [],
                        "sample_set": {cname} if cname else set(),
                    }
                else:
                    if guid < entry["guid"]:
                        entry["guid"] = guid
                    entry["cards"].add(cpath)
                    if cname and cname not in entry["sample_set"] and len(entry["samples"]) < 4:
                        entry["sample_set"].add(cname)
                        entry["samples"].append(cname)

            missing_rows = sorted(
                (
                    {
                        "guid": e["guid"],
                        "guid_lower": e["guid_lower"],
                        "cards_count": len(e["cards"]),
                        "samples": e["samples"],
                    }
                    for e in miss_agg.values()
                ),
                key=lambda r: (-r["cards_count"], r["guid"]),
            )
            present = max(0, referenced - len(missing_rows))

            miss_gls = [r["guid_lower"] for r in missing_rows if r["guid_lower"]]
            local_by_gl: dict[str, list[dict[str, Any]]] = {}
            if miss_gls:
                # SQLite 默认变量上限 999，分块查询
                for i in range(0, len(miss_gls), 800):
                    chunk = miss_gls[i : i + 800]
                    cph = ",".join("?" for _ in chunk)
                    for mr in conn.execute(
                        f"SELECT path, name, game, kks_loadable, parse_error, guid_lower FROM mods WHERE guid_lower IN ({cph})",
                        chunk,
                    ):
                        local_by_gl.setdefault(mr["guid_lower"], []).append(dict(mr))

        missing: list[dict[str, Any]] = []
        kk_skipped_total = 0
        disabled_total = 0
        for r in missing_rows:
            gl = r["guid_lower"]
            locs = local_by_gl.get(gl, [])
            kk_only = [
                m for m in locs
                if not m["name"].lower().endswith(".zipmod_") and m["kks_loadable"] == 0 and not m["parse_error"]
            ]
            disabled = [m for m in locs if m["name"].lower().endswith(".zipmod_")]
            if kk_only:
                status = "kk_skipped"
                local_paths = [m["path"] for m in kk_only]
                local_games = ", ".join(dict.fromkeys(m["game"] for m in kk_only if m.get("game")))
                kk_skipped_total += 1
            elif disabled:
                status = "disabled"
                local_paths = [m["path"] for m in disabled]
                local_games = ", ".join(dict.fromkeys(m["game"] for m in disabled if m.get("game")))
                disabled_total += 1
            else:
                status = "missing"
                local_paths = []
                local_games = ""
            missing.append({
                "guid": r["guid"],
                "cards": r["cards_count"],
                "samples": r["samples"],
                "status": status,
                "local_paths": local_paths,
                "local_games": local_games,
            })

        result = {
            "summary": {
                "cards_total": cards_total,
                "referenced": referenced,
                "present": present,
                "missing_total": len(missing),
                "kk_skipped_total": kk_skipped_total,
                "disabled_total": disabled_total,
            },
            "missing": missing,
        }
        with self._lock:
            if self._query_cache["key"] == ver:
                self._query_cache["missing_mods"][cache_k] = copy.deepcopy(result)
        return result
