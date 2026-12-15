"""模块测试：整理安全红线、去重隔离、SQLite 增量索引、服装卡缺失检测、manual_links 持久化与 KK<->KKS 转换。"""
from __future__ import annotations

import copy
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from card_mod_manager import converter, missing_mods, organizer
from card_mod_manager.config import DEFAULT_CONFIG
from card_mod_manager.index_db import IndexDB
from card_mod_manager.safety import ToolError
from tests.conftest import make_synthetic_chara_card, make_synthetic_coordinate_card


def _cfg(tmp_path: Path) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"] = {
        "game_root": str(tmp_path / "game"),
        "chara_female_dir": str(tmp_path / "game" / "UserData" / "chara" / "female"),
        "chara_male_dir": str(tmp_path / "game" / "UserData" / "chara" / "male"),
        "coordinate_dir": str(tmp_path / "game" / "UserData" / "coordinate"),
        "scene_dir": str(tmp_path / "game" / "UserData" / "studio" / "scene"),
        "mods_root": str(tmp_path / "game" / "mods"),
        "mods_import_target": str(tmp_path / "game" / "mods" / "MyMods" / "chara"),
        "backup_root": str(tmp_path / "backup"),
    }
    for k in ("chara_female_dir", "chara_male_dir", "coordinate_dir", "scene_dir", "mods_import_target", "backup_root"):
        Path(cfg["paths"][k]).mkdir(parents=True, exist_ok=True)
    return cfg


def _make_zipmod(dst: Path, guid: str, author: str, payload: str = "x") -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w") as z:
        z.writestr("manifest.xml", f'<manifest><guid>{guid}</guid><name>{guid}</name><version>1.0</version><author>{author}</author></manifest>')
        z.writestr("abdata/x.txt", payload)


def test_organize_zipmod_forbids_copy_and_allows_move(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])
    _make_zipmod(lib / "a.zipmod", "g.a", "Alice")

    with pytest.raises(ToolError) as exc:
        organizer.preview_organize("zipmods", str(lib), str(lib), "copy", True, cfg, db)
    assert exc.value.code == "zipmod_copy_forbidden"

    res = organizer.apply_organize("zipmods", str(lib), str(lib), "move", True, cfg, db)
    assert res["placed"] == 1
    assert (lib / "Alice" / "a.zipmod").is_file()
    assert not (lib / "a.zipmod").exists()
    assert list(Path(cfg["paths"]["backup_root"]).rglob("*.zipmod"))

    # 验证 SQLite 缓存命中后 preview_organize 仍保持一致结果
    db.sync_mods(cfg)
    prev_cached = organizer.preview_organize("zipmods", str(lib), str(lib), "move", True, cfg, db)
    assert prev_cached["total"] == 1 and prev_cached["in_place"] == 1


def test_dedup_quarantines_duplicate_and_keeps_one(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])
    _make_zipmod(lib / "Alice" / "x.zipmod", "g.x", "Alice", payload="same")
    _make_zipmod(lib / "_未分类" / "x_copy.zipmod", "g.x", "Alice", payload="same")

    plan = organizer.preview_dedup("mods", "content_hash", cfg, db)
    assert plan["group_count"] == 1
    assert Path(plan["groups"][0]["keep"]).parts[-2:] == ("Alice", "x.zipmod")

    to_q = [it["path"] for it in plan["groups"][0]["items"] if it["path"] != plan["groups"][0]["keep"]]
    res = organizer.apply_dedup(to_q, "mods", cfg, db)
    assert res["quarantined_count"] == 1
    assert (lib / "Alice" / "x.zipmod").is_file()
    assert not (lib / "_未分类" / "x_copy.zipmod").exists()


def test_incremental_index_and_coordinate_missing_mods(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")

    # 构造一张含 KKEx 依赖的合成服装卡
    coord_dir = Path(cfg["paths"]["coordinate_dir"])
    make_synthetic_coordinate_card(
        coord_dir / "sample_coord.png",
        author="CoordAuthor",
        mod_guids=("demo.coord.skirt", "demo.coord.shoes"),
    )

    s1 = db.sync_cards(cfg, include_scenes=False)
    assert s1["total"] == 1 and s1["updated"] == 1
    s2 = db.sync_cards(cfg, include_scenes=False)
    assert s2["total"] == 1 and s2["updated"] == 0  # 二次增量同步跳过未改动卡

    # 缺失扫描应能检出服装卡依赖的缺失 Mod
    ml_path = tmp_path / "manual_links.json"
    miss = missing_mods.scan_missing(cfg, db, card_types=["coordinate"], manual_links_path=ml_path)
    assert miss["summary"]["cards_total"] == 1
    assert miss["summary"]["missing_total"] > 0

    first_guid = miss["rows"][0]["guid"]
    missing_mods.add_manual_link(first_guid, "作者主页", "https://www.patreon.com/demo", path=ml_path)
    miss2 = missing_mods.scan_missing(cfg, db, card_types=["coordinate"], only_verified=True, manual_links_path=ml_path)
    assert any(r["guid"] == first_guid and r["has_verified"] for r in miss2["rows"])

    missing_mods.remove_manual_link(first_guid, "https://www.patreon.com/demo", path=ml_path)
    assert first_guid not in missing_mods.load_manual_links(ml_path)


def test_converter_kk_kks_roundtrip(tmp_path: Path):
    cfg = _cfg(tmp_path)
    src = make_synthetic_chara_card(tmp_path / "src_girl.png", sex=1, author="ConvertAuthor", game="KKS")

    prev = converter.preview_convert([str(src)], "KK", cfg)
    assert len(prev) == 1
    assert prev[0]["status"] == "ready"
    res = converter.apply_convert([str(src)], "KK", str(tmp_path / "out"), cfg)
    assert res["converted"] == 1
    assert res["results"][0]["verdict"] in ("pass", "warn")
    assert Path(res["results"][0]["output"]).is_file()


def _make_zipmod_ex(
    dst: Path,
    guid: str,
    author: str,
    version: str = "1.0",
    game: str = "",
    compress_type: int = zipfile.ZIP_STORED,
    date_time: tuple[int, int, int, int, int, int] = (2023, 5, 1, 12, 0, 0),
    assets: dict[str, bytes] | None = None,
) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w", compression=compress_type) as z:
        zi_mf = zipfile.ZipInfo("manifest.xml", date_time=date_time)
        zi_mf.compress_type = compress_type
        game_xml = f"<game>{game}</game>" if game else ""
        z.writestr(
            zi_mf,
            f"<manifest><guid>{guid}</guid><name>{guid}</name><version>{version}</version><author>{author}</author>{game_xml}</manifest>",
        )
        for name, data in (assets or {"abdata/item.txt": b"ok"}).items():
            zi = zipfile.ZipInfo(name, date_time=date_time)
            zi.compress_type = compress_type
            z.writestr(zi, data)


def test_dedup_guid_conflict_prefers_latest_version_over_newer_mtime(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    mods = Path(cfg["paths"]["mods_root"])
    p_old_ver = mods / "A" / "mod_v1.0.zipmod"
    p_new_ver = mods / "A" / "mod_v1.4.1.zipmod"
    _make_zipmod_ex(p_old_ver, "g.ver", "Alice", version="1.0", compress_type=zipfile.ZIP_STORED)
    _make_zipmod_ex(p_new_ver, "g.ver", "Alice", version="v1.4.1", compress_type=zipfile.ZIP_DEFLATED)
    # 故意让旧版本的 mtime 更新
    os.utime(p_old_ver, (1_800_000_000, 1_800_000_000))
    os.utime(p_new_ver, (1_700_000_000, 1_700_000_000))
    db.sync_mods(cfg)

    plan = organizer.preview_dedup("mods", "guid_conflict", cfg, db)
    assert plan["group_count"] == 1
    grp = plan["groups"][0]
    assert grp["has_version_diff"] is True
    assert grp["default_enabled"] is True
    assert Path(grp["keep"]) == p_new_ver.resolve()
    assert "版本最新" in grp["recommend_reason"]


def test_dedup_guid_conflict_prefers_kks_store_and_valid_over_corrupt(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    mods = Path(cfg["paths"]["mods_root"])
    p_deflate = mods / "Sideloader Modpack" / "Rio" / "old.zipmod"
    p_store = mods / "Sideloader Modpack - Exclusive KK KKS" / "Rio" / "new_store.zipmod"
    p_corrupt = mods / "MyMods" / "chara" / "broken.zipmod"

    _make_zipmod_ex(
        p_deflate, "g.qual", "Rio", version="1.0", game="Koikatsu",
        compress_type=zipfile.ZIP_DEFLATED, date_time=(2020, 5, 1, 10, 0, 0),
        assets={"abdata/a.png": b"x" * 2000},
    )
    _make_zipmod_ex(
        p_store, "g.qual", "Rio", version="v1.0", game="",
        compress_type=zipfile.ZIP_STORED, date_time=(2022, 6, 1, 10, 0, 0),
        assets={"abdata/a.png": b"x" * 500},
    )
    # 损坏包但先伪造一条同 GUID 记录在 DB 中测试 valid 优先级
    p_corrupt.parent.mkdir(parents=True, exist_ok=True)
    p_corrupt.write_bytes(b"not a zip")
    db.sync_mods(cfg)
    with db._connect() as conn:
        conn.execute(
            "UPDATE mods SET guid='g.qual', guid_lower='g.qual', version='9.9', parse_error='zip_invalid' WHERE path=?",
            (str(p_corrupt.resolve()),),
        )
        conn.commit()

    plan = organizer.preview_dedup("mods", "guid_conflict", cfg, db)
    grp = plan["groups"][0]
    assert Path(grp["keep"]) == p_store.resolve()
    assert "KKS 适配" in grp["recommend_reason"]
    corrupt_item = next(it for it in grp["items"] if Path(it["path"]) == p_corrupt.resolve())
    assert corrupt_item["valid"] is False
    assert corrupt_item["recommended_keep"] is False


def test_dedup_guid_conflict_flags_suspect_different_mods(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    mods = Path(cfg["paths"]["mods_root"])
    p1 = mods / "A" / "hair1.zipmod"
    p2 = mods / "B" / "hair2.zipmod"
    _make_zipmod_ex(p1, "Sara Hair", "Yeeted", assets={"abdata/yeeted_hair.unity3d": b"111"})
    _make_zipmod_ex(p2, "Sara Hair", "Lockbox", assets={"abdata/lockbox_hair.unity3d": b"222"})
    db.sync_mods(cfg)

    plan = organizer.preview_dedup("mods", "guid_conflict", cfg, db)
    grp = plan["groups"][0]
    assert grp["suspect_different_mod"] is True
    assert grp["default_enabled"] is False


def test_dedup_content_hash_prefers_clean_organized_path(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    mods = Path(cfg["paths"]["mods_root"])
    p_dup = mods / "MyMods" / "chara" / "Alice" / "x (1).zipmod"
    p_clean = mods / "MyMods" / "chara" / "Alice" / "x.zipmod"
    _make_zipmod_ex(p_dup, "g.same", "Alice")
    shutil.copy2(p_dup, p_clean)

    plan = organizer.preview_dedup("mods", "content_hash", cfg, db)
    assert plan["group_count"] == 1
    grp = plan["groups"][0]
    assert grp["default_enabled"] is True
    assert Path(grp["keep"]) == p_clean.resolve()
    assert grp["recommend_reason"] == "非副本命名"


def test_organize_skips_unclassified_by_default_and_moves_when_enabled(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])
    p_no_author = lib / "no_author.zipmod"
    p_has_author = lib / "alice_mod.zipmod"
    _make_zipmod(p_no_author, "g.none", "")
    _make_zipmod(p_has_author, "g.alice", "Alice")

    # 默认 move_unclassified=False：无作者文件跳过不动，有作者文件正常归档
    p1 = organizer.preview_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=False,
    )
    assert p1["to_place"] == 1
    assert p1["skipped_unclassified"] == 1
    by_name = {r["name"]: r for r in p1["rows"]}
    assert by_name["no_author.zipmod"]["action"] == "skip_unclassified"
    assert by_name["alice_mod.zipmod"]["action"] == "place"

    res1 = organizer.apply_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=False,
    )
    assert res1["placed"] == 1
    assert p_no_author.is_file()
    assert (lib / "Alice" / "alice_mod.zipmod").is_file()

    # 开启 move_unclassified=True：移入 _未分类（保留前导下划线）
    res2 = organizer.apply_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=True,
    )
    assert res2["placed"] == 1
    assert (lib / "_未分类" / "no_author.zipmod").is_file()
    assert not p_no_author.exists()


def test_organize_root_only_protects_existing_subfolders(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])
    manual_dir = lib / "我的收藏"
    _make_zipmod(manual_dir / "inside.zipmod", "g.in", "Bob")
    _make_zipmod(lib / "loose.zipmod", "g.loose", "Carol")

    plan = organizer.preview_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=False,
    )
    assert plan["total"] == 1
    assert plan["to_place"] == 1
    assert plan["rows"][0]["name"] == "loose.zipmod"

    organizer.apply_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=False,
    )
    # 手动子目录内的文件完全未动
    assert (manual_dir / "inside.zipmod").is_file()
    assert (lib / "Carol" / "loose.zipmod").is_file()


def test_organize_root_and_unclassified_autosave_and_partial_apply(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])

    _make_zipmod(lib / "root_a.zipmod", "g.ra", "Alice")
    _make_zipmod(lib / "root_b.zipmod", "g.rb", "Bob")
    _make_zipmod(lib / "_未分类" / "in_unclass.zipmod", "g.uc", "Carol")
    _make_zipmod(lib / "_未分类" / "blhx" / "nested_manual.zipmod", "g.blhx", "Dan")
    _make_zipmod(lib / "_autosave" / "auto.zipmod", "g.auto", "Eve")

    # root_and_unclassified：只扫根目录和 _未分类 直属文件，不碰 _未分类/blhx 和 _autosave
    plan = organizer.preview_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_and_unclassified", move_unclassified=False,
    )
    names = {r["name"] for r in plan["rows"]}
    assert names == {"root_a.zipmod", "root_b.zipmod", "in_unclass.zipmod"}
    assert "nested_manual.zipmod" not in names
    assert "auto.zipmod" not in names

    # partial apply：只勾选 root_a 与 in_unclass
    res = organizer.apply_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_and_unclassified",
        move_unclassified=False,
        selected_sources=[str(lib / "root_a.zipmod"), str(lib / "_未分类" / "in_unclass.zipmod")],
    )
    assert res["placed"] == 2
    assert (lib / "Alice" / "root_a.zipmod").is_file()
    assert (lib / "Carol" / "in_unclass.zipmod").is_file()
    assert (lib / "root_b.zipmod").is_file()  # 未勾选留在原地
    assert (lib / "_未分类" / "blhx" / "nested_manual.zipmod").is_file()
    assert (lib / "_autosave" / "auto.zipmod").is_file()

    # 即便 all_subdirs 也绝不碰 _autosave
    plan_all = organizer.preview_organize(
        "zipmods", str(lib), str(lib), "move", True, cfg, db,
        scan_scope="all_subdirs", move_unclassified=False,
    )
    assert "auto.zipmod" not in {r["name"] for r in plan_all["rows"]}


def test_preview_organize_creates_no_directories(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])
    _make_zipmod(lib / "a.zipmod", "g.a", "Alice")
    _make_zipmod(lib / "b.zipmod", "g.b", "")

    plan = organizer.preview_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=True,
    )
    assert plan["to_place"] == 2
    assert [p for p in lib.iterdir() if p.is_dir()] == []

    res = organizer.apply_organize(
        "zipmods", str(lib), str(lib), "move", False, cfg, db,
        scan_scope="root_only", move_unclassified=True,
    )
    assert res["placed"] == 2
    assert (lib / "Alice" / "a.zipmod").is_file()
    assert (lib / "_未分类" / "b.zipmod").is_file()


def test_kk_compat_missing_detection_and_cli(tmp_path: Path):
    import json
    import sqlite3
    from card_mod_manager import kk_compat
    from card_mod_manager.config import save_config

    cfg = _cfg(tmp_path)
    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)
    db_path = tmp_path / "index.sqlite"
    db = IndexDB(db_path)

    mods_root = Path(cfg["paths"]["mods_root"])
    # 1. 带中文与空格路径的纯 KK 安全包（.zipmod 与 .zip）
    safe_mod = mods_root / "MyMods" / "chara" / "测试 作者" / "[i] Modified headmod v2.3.zipmod"
    _make_zipmod_ex(
        safe_mod, "Modified headmod", "i", version="2.3", game="Koikatsu",
        compress_type=zipfile.ZIP_STORED,
        assets={"abdata/chara/modified_headmod.unity3d": b"UNITYFS_DATA", "abdata/list/characustom/00/m.csv": b"100"},
    )
    zip_mod = mods_root / "Sideloader Modpack" / "BBQ" / "bltoufa.zip"
    _make_zipmod_ex(zip_mod, "bltoufa", "BBQ", version="1.0", game="Koikatsu")

    # 2. 风险包（BP / H 动画）与同 GUID 冲突包
    bp_mod = mods_root / "MyMods" / "Ermin" / "BetterPenetration" / "[KK][Female]BP_Test.zipmod"
    _make_zipmod_ex(bp_mod, "bp.uncensorselector.test", "Ermin", game="Koikatsu")
    h_mod = mods_root / "Sideloader Modpack" / "anim.zipmod"
    _make_zipmod_ex(
        h_mod, "anim.demo", "Tester", game="Koikatsu",
        assets={"abdata/h/anim/female/pose.unity3d": b"anim"},
    )
    dup_kk = mods_root / "MyMods" / "old_kk.zipmod"
    _make_zipmod_ex(dup_kk, "shared.guid", "A", game="Koikatsu")
    dup_kks = mods_root / "MyMods" / "new_kks.zipmod"
    _make_zipmod_ex(dup_kks, "shared.guid", "A", game="Koikatsu Sunshine")

    # 3. 构造一张依赖 Modified headmod 的合成卡片到库中
    card_dir = Path(cfg["paths"]["chara_female_dir"]) / "yubao"
    card_dir.mkdir(parents=True, exist_ok=True)
    card_path = make_synthetic_chara_card(
        card_dir / "test_card.png",
        sex=1,
        author="yubao",
        mod_guids=("Modified headmod",),
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO cards(path, name, size, mtime_ns, card_type, game, display_name, author, folder_name, mod_count) "
            "VALUES (?, ?, 100, 1, 'chara_f', 'KKS', 'TestCard', 'yubao', 'yubao', 1)",
            (str(card_path.resolve()), card_path.name),
        )
        conn.execute(
            "INSERT INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
            (str(card_path.resolve()), "Modified headmod", "modified headmod"),
        )
        conn.commit()

    # 同步索引后：.zip 必须被扫入，Modified headmod 应判为 kk_skipped（计入缺失，不再假阳性已安装）
    sync_res = db.sync_mods(cfg)
    assert sync_res["total"] == 6
    assert "modified headmod" not in db.all_installed_guids_lower()

    miss = missing_mods.scan_missing(cfg, db, card_types=["chara_f"])
    mh_row = next(r for r in miss["rows"] if r["guid"] == "Modified headmod")
    assert mh_row["status"] == "kk_skipped"
    assert str(safe_mod.resolve()) in mh_row["local_paths"]
    detail = db.get_card_detail(str(card_path.resolve()))
    assert detail["deps"][0]["status"] == "kk_skipped"
    assert detail["deps"][0]["installed"] is False

    # 预览风险分级
    prev = kk_compat.preview_kk_compat(cfg, db, refresh=False)
    by_name = {it["name"]: it for it in prev["items"]}
    assert by_name["[i] Modified headmod v2.3.zipmod"]["risk"] == "safe"
    assert by_name["[i] Modified headmod v2.3.zipmod"]["card_count"] == 1
    assert by_name["bltoufa.zip"]["risk"] == "safe"
    assert by_name["[KK][Female]BP_Test.zipmod"]["risk"] == "caution"
    assert by_name["anim.zipmod"]["risk"] == "caution"
    assert by_name["old_kk.zipmod"]["risk"] == "conflict"

    # CLI --scan 正常退出码 0
    assert kk_compat.main(["--scan", "--config", str(cfg_path), "--db", str(db_path), "--json"]) == 0
    # CLI --apply 修复 safe 项并全量备份，保留 ZIP_STORED 与内部资产
    assert kk_compat.main(["--apply", "--config", str(cfg_path), "--db", str(db_path)]) == 0
    assert not safe_mod.with_name(safe_mod.name + ".cmm_tmp").exists()
    with zipfile.ZipFile(safe_mod, "r") as zf:
        assert zf.getinfo("abdata/chara/modified_headmod.unity3d").compress_type == zipfile.ZIP_STORED
        assert zf.read("abdata/chara/modified_headmod.unity3d") == b"UNITYFS_DATA"
    assert "modified headmod" in db.all_installed_guids_lower()
    assert db.get_card_detail(str(card_path.resolve()))["deps"][0]["status"] == "installed"

    # 二次运行幂等性：再次修复同一文件应跳过（already_compatible）
    bk_res = kk_compat.apply_kk_compat([str(safe_mod)], cfg, db)
    assert bk_res["patched_count"] == 0 and bk_res["skipped_count"] == 1

    # 异常输入（库外路径 / 不存在配置）返回非零且报错清晰
    with pytest.raises(ToolError) as exc_out:
        kk_compat.apply_kk_compat([str(tmp_path / "outside.zipmod")], cfg, db)
    assert exc_out.value.code in ("source_missing", "outside_mods_root")
    assert kk_compat.main(["--scan", "--config", str(tmp_path / "missing.json")]) != 0

    # 兼容旧 DB（缺 kks_loadable 列且缺少 mods_schema_version）时自动 ALTER TABLE 并重扫
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE mods")
        conn.execute(
            "CREATE TABLE mods (path TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL, "
            "mtime_ns INTEGER NOT NULL, guid TEXT NOT NULL DEFAULT '', guid_lower TEXT NOT NULL DEFAULT '', "
            "version TEXT NOT NULL DEFAULT '', mod_name TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', "
            "game TEXT NOT NULL DEFAULT '', content_hash TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'global', "
            "parse_error TEXT NOT NULL DEFAULT '')"
        )
        conn.execute("DELETE FROM meta WHERE key='mods_schema_version'")
        conn.commit()
    migrated_db = IndexDB(db_path)
    migrated_db.sync_mods(cfg)
    assert "modified headmod" in migrated_db.all_installed_guids_lower()


def test_scene_dedup_and_download_resilience(tmp_path: Path, monkeypatch):
    import io
    from PIL import Image
    from card_mod_manager import missing_mods

    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    sc_dir = Path(cfg["paths"]["scene_dir"])
    sc_dir.mkdir(parents=True, exist_ok=True)

    # 1. 场景卡去重（content_hash）
    img = Image.new("RGB", (16, 16), (40, 80, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    payload = buf.getvalue() + b"\x00\x00\x00\x00\x07KStudio"
    (sc_dir / "Alice" / "scene1.png").parent.mkdir(parents=True, exist_ok=True)
    (sc_dir / "Alice" / "scene1.png").write_bytes(payload)
    (sc_dir / "_未分类" / "scene1 (1).png").parent.mkdir(parents=True, exist_ok=True)
    (sc_dir / "_未分类" / "scene1 (1).png").write_bytes(payload)

    plan = organizer.preview_dedup("scene", "content_hash", cfg, db)
    assert plan["group_count"] == 1
    assert plan["groups"][0]["keep"].endswith("Alice\\scene1.png")

    # 2. download_missing 单项失败不应中断后续 GUID 下载
    good_buf = io.BytesIO()
    with zipfile.ZipFile(good_buf, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>good.mod.id</guid><name>Good</name><version>1.0</version><author>Tester</author></manifest>")
        z.writestr("abdata/x.txt", "ok")
    good_bytes = good_buf.getvalue()

    monkeypatch.setattr(
        missing_mods,
        "_load_cached_sources",
        lambda: (
            [
                {"filename": "bad_mod_item.zipmod", "url": "https://example.com/bad.zipmod"},
                {"filename": "good.mod.id.zipmod", "url": "https://example.com/good.zipmod"},
            ],
            [],
        ),
    )

    def _fake_dl(url, **_kw):
        if "bad" in url:
            raise RuntimeError("simulated timeout")
        return good_bytes

    monkeypatch.setattr(missing_mods, "_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(missing_mods, "http_download_fast", _fake_dl)
    res = missing_mods.download_missing(["bad_mod_item", "good.mod.id"], cfg, db)
    assert len(res["failed"]) == 1 and res["failed"][0]["guid"] == "bad_mod_item"
    assert len(res["downloaded"]) == 1 and res["downloaded"][0]["guid"] == "good.mod.id"


def test_read_zipmod_manifest_migration_info(tmp_path: Path):
    from card_mod_manager.parsers import read_zipmod_manifest

    zp = tmp_path / "migrated.zipmod"
    xml = (
        '<manifest schema-ver="1">'
        "<guid>new.mod.guid</guid>"
        "<name>Migrated Mod</name>"
        "<version>2.0</version>"
        "<author>Tester</author>"
        "<migrationInfo>"
        '<info migrationType="MigrateAll" guidOld="old.mod.v1" guidNew="new.mod.guid" />'
        '<info migrationType="MigrateGUID" guidOld="legacy.mod.guid" guidNew="new.mod.guid" />'
        '<info migrationType="StripAll" guidOld="stripped.mod.guid" />'
        "</migrationInfo>"
        "</manifest>"
    )
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("manifest.xml", xml)

    mf = read_zipmod_manifest(zp, verify_zip=True)
    assert mf["guid"] == "new.mod.guid"
    assert mf["migration_guids"] == ["old.mod.v1", "legacy.mod.guid"]


def test_br_false_positive_filtered_by_known_guids(tmp_path: Path):
    from card_mod_manager import missing_mods

    br_entries = [
        {"filename": "[ZONE]Dehya.zipmod", "url": "https://example.com/dehya1.zipmod"},
        {"filename": "[ZONE]Dehya.zipmod", "url": "https://example.com/dehya1.zipmod"},
        {"filename": "[sjjpl] HS_qipao v1.0..zipmod", "url": "https://example.com/qipao.zipmod"},
        {"filename": "xinyan_2.zipmod", "url": "https://example.com/xinyan2.zipmod"},
        {"filename": "[蓬莱伝説]沙花叉クロエ mod.zipmod", "url": "https://example.com/chloe.zipmod"},
    ]
    ka_entries = [
        {"filename": "[sjjpl] HS_qipao v1.0..zipmod", "guid": "HS_qipao_v2", "detail_url": "https://ka/1"},
        {"filename": "xinyan_2.zipmod", "guid": "Xinyan_123", "detail_url": "https://ka/2"},
    ]
    db = IndexDB(tmp_path / "index.sqlite")
    cfg = _cfg(tmp_path)
    z_dehya = Path(cfg["paths"]["mods_import_target"]) / "ZONE" / "[ZONE]Dehya.zipmod"
    _make_zipmod_ex(z_dehya, "[ZONE]Dehya", "ZONE", game="Koikatsu Sunshine")
    db.upsert_mod(z_dehya, cfg)

    br_indexed, _ = missing_mods._build_source_index(br_entries, ka_entries)
    assert len(br_indexed) == 4  # 去除了重复 URL

    known = missing_mods._build_known_filename_guids(ka_entries, db=db)
    assert missing_mods._find_br_candidates("Dehya", br_indexed, known_fn_guids=known) == []
    assert missing_mods._find_br_candidates("HS_qipao", br_indexed, known_fn_guids=known) == []
    assert missing_mods._find_br_candidates("XINYAN", br_indexed, known_fn_guids=known) == []
    chloe_cands = missing_mods._find_br_candidates("[蓬莱伝説]沙花叉クロエ mod", br_indexed, known_fn_guids=known)
    assert len(chloe_cands) == 1 and chloe_cands[0]["filename"] == "[蓬莱伝説]沙花叉クロエ mod.zipmod"


def test_download_missing_accepts_migration_info_and_caches_mismatch(tmp_path: Path, monkeypatch):
    import io
    from card_mod_manager import missing_mods

    cfg = _cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(missing_mods, "_cache_dir", lambda: cache_dir)

    mig_buf = io.BytesIO()
    with zipfile.ZipFile(mig_buf, "w") as z:
        z.writestr(
            "manifest.xml",
            "<manifest><guid>new_mod_v2</guid><name>NewMod</name><version>2.0</version><author>Alice</author>"
            '<migrationInfo><info migrationType="MigrateAll" guidOld="old_mod_v1" guidNew="new_mod_v2"/></migrationInfo></manifest>',
        )
        z.writestr("abdata/a.txt", "ok")

    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as z:
        z.writestr(
            "manifest.xml",
            "<manifest><guid>[OTHER]TargetName</guid><name>Other</name><version>1.0</version><author>Bob</author></manifest>",
        )
        z.writestr("abdata/b.txt", "ok")

    br_entries = [
        {"filename": "old_mod_v1_repack.zipmod", "url": "https://example.com/mig.zipmod"},
        {"filename": "[OTHER]TargetName.zipmod", "url": "https://example.com/other.zipmod"},
    ]
    monkeypatch.setattr(missing_mods, "_load_cached_sources", lambda: (br_entries, []))

    def _fake_dl(url, **_kw):
        return mig_buf.getvalue() if "mig" in url else bad_buf.getvalue()

    monkeypatch.setattr(missing_mods, "http_download_fast", _fake_dl)
    res = missing_mods.download_missing(["old_mod_v1", "TargetName"], cfg, db)
    assert len(res["downloaded"]) == 1
    assert res["downloaded"][0]["guid"] == "old_mod_v1"
    assert res["downloaded"][0]["matched_via"] == "migration"
    assert res["downloaded"][0]["actual_guid"] == "new_mod_v2"
    assert len(res["failed"]) == 1 and res["failed"][0]["guid"] == "TargetName"

    # 探测失败后写入缓存，下次候选过滤自动排除
    cached = missing_mods._load_br_guid_cache(cache_dir)
    assert "[other]targetname.zipmod" in cached
    br_indexed, _ = missing_mods._build_source_index(br_entries, [])
    known2 = missing_mods._build_known_filename_guids([], db=db, br_guid_cache=cached)
    assert missing_mods._find_br_candidates("TargetName", br_indexed, known_fn_guids=known2) == []


def test_empty_default_paths_do_not_scan_cwd(tmp_path: Path, monkeypatch):
    """未配置游戏路径（空字符串）时，sync_mods / sync_cards 绝不能把 '' 当作当前工作目录扫描。"""
    (tmp_path / "stray.zipmod").write_bytes(b"not_scanned")
    (tmp_path / "stray.png").write_bytes(b"not_scanned")
    monkeypatch.chdir(tmp_path)

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    db = IndexDB(tmp_path / "empty_paths.sqlite")
    m_res = db.sync_mods(cfg)
    c_res = db.sync_cards(cfg, include_scenes=True)
    assert m_res["total"] == 0
    assert c_res["total"] == 0
