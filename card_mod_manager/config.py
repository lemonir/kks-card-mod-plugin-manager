"""配置管理：路径、作者归一化、下载源与安全策略。"""
from __future__ import annotations

import copy
import ctypes
import json
import locale
import os
import sys
import threading
from pathlib import Path
from typing import Any

SUPPORTED_LANGUAGES: tuple[str, ...] = ("zh-CN", "zh-TW", "en", "ja")
LANGUAGE_PREFS: tuple[str, ...] = ("auto", "zh-CN", "zh-TW", "en", "ja")

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))


def resolve_runtime_roots(
    *,
    frozen: bool | None = None,
    meipass: str | Path | None = None,
    executable: str | Path | None = None,
    module_file: str | Path | None = None,
) -> tuple[Path, Path]:
    """解析只读打包资源目录 (BUNDLE_DIR) 与可写数据目录 (DATA_DIR)。

    - 源码 / venv 模式：两者均指向 card_mod_manager/，完全兼容既有目录结构。
    - PyInstaller --onedir 冻结模式：
      * BUNDLE_DIR = <sys._MEIPASS>/card_mod_manager（只读静态资源：web/、vendor/、内置目录）
      * DATA_DIR   = Path(sys.executable).resolve().parent（config.json、runtime/ 严格留在 .exe 同目录，绝不写入 %LOCALAPPDATA%/%TEMP%）
    """
    is_frozen = IS_FROZEN if frozen is None else bool(frozen)
    if is_frozen:
        exe_dir = Path(executable if executable is not None else sys.executable).resolve().parent
        raw_mei = meipass if meipass is not None else getattr(sys, "_MEIPASS", None)
        if raw_mei:
            mei_root = Path(raw_mei).resolve()
            bundle_dir = mei_root / "card_mod_manager"
            if not bundle_dir.is_dir():
                bundle_dir = mei_root
        else:
            bundle_dir = exe_dir
        return bundle_dir, exe_dir
    src_dir = Path(module_file if module_file is not None else __file__).resolve().parent
    return src_dir, src_dir


def ensure_writable_data_dir(data_dir: Path | None = None) -> Path:
    """校验数据目录可写；冻结模式下若解压在只读目录直接报错，绝不静默回退 %LOCALAPPDATA%。"""
    target = Path(data_dir) if data_dir is not None else DATA_DIR
    probe = target / f".write_probe_{os.getpid()}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
    except OSError as exc:
        raise PermissionError(
            f"程序目录不可写：{target}。请将 KKS Studio Desk 解压或移动到可写目录（例如 D:\\KKS-Studio-Desk）后重试，"
            f"本工具不会向 %LOCALAPPDATA% 写入额外数据。原始错误：{exc}"
        ) from exc
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
    return target


BUNDLE_DIR, DATA_DIR = resolve_runtime_roots()
APP_DIR = BUNDLE_DIR
WEB_DIR = BUNDLE_DIR / "web"
CONFIG_PATH = DATA_DIR / "config.json"
RUNTIME_DIR = DATA_DIR / "runtime"
BUNDLED_MANUAL_LINKS_PATH = BUNDLE_DIR / "manual_links.json"
MANUAL_LINKS_PATH = DATA_DIR / "manual_links.json"
PLUGIN_CATALOG_PATH = (
    DATA_DIR / "plugin_catalog.json"
    if (DATA_DIR / "plugin_catalog.json").is_file()
    else (BUNDLE_DIR / "plugin_catalog.json")
)
PLUGIN_LINKS_PATH = RUNTIME_DIR / "plugin_links.json"
VENDOR_KKTOOLS = BUNDLE_DIR / "vendor" / "kktools"


def temp_root() -> Path:
    """内部临时工作目录：统一收口到 runtime/tmp，绝不向系统 %TEMP% 散落残留文件。"""
    d = RUNTIME_DIR / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d

DEFAULT_CONFIG: dict[str, Any] = {
    "paths": {
        "game_root": "",
        "chara_female_dir": "",
        "chara_male_dir": "",
        "coordinate_dir": "",
        "scene_dir": "",
        "mods_root": "",
        "mods_import_target": "",
        "bepinex_root": "",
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
    "plugins": {
        "github_token": "",
        "http_proxy": "",
        "request_timeout": 20,
        "download_timeout": 180,
        "include_prerelease": False,
        "preferred_asset_keywords": ["KKS", "KoikatsuSunshine", "Sunshine"],
        "exclude_asset_keywords": ["KK_", "EC_", "HS2", "AI_", "PH_", "HoneySelect", "EmotionCreators", "BepInEx5_x86"],
        "bepinex_backup_excludes": [
            "*.log",
            "*.log.*",
            "*.tmp",
            "*.temp",
            "*.bak",
            "*.old",
            "*.dmp",
            "*.crash",
            "crash*",
            "ErrorLog*",
            "cache/",
            "Cache/",
            "Thumbs.db",
            "desktop.ini",
        ],
        "game_processes": ["KoikatsuSunshine.exe", "CharaStudio.exe", "KoikatsuSunshine_VR.exe"],
    },
    "backups": {
        "auto_cleanup_enabled": True,
        "auto_cleanup_on_startup": True,
        "retention_days": 30,
    },
    "danger": {
        "permanent_delete_backups": False,
        "allow_plugin_downgrade": False,
        "skip_game_process_check": False,
        "skip_pre_update_backup": False,
        "allow_clean_external_backups": False,
    },
    "ui": {
        "theme": "light",
        "language": "auto",
        "include_scenes_in_missing": False,
        "include_scenes_in_gallery": True,
    },
    "debug": {
        "enabled": False,
        "log_level": "INFO",
        "log_http_requests": True,
        "log_frontend_events": True,
        "capture_console": False,
        "max_file_mb": 5,
        "backup_count": 5,
        "sanitize_exports": True,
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
    backups_cfg = cfg.setdefault("backups", {})
    try:
        backups_cfg["retention_days"] = max(0, int(backups_cfg.get("retention_days", 30)))
    except (TypeError, ValueError):
        backups_cfg["retention_days"] = 30
    plugins_cfg = cfg.setdefault("plugins", {})
    try:
        plugins_cfg["request_timeout"] = max(5, int(plugins_cfg.get("request_timeout", 20)))
    except (TypeError, ValueError):
        plugins_cfg["request_timeout"] = 20
    try:
        plugins_cfg["download_timeout"] = max(15, int(plugins_cfg.get("download_timeout", 180)))
    except (TypeError, ValueError):
        plugins_cfg["download_timeout"] = 180
    ui_cfg = cfg.setdefault("ui", {})
    lang_raw = str(ui_cfg.get("language") or "auto").strip()
    if lang_raw not in LANGUAGE_PREFS:
        lang_raw = "auto"
    ui_cfg["language"] = lang_raw
    debug_cfg = cfg.setdefault("debug", {})
    debug_cfg["enabled"] = bool(debug_cfg.get("enabled", False))
    lvl = str(debug_cfg.get("log_level") or "INFO").strip().upper()
    if lvl not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        lvl = "INFO"
    debug_cfg["log_level"] = lvl
    debug_cfg["log_http_requests"] = bool(debug_cfg.get("log_http_requests", True))
    debug_cfg["log_frontend_events"] = bool(debug_cfg.get("log_frontend_events", True))
    debug_cfg["capture_console"] = bool(debug_cfg.get("capture_console", False))
    debug_cfg["sanitize_exports"] = bool(debug_cfg.get("sanitize_exports", True))
    try:
        debug_cfg["max_file_mb"] = min(50, max(1, int(debug_cfg.get("max_file_mb", 5))))
    except (TypeError, ValueError):
        debug_cfg["max_file_mb"] = 5
    try:
        debug_cfg["backup_count"] = min(20, max(1, int(debug_cfg.get("backup_count", 5))))
    except (TypeError, ValueError):
        debug_cfg["backup_count"] = 5
    return cfg


def normalize_language_code(raw: str | None) -> str:
    """将系统或浏览器语言标签归一化为 zh-CN / zh-TW / en / ja。"""
    s = str(raw or "").strip().replace("_", "-").lower()
    if not s:
        return "en"
    primary = s.split("-", 1)[0]
    if primary == "zh" or "chinese" in s:
        if any(tok in s for tok in ("hant", "-tw", "-hk", "-mo", "traditional", "taiwan", "hong kong", "macau")):
            return "zh-TW"
        return "zh-CN"
    if primary in ("ja", "jpn") or "japanese" in s:
        return "ja"
    return "en"


def detect_os_language() -> str:
    """检测当前操作系统界面语言，返回 zh-CN / zh-TW / en / ja。"""
    if sys.platform == "win32":
        try:
            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = lcid & 0x03FF
            if primary == 0x04:  # LANG_CHINESE
                if lcid in (0x0404, 0x0C04, 0x1404, 0x7C04):
                    return "zh-TW"
                return "zh-CN"
            if primary == 0x11:  # LANG_JAPANESE
                return "ja"
            return "en"
        except Exception:
            pass
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = os.environ.get(env_key)
        if val:
            return normalize_language_code(val.split(":", 1)[0].split(".", 1)[0])
    try:
        loc = locale.getlocale()[0]
        if loc:
            return normalize_language_code(loc)
    except Exception:
        pass
    return "en"


def resolve_bepinex_root(cfg: dict[str, Any]) -> Path | None:
    """解析 BepInEx 根目录：优先 paths.bepinex_root，否则从 game_root/BepInEx 推导。"""
    paths = cfg.get("paths") or {}
    raw_bep = str(paths.get("bepinex_root") or "").strip()
    if raw_bep:
        return Path(raw_bep)
    raw_game = str(paths.get("game_root") or "").strip()
    if raw_game:
        return Path(raw_game) / "BepInEx"
    return None


def derive_paths_from_game_root(game_root: str) -> dict[str, str]:
    """根据游戏根目录一键推导常用子目录路径。"""
    raw = (game_root or "").strip()
    if not raw:
        return {}
    root = Path(raw)
    return {
        "game_root": str(root),
        "chara_female_dir": str(root / "UserData" / "chara" / "female"),
        "chara_male_dir": str(root / "UserData" / "chara" / "male"),
        "coordinate_dir": str(root / "UserData" / "coordinate"),
        "scene_dir": str(root / "UserData" / "studio" / "scene"),
        "mods_root": str(root / "mods"),
        "mods_import_target": str(root / "mods" / "MyMods" / "chara"),
        "bepinex_root": str(root / "BepInEx"),
    }


def validate_paths(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """校验各配置路径是否存在且为目录。"""
    paths = cfg.get("paths") or {}
    keys = (
        "game_root",
        "chara_female_dir",
        "chara_male_dir",
        "coordinate_dir",
        "scene_dir",
        "mods_root",
        "mods_import_target",
        "bepinex_root",
        "backup_root",
    )
    out: dict[str, dict[str, Any]] = {}
    for k in keys:
        raw = str(paths.get(k) or "").strip()
        eff = raw
        if k == "bepinex_root" and not raw:
            resolved = resolve_bepinex_root(cfg)
            eff = str(resolved) if resolved else ""
        if eff:
            p = Path(eff)
            exists = p.exists()
            is_dir = p.is_dir()
        else:
            exists = False
            is_dir = False
        out[k] = {
            "path": raw,
            "effective_path": eff,
            "exists": exists,
            "is_dir": is_dir,
            "derived": k == "bepinex_root" and not raw and bool(eff),
        }
    return out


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
