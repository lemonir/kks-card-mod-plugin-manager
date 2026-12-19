"""Unit & API tests for coordinate smart rename and gallery name inference."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from card_mod_manager.coord_renamer import (
    apply_coord_rename,
    clean_mod_outfit_name,
    is_generic_coord_filename,
    is_meaningful_coord_name,
    preview_coord_rename,
    rename_single_card,
    sanitize_filename_stem,
    undo_coord_rename,
)
from card_mod_manager.index_db import IndexDB
from card_mod_manager.safety import ToolError
from card_mod_manager.server import create_app


def _make_cfg(tmp_path: Path) -> dict[str, Any]:
    game_root = tmp_path / "Game"
    coord_dir = game_root / "UserData" / "coordinate"
    chara_f = game_root / "UserData" / "chara" / "female"
    chara_m = game_root / "UserData" / "chara" / "male"
    scene_dir = game_root / "UserData" / "studio" / "scene"
    mods_dir = game_root / "mods"
    backup_root = tmp_path / "backups"
    for d in (coord_dir, chara_f, chara_m, scene_dir, mods_dir, backup_root):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "paths": {
            "game_root": str(game_root),
            "coordinate_dir": str(coord_dir),
            "chara_female_dir": str(chara_f),
            "chara_male_dir": str(chara_m),
            "scene_dir": str(scene_dir),
            "mods_root": str(mods_dir),
            "mods_import_target": str(mods_dir / "MyMods" / "chara"),
            "backup_root": str(backup_root),
        },
        "language": "zh-CN",
        "danger": {"skip_game_process_check": True},
    }


def _insert_mod(
    db: IndexDB,
    path: Path,
    guid: str,
    mod_name: str,
    author: str = "",
    kks_loadable: int = 1,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"zip")
    with db._connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO mods
            (path, name, size, mtime_ns, guid, guid_lower, version, mod_name, author, game, kks_loadable, parse_error)
            VALUES (?, ?, ?, ?, ?, ?, '1.0', ?, ?, 'KKS', ?, '')
            """,
            (str(path.resolve()), path.name, 3, 1, guid, guid.lower(), mod_name, author, kks_loadable),
        )
        conn.commit()


def _insert_coord(
    db: IndexDB,
    path: Path,
    display_name: str,
    folder_name: str = "_未分类",
    author: str = "",
    dep_guids: list[str] | None = None,
    payload: bytes = b"PNGDATA",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    rp = str(path.resolve())
    deps = dep_guids or []
    with db._connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO cards
            (path, name, size, mtime_ns, card_type, game, display_name, author, author_source, folder_name, payload_sha256, mod_count, parse_error)
            VALUES (?, ?, ?, ?, 'coordinate', 'KKS', ?, ?, '', ?, 'sha', ?, '')
            """,
            (rp, path.name, len(payload), 1, display_name, author, folder_name, len(deps)),
        )
        for g in deps:
            conn.execute(
                "INSERT OR REPLACE INTO card_deps (card_path, mod_guid, mod_guid_lower) VALUES (?, ?, ?)",
                (rp, g, g.lower()),
            )
        conn.commit()
    return path.resolve()


def test_name_helpers_and_sanitize() -> None:
    assert is_generic_coord_filename("KKCoordeF_20261205143748466.png")
    assert is_generic_coord_filename("koikatu_coord_f_12345.png")
    assert is_generic_coord_filename("202612051437.png")
    assert not is_generic_coord_filename("Latex nurse 1.png")

    assert is_meaningful_coord_name("Rosemary White")
    assert not is_meaningful_coord_name("")
    assert not is_meaningful_coord_name("コーディネート")
    assert not is_meaningful_coord_name("KKCoordeF_20261205143748466")
    assert not is_meaningful_coord_name("123456")

    assert sanitize_filename_stem('  A<b>c:d/e\\f|g?h*i..  ') == "A b c d e f g h i"
    assert sanitize_filename_stem("CON") == "_CON"
    assert sanitize_filename_stem("   ...   ") == ""
    assert len(sanitize_filename_stem("x" * 120, max_len=80)) == 80


def test_clean_mod_outfit_name_cjk_preference_and_affixes() -> None:
    assert clean_mod_outfit_name("YueQi_Tu", "[Void叶]月祈兔.zipmod", "Void叶") == "月祈兔"
    assert clean_mod_outfit_name("[纸鸢]瓦蕾莎", "Varesa.zipmod", "纸鸢") == "瓦蕾莎"
    assert clean_mod_outfit_name("Elizabeth", "[Kraitx] Elizabeth v1.0.zipmod", "Kraitx") == "Elizabeth"
    assert clean_mod_outfit_name("", "[aumi] oversize clothes v1.0__a1b2c3d4e5.zipmod.zipmod") == "oversize clothes"


def test_preview_tiers_author_prefix_and_collisions(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    coord_root = Path(cfg["paths"]["coordinate_dir"])
    mods_root = Path(cfg["paths"]["mods_root"])

    _insert_mod(db, mods_root / "[Void叶]月祈兔.zipmod", "YueQi_Tu", "YueQi_Tu", author="Void叶")
    _insert_mod(db, mods_root / "[DeathWeasel]Nails Accessories v1.0.zipmod", "dw.nails", "Nails", author="DW")
    _insert_mod(db, mods_root / "[Kraitx] Elizabeth v1.0.zipmod", "kraitx.elizabeth", "Elizabeth", author="Kraitx")
    _insert_mod(db, mods_root / "[A] OutfitOne.zipmod", "a.outfit1", "OutfitOne", author="A")
    _insert_mod(db, mods_root / "[B] OutfitTwo.zipmod", "b.outfit2", "OutfitTwo", author="B")

    # Tier 1: internal name
    _insert_coord(db, coord_root / "KKCoordeF_1001.png", display_name="Latex nurse 1")
    # Tier 2: single mod (2 identical-target cards -> _2 suffix)
    _insert_coord(db, coord_root / "void叶" / "KKCoordeF_2001.png", display_name="KKCoordeF_2001", folder_name="void叶", author="Void叶", dep_guids=["YueQi_Tu"])
    _insert_coord(db, coord_root / "void叶" / "KKCoordeF_2002.png", display_name="KKCoordeF_2002", folder_name="void叶", author="Void叶", dep_guids=["YueQi_Tu"])
    # Tier 2: filtered primary mod (Nails excluded by common-pack pattern)
    _insert_coord(db, coord_root / "KKCoordeF_3001.png", display_name="", dep_guids=["kraitx.elizabeth", "dw.nails"])
    # Tier 3: mix-and-match
    _insert_coord(db, coord_root / "KKCoordeF_4001.png", display_name="", dep_guids=["a.outfit1", "b.outfit2"])
    # Tier 3: no deps
    _insert_coord(db, coord_root / "KKCoordeF_5001.png", display_name="")

    plan = preview_coord_rename(cfg, db, include_author=False, only_generic=True)
    by_name = {it["name"]: it for it in plan["items"]}

    assert plan["summary"]["internal"] == 1
    assert plan["summary"]["mod"] == 3
    assert plan["summary"]["mix"] == 1
    assert plan["summary"]["unknown"] == 1

    assert by_name["KKCoordeF_1001.png"]["tier"] == "internal"
    assert by_name["KKCoordeF_1001.png"]["proposed_name"] == "Latex nurse 1.png"
    assert by_name["KKCoordeF_1001.png"]["selected"] is True

    assert by_name["KKCoordeF_2001.png"]["proposed_name"] == "月祈兔.png"
    assert by_name["KKCoordeF_2002.png"]["proposed_name"] == "月祈兔_2.png"
    assert by_name["KKCoordeF_3001.png"]["proposed_name"] == "Elizabeth.png"
    assert by_name["KKCoordeF_3001.png"]["source_label"] == "mod_primary"

    assert by_name["KKCoordeF_4001.png"]["tier"] == "mix"
    assert by_name["KKCoordeF_4001.png"]["selected"] is False
    assert len(by_name["KKCoordeF_4001.png"]["candidates"]) == 2
    assert by_name["KKCoordeF_5001.png"]["tier"] == "unknown"
    assert by_name["KKCoordeF_5001.png"]["selected"] is False

    # With author prefix enabled
    plan_author = preview_coord_rename(cfg, db, include_author=True, only_generic=True)
    by_name_a = {it["name"]: it for it in plan_author["items"]}
    assert by_name_a["KKCoordeF_2001.png"]["proposed_name"] == "[Void叶] 月祈兔.png"
    assert by_name_a["KKCoordeF_2002.png"]["proposed_name"] == "[Void叶] 月祈兔_2.png"


def test_apply_case_only_sha_unchanged_and_undo(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    coord_root = Path(cfg["paths"]["coordinate_dir"])

    raw1 = b"\x89PNG-COORD-ONE-BINARY"
    raw2 = b"\x89PNG-COORD-TWO-BINARY"
    sha1 = hashlib.sha256(raw1).hexdigest()
    p1 = _insert_coord(db, coord_root / "KKCoordeF_001.png", display_name="MyDress", payload=raw1)
    p2 = _insert_coord(db, coord_root / "lowername.png", display_name="LowerName", payload=raw2)

    res = apply_coord_rename(
        [
            {"path": str(p1), "new_name": "MyDress.png"},
            {"path": str(p2), "new_name": "LowerName.png"},
        ],
        cfg,
        db,
    )
    assert res["renamed_count"] == 2
    assert not res["failed"]
    assert "_coord_rename" in res["session_name"]

    new_p1 = coord_root / "MyDress.png"
    new_p2 = coord_root / "LowerName.png"
    assert new_p1.is_file()
    assert not p1.exists()
    assert hashlib.sha256(new_p1.read_bytes()).hexdigest() == sha1
    assert new_p2.name == "LowerName.png"
    assert new_p2.read_bytes() == raw2

    # DB path updated
    with db._connect() as conn:
        names = sorted(r[0] for r in conn.execute("SELECT name FROM cards WHERE card_type='coordinate'").fetchall())
    assert names == ["LowerName.png", "MyDress.png"]

    # Undo restores both
    ures = undo_coord_rename(res["session_name"], cfg, db)
    assert ures["restored"] == 2
    assert ures["skipped"] == 0
    assert (coord_root / "KKCoordeF_001.png").is_file()
    assert (coord_root / "lowername.png").is_file()
    assert hashlib.sha256((coord_root / "KKCoordeF_001.png").read_bytes()).hexdigest() == sha1

    # Double undo rejected
    with pytest.raises(ToolError) as exc:
        undo_coord_rename(res["session_name"], cfg, db)
    assert exc.value.code == "already_undone"


def test_rename_single_card_security_and_gallery_search(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    coord_root = Path(cfg["paths"]["coordinate_dir"])
    mods_root = Path(cfg["paths"]["mods_root"])

    _insert_mod(db, mods_root / "[Void叶]月祈兔.zipmod", "YueQi_Tu", "YueQi_Tu", author="Void叶")
    card_p = _insert_coord(db, coord_root / "KKCoordeF_999.png", display_name="KKCoordeF_999", dep_guids=["YueQi_Tu"])

    # Gallery search by linked mod name finds generic card & populates inferred_name
    gal = db.query_gallery(card_type="coordinate", q="月祈兔")
    assert gal["total"] == 1
    assert gal["items"][0]["inferred_name"] == "月祈兔"
    assert gal["items"][0]["effective_name"] == "月祈兔"

    det = db.get_card_detail(str(card_p))
    assert det is not None
    assert det["inferred_name"] == "月祈兔"
    assert det["inferred_tier"] == "mod"

    # Security: reject outside library
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    with pytest.raises(ToolError) as exc1:
        rename_single_card(str(outside), "evil.png", cfg, db)
    assert exc1.value.code == "path_outside_scope"

    # Security: reject path traversal in new_name
    with pytest.raises(ToolError) as exc2:
        rename_single_card(str(card_p), "..\\evil.png", cfg, db)
    assert exc2.value.code == "invalid_name"


def test_coord_rename_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg(tmp_path)
    db_path = tmp_path / "runtime" / "index.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    coord_root = Path(cfg["paths"]["coordinate_dir"])
    mods_root = Path(cfg["paths"]["mods_root"])

    import card_mod_manager.server as srv

    monkeypatch.setattr(srv, "load_config", lambda *a, **kw: cfg)
    db = IndexDB(db_path)
    _insert_mod(db, mods_root / "[Void叶]月间纱.zipmod", "YueJianSha_", "YueJianSha_", author="Void叶")
    p = _insert_coord(db, coord_root / "KKCoordeF_888.png", display_name="KKCoordeF_888", dep_guids=["YueJianSha_"])

    monkeypatch.setattr(srv, "IndexDB", lambda *a, **kw: db)
    app = create_app()
    client = TestClient(app)

    r_prev = client.post("/api/coord-rename/preview", json={"include_author": False, "only_generic": True})
    assert r_prev.status_code == 200
    data = r_prev.json()
    assert data["summary"]["mod"] == 1
    assert data["items"][0]["proposed_name"] == "月间纱.png"

    r_ren = client.post("/api/cards/rename", json={"path": str(p), "new_name": "月间纱"})
    assert r_ren.status_code == 200
    rjson = r_ren.json()
    assert rjson["new_name"] == "月间纱.png"
    assert (coord_root / "月间纱.png").is_file()

    r_undo = client.post("/api/coord-rename/undo", json={"session_name": rjson["session_name"]})
    assert r_undo.status_code == 200
    assert r_undo.json()["restored"] == 1
    assert (coord_root / "KKCoordeF_888.png").is_file()


def test_preview_folders_use_real_disk_subdirs(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    coord_root = Path(cfg["paths"]["coordinate_dir"])

    # Simulate real library state where DB folder_name is "_未分类" for cards in nested subdirs
    _insert_coord(db, coord_root / "KKCoordeF_101.png", display_name="RootCard", folder_name="_未分类")
    _insert_coord(db, coord_root / "Void叶" / "KKCoordeF_102.png", display_name="VoidCard", folder_name="_未分类")
    _insert_coord(
        db,
        coord_root / "Meropanaii" / "extra" / "KKCoordeF_103.png",
        display_name="NestedCard",
        folder_name="_未分类",
    )

    plan = preview_coord_rename(cfg, db, include_author=False, only_generic=True)
    folder_names = {f["name"]: f["count"] for f in plan["folders"]}
    assert "_未分类" not in folder_names
    assert folder_names == {".": 1, "Meropanaii/extra": 1, "Void叶": 1}

    by_name = {it["name"]: it for it in plan["items"]}
    assert by_name["KKCoordeF_101.png"]["folder_name"] == "."
    assert by_name["KKCoordeF_102.png"]["folder_name"] == "Void叶"
    assert by_name["KKCoordeF_103.png"]["folder_name"] == "Meropanaii/extra"

    # Filtering by nested subdir works (with backslash or forward slash) and preserves full folder list
    plan_nested = preview_coord_rename(cfg, db, include_author=False, only_generic=True, folder=r"Meropanaii\extra")
    assert [it["name"] for it in plan_nested["items"]] == ["KKCoordeF_103.png"]
    assert {f["name"]: f["count"] for f in plan_nested["folders"]} == {".": 1, "Meropanaii/extra": 1, "Void叶": 1}

    # Filtering by root "." works
    plan_root = preview_coord_rename(cfg, db, include_author=False, only_generic=True, folder=".")
    assert [it["name"] for it in plan_root["items"]] == ["KKCoordeF_101.png"]
