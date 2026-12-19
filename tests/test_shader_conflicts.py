"""MaterialEditor 着色器冲突解析、索引、导入拦截与库内扫描测试。"""
from __future__ import annotations

import zipfile
from pathlib import Path

from card_mod_manager import importer, organizer
from card_mod_manager.index_db import MODS_SCHEMA_VERSION, IndexDB
from card_mod_manager.parsers import read_zipmod_manifest


def _make_shader_zipmod(
    path: Path,
    guid: str,
    version: str,
    shaders: list[str],
    unity_version: str = "2019.4.9f1",
    games: list[str] | None = None,
    author: str = "nHaruka",
    bundle_name: str = "chara/kkuts.unity3d",
    duplicate_tag_in_manifest: bool = False,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    game_xml = "".join(f"<game>{g}</game>" for g in (games or []))
    shader_entries = list(shaders)
    if duplicate_tag_in_manifest and shaders:
        shader_entries.append(shaders[0])
    shader_xml = "".join(
        f'<Shader Name="{s}" AssetBundle="{bundle_name}" />' for s in shader_entries
    )
    manifest = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f"<manifest schema-ver=\"1\">"
        f"<guid>{guid}</guid>"
        f"<name>{guid}</name>"
        f"<version>{version}</version>"
        f"<author>{author}</author>"
        f"{game_xml}"
        f"<MaterialEditor>{shader_xml}</MaterialEditor>"
        "</manifest>"
    )
    header = b"UnityFS\x00\x00\x00\x00\x07" + b"5.x.x\x00" + unity_version.encode("ascii") + b"\x00" * 32
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.xml", manifest.encode("utf-8"))
        z.writestr(f"abdata/{bundle_name}", header)
    return path


def _make_cfg(tmp_path: Path) -> dict:
    mods_root = tmp_path / "mods"
    mymods = mods_root / "MyMods" / "chara"
    backup_root = tmp_path / "backup"
    for d in (
        mods_root,
        mymods,
        backup_root,
        tmp_path / "chara" / "female",
        tmp_path / "chara" / "male",
        tmp_path / "coordinate",
        tmp_path / "scene",
    ):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "paths": {
            "mods_root": str(mods_root),
            "mods_import_target": str(mymods),
            "backup_root": str(backup_root),
            "chara_female_dir": str(tmp_path / "chara" / "female"),
            "chara_male_dir": str(tmp_path / "chara" / "male"),
            "coordinate_dir": str(tmp_path / "coordinate"),
            "scene_dir": str(tmp_path / "scene"),
        },
        "authors": {"fallback_dir": "_未分类", "aliases": {}},
    }


def test_read_zipmod_manifest_extracts_shaders_and_unity_version(tmp_path: Path) -> None:
    p = _make_shader_zipmod(
        tmp_path / "KKSUTS.zipmod",
        guid="KKSUTS",
        version="1.1",
        shaders=["KKUTS", "KKUTSalpha", "KKUTSitem"],
        unity_version="2019.4.9f1",
        duplicate_tag_in_manifest=True,
    )
    mf = read_zipmod_manifest(p)
    assert mf["guid"] == "KKSUTS"
    assert mf["shaders"] == ["KKUTS", "KKUTSalpha", "KKUTSitem"]
    assert mf["unity_version"] == "2019.4.9f1"


def test_index_db_v3_stores_and_cleans_mod_shaders(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    kks_mod = _make_shader_zipmod(
        Path(cfg["paths"]["mods_root"]) / "Sideloader Modpack - Exclusive KKS" / "nHaruka" / "KKSUTS.zipmod",
        guid="KKSUTS",
        version="1.1",
        shaders=["KKUTS", "KKUTSalpha"],
        unity_version="2019.4.9f1",
    )
    res = db.sync_mods(cfg)
    assert res["total"] == 1
    assert db.get_meta("mods_schema_version") == MODS_SCHEMA_VERSION

    hits = db.lookup_mods_by_shaders(["kkuts", "nonexistent"], exclude_guid_lower="kkuts")
    assert "kkuts" in hits
    assert hits["kkuts"][0]["guid"] == "KKSUTS"
    assert hits["kkuts"][0]["unity_version"] == "2019.4.9f1"
    # 同 GUID 应被排除
    assert db.lookup_mods_by_shaders(["kkuts"], exclude_guid_lower="kksuts") == {}

    db.delete_mod(kks_mod)
    assert db.list_active_mod_shaders() == []
    db.close()


def test_import_preview_flags_shader_conflict_and_manual_apply_keeps_existing(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    existing = _make_shader_zipmod(
        Path(cfg["paths"]["mods_root"]) / "Sideloader Modpack - Exclusive KKS" / "nHaruka" / "KKSUTS.zipmod",
        guid="KKSUTS",
        version="1.1",
        shaders=["KKUTS", "KKUTSalpha"],
        unity_version="2019.4.9f1",
    )
    db.sync_mods(cfg)

    incoming = _make_shader_zipmod(
        tmp_path / "incoming" / "[nHaruka] KKUTS v2.3.zipmod",
        guid="KKUTS",
        version="2.3",
        shaders=["KKUTS", "KKUTSalpha"],
        unity_version="5.6.2f1",
    )
    prev = importer.preview_import([str(incoming)], cfg, db)
    assert prev["summary"]["shader_conflicts"] == 1
    it = prev["items"][0]
    assert it["status"] == "shader_conflict"
    assert it["selected"] is False
    assert it["conflict"]["type"] == "shader_conflict"
    assert "5.6.2f1" in it["reason"]
    assert "KKSUTS" in it["reason"]

    # 用户手动强行勾选入库时，绝不能自动隔离库内不同 GUID 的 KKSUTS 原包
    rep = importer.apply_import(
        prev["session_id"],
        [{"id": it["id"], "selected": True, "folder": "nHaruka"}],
        cfg,
        db,
    )
    assert rep["imported_count"] == 1
    assert rep["upgraded_count"] == 0
    assert existing.is_file()
    db.close()


def test_import_preview_detects_in_batch_shader_conflict(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    p1 = _make_shader_zipmod(
        tmp_path / "incoming" / "a_KKSUTS.zipmod",
        guid="KKSUTS",
        version="1.1",
        shaders=["KKUTS", "KKUTSalpha"],
        unity_version="2019.4.9f1",
    )
    p2 = _make_shader_zipmod(
        tmp_path / "incoming" / "b_KKUTS.zipmod",
        guid="KKUTS",
        version="2.3",
        shaders=["KKUTS"],
        unity_version="5.6.2f1",
    )
    prev = importer.preview_import([str(p1), str(p2)], cfg, db)
    statuses = {it["guid"]: it["status"] for it in prev["items"]}
    assert statuses["KKSUTS"] == "import"
    assert statuses["KKUTS"] == "shader_conflict"
    importer.discard_session(prev["session_id"])
    db.close()


def test_dedup_shader_conflict_prefers_unity_2019_and_ignores_single_mod_dup(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    mods_root = Path(cfg["paths"]["mods_root"])

    kks = _make_shader_zipmod(
        mods_root / "Sideloader Modpack - Exclusive KKS" / "nHaruka" / "KKSUTS.zipmod",
        guid="KKSUTS",
        version="1.1",
        shaders=["KKUTS", "KKUTSalpha", "KKUTSclothes"],
        unity_version="2019.4.9f1",
    )
    _make_shader_zipmod(
        mods_root / "MyMods" / "chara" / "nHaruka" / "[nHaruka] KKUTS v2.3.zipmod",
        guid="KKUTS",
        version="2.3",
        shaders=["KKUTS", "KKUTSalpha"],
        unity_version="5.6.2f1",
    )
    # 单包内重复声明不应误报
    _make_shader_zipmod(
        mods_root / "Sideloader Modpack - KK_MaterialEditor" / "AI_Shaders.zipmod",
        guid="MaterialEditor.AI Shaders",
        version="1.0",
        shaders=["AIT/Item studio"],
        unity_version="2018.2.21f1",
        duplicate_tag_in_manifest=True,
    )

    plan = organizer.preview_dedup("mods", "shader_conflict", cfg, db)
    assert plan["group_count"] == 1
    grp = plan["groups"][0]
    assert grp["kind"] == "shader_conflict"
    assert Path(grp["keep"]).resolve() == kks.resolve()
    assert "2019.4.9f1" in grp["recommend_reason"]
    db.close()
