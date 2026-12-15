"""配置管理：路径、作者归一化、下载源与安全策略。"""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
RUNTIME_DIR = APP_DIR / "runtime"
MANUAL_LINKS_PATH = APP_DIR / "manual_links.json"
VENDOR_KKTOOLS = APP_DIR / "vendor" / "kktools"

DEFAULT_CONFIG: dict[str, Any] = {
    "paths": {
        "game_root": "",
        "chara_female_dir": "",
        "chara_male_dir": "",
        "coordinate_dir": "",
        "scene_dir": "",
        "mods_root": "",
        "mods_import_target": "",
        "backup_root": str(RUNTIME_DIR / "backups"),
    },
    "authors": {
        "fallback_dir": "_未分类",
        "aliases": {
            "screwthisnoise": "screwthisnoise",
            "animal42069": "animal42069",
            "月": "Yue",
            "yue_": "Yue",
        },
        "invalid_values": ["dddddddddd", "ddddddd", "test", "temp"],
        "max_author_len": 80,
    },
    "sources": [
        {
            "name": "betterrepack",
            "type": "apaxy",
            "base_url": "https://sideload2.betterrepack.com/download/KKEC/",
            "enabled": True,
            "max_depth": 3,
            "max_index_pages": 90,
            "timeout": 15,
            "cache_ttl_hours": 24,
        },
        {
            "name": "kkarchive",
            "type": "kkarchive",
            "index_url": "https://koikatsucards.com/zh-CN/mod_library",
            "enabled": True,
            "timeout": 20,
            "workers": 5,
            "max_pages": 0,
            "cache_ttl_hours": 24,
        },
    ],
    "download": {
        "deadline": 120,
        "timeout": 20,
        "max_bytes": 209715200,
        "retries": 1,
        "workers": 4,
        "match_policy": "guid",
    },
    "safety": {
        "never_overwrite": True,
    },
    "ui": {
        "theme": "light",
        "include_scenes_in_missing": False,
        "include_scenes_in_gallery": True,
    },
}

_CFG_LOCK = threading.RLock()


def deep_merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """递归合并配置字典，不修改入参。"""
    out = copy.deepcopy(base)
    if not override:
        return out
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _enforce_safety(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg.setdefault("safety", {})["never_overwrite"] = True
    return cfg


def load_config(path: Path | None = None) -> dict[str, Any]:
    """加载配置；首次运行自动写入 config.json。"""
    target = Path(path) if path else CONFIG_PATH
    with _CFG_LOCK:
        if not target.is_file():
            cfg = _enforce_safety(copy.deepcopy(DEFAULT_CONFIG))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            return cfg
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"配置文件格式非法：{target}")
        return _enforce_safety(deep_merge(DEFAULT_CONFIG, raw))


def save_config(cfg: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """合并默认值、强制安全约束并持久化写入。"""
    target = Path(path) if path else CONFIG_PATH
    with _CFG_LOCK:
        merged = _enforce_safety(deep_merge(DEFAULT_CONFIG, cfg))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        return merged
