"""v2.1.0 插件管理、备份中心、插件导入与设置 API 全面测试（隔离于 tmp_path）。"""
from __future__ import annotations

import copy
import datetime as dt
import io
import json
import os
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from card_mod_manager import backups, importer, plugins, safety
from card_mod_manager.config import DEFAULT_CONFIG, derive_paths_from_game_root, save_config
from card_mod_manager.index_db import IndexDB
from card_mod_manager.server import create_app


def make_synthetic_dll(
    path: Path,
    *,
    file_version: str = "1.2.3.0",
    product_name: str = "DemoPlugin",
    company: str = "DemoAuthor",
    github_url: str = "",
    github_utf16: bool = False,
    is_plugin_marker: bool = True,
    fixed_version: tuple[int, int, int, int] | None = None,
) -> Path:
    """构造最小有效 PE/DLL 夹具（MZ 头 + VS_FIXEDFILEINFO + UTF-16LE 版本字串 + 可选内嵌 GitHub URL）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(b"MZ" + b"\x00" * 126)

    if fixed_version:
        v1, v2, v3, v4 = fixed_version
        ms = ((v1 & 0xFFFF) << 16) | (v2 & 0xFFFF)
        ls = ((v3 & 0xFFFF) << 16) | (v4 & 0xFFFF)
        buf.extend(b"\xbd\x04\xef\xfe")
        buf.extend(struct.pack("<III", 0x00010000, ms, ls))
        buf.extend(b"\x00" * 16)

    def _add_kv(k: str, v: str) -> None:
        buf.extend((k + "\x00").encode("utf-16-le"))
        buf.extend(b"\x00\x00")
        buf.extend((v + "\x00").encode("utf-16-le"))
        buf.extend(b"\x00\x00")

    if file_version:
        _add_kv("FileVersion", file_version)
    if product_name:
        _add_kv("ProductName", product_name)
    if company:
        _add_kv("CompanyName", company)
    if is_plugin_marker:
        buf.extend(b"\x00BaseUnityPlugin\x00BepInPlugin\x00")
    if github_url:
        if github_utf16:
            buf.extend(b"\x00\x00" + github_url.encode("utf-16-le") + b"\x00\x00")
        else:
            buf.extend(b"\x00" + github_url.encode("ascii") + b"\x00")

    path.write_bytes(bytes(buf))
    return path


def _make_env(tmp_path: Path, *, run_startup_cleanup: bool = False) -> tuple[TestClient, dict[str, Any], Path, Path, Path]:
    game_root = tmp_path / "game"
    bep_root = game_root / "BepInEx"
    (bep_root / "plugins").mkdir(parents=True, exist_ok=True)
    (bep_root / "patchers").mkdir(parents=True, exist_ok=True)
    (bep_root / "config").mkdir(parents=True, exist_ok=True)

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    derived = derive_paths_from_game_root(str(game_root))
    cfg["paths"].update(derived)
    cfg["paths"]["backup_root"] = str(tmp_path / "backups")
    for k in ("chara_female_dir", "chara_male_dir", "coordinate_dir", "scene_dir", "mods_import_target", "backup_root"):
        Path(cfg["paths"][k]).mkdir(parents=True, exist_ok=True)

    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)
    db = IndexDB(tmp_path / "index.sqlite")
    pl_path = tmp_path / "plugin_links.json"
    pc_path = tmp_path / "plugin_cache.json"
    app = create_app(
        cfg_path=cfg_path,
        db=db,
        manual_links_path=tmp_path / "manual_links.json",
        run_startup_cleanup=run_startup_cleanup,
        plugin_links_path=pl_path,
        plugin_cache_path=pc_path,
        logs_dir=tmp_path / "logs",
    )
    return TestClient(app), cfg, cfg_path, pl_path, pc_path


def _wait_job(client: TestClient, job_id: str) -> dict[str, Any]:
    with client.stream("GET", f"/api/jobs/{job_id}/events") as sse:
        _ = "".join(sse.iter_text())
    res = client.get(f"/api/jobs/{job_id}/result")
    assert res.status_code == 200
    payload = res.json()
    return payload


class _FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None):
        self._bio = io.BytesIO(body)
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_pe_inspect_and_three_tier_repo_resolution(tmp_path: Path):
    """验证 PE 元数据解析、内嵌 GitHub URL（ASCII + UTF-16LE）、依赖库过滤与三级仓库优先级。"""
    p_ascii = make_synthetic_dll(
        tmp_path / "plugins" / "CoolPlugin.dll",
        file_version="2.4.1.0",
        product_name="Cool Plugin",
        company="ModderA",
        github_url="https://github.com/ModderA/CoolPlugin",
    )
    p_u16 = make_synthetic_dll(
        tmp_path / "plugins" / "Utf16Plugin.dll",
        file_version="",
        fixed_version=(3, 1, 0, 5),
        product_name="UTF16 Plugin",
        github_url="https://github.com/ModderB/Utf16Plugin",
        github_utf16=True,
    )
    p_lib = make_synthetic_dll(
        tmp_path / "plugins" / "libs" / "Newtonsoft.Json.dll",
        file_version="13.0.1",
        product_name="Json.NET",
        github_url="https://github.com/JamesNK/Newtonsoft.Json",
        is_plugin_marker=False,
    )

    info_a = plugins.inspect_plugin_dll(p_ascii)
    assert info_a["is_pe"] is True
    assert info_a["version"] == "2.4.1.0"
    assert info_a["display_name"] == "Cool Plugin"
    assert info_a["embedded_repo_slug"] == "ModderA/CoolPlugin"
    assert info_a["is_library"] is False

    info_u16 = plugins.inspect_plugin_dll(p_u16)
    assert info_u16["version"] == "3.1.0.5"
    assert info_u16["embedded_repo_slug"] == "ModderB/Utf16Plugin"

    info_lib = plugins.inspect_plugin_dll(p_lib)
    assert info_lib["is_library"] is True
    assert info_lib["embedded_repo_slug"] == ""  # 框架作者应被过滤

    # 三级优先级：user > embedded > catalog
    links_path = tmp_path / "plugin_links.json"
    slug, _url, src = plugins.resolve_plugin_repo(
        "plugins/KKS_MaterialEditor.dll",
        "KKS_MaterialEditor.dll",
        embedded_slug="",
        links=plugins.load_plugin_links(links_path),
    )
    assert src == "catalog" and slug.lower() == "illusionmods/kk_plugins"

    slug2, _url2, src2 = plugins.resolve_plugin_repo(
        "plugins/KKS_MaterialEditor.dll",
        "KKS_MaterialEditor.dll",
        embedded_slug="CustomOwner/CustomME",
        links=plugins.load_plugin_links(links_path),
    )
    assert src2 == "embedded" and slug2 == "CustomOwner/CustomME"

    plugins.set_plugin_repo_link("plugins/KKS_MaterialEditor.dll", "https://github.com/UserFork/MEFork", path=links_path)
    slug3, _url3, src3 = plugins.resolve_plugin_repo(
        "plugins/KKS_MaterialEditor.dll",
        "KKS_MaterialEditor.dll",
        embedded_slug="CustomOwner/CustomME",
        links=plugins.load_plugin_links(links_path),
    )
    assert src3 == "user" and slug3 == "UserFork/MEFork"


def test_plugin_scan_manual_check_safe_update_and_toggle(tmp_path: Path, monkeypatch):
    """端到端验证插件扫描、手动检查更新(ETag/限额)、排垃圾备份+防降级+保留配置更新与启停。"""
    client, cfg, _cfg_path, pl_path, pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])

    # 本地插件：一个旧版主插件 + 一个高版本受保护插件（如 MaterialEditor 5.0）+ 依赖库 + 配置 + 垃圾文件
    make_synthetic_dll(
        bep_root / "plugins" / "DemoMod.dll",
        file_version="1.0.0",
        product_name="DemoMod",
        github_url="https://github.com/DemoOrg/DemoMod",
    )
    make_synthetic_dll(
        bep_root / "plugins" / "ProtectedHigh.dll",
        file_version="5.0.0",
        product_name="ProtectedHigh",
        github_url="https://github.com/DemoOrg/DemoMod",
    )
    make_synthetic_dll(
        bep_root / "plugins" / "libs" / "System.Helper.dll",
        file_version="1.0.0",
        product_name="Helper",
        is_plugin_marker=False,
    )
    (bep_root / "config" / "DemoMod.cfg").write_text("user_setting = keep_me\n", encoding="utf-8")
    (bep_root / "LogOutput.log").write_text("HUGE LOG NOISE" * 100, encoding="utf-8")
    (bep_root / "cache").mkdir(parents=True, exist_ok=True)
    (bep_root / "cache" / "junk.bin").write_bytes(b"X" * 2048)

    # 1. 纯离线扫描（默认过滤依赖库）
    r_scan = client.get("/api/plugins")
    assert r_scan.status_code == 200
    sdata = r_scan.json()
    assert sdata["summary"]["total_dlls"] == 2
    assert sdata["summary"]["library_dlls"] == 1
    assert len(sdata["repos"]) == 1
    assert sdata["repos"][0]["repo_slug"] == "DemoOrg/DemoMod"

    r_scan_libs = client.get("/api/plugins?include_libs=true")
    assert r_scan_libs.json()["summary"]["total_dlls"] == 3

    # 2. 构造更新包 ZIP（DemoMod 升级 1.0 -> 2.0，ProtectedHigh 试图降级 5.0 -> 4.1，含 config/DemoMod.cfg）
    upd_zip_path = tmp_path / "release_kks.zip"
    tmp_pkg = tmp_path / "pkg_src"
    make_synthetic_dll(tmp_pkg / "DemoMod.dll", file_version="2.0.0", product_name="DemoMod")
    make_synthetic_dll(tmp_pkg / "ProtectedHigh.dll", file_version="4.1.0", product_name="ProtectedHigh")
    with zipfile.ZipFile(upd_zip_path, "w") as z:
        z.write(tmp_pkg / "DemoMod.dll", "BepInEx/plugins/DemoMod.dll")
        z.write(tmp_pkg / "ProtectedHigh.dll", "BepInEx/plugins/ProtectedHigh.dll")
        z.writestr("BepInEx/config/DemoMod.cfg", "default_setting = overwrite_attempt\n")
        z.writestr("BepInEx/plugins/NewHelper.txt", "extra_asset")
    upd_zip_bytes = upd_zip_path.read_bytes()

    api_calls: list[str] = []

    class FakeOpener:
        def open(self, req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            api_calls.append(url)
            if "api.github.com/repos/DemoOrg/DemoMod/releases/latest" in url:
                if req.get_header("If-none-match") == 'W/"etag-v2"':
                    import urllib.error
                    raise urllib.error.HTTPError(url, 304, "Not Modified", {"X-RateLimit-Remaining": "59", "X-RateLimit-Limit": "60"}, None)
                rel = {
                    "tag_name": "v2.0.0",
                    "name": "Release 2.0.0",
                    "html_url": "https://github.com/DemoOrg/DemoMod/releases/tag/v2.0.0",
                    "published_at": "2026-12-16T00:00:00Z",
                    "body": "Changelog line",
                    "assets": [
                        {"name": "DemoMod_KK_v2.0.0.zip", "browser_download_url": "https://dl.example/kk.zip", "size": 100},
                        {"name": "DemoMod_KKS_v2.0.0.zip", "browser_download_url": "https://dl.example/kks.zip", "size": len(upd_zip_bytes)},
                    ],
                }
                return _FakeResponse(
                    json.dumps(rel).encode("utf-8"),
                    headers={"ETag": 'W/"etag-v2"', "X-RateLimit-Remaining": "59", "X-RateLimit-Limit": "60"},
                )
            if url == "https://dl.example/kks.zip":
                return _FakeResponse(upd_zip_bytes, headers={"Content-Length": str(len(upd_zip_bytes))})
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(plugins, "_build_opener", lambda _cfg: FakeOpener())
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: [])

    # 3. 手动检查更新（第一次 200，第二次命中 ETag 304）
    chk_job = client.post("/api/plugins/check-updates", json={}).json()["job_id"]
    chk_res = _wait_job(client, chk_job)["result"]
    assert chk_res["checked_count"] == 1
    assert chk_res["rate_limit"]["remaining"] == 59
    assets = chk_res["results"][0]["assets"]
    assert assets[0]["name"] == "DemoMod_KKS_v2.0.0.zip" and assets[0]["recommended"] is True

    chk_job2 = client.post("/api/plugins/check-updates", json={"repo_slugs": ["DemoOrg/DemoMod"]}).json()["job_id"]
    chk_res2 = _wait_job(client, chk_job2)["result"]
    assert chk_res2["results"][0]["status"] == "not_modified"

    # 4. 执行安全更新：先精简备份 BepInEx，再升级 DemoMod，防降级跳过 ProtectedHigh，保留 config，默认不擅自安装新文件
    upd_job = client.post("/api/plugins/update", json={"repo_slug": "DemoOrg/DemoMod"}).json()["job_id"]
    upd_res = _wait_job(client, upd_job)["result"]
    assert "plugins/DemoMod.dll" in upd_res["updated_files"]
    assert upd_res["added_files"] == []
    assert "plugins/NewHelper.txt" in upd_res["skipped_new_files"]
    assert not (bep_root / "plugins" / "NewHelper.txt").exists()
    assert "config/DemoMod.cfg" in upd_res["preserved_configs"]
    assert len(upd_res["skipped_downgrades"]) == 1
    assert upd_res["skipped_downgrades"][0]["rel_path"] == "plugins/ProtectedHigh.dll"
    assert plugins.inspect_plugin_dll(bep_root / "plugins" / "DemoMod.dll")["version"] == "2.0.0"
    assert plugins.inspect_plugin_dll(bep_root / "plugins" / "ProtectedHigh.dll")["version"] == "5.0.0"
    assert "keep_me" in (bep_root / "config" / "DemoMod.cfg").read_text(encoding="utf-8")

    # 验证排垃圾备份排除了 LogOutput.log 和 cache/
    bak_sess = Path(upd_res["backup_session"])
    assert (bak_sess / ".cmm_backup.json").is_file()
    assert (bak_sess / "BepInEx" / "plugins" / "DemoMod.dll").is_file()
    assert not (bak_sess / "BepInEx" / "LogOutput.log").exists()
    assert not (bak_sess / "BepInEx" / "cache").exists()
    assert upd_res["backup_stats"]["excluded_files"] >= 2

    # 5. 插件禁用 / 启用切换
    t_off = client.post("/api/plugins/toggle", json={"rel_path": "plugins/DemoMod.dll", "enabled": False})
    assert t_off.status_code == 200
    assert (bep_root / "plugins" / "DemoMod.dll.disabled").is_file()
    t_on = client.post("/api/plugins/toggle", json={"rel_path": "plugins/DemoMod.dll.disabled", "enabled": True})
    assert t_on.status_code == 200
    assert (bep_root / "plugins" / "DemoMod.dll").is_file()

    # 6. 进程运行拦截
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: ["CharaStudio.exe"])
    t_blocked = client.post("/api/plugins/toggle", json={"rel_path": "plugins/DemoMod.dll", "enabled": False})
    assert t_blocked.status_code == 400
    assert t_blocked.json()["code"] == "game_running"


def test_plugin_import_and_github_repo_binding(tmp_path: Path, monkeypatch):
    """验证一键导入页支持 BepInEx 压缩包/散落 DLL、行内绑定 GitHub 地址与 GitHub 导入接口。"""
    client, cfg, _cfg_path, pl_path, _pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])
    monkeypatch.setattr(importer, "detect_running_processes", lambda _procs: [])
    monkeypatch.setattr(plugins, "PLUGIN_LINKS_PATH", pl_path)

    # 构造含 BepInEx 结构的插件压缩包
    src_dll = make_synthetic_dll(tmp_path / "src" / "AwesomePlugin.dll", file_version="1.5.0", product_name="Awesome")
    arc = tmp_path / "AwesomePlugin_KKS.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.write(src_dll, "BepInEx/plugins/Awesome/AwesomePlugin.dll")
        z.writestr("BepInEx/plugins/Awesome/data.txt", "companion")

    prev = client.post("/api/import/preview-sync", json={"paths": [str(arc)]})
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["summary"]["plugin"] == 1
    pit = pdata["items"][0]
    assert pit["kind"] == "plugin"
    assert pit["plugin_rel_path"] == "plugins/Awesome/AwesomePlugin.dll"
    assert len(pit["bundle_files"]) == 1

    # 确认导入同时绑定 GitHub 地址
    app_job = client.post(
        "/api/import/apply",
        json={
            "session_id": pdata["session_id"],
            "decisions": [
                {
                    "id": pit["id"],
                    "selected": True,
                    "plugin_rel_path": pit["plugin_rel_path"],
                    "repo_url": "https://github.com/TestOrg/AwesomePlugin",
                }
            ],
        },
    ).json()["job_id"]
    app_res = _wait_job(client, app_job)["result"]
    assert app_res["imported_count"] == 1
    assert len(app_res["bound_links"]) == 1
    assert (bep_root / "plugins" / "Awesome" / "AwesomePlugin.dll").is_file()
    assert (bep_root / "plugins" / "Awesome" / "data.txt").is_file()

    # 扫描本地插件应自动识别已绑定的 GitHub 仓库
    scan = client.get("/api/plugins").json()
    assert any(r["repo_slug"] == "TestOrg/AwesomePlugin" for r in scan["repos"])


def test_backups_lifecycle_cleanup_and_restore(tmp_path: Path, monkeypatch):
    """验证备份中心：托管 vs 外部区分、加锁保护、30天回收站清理与一键还原。"""
    client, cfg, cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    backup_root = Path(cfg["paths"]["backup_root"])
    bep_root = Path(cfg["paths"]["bepinex_root"])
    monkeypatch.setattr(backups, "detect_running_processes", lambda _procs: [])

    # 当前 BepInEx 状态
    (bep_root / "plugins" / "Current.dll").write_bytes(b"MZ" + b"NEW_VER" * 16)

    # 1. 创建一份 45 天前的未加锁托管快照、一份 45 天前的已加锁托管快照、一份 60 天前的外部目录
    old_ts = (dt.datetime.now() - dt.timedelta(days=45)).isoformat(timespec="seconds")
    exp_dir = backup_root / "2026-01-01_CardModManager_bepinex_old_010101"
    (exp_dir / "BepInEx" / "plugins").mkdir(parents=True, exist_ok=True)
    (exp_dir / "BepInEx" / "plugins" / "Current.dll").write_bytes(b"MZ" + b"OLD_VER" * 16)
    safety.write_backup_meta(exp_dir, {"kind": "bepinex_snapshot", "created_at": old_ts, "pinned": False, "summary": "旧快照"})

    pin_dir = backup_root / "2026-01-02_CardModManager_bepinex_pinned_010101"
    (pin_dir / "BepInEx" / "plugins").mkdir(parents=True, exist_ok=True)
    (pin_dir / "BepInEx" / "plugins" / "Pinned.dll").write_bytes(b"MZ" + b"PIN" * 16)
    safety.write_backup_meta(pin_dir, {"kind": "bepinex_snapshot", "created_at": old_ts, "pinned": True, "summary": "加锁快照"})

    ext_dir = backup_root / "my_manual_backup_2025"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "note.txt").write_text("important manual backup", encoding="utf-8")
    old_epoch = (dt.datetime.now() - dt.timedelta(days=60)).timestamp()
    os.utime(ext_dir, (old_epoch, old_epoch))

    # 列表统计
    lst = client.get("/api/backups").json()
    assert lst["summary"]["total_count"] == 3
    assert lst["summary"]["managed_count"] == 2
    assert lst["summary"]["external_count"] == 1
    assert lst["summary"]["pinned_count"] == 1
    assert lst["summary"]["expired_count"] == 1

    # 详情接口
    det = client.get(f"/api/backups/{exp_dir.name}").json()
    assert det["restorable_kind"] == "bepinex_snapshot"
    assert len(det["files"]) >= 1

    # 外部目录默认禁止删除
    del_ext = client.delete(f"/api/backups/{ext_dir.name}")
    assert del_ext.status_code == 400 and del_ext.json()["code"] == "external_backup_protected"

    # 已加锁备份禁止删除
    del_pin = client.delete(f"/api/backups/{pin_dir.name}")
    assert del_pin.status_code == 400 and del_pin.json()["code"] == "backup_pinned"

    # 一键还原 BepInEx 快照（应先生成 bepinex_pre_restore 快照，再恢复旧版 Current.dll）
    r_job = client.post(f"/api/backups/{exp_dir.name}/restore").json()["job_id"]
    r_res = _wait_job(client, r_job)["result"]
    assert r_res["kind"] == "bepinex_snapshot"
    assert Path(r_res["pre_restore_session"]).is_dir()
    assert b"OLD_VER" in (bep_root / "plugins" / "Current.dll").read_bytes()
    assert b"NEW_VER" in (Path(r_res["pre_restore_session"]) / "BepInEx" / "plugins" / "Current.dll").read_bytes()

    # 30 天清理：dry_run 仅命中未加锁超期托管备份；执行清理调用 move_to_trash
    trashed: list[Path] = []
    def _fake_trash(p: Path) -> None:
        trashed.append(p)
        import shutil
        shutil.rmtree(p)

    monkeypatch.setattr(backups, "move_to_trash", _fake_trash)
    dry = client.post("/api/backups/cleanup", json={"include_external": False, "dry_run": True}).json()
    assert dry["count"] == 1 and dry["candidates"][0]["name"] == exp_dir.name
    assert dry["mode"] == "recycle_bin"

    real_cln = client.post("/api/backups/cleanup", json={"include_external": False, "dry_run": False}).json()
    assert real_cln["count"] == 1 and real_cln["deleted"] == [exp_dir.name]
    assert len(trashed) == 1
    assert pin_dir.is_dir() and ext_dir.is_dir()  # 加锁与外部目录完好无损


def test_settings_derive_validate_reset_and_safety_locks(tmp_path: Path):
    """验证路径自动推导、实时校验、分组重置与不可关闭的安全红线。"""
    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)

    d_res = client.post("/api/settings/derive-paths", json={"game_root": str(tmp_path / "game")})
    assert d_res.status_code == 200
    derived = d_res.json()["paths"]
    assert derived["bepinex_root"].endswith("BepInEx")
    assert derived["mods_root"].endswith("mods")

    v_res = client.get("/api/settings/validate")
    assert v_res.status_code == 200
    assert v_res.json()["path_status"]["bepinex_root"]["is_dir"] is True

    # POST /api/settings/validate 实时校验未保存的草稿路径，不修改磁盘 config.json
    unsaved_root = tmp_path / "unsaved_game"
    (unsaved_root / "BepInEx").mkdir(parents=True)
    vp_res = client.post(
        "/api/settings/validate",
        json={
            "paths": {
                "game_root": str(unsaved_root),
                "bepinex_root": "",
                "mods_root": str(unsaved_root / "missing_mods"),
            }
        },
    )
    assert vp_res.status_code == 200
    vps = vp_res.json()["path_status"]
    assert vps["game_root"]["is_dir"] is True
    assert vps["game_root"]["path"] == str(unsaved_root)
    assert vps["bepinex_root"]["is_dir"] is True
    assert vps["bepinex_root"]["derived"] is True
    assert vps["mods_root"]["is_dir"] is False
    # 磁盘已保存配置未被篡改
    v_after = client.get("/api/settings/validate").json()["path_status"]
    assert v_after["game_root"]["path"] == cfg["paths"]["game_root"]

    # 尝试关闭 safety.never_overwrite 必须被强制拉回 True
    tampered = copy.deepcopy(cfg)
    tampered["safety"]["never_overwrite"] = False
    tampered["backups"]["retention_days"] = 7
    put_res = client.put("/api/settings", json=tampered)
    assert put_res.status_code == 200
    assert put_res.json()["safety"]["never_overwrite"] is True
    assert put_res.json()["backups"]["retention_days"] == 7

    # 重置 backups 分组应恢复为 30 天且保留路径
    rst = client.post("/api/settings/reset", json={"section": "backups", "include_paths": False})
    assert rst.status_code == 200
    assert rst.json()["backups"]["retention_days"] == 30
    assert rst.json()["paths"]["game_root"] == cfg["paths"]["game_root"]


def test_real_kks_plugins_readonly_scan(tmp_path: Path):
    """当设置 KKS_GAME_DIR 时，纯只读扫描真实游戏 BepInEx 插件目录，不写入任何游戏文件。"""
    game_dir = os.environ.get("KKS_GAME_DIR", "").strip()
    if not game_dir or not (Path(game_dir) / "BepInEx").is_dir():
        pytest.skip("KKS_GAME_DIR not set or missing BepInEx/")

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"]["game_root"] = game_dir
    cfg["paths"]["bepinex_root"] = str(Path(game_dir) / "BepInEx")
    cfg["paths"]["backup_root"] = str(tmp_path / "readonly_bak")

    res = plugins.scan_local_plugins(
        cfg,
        include_libs=True,
        links_path=tmp_path / "pl.json",
        cache_path=tmp_path / "pc.json",
    )
    assert res["bepinex_exists"] is True
    assert res["summary"]["total_dlls"] > 50
    assert res["summary"]["repo_count"] >= 5


def test_dl_underscore_bepinplugin_and_repo_aliases(tmp_path: Path, monkeypatch):
    """验证 KKManager .dl_ 禁用兼容、[BepInPlugin] 版本兜底提取与旧仓库别名合并。"""
    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: [])

    # 1. KKManager .dl_ 禁用文件 + 内嵌旧别名仓库 DeathWeasel1337/KK_Plugins
    make_synthetic_dll(
        bep_root / "plugins" / "KKS_Legacy.dl_",
        file_version="1.2.0",
        github_url="https://github.com/DeathWeasel1337/KK_Plugins",
    )
    # 2. KKSAPI.dll 应映射到规范仓库 IllusionMods/IllusionModdingAPI
    make_synthetic_dll(bep_root / "plugins" / "KKSAPI.dll", file_version="1.48.1")
    # 3. 缺失 VS_VERSION_INFO 但含 .NET [BepInPlugin(guid, name, version)] Blob 的 DLL
    guid_b, name_b, ver_b = b"com.demo.blob", b"BlobPlugin", b"3.4.5"
    blob = b"\x01\x00" + bytes([len(guid_b)]) + guid_b + bytes([len(name_b)]) + name_b + bytes([len(ver_b)]) + ver_b + b"\x00\x00"
    (bep_root / "plugins" / "BlobOnly.dll").write_bytes(b"MZ" + b"\x00" * 62 + b"BepInPlugin" + blob)

    scan = client.get("/api/plugins").json()
    by_name = {p["name"]: p for p in scan["plugins"]}
    assert by_name["KKS_Legacy.dl_"]["enabled"] is False
    assert by_name["KKS_Legacy.dl_"]["repo_slug"] == "IllusionMods/KK_Plugins"
    assert by_name["KKSAPI.dll"]["repo_slug"] == "IllusionMods/IllusionModdingAPI"
    assert by_name["BlobOnly.dll"]["version"] == "3.4.5"

    # 启用 .dl_ 应重命名为 .dll
    en = client.post("/api/plugins/toggle", json={"rel_path": "plugins/KKS_Legacy.dl_", "enabled": True})
    assert en.status_code == 200
    assert (bep_root / "plugins" / "KKS_Legacy.dll").is_file()
    assert not (bep_root / "plugins" / "KKS_Legacy.dl_").exists()


def test_four_layer_update_engine_per_asset_zip_crc_and_ack(tmp_path: Path, monkeypatch):
    """验证四层插件更新判定：per_asset、HTTP Range ZIP CRC-32、needs_review、ack-release 与辅助子 DLL 抑噪。"""
    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: [])

    # 1. per_asset 仓库（BepInEx/BepInEx.Utility r9）：1 个已最新，1 个可更新
    make_synthetic_dll(
        bep_root / "plugins" / "BepInEx.EnableResize.dll",
        file_version="3.0",
        github_url="https://github.com/BepInEx/BepInEx.Utility",
    )
    make_synthetic_dll(
        bep_root / "plugins" / "BepInEx.InputHotkeyBlock.dll",
        file_version="1.1",
        github_url="https://github.com/BepInEx/BepInEx.Utility",
    )

    # 2. Monorepo ZIP CRC-32（IllusionMods/KK_Plugins v273.1）：A 与远端 ZIP 完全一致（且无版本号），B 被改过
    dll_a_bytes = b"MZ" + b"\x00" * 62 + b"BepInPlugin" + b"https://github.com/IllusionMods/KK_Plugins\x00SAME_CONTENT_A"
    dll_b_old = make_synthetic_dll(
        bep_root / "plugins" / "KKS_Plugins" / "KKS_ModB.dll",
        file_version="1.0.4",
        github_url="https://github.com/IllusionMods/KK_Plugins",
    ).read_bytes()
    (bep_root / "plugins" / "KKS_Plugins" / "KKS_ModA.dll").write_bytes(dll_a_bytes)
    dll_b_new = dll_b_old + b"NEW_FIX_BYTES"

    remote_zip_path = tmp_path / "KKS_Plugins_2026-12-02.zip"
    with zipfile.ZipFile(remote_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("BepInEx/plugins/KKS_Plugins/KKS_ModA.dll", dll_a_bytes)
        zf.writestr("BepInEx/plugins/KKS_Plugins/KKS_ModB.dll", dll_b_new)
    remote_zip_bytes = remote_zip_path.read_bytes()

    # 3. 日期标签且无 ZIP（.7z）→ 降级为 needs_review（不误报 has_update）
    make_synthetic_dll(
        bep_root / "plugins" / "KeelPlugins" / "KKS_MakerBrowser.dll",
        file_version="2.7.0.1",
        github_url="https://github.com/IllusionMods/KeelPlugins",
    )

    # 4. 统一版本套件（XUnity.AutoTranslator）：主 DLL 5.6.4 + 辅助小 DLL 1.0.1，不应误报辅助 DLL
    make_synthetic_dll(
        bep_root / "plugins" / "XUnity.AutoTranslator" / "XUnity.AutoTranslator.Plugin.Core.dll",
        file_version="5.6.4.0",
        github_url="https://github.com/bbepis/XUnity.AutoTranslator",
    )
    make_synthetic_dll(
        bep_root / "plugins" / "XUnity.AutoTranslator" / "XUnity.Common.dll",
        file_version="1.0.1.0",
        github_url="https://github.com/bbepis/XUnity.AutoTranslator",
    )

    fake_releases = {
        "BepInEx/BepInEx.Utility": {
            "tag_name": "r9",
            "name": "r9",
            "html_url": "https://github.com/BepInEx/BepInEx.Utility/releases/tag/r9",
            "published_at": "2024-08-29T00:00:00Z",
            "body": "utility release",
            "assets": [
                {"name": "BepInEx.EnableResize.v3.0.zip", "browser_download_url": "https://example.invalid/resize.zip", "size": 100},
                {"name": "BepInEx.InputHotkeyBlock.v1.4.zip", "browser_download_url": "https://example.invalid/hotkey.zip", "size": 100},
            ],
        },
        "IllusionMods/KK_Plugins": {
            "tag_name": "v273.1",
            "name": "v273.1",
            "html_url": "https://github.com/IllusionMods/KK_Plugins/releases/tag/v273.1",
            "published_at": "2026-11-29T00:00:00Z",
            "body": "bundle",
            "assets": [
                {"name": "KKS_Plugins_2026-12-02.zip", "browser_download_url": "https://example.invalid/kks_plugins.zip", "size": len(remote_zip_bytes)},
            ],
        },
        "IllusionMods/KeelPlugins": {
            "tag_name": "2025-10-31",
            "name": "2025-10-31",
            "html_url": "https://github.com/IllusionMods/KeelPlugins/releases/tag/2025-10-31",
            "published_at": "2025-10-31T00:00:00Z",
            "body": "date bundle",
            "assets": [
                {"name": "KeelPlugins_2025-10-31.7z", "browser_download_url": "https://example.invalid/keel.7z", "size": 500},
            ],
        },
        "bbepis/XUnity.AutoTranslator": {
            "tag_name": "v5.6.4",
            "name": "v5.6.4",
            "html_url": "https://github.com/bbepis/XUnity.AutoTranslator/releases/tag/v5.6.4",
            "published_at": "2026-12-01T00:00:00Z",
            "body": "translator",
            "assets": [
                {"name": "XUnity.AutoTranslator-BepInEx-5.6.4.zip", "browser_download_url": "https://example.invalid/xuat.zip", "size": 500},
            ],
        },
    }

    class _FakeResp:
        def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None):
            self._body = body
            self.status = status
            self.headers = headers or {}
            self._off = 0

        def read(self, n: int = -1) -> bytes:
            if n < 0:
                out = self._body[self._off :]
                self._off = len(self._body)
                return out
            out = self._body[self._off : self._off + n]
            self._off += len(out)
            return out

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpener:
        def open(self, req, timeout=20):
            url = req.full_url
            if url == "https://example.invalid/kks_plugins.zip":
                rng = req.get_header("Range") or ""
                total = len(remote_zip_bytes)
                if rng.startswith("bytes=-"):
                    tail_n = int(rng.split("-", 1)[1])
                    start = max(0, total - tail_n)
                    chunk = remote_zip_bytes[start:]
                    return _FakeResp(chunk, status=206, headers={"Content-Range": f"bytes {start}-{total - 1}/{total}"})
                return _FakeResp(remote_zip_bytes, status=200)
            for slug, payload in fake_releases.items():
                if f"/repos/{slug}/releases" in url:
                    return _FakeResp(
                        json.dumps(payload).encode("utf-8"),
                        headers={"ETag": f'"etag-{slug}"', "X-RateLimit-Remaining": "50", "X-RateLimit-Limit": "60"},
                    )
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(plugins, "_build_opener", lambda _cfg: _FakeOpener())

    jid = client.post("/api/plugins/check-updates", json={}).json()["job_id"]
    chk = _wait_job(client, jid)["result"]
    assert chk["errors"] == 0
    repos = {r["repo_slug"]: r for r in chk["scan"]["repos"]}

    # 1. per_asset：只报 InputHotkeyBlock，不报 EnableResize
    util = repos["BepInEx/BepInEx.Utility"]
    assert util["update_status"] == "update" and util["match_method"] == "per_asset"
    assert util["changed_dlls"] == ["plugins/BepInEx.InputHotkeyBlock.dll"]

    # 2. zip_crc32：即使 KKS_ModA 无版本号，因 CRC-32 一致判最新，仅 KKS_ModB 报有变
    kkp = repos["IllusionMods/KK_Plugins"]
    assert kkp["update_status"] == "update" and kkp["match_method"] == "zip_crc32"
    assert kkp["changed_dlls"] == ["plugins/KKS_Plugins/KKS_ModB.dll"]
    mod_a = next(d for d in kkp["dlls"] if d["name"] == "KKS_ModA.dll")
    mod_b = next(d for d in kkp["dlls"] if d["name"] == "KKS_ModB.dll")
    assert mod_a["has_update"] is False
    assert mod_b["has_update"] is True

    # 把本地 KKS_ModB 换成与远端一致的内容后重新离线扫描，应直接变成 up_to_date
    (bep_root / "plugins" / "KKS_Plugins" / "KKS_ModB.dll").write_bytes(dll_b_new)
    rescan = client.get("/api/plugins").json()
    kkp2 = next(r for r in rescan["repos"] if r["repo_slug"] == "IllusionMods/KK_Plugins")
    assert kkp2["update_status"] == "up_to_date" and kkp2["has_update"] is False

    # 3. KeelPlugins（日期标签 + .7z）→ needs_review，经 ack-release 标为当前版后变 up_to_date
    keel = repos["IllusionMods/KeelPlugins"]
    assert keel["update_status"] == "needs_review" and keel["has_update"] is False
    ack = client.post("/api/plugins/ack-release", json={"repo_slug": "IllusionMods/KeelPlugins", "tag": "2025-10-31"})
    assert ack.status_code == 200
    after_ack = client.get("/api/plugins").json()
    keel2 = next(r for r in after_ack["repos"] if r["repo_slug"] == "IllusionMods/KeelPlugins")
    assert keel2["update_status"] == "up_to_date" and keel2["match_method"] == "ignored"

    # 4. AutoTranslator：仓库级最新时，1.0.1 辅助 DLL 不再误报 has_update
    xuat = repos["bbepis/XUnity.AutoTranslator"]
    assert xuat["update_status"] == "up_to_date" and xuat["has_update"] is False
    assert all(d["has_update"] is False for d in xuat["dlls"])


def test_assimpnetter_library_and_unsupported_nupkg_guard(tmp_path: Path, monkeypatch):
    """验证 AssimpNetter 被归类为依赖库，且仅含 .nupkg/.snupkg 的 Release 绝不误报更新且在备份前被拦截。"""
    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])
    backup_root = Path(cfg["paths"]["backup_root"])
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: [])

    # 1. 无 BepInPlugin 标记的 AssimpNetter.dll 默认视为依赖库（不出现在普通插件列表）
    make_synthetic_dll(
        bep_root / "plugins" / "AssetImport" / "AssimpNetter.dll",
        file_version="6.0.4.0",
        product_name="AssimpNetter",
        github_url="https://github.com/Saalvage/AssimpNetter",
        is_plugin_marker=False,
    )
    # 2. 真实带 BepInPlugin 标记但远端仅发布 .nupkg 的插件
    make_synthetic_dll(
        bep_root / "plugins" / "NugetOnlyPlugin.dll",
        file_version="1.0.0.0",
        product_name="NugetOnlyPlugin",
        github_url="https://github.com/DemoOwner/NugetOnlyPlugin",
        is_plugin_marker=True,
    )

    scan_default = client.get("/api/plugins?include_libs=false").json()
    names_default = {p["name"] for p in scan_default["plugins"]}
    assert "AssimpNetter.dll" not in names_default
    assert "NugetOnlyPlugin.dll" in names_default
    assert scan_default["summary"]["library_dlls"] >= 1

    scan_with_libs = client.get("/api/plugins?include_libs=true").json()
    assimp = next(p for p in scan_with_libs["plugins"] if p["name"] == "AssimpNetter.dll")
    assert assimp["is_library"] is True
    assert assimp["repo_slug"] == ""  # 框架/第三方 NuGet 仓库不再内嵌认领

    # 模拟 DemoOwner/NugetOnlyPlugin 最新 Release 仅有 .nupkg/.snupkg
    fake_rel = {
        "tag_name": "v2.0.0",
        "name": "v2.0.0",
        "html_url": "https://github.com/DemoOwner/NugetOnlyPlugin/releases/tag/v2.0.0",
        "published_at": "2026-12-01T00:00:00Z",
        "body": "NuGet package only",
        "assets": [
            {"name": "NugetOnlyPlugin.2.0.0.nupkg", "browser_download_url": "https://example.invalid/a.nupkg", "size": 1024},
            {"name": "NugetOnlyPlugin.2.0.0.snupkg", "browser_download_url": "https://example.invalid/a.snupkg", "size": 512},
        ],
    }

    class _FakeOpener:
        def open(self, req, timeout=20):
            return _FakeResponse(
                json.dumps(fake_rel).encode("utf-8"),
                headers={"ETag": '"etag-nuget"', "X-RateLimit-Remaining": "59", "X-RateLimit-Limit": "60"},
            )

    monkeypatch.setattr(plugins, "_build_opener", lambda _cfg: _FakeOpener())

    jid = client.post("/api/plugins/check-updates", json={"repo_slugs": ["DemoOwner/NugetOnlyPlugin"]}).json()["job_id"]
    chk = _wait_job(client, jid)["result"]
    repo = next(r for r in chk["scan"]["repos"] if r["repo_slug"] == "DemoOwner/NugetOnlyPlugin")
    assert repo["has_update"] is False
    assert repo["update_status"] == "needs_review"
    assert repo["match_method"] == "unsupported_assets"
    assert all(a["supported"] is False and a["recommended"] is False for a in repo["assets"])

    # 尝试直接调用更新 API：必须在创建 BepInEx 备份之前就被拦截为 unsupported_asset
    before_backups = list(backup_root.iterdir())
    upd_jid = client.post(
        "/api/plugins/update",
        json={
            "repo_slug": "DemoOwner/NugetOnlyPlugin",
            "asset_name": "NugetOnlyPlugin.2.0.0.nupkg",
            "asset_url": "https://example.invalid/a.nupkg",
        },
    ).json()["job_id"]
    upd_res = _wait_job(client, upd_jid)
    assert upd_res["status"] == "error"
    assert upd_res["error"]["code"] == "unsupported_asset"
    assert list(backup_root.iterdir()) == before_backups


def test_strict_debug_logging_redaction_and_bundle(tmp_path: Path):
    """验证严格 Debug 热切换、Token 强脱敏、前端错误上报、日志检索清空与 Bug 诊断包导出。"""
    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    secret_tok = "ghp_SecretTokenExample1234567890abcd"

    # 1. 保存开启严格 Debug 模式 + 写入 GitHub Token
    cfg_upd = copy.deepcopy(cfg)
    cfg_upd["plugins"]["github_token"] = secret_tok
    cfg_upd["debug"]["enabled"] = True
    cfg_upd["debug"]["capture_console"] = True
    r_save = client.put("/api/settings", json=cfg_upd)
    assert r_save.status_code == 200
    assert r_save.headers.get("X-Request-ID")

    st = client.get("/api/debug/status").json()
    assert st["enabled"] is True
    assert st["effective_level"] == "DEBUG"

    # 2. 前端上报包含疑似 Token 的错误日志与 Debug 轨迹
    r_cl = client.post(
        "/api/debug/client-log",
        json={
            "events": [
                {"level": "error", "message": f"UI boom with {secret_tok} Bearer my_secret_bearer_token", "kind": "window_error"},
                {"level": "debug", "message": "clicked modal close button", "kind": "modal_close"},
            ]
        },
    )
    assert r_cl.status_code == 200
    assert r_cl.json()["accepted"] == 2

    # 3. 验证日志检索与强制脱敏（磁盘与接口中绝不可出现明文 Token）
    logs_err = client.get("/api/debug/logs?level=ERROR&logger=frontend").json()
    assert logs_err["counts"]["returned"] >= 1
    hit = logs_err["entries"][0]
    assert secret_tok not in hit["msg"]
    assert "my_secret_bearer_token" not in hit["msg"]
    assert "<REDACTED" in hit["msg"]

    logs_dbg = client.get("/api/debug/logs?level=DEBUG&q=modal").json()
    assert any("clicked modal close button" in e["msg"] for e in logs_dbg["entries"])

    # 4. 生成 Markdown 报障摘要与脱敏 Bug 诊断包 (.zip)
    md = client.get("/api/debug/report-md").json()["markdown"]
    assert "运行环境" in md and "最近报错记录" in md
    assert secret_tok not in md

    b_save = client.post("/api/debug/bundle-save").json()
    assert b_save["ok"] is True
    saved_zip = Path(b_save["saved_path"])
    assert saved_zip.is_file()
    with zipfile.ZipFile(saved_zip, "r") as zf:
        names = set(zf.namelist())
        assert {"environment.json", "config_sanitized.json", "bug_report_template.md", "logs/app.log", "logs/events.jsonl"}.issubset(names)
        for member in names:
            content = zf.read(member).decode("utf-8", errors="replace")
            assert secret_tok not in content, f"明文 Token 泄露于诊断包成员 {member}"
        cfg_in_zip = json.loads(zf.read("config_sanitized.json").decode("utf-8"))
        assert cfg_in_zip["plugins"]["github_token"] == "<REDACTED>"

    # 5. 流式下载诊断包与清空日志
    dl = client.get("/api/debug/bundle")
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/zip"
    assert len(dl.content) > 100

    clr = client.post("/api/debug/clear-logs").json()
    assert clr["ok"] is True
    after_clr = client.get("/api/debug/logs?level=ERROR").json()
    assert after_clr["counts"]["returned"] == 0


def test_plugin_update_existing_only_relocation_and_opt_in_new(tmp_path: Path, monkeypatch):
    """验证压缩包更新默认仅更新本地已有文件（含子目录重定位与禁用态），绝不擅自安装新插件；显式开启时可安装。"""
    client, cfg, _cfg_path, _pl_path, pc_path = _make_env(tmp_path)
    bep_root = Path(cfg["paths"]["bepinex_root"])

    # 本地插件位于子目录 SubPack 下（模拟 HF Patch 分目录存放），其中一个处于禁用态
    make_synthetic_dll(
        bep_root / "plugins" / "SubPack" / "ExistingMod.dll",
        file_version="1.0.0",
        product_name="ExistingMod",
        github_url="https://github.com/DemoOrg/BundlePack",
    )
    make_synthetic_dll(
        bep_root / "plugins" / "SubPack" / "DisabledMod.dll.disabled",
        file_version="1.0.0",
        product_name="DisabledMod",
        github_url="https://github.com/DemoOrg/BundlePack",
    )

    # 构造合集 ZIP：扁平位于 BepInEx/plugins/ 下，同时携带未安装的新插件与杂项
    pkg_src = tmp_path / "bundle_src"
    make_synthetic_dll(pkg_src / "ExistingMod.dll", file_version="2.0.0", product_name="ExistingMod")
    make_synthetic_dll(pkg_src / "DisabledMod.dll", file_version="2.0.0", product_name="DisabledMod")
    make_synthetic_dll(pkg_src / "UnwantedExtra.dll", file_version="2.0.0", product_name="UnwantedExtra")
    zip_bundle = tmp_path / "bundle_kks.zip"
    with zipfile.ZipFile(zip_bundle, "w") as z:
        z.write(pkg_src / "ExistingMod.dll", "BepInEx/plugins/ExistingMod.dll")
        z.write(pkg_src / "DisabledMod.dll", "BepInEx/plugins/DisabledMod.dll")
        z.write(pkg_src / "UnwantedExtra.dll", "BepInEx/plugins/UnwantedExtra.dll")
        z.writestr("BepInEx/plugins/ExtraNote.txt", "do not auto install")
    zip_bundle_bytes = zip_bundle.read_bytes()

    # 再构造一个完全不含任何本地已有文件的包
    zip_none = tmp_path / "unmatched_kks.zip"
    with zipfile.ZipFile(zip_none, "w") as z:
        z.write(pkg_src / "UnwantedExtra.dll", "BepInEx/plugins/BrandNewOnly.dll")
    zip_none_bytes = zip_none.read_bytes()

    class FakeOpener:
        def open(self, req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url == "https://dl.example/bundle_kks.zip":
                return _FakeResponse(zip_bundle_bytes, headers={"Content-Length": str(len(zip_bundle_bytes))})
            if url == "https://dl.example/unmatched_kks.zip":
                return _FakeResponse(zip_none_bytes, headers={"Content-Length": str(len(zip_none_bytes))})
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(plugins, "_build_opener", lambda _cfg: FakeOpener())
    monkeypatch.setattr(plugins, "detect_running_processes", lambda _procs: [])

    # 1. 默认更新：仅更新本地已有的 2 个 DLL（自动重定位到 SubPack），绝不新增 UnwantedExtra / ExtraNote
    j1 = client.post(
        "/api/plugins/update",
        json={
            "repo_slug": "DemoOrg/BundlePack",
            "asset_name": "BundlePack_KKS_v2.zip",
            "asset_url": "https://dl.example/bundle_kks.zip",
        },
    ).json()["job_id"]
    r1 = _wait_job(client, j1)["result"]
    assert set(r1["updated_files"]) == {
        "plugins/SubPack/ExistingMod.dll",
        "plugins/SubPack/DisabledMod.dll",
    }
    assert r1["added_files"] == []
    assert set(r1["skipped_new_files"]) == {
        "plugins/UnwantedExtra.dll",
        "plugins/ExtraNote.txt",
    }
    assert plugins.inspect_plugin_dll(bep_root / "plugins" / "SubPack" / "ExistingMod.dll")["version"] == "2.0.0"
    assert plugins.inspect_plugin_dll(bep_root / "plugins" / "SubPack" / "DisabledMod.dll.disabled")["version"] == "2.0.0"
    assert not (bep_root / "plugins" / "ExistingMod.dll").exists()
    assert not (bep_root / "plugins" / "DisabledMod.dll").exists()
    assert not (bep_root / "plugins" / "UnwantedExtra.dll").exists()
    assert not (bep_root / "plugins" / "ExtraNote.txt").exists()

    # 2. 包内全为本地未安装文件时：0 写入且不记录 installed 收据
    pc_path.write_text(
        json.dumps({"repos": {"DemoOrg/Unmatched": {"latest_tag": "v9.0.0", "assets": []}}}),
        encoding="utf-8",
    )
    j2 = client.post(
        "/api/plugins/update",
        json={
            "repo_slug": "DemoOrg/Unmatched",
            "asset_name": "Unmatched_KKS.zip",
            "asset_url": "https://dl.example/unmatched_kks.zip",
        },
    ).json()["job_id"]
    r2 = _wait_job(client, j2)["result"]
    assert r2["updated_files"] == []
    assert r2["added_files"] == []
    assert r2["skipped_new_files"] == ["plugins/BrandNewOnly.dll"]
    assert not (bep_root / "plugins" / "BrandNewOnly.dll").exists()
    st_path = pc_path.parent.parent / "plugin_state.json"
    if st_path.is_file():
        st_data = json.loads(st_path.read_text(encoding="utf-8"))
        assert "DemoOrg/Unmatched" not in (st_data.get("installed") or {})

    # 3. 显式开启 install_new_files=True 时允许写入新增文件
    j3 = client.post(
        "/api/plugins/update",
        json={
            "repo_slug": "DemoOrg/BundlePack",
            "asset_name": "BundlePack_KKS_v2.zip",
            "asset_url": "https://dl.example/bundle_kks.zip",
            "install_new_files": True,
        },
    ).json()["job_id"]
    r3 = _wait_job(client, j3)["result"]
    assert "plugins/UnwantedExtra.dll" in r3["added_files"]
    assert (bep_root / "plugins" / "UnwantedExtra.dll").is_file()


def test_os_language_detection_and_config_validation(tmp_path: Path):
    """验证系统语言归一化、/api/bootstrap 下发 system_language 以及 ui.language 配置校验。"""
    from card_mod_manager import config as cfg_mod

    assert cfg_mod.normalize_language_code("zh-CN") == "zh-CN"
    assert cfg_mod.normalize_language_code("zh_SG") == "zh-CN"
    assert cfg_mod.normalize_language_code("zh-TW") == "zh-TW"
    assert cfg_mod.normalize_language_code("zh_HK") == "zh-TW"
    assert cfg_mod.normalize_language_code("zh-Hant") == "zh-TW"
    assert cfg_mod.normalize_language_code("ja-JP") == "ja"
    assert cfg_mod.normalize_language_code("en-US") == "en"
    assert cfg_mod.normalize_language_code("fr-FR") == "en"
    assert cfg_mod.normalize_language_code("javanese") == "en"
    assert cfg_mod.detect_os_language() in cfg_mod.SUPPORTED_LANGUAGES

    client, cfg, _cfg_path, _pl_path, _pc_path = _make_env(tmp_path)
    boot = client.get("/api/bootstrap").json()
    assert boot["system_language"] in cfg_mod.SUPPORTED_LANGUAGES
    assert boot["config"]["ui"]["language"] == "auto"

    # 保存合法语言与非法语言回退
    cfg["ui"]["language"] = "ja"
    saved = client.put("/api/settings", json=cfg).json()
    assert saved["ui"]["language"] == "ja"

    cfg["ui"]["language"] = "xx-INVALID"
    saved2 = client.put("/api/settings", json=cfg).json()
    assert saved2["ui"]["language"] == "auto"


def test_frozen_self_contained_paths_and_perf_caches(tmp_path: Path):
    """验证冻结打包零外部残留路径拆分、SQLite 缓存失效、插件增量缓存与缩略图 WebP/304 链路。"""
    from card_mod_manager import config as cfg_mod
    from card_mod_manager.index_db import IndexDB
    from card_mod_manager.server import create_app
    from fastapi.testclient import TestClient

    # 1. 冻结态 BUNDLE_DIR / DATA_DIR 拆分（严格留在 exe 同目录）
    fake_exe = tmp_path / "portable_app" / "KKS-Studio-Desk.exe"
    fake_mei = tmp_path / "portable_app" / "_internal"
    (fake_mei / "card_mod_manager").mkdir(parents=True)
    bdir, ddir = cfg_mod.resolve_runtime_roots(
        frozen=True,
        meipass=fake_mei,
        executable=fake_exe,
    )
    assert bdir == (fake_mei / "card_mod_manager").resolve()
    assert ddir == fake_exe.parent.resolve()
    assert cfg_mod.ensure_writable_data_dir(ddir) == ddir
    assert not list(ddir.glob(".write_probe_*"))

    # 2. 插件扫描增量缓存命中与变更失效
    client, cfg, cfg_path, pl_path, pc_path = _make_env(tmp_path / "env")
    bep_root = Path(cfg["paths"]["bepinex_root"])
    dll_p = bep_root / "plugins" / "KKS_DemoCache.dll"
    make_synthetic_dll(dll_p, file_version="1.0.0.0", github_url="https://github.com/DemoOrg/CachePlug")

    s1 = plugins.scan_local_plugins(cfg, links_path=pl_path, cache_path=pc_path)
    assert any(p["name"] == "KKS_DemoCache.dll" and p["version"] == "1.0.0.0" for p in s1["plugins"])
    assert pc_path.with_name("plugin_scan_cache.json").is_file()

    # 二次扫描应命中缓存并保持一致
    s2 = plugins.scan_local_plugins(cfg, links_path=pl_path, cache_path=pc_path)
    assert any(p["name"] == "KKS_DemoCache.dll" and p["version"] == "1.0.0.0" for p in s2["plugins"])

    # 修改 DLL 后缓存自动失效并读到新版本
    make_synthetic_dll(dll_p, file_version="2.3.0.0", github_url="https://github.com/DemoOrg/CachePlug")
    st = dll_p.stat()
    os.utime(dll_p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    s3 = plugins.scan_local_plugins(cfg, links_path=pl_path, cache_path=pc_path)
    assert any(p["name"] == "KKS_DemoCache.dll" and p["version"] == "2.3.0.0" for p in s3["plugins"])

    # 3. IndexDB 缺失缓存随写入立即失效
    db = IndexDB(tmp_path / "perf_idx.sqlite")
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO cards(path, name, size, mtime_ns, card_type, game, display_name, author, folder_name, mod_count) "
            "VALUES ('c1.png', 'c1.png', 100, 1000, 'scene', 'KKS', 'Scene1', 'A', 'A', 1)"
        )
        conn.execute("INSERT INTO card_deps(card_path, mod_guid, mod_guid_lower) VALUES ('c1.png', 'com.test.m1', 'com.test.m1')")
        conn.commit()
    db._bump_write_seq()

    g1 = db.query_gallery(card_type="scene", missing_only=True, sort="missing_desc")
    assert g1["total"] == 1 and g1["items"][0]["missing_count"] == 1
    m1 = db.query_missing_mods(card_types=["scene"])
    assert m1["summary"]["missing_total"] == 1

    # 模拟安装该 mod 后缓存立刻失效
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO mods(path, name, size, mtime_ns, guid, guid_lower, kks_loadable, parse_error) "
            "VALUES ('m1.zipmod', 'm1.zipmod', 100, 1000, 'com.test.m1', 'com.test.m1', 1, '')"
        )
        conn.commit()
    db._bump_write_seq()
    g2 = db.query_gallery(card_type="scene", missing_only=True, sort="missing_desc")
    assert g2["total"] == 0
    m2 = db.query_missing_mods(card_types=["scene"])
    assert m2["summary"]["missing_total"] == 0
    db.close()

    # 4. /api/thumb 支持 ?w=320 轻量缩放与 ETag 304 Not Modified
    from PIL import Image
    import io

    chara_dir = Path(cfg["paths"]["chara_female_dir"])
    chara_dir.mkdir(parents=True, exist_ok=True)
    img_buf = io.BytesIO()
    Image.new("RGB", (640, 900), color=(180, 120, 90)).save(img_buf, format="PNG")
    card_png = chara_dir / "thumb_test.png"
    card_png.write_bytes(img_buf.getvalue())

    r_raw = client.get("/api/thumb", params={"path": str(card_png)})
    assert r_raw.status_code == 200 and r_raw.headers.get("etag")
    r_small = client.get("/api/thumb", params={"path": str(card_png), "w": 320})
    assert r_small.status_code == 200
    assert r_small.headers["content-type"] in ("image/webp", "image/jpeg", "image/png")
    etag = r_small.headers["etag"]
    r_304 = client.get("/api/thumb", params={"path": str(card_png), "w": 320}, headers={"If-None-Match": etag})
    assert r_304.status_code == 304




