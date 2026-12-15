"""测试公共夹具：确保包路径可用，并提供零外部依赖的合成 KKS/KK 卡片生成器。"""
from __future__ import annotations

import io
import os
import struct
import sys
from pathlib import Path

import msgpack
from PIL import Image

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def get_real_game_dir() -> Path | None:
    raw = os.environ.get("KKS_GAME_DIR", "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_dir() else None


def has_real_game_dir() -> bool:
    g = get_real_game_dir()
    return bool(g and (g / "UserData").is_dir())


def _png_bytes(color: tuple[int, int, int] = (96, 144, 192), size: tuple[int, int] = (16, 16)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _lp(b: bytes) -> bytes:
    """C# BinaryWriter 7-bit length-prefixed string bytes (short strings < 128 bytes)."""
    assert len(b) < 128
    return bytes([len(b)]) + b


def make_synthetic_chara_card(
    dst: Path,
    *,
    sex: int = 1,
    author: str | None = "DemoAuthor",
    mod_guids: tuple[str, ...] = ("demo.hair.mod",),
    firstname: str = "Demo",
    lastname: str = "Card",
    game: str = "KKS",
) -> Path:
    """生成可通过 kkloader / kktools_core / parsers / converter 完整解析的合成角色卡。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    thumb = _png_bytes((110, 150, 210) if sex == 1 else (90, 120, 160))
    face = _png_bytes((220, 180, 160))

    header_str = "【KoiKatuCharaSun】" if game.upper() == "KKS" else "【KoiKatuChara】"
    param_ver = "0.0.6" if game.upper() == "KKS" else "0.0.5"

    blocks_meta: list[dict[str, object]] = []
    blocks_bytes = bytearray()

    def add_block(name: str, ver: str, payload: bytes) -> None:
        pos = len(blocks_bytes)
        blocks_bytes.extend(payload)
        blocks_meta.append({"name": name, "version": ver, "pos": pos, "size": len(payload)})

    add_block(
        "Parameter",
        param_ver,
        msgpack.packb(
            {
                "sex": sex,
                "lastname": lastname,
                "firstname": firstname,
                "nickname": "",
                "version": param_ver,
            },
            use_bin_type=True,
        ),
    )

    kkex: dict[str, object] = {}
    if author:
        kkex["marco.authordata"] = [1, {"Authors": msgpack.packb([author], use_bin_type=True)}]
    if mod_guids:
        kkex["com.bepis.sideloader.universalautoresolver"] = [
            1,
            {"info": [{"ModID": g, "Slot": idx} for idx, g in enumerate(mod_guids)]},
        ]
    add_block("KKEx", "3", msgpack.packb(kkex, use_bin_type=True))

    info_bytes = msgpack.packb({"lstInfo": blocks_meta}, use_bin_type=True)
    raw = (
        thumb
        + struct.pack("<i", 100)
        + _lp(header_str.encode("utf-8"))
        + _lp(b"0.0.0")
        + struct.pack("<i", len(face))
        + face
        + struct.pack("<i", len(info_bytes))
        + info_bytes
        + struct.pack("<q", len(blocks_bytes))
        + bytes(blocks_bytes)
    )
    dst.write_bytes(raw)
    return dst


def make_synthetic_coordinate_card(
    dst: Path,
    *,
    author: str | None = "DemoAuthor",
    mod_guids: tuple[str, ...] = ("demo.coord.mod",),
    name: str = "DemoCoord",
    game: str = "KKS",
) -> Path:
    """生成带尾部 KKEx 的合成服装卡，支持依赖提取与作者写回测试。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    thumb = _png_bytes((180, 140, 200))
    marker = "【KoiKatuClothesSun】" if game.upper() == "KKS" else "【KoiKatuClothes】"
    body = msgpack.packb({"clothes": []}, use_bin_type=True)

    kkex: dict[str, object] = {}
    if author:
        kkex["marco.authordata"] = [1, {"Authors": msgpack.packb([author], use_bin_type=True)}]
    if mod_guids:
        kkex["com.bepis.sideloader.universalautoresolver"] = [
            1,
            {"info": [{"ModID": g, "Slot": idx} for idx, g in enumerate(mod_guids)]},
        ]
    kkex_raw = msgpack.packb(kkex, use_bin_type=True)

    raw = (
        thumb
        + struct.pack("<i", 100)
        + _lp(marker.encode("utf-8"))
        + _lp(b"0.0.0")
        + _lp(name.encode("utf-8"))
        + struct.pack("<i", len(body))
        + body
        + _lp(b"KKEx")
        + struct.pack("<ii", 3, len(kkex_raw))
        + kkex_raw
    )
    dst.write_bytes(raw)
    return dst
