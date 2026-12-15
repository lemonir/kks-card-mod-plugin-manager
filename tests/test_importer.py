"""一键导入引擎集成测试：全部写入严格在 tmp_path，零污染真实库。"""
from __future__ import annotations

import copy
import shutil
import subprocess
import zipfile
from pathlib import Path

from PIL import Image

from card_mod_manager.config import DEFAULT_CONFIG
from card_mod_manager.importer import apply_import, preview_import
from card_mod_manager.index_db import IndexDB
from tests.conftest import make_synthetic_chara_card, make_synthetic_coordinate_card


def _make_cfg(tmp_path: Path) -> dict:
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


def _make_zipmod(dst: Path, guid: str, version: str, author: str, extra: str = "x") -> None:
    with zipfile.ZipFile(dst, "w") as z:
        z.writestr(
            "manifest.xml",
            f'<manifest schema-ver="1"><guid>{guid}</guid><name>{guid}</name><version>{version}</version><author>{author}</author></manifest>',
        )
        z.writestr("abdata/data.txt", f"{guid}:{version}:{extra}")


def test_mixed_archive_routing_nested_and_7z(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")

    real_f = make_synthetic_chara_card(tmp_path / "src" / "girl.png", sex=1, author="DemoF")
    real_m = make_synthetic_chara_card(tmp_path / "src" / "boy.png", sex=0, author="DemoM")
    real_c = make_synthetic_coordinate_card(tmp_path / "src" / "coord.png", author="DemoC")
    plain_png = tmp_path / "plain.png"
    Image.new("RGB", (32, 32), (0, 128, 255)).save(plain_png)

    # 嵌套 zip，包含两个子目录同名但不同 GUID 的 zipmod（验证不会互相覆盖）
    inner_zip = tmp_path / "inner.zip"
    _make_zipmod(tmp_path / "m_a.zipmod", "guid.a", "1.0", "Alice")
    _make_zipmod(tmp_path / "m_b.zipmod", "guid.b", "1.0", "Bob")
    with zipfile.ZipFile(inner_zip, "w") as iz:
        iz.write(tmp_path / "m_a.zipmod", "sub1/same.zipmod")
        iz.write(tmp_path / "m_b.zipmod", "sub2/same.zipmod")

    outer_zip = tmp_path / "pack.zip"
    with zipfile.ZipFile(outer_zip, "w") as oz:
        oz.write(inner_zip, "nested/inner.zip")
        oz.write(real_f, f"chara/{real_f.name}")
        oz.write(real_m, f"chara/{real_m.name}")
        oz.write(real_c, f"coord/{real_c.name}")
        oz.write(plain_png, "preview.png")
        oz.write(plain_png, "Overlays/overlay.png")
        oz.writestr("readme.txt", "ignore")

    # 额外用 Windows bsdtar 打一个 .7z 包
    m_7z_src = tmp_path / "c.zipmod"
    _make_zipmod(m_7z_src, "guid.c", "1.0", "Carol")
    sevenz = tmp_path / "extra.7z"
    subprocess.run(["tar", "-a", "-cf", str(sevenz), "-C", str(tmp_path), "c.zipmod"], check=True)

    # 预览零副作用
    prev = preview_import([str(outer_zip), str(sevenz)], cfg, db)
    assert prev["summary"]["zipmod"] == 3
    assert prev["summary"]["chara_f"] == 1
    assert prev["summary"]["chara_m"] == 1
    assert prev["summary"]["coordinate"] == 1
    assert prev["summary"]["skipped"] >= 3  # preview.png, Overlays, readme.txt

    # 验证预览期间目标目录为空
    assert not list(Path(cfg["paths"]["mods_import_target"]).rglob("*.zipmod"))

    # 自定义修改其中一项作者目录并执行导入
    decisions = []
    for it in prev["items"]:
        folder = "CustomCarol" if it.get("guid") == "guid.c" else it["folder"]
        decisions.append({"id": it["id"], "selected": True, "folder": folder})

    res = apply_import(prev["session_id"], decisions, cfg, db)
    assert res["imported_count"] == 3 + 3
    assert res["failed_count"] == 0

    # 验证 3 个 zipmod 全部安全落位且同名加 (1) 不覆盖
    mods_in_lib = list(Path(cfg["paths"]["mods_import_target"]).rglob("*.zipmod"))
    assert len(mods_in_lib) == 3
    assert (Path(cfg["paths"]["mods_import_target"]) / "CustomCarol" / "c.zipmod").is_file()
    assert len(list(Path(cfg["paths"]["chara_female_dir"]).rglob("*.png"))) == 1
    assert len(list(Path(cfg["paths"]["chara_male_dir"]).rglob("*.png"))) == 1
    assert len(list(Path(cfg["paths"]["coordinate_dir"]).rglob("*.png"))) == 1


def test_version_conflict_upgrade_quarantines_old_mod(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")
    lib = Path(cfg["paths"]["mods_import_target"])

    # 先预装 v1.0
    old_mod = lib / "Alice" / "mod_alice.zipmod"
    old_mod.parent.mkdir(parents=True, exist_ok=True)
    _make_zipmod(old_mod, "alice.hair", "1.0", "Alice", extra="v1")
    db.sync_mods(cfg)

    # 导入 v2.0 与一个完全重复的包
    new_mod = tmp_path / "mod_alice_v2.zipmod"
    _make_zipmod(new_mod, "alice.hair", "2.0", "Alice", extra="v2_longer_payload")
    dup_mod = tmp_path / "mod_alice_dup.zipmod"
    shutil.copy2(old_mod, dup_mod)

    prev = preview_import([str(new_mod), str(dup_mod)], cfg, db)
    by_name = {it["name"]: it for it in prev["items"]}
    assert by_name["mod_alice_v2.zipmod"]["status"] == "version_conflict"
    assert by_name["mod_alice_v2.zipmod"]["selected"] is False
    assert by_name["mod_alice_v2.zipmod"]["conflict"]["cmp"] == "upgrade"
    assert by_name["mod_alice_dup.zipmod"]["status"] == "duplicate"

    # 勾选升级 v2.0
    decisions = [{"id": by_name["mod_alice_v2.zipmod"]["id"], "selected": True, "folder": "Alice"}]
    res = apply_import(prev["session_id"], decisions, cfg, db)
    assert res["imported_count"] == 1
    assert res["upgraded_count"] == 1

    # 确认库里只剩 1 份 alice.hair（且为 v2.0），旧版已隔离在 temp backup_root
    mods_now = list(lib.rglob("*.zipmod"))
    assert len(mods_now) == 1
    assert mods_now[0].name == "mod_alice_v2.zipmod"
    assert not old_mod.exists()
    quarantined = list(Path(cfg["paths"]["backup_root"]).rglob("*mod_alice.zipmod"))
    assert len(quarantined) >= 2  # backup + quarantine 各一份


def _make_unclassified_coord(dst: Path, name: str = "coord") -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    thumb_buf = dst.with_suffix(".tmp.png")
    Image.new("RGB", (16, 16), (20, 40, 60)).save(thumb_buf)
    thumb_bytes = thumb_buf.read_bytes()
    thumb_buf.unlink()
    nb = name.encode("utf-8")
    tail = (
        b"\x64\x00\x00\x00"
        + b"\x14\xe3\x80\x90KoiKatuClothes\xe3\x80\x91"
        + b"\x050.0.0"
        + bytes([len(nb)]) + nb
        + b"\x00\x00\x00\x00"
    )
    dst.write_bytes(thumb_bytes + tail)


def _make_authored_chara(dst: Path, author: str, tag: str = "a") -> None:
    """生成带指定 marco.authordata 的合成女卡（仅写入 tmp_path 测试文件）。"""
    make_synthetic_chara_card(dst, sex=1, author=author, firstname=f"Char_{tag}", lastname="")


def test_shift_jis_zip_and_archive_author_inference(tmp_path: Path):
    from card_mod_manager.archives import extract_archive

    cfg = _make_cfg(tmp_path)
    db = IndexDB(tmp_path / "index.sqlite")

    # 预设目标库已有目录「マキス」
    (Path(cfg["paths"]["chara_female_dir"]) / "マキス").mkdir(parents=True, exist_ok=True)
    (Path(cfg["paths"]["coordinate_dir"]) / "マキス").mkdir(parents=True, exist_ok=True)

    # 1. 测试 cp932 (Shift-JIS, 无 0x800 UTF-8 标志) 日语压缩包解码
    sjis_zip = tmp_path / "sjis_pack.zip"
    coord_a = tmp_path / "coord_a.png"
    _make_unclassified_coord(coord_a, "coord_sjis")
    mod_makise = tmp_path / "makise_acc.zipmod"
    _make_zipmod(mod_makise, "makise.acc", "1.0", "Makise")

    class _Cp932ZipInfo(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return self.filename.encode("cp932"), self.flag_bits & ~0x800

    with zipfile.ZipFile(sjis_zip, "w") as z:
        z.writestr(_Cp932ZipInfo("【マキス】アルレッキーノ/衣装セット.png"), coord_a.read_bytes())
        z.writestr(_Cp932ZipInfo("【マキス】アルレッキーノ/makise_acc.zipmod"), mod_makise.read_bytes())

    leaves = extract_archive(sjis_zip, tmp_path / "ext_sjis")
    rels = {lf["rel_path"] for lf in leaves}
    assert "【マキス】アルレッキーノ/衣装セット.png" in rels

    # 2. 场景 A：同包内 Makise zipmod + 未知服装卡，且库内已有 マキス 目录 → 服装卡推断并对齐到 マキス
    pack_a = tmp_path / "pack_a.zip"
    coord_b = tmp_path / "coord_b.png"
    _make_unclassified_coord(coord_b, "coord_b")
    with zipfile.ZipFile(pack_a, "w") as z:
        z.write(mod_makise, "mods/makise_acc.zipmod")
        z.write(coord_b, "coords/plain_coord.png")

    # 3. 场景 B：角色卡作者为 マキス + 未知服装卡 + 3 个不同第三方作者的依赖 zipmod → 不被第三方 zipmod 干扰
    pack_b = tmp_path / "pack_b.zip"
    chara_makisu = tmp_path / "chara_makisu.png"
    _make_authored_chara(chara_makisu, "マキス", "makisu")
    coord_c = tmp_path / "coord_c.png"
    _make_unclassified_coord(coord_c, "coord_c")
    m1, m2, m3 = tmp_path / "m1.zipmod", tmp_path / "m2.zipmod", tmp_path / "m3.zipmod"
    _make_zipmod(m1, "dep.xukmi", "1.0", "xukmi")
    _make_zipmod(m2, "dep.madevil", "1.0", "Madevil")
    _make_zipmod(m3, "dep.buns", "1.0", "Buns")
    with zipfile.ZipFile(pack_b, "w") as z:
        z.write(chara_makisu, "chara.png")
        z.write(coord_c, "coord_c.png")
        z.write(m1, "mods/m1.zipmod")
        z.write(m2, "mods/m2.zipmod")
        z.write(m3, "mods/m3.zipmod")

    # 4. 场景 C：多作者合集包（2 位不同作者角色卡 + 1 张未知卡）→ 不乱推，保持 _未分类
    pack_c = tmp_path / "pack_c.zip"
    chara_alice = tmp_path / "chara_alice.png"
    chara_bob = tmp_path / "chara_bob.png"
    coord_d = tmp_path / "coord_d.png"
    _make_authored_chara(chara_alice, "Alice", "alice")
    _make_authored_chara(chara_bob, "Bob", "bob")
    _make_unclassified_coord(coord_d, "coord_d")
    with zipfile.ZipFile(pack_c, "w") as z:
        z.write(chara_alice, "alice.png")
        z.write(chara_bob, "bob.png")
        z.write(coord_d, "coord_d.png")

    prev = preview_import([str(pack_a), str(pack_b), str(pack_c)], cfg, db)
    assert len(prev["origins"]) == 3
    assert {o["label"] for o in prev["origins"]} == {"pack_a.zip", "pack_b.zip", "pack_c.zip"}

    by_orig = {}
    for it in prev["items"]:
        by_orig.setdefault(it["origin_label"], []).append(it)

    coord_in_a = next(x for x in by_orig["pack_a.zip"] if x["kind"] == "coordinate")
    assert coord_in_a["folder"] == "マキス"
    assert coord_in_a["author_source"] == "inferred_archive"

    coord_in_b = next(x for x in by_orig["pack_b.zip"] if x["kind"] == "coordinate")
    assert coord_in_b["folder"] == "マキス"
    assert coord_in_b["author_source"] == "inferred_archive"
    # 第三方依赖 zipmod 仍保留各自作者
    mods_in_b = {x["name"]: x["folder"] for x in by_orig["pack_b.zip"] if x["kind"] == "zipmod"}
    assert mods_in_b == {"m1.zipmod": "xukmi", "m2.zipmod": "Madevil", "m3.zipmod": "Buns"}

    coord_in_c = next(x for x in by_orig["pack_c.zip"] if x["kind"] == "coordinate")
    assert coord_in_c["folder"] == "_未分类"
    assert coord_in_c["author_source"] == "unclassified"

    # 验证 apply_import 保留 _未分类 的前导下划线
    decisions = [
        {"id": it["id"], "selected": (it["id"] == coord_in_c["id"]), "folder": it["folder"]}
        for it in prev["items"]
    ]
    res = apply_import(prev["session_id"], decisions, cfg, db)
    assert res["imported_count"] == 1
    assert (Path(cfg["paths"]["coordinate_dir"]) / "_未分类" / "coord_d.png").is_file()
