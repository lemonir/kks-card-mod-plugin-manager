"""解析层单元测试：覆盖真实女卡、男卡、服装卡(含 KKEx)、场景卡、普通 PNG、zipmod 与版本对比。"""
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

from PIL import Image
import pytest

from card_mod_manager.config import DEFAULT_CONFIG
from card_mod_manager.parsers import (
    compare_versions,
    inspect_card,
    inspect_zipmod,
    read_thumbnail_bytes,
)
from tests.conftest import (
    get_real_game_dir,
    has_real_game_dir,
    make_synthetic_chara_card,
    make_synthetic_coordinate_card,
)


@pytest.mark.skipif(not has_real_game_dir(), reason="Set KKS_GAME_DIR to run real-library integration tests")
def test_real_female_male_coordinate_scene_cards():
    cfg = DEFAULT_CONFIG
    game = get_real_game_dir()
    assert game is not None

    # 1. 真实女角色卡
    f_cards = sorted((game / "UserData" / "chara" / "female").rglob("*.png"))[:3]
    assert f_cards, "未找到本机女角色卡"
    info_f = inspect_card(f_cards[0], cfg, include_deps=True)
    assert info_f["card_type"] == "chara_f"
    assert info_f["game"] in ("KK", "KKS")
    assert info_f["payload_sha256"]
    assert read_thumbnail_bytes(f_cards[0])[:8] == b"\x89PNG\r\n\x1a\n"

    # 2. 真实男角色卡
    m_cards = sorted((game / "UserData" / "chara" / "male").rglob("*.png"))[:2]
    assert m_cards, "未找到本机男角色卡"
    info_m = inspect_card(m_cards[0], cfg, include_deps=True)
    assert info_m["card_type"] == "chara_m"

    # 3. 真实服装卡（含带 KKEx 的与不带 KKEx 的）
    c_cards = sorted((game / "UserData" / "coordinate").rglob("*.png"))[:8]
    assert c_cards, "未找到本机服装卡"
    parsed_coords = [inspect_card(p, cfg, include_deps=True) for p in c_cards]
    assert all(x["card_type"] == "coordinate" for x in parsed_coords)
    assert any(x["mod_count"] > 0 for x in parsed_coords), "至少应有一张服装卡从 KKEx 提取出 ModID"

    # 4. 真实场景卡
    s_cards = sorted((game / "UserData" / "studio" / "scene").rglob("*.png"))[:2]
    if s_cards:
        info_s = inspect_card(s_cards[0], cfg, include_deps=False)
        assert info_s["card_type"] == "scene"


def test_plain_png_filtered_as_other(tmp_path: Path):
    p = tmp_path / "normal_image.png"
    Image.new("RGB", (64, 64), (120, 180, 220)).save(p)
    info = inspect_card(p, DEFAULT_CONFIG, include_deps=True)
    assert info["card_type"] == "other"


def test_payload_sha256_not_fooled_by_face_image_iend(tmp_path: Path):
    """验证 payload_sha256 严格从首张缩略图 PNG 结尾开始计算，不被后续二进制里的 IEND 误导。"""
    p = tmp_path / "fake_card.png"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(p)
    thumb_bytes = p.read_bytes()
    fake_tail = b"\x64\x00\x00\x00\x14\xe3\x80\x90KoiKatuClothes\xe3\x80\x91\x050.0.0\x04test\x00\x00\x00\x00IEND\xaeB`\x82after"
    p.write_bytes(thumb_bytes + fake_tail)
    info = inspect_card(p, DEFAULT_CONFIG, include_deps=False)
    assert info["card_type"] == "coordinate"
    assert info["payload_sha256"] == hashlib.sha256(fake_tail).hexdigest()


def test_zipmod_and_version_compare(tmp_path: Path):
    z = tmp_path / "good.zipmod"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(
            "manifest.xml",
            '<manifest schema-ver="1"><guid>demo.mod</guid><name>Demo</name><version>v1.2</version><author>月</author></manifest>',
        )
    info = inspect_zipmod(z, DEFAULT_CONFIG, verify_zip=True)
    assert info["guid"] == "demo.mod"
    assert info["folder_name"] == "Yue"  # 别名映射生效
    assert info["parse_error"] is None

    bad = tmp_path / "bad.zipmod"
    bad.write_bytes(b"not a zip")
    binfo = inspect_zipmod(bad, DEFAULT_CONFIG, verify_zip=True)
    assert binfo["parse_error"]

    assert compare_versions("v1.3", "v1.2") == "upgrade"
    assert compare_versions("1.2.0", "1.2") == "same"
    assert compare_versions("1.0", "2.0") == "downgrade"
    assert compare_versions("beta", "alpha") == "changed"


def test_author_matcher_japanese_romaji_equivalence():
    from card_mod_manager.author_matcher import authors_equivalent, match_existing_author

    # 正例：假名 ↔ 罗马音 & 双语名
    assert authors_equivalent("Makise", "マキス")
    assert authors_equivalent("Makisu", "マキス")
    assert authors_equivalent("Kirikumori", "きりくもり")
    assert authors_equivalent("higashi", "ひがし")
    assert authors_equivalent("Hatoko", "はとこ")
    assert authors_equivalent("Sirius", "シリウス")

    # 已有目录对齐
    existing = {
        "マキス": "マキス",
        "hitori波奇": "Hitori波奇",
        "earthship 地球船": "earthship 地球船",
        "rinu": "Rinu",
        "anna": "Anna",
    }
    assert match_existing_author("Makise", existing) == ("マキス", True)
    assert match_existing_author("Hitori", existing) == ("Hitori波奇", True)
    assert match_existing_author("earthship", existing) == ("earthship 地球船", True)

    # 负例：纯拉丁短名/相近名绝不误合并
    assert not authors_equivalent("Rinu", "Rina")
    assert not authors_equivalent("Anna", "Anny")
    assert not authors_equivalent("Alice", "Bob")
    assert not authors_equivalent("ay", "ab")


def test_japanese_brackets_and_ext99_and_card_info(tmp_path: Path):
    import msgpack
    from card_mod_manager.parsers import _deep_unpack, _extract_from_kkex, extract_author_from_name

    assert extract_author_from_name("【マキス】アルレッキーノ.png") == "マキス"
    assert extract_author_from_name("[KKS][きりくもり]#01 キャラ.zip") == "きりくもり"
    assert extract_author_from_name("【コイカツ】【配布】【ひがし】Ellen.zip") == "ひがし"
    assert extract_author_from_name("キャラ名【はとこ】.png") == "はとこ"
    assert extract_author_from_name("Anis (OC) [v1.0].png") is None

    # 合成 LZ4Block (ExtType 99, 纯 literal block) 测试 _deep_unpack 与 _extract_from_kkex
    inner = msgpack.packb(["[Unknown]", "Anonymous", "マキス"], use_bin_type=True)
    # LZ4 block with only literals: token = (len<<4)|0 (when len<15) or 0xF0 + ext len
    assert len(inner) >= 15
    lz4_block = bytes([0xF0, len(inner) - 15]) + inner
    ext99_payload = msgpack.packb(len(inner)) + lz4_block
    kkex = {
        "marco.authordata": [1, {"Authors": msgpack.ExtType(99, ext99_payload)}],
        "Additional_Card_Info": msgpack.packb(
            [1, {"CoordinateInfo": {"0": {"_creatornames": ["きりくもり"]}}}]
        ),
    }
    assert _deep_unpack(kkex["marco.authordata"])[1]["Authors"] == ["[Unknown]", "Anonymous", "マキス"]
    authors, _mods = _extract_from_kkex(kkex)
    assert ("マキス", "authordata") in authors
    assert ("きりくもり", "card_info") in authors


def test_zipmod_multi_game_and_kks_loadable(tmp_path: Path):
    from card_mod_manager.parsers import is_kks_loadable

    dual = tmp_path / "dual.zipmod"
    with zipfile.ZipFile(dual, "w") as z:
        z.writestr(
            "manifest.xml",
            "<manifest><guid>g.dual</guid><name>Dual</name><version>1.0</version><author>A</author>"
            "<game>Koikatsu</game><game>Koikatsu Sunshine</game></manifest>",
        )
    d_info = inspect_zipmod(dual, DEFAULT_CONFIG)
    assert d_info["games"] == ["Koikatsu", "Koikatsu Sunshine"]
    assert d_info["game"] == "Koikatsu, Koikatsu Sunshine"
    assert d_info["kks_loadable"] is True

    kk_only = tmp_path / "kk_only.zipmod"
    with zipfile.ZipFile(kk_only, "w") as z:
        z.writestr(
            "manifest.xml",
            "<manifest><guid>g.kk</guid><name>KK</name><version>1.0</version><author>A</author>"
            "<game>Koikatsu</game></manifest>",
        )
    k_info = inspect_zipmod(kk_only, DEFAULT_CONFIG)
    assert k_info["games"] == ["Koikatsu"]
    assert k_info["kks_loadable"] is False

    empty_g = tmp_path / "empty.zipmod"
    with zipfile.ZipFile(empty_g, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>g.empty</guid><game></game></manifest>")
    assert inspect_zipmod(empty_g, DEFAULT_CONFIG)["kks_loadable"] is True

    disabled = tmp_path / "off.zipmod_"
    with zipfile.ZipFile(disabled, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>g.off</guid></manifest>")
    assert inspect_zipmod(disabled, DEFAULT_CONFIG)["kks_loadable"] is False
    assert is_kks_loadable(["コイカツ Sunshine"]) is True


@pytest.mark.skipif(not has_real_game_dir(), reason="Set KKS_GAME_DIR to run real-library integration tests")
def test_real_scene_card_extracts_nonzero_mods():
    """真实 Studio 场景卡应提取出内嵌角色与场景级 Mod 依赖，不再全为 0。"""
    game = get_real_game_dir()
    assert game is not None
    scenes = sorted((game / "UserData" / "studio" / "scene").rglob("*.png"))[:5]
    assert scenes, "未找到真实场景卡样本"
    counts = [inspect_card(p, DEFAULT_CONFIG, include_deps=True)["mod_count"] for p in scenes]
    assert any(c > 0 for c in counts), f"前 5 张真实场景卡依赖数全为 0: {counts}"


def test_short_guid_does_not_false_match_version_strings():
    from card_mod_manager import missing_mods

    br = [{"filename": "[DeathWeasel][EC]Accessory Hair Vanilla Fix v1.1.zipmod", "url": "https://example.com/a.zipmod"}]
    assert missing_mods._match_cached_links("1", br, []) == []
    assert missing_mods._match_cached_links("a", br, []) == []
    assert len(missing_mods._match_cached_links("Accessory Hair Vanilla Fix", br, [])) == 1


def test_write_card_author_data_chara_and_coordinate(tmp_path: Path):
    """验证字节级无损写入 marco.authordata：保留全部其他插件数据，兼容 KKSAPI byte[] 格式。"""
    import msgpack
    from kkloader import KoikatuCharaData
    from card_mod_manager.parsers import write_card_author_data

    card_copy = make_synthetic_chara_card(
        tmp_path / "girl_copy.png",
        sex=1,
        author="InitialAuthor",
        mod_guids=("demo.hair.mod", "demo.eyes.mod"),
    )

    orig_info = inspect_card(card_copy, DEFAULT_CONFIG, include_deps=True)
    orig_kc = KoikatuCharaData.load(card_copy.read_bytes())
    orig_kkex_keys = set((orig_kc["KKEx"].data or {}).keys()) if "KKEx" in (orig_kc.blockdata or []) else set()

    wres = write_card_author_data(card_copy, "NewManualAuthor", DEFAULT_CONFIG)
    assert wres["written"] is True

    new_kc = KoikatuCharaData.load(card_copy.read_bytes())
    new_kkex = new_kc["KKEx"].data
    assert set(new_kkex.keys()) >= orig_kkex_keys
    assert new_kkex["marco.authordata"] == [1, {"Authors": ["NewManualAuthor"]}]

    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor" / "kktools"))
    from kktools_core import kk_card
    raw_kkex = msgpack.unpackb(kk_card.KoikatuCard.load(card_copy).blocks["KKEx"], raw=False, strict_map_key=False)
    raw_ad = raw_kkex["marco.authordata"]
    assert raw_ad[0] == 1 and isinstance(raw_ad[1]["Authors"], (bytes, bytearray))
    assert msgpack.unpackb(raw_ad[1]["Authors"], raw=False) == ["NewManualAuthor"]

    after_info = inspect_card(card_copy, DEFAULT_CONFIG, include_deps=True)
    assert after_info["author"] == "NewManualAuthor"
    assert after_info["author_source"] == "authordata"
    assert set(after_info["mod_ids"]) == set(orig_info["mod_ids"])

    # 服装卡写回验证
    coord_copy = make_synthetic_coordinate_card(
        tmp_path / "coord_copy.png",
        author="InitialCoordAuthor",
        mod_guids=("demo.coord.top", "demo.coord.shoes"),
    )
    orig_c = inspect_card(coord_copy, DEFAULT_CONFIG, include_deps=True)
    cres = write_card_author_data(coord_copy, "CoordManualAuthor", DEFAULT_CONFIG)
    assert cres["written"] is True
    after_c = inspect_card(coord_copy, DEFAULT_CONFIG, include_deps=True)
    assert after_c["author"] == "CoordManualAuthor"
    assert set(after_c["mod_ids"]) == set(orig_c["mod_ids"])
