"""FastAPI TestClient 端到端接口测试（完全隔离在 tmp_path）。"""
from __future__ import annotations

import copy
import shutil
import subprocess
import sys
import types
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from card_mod_manager import __version__
from card_mod_manager.config import DEFAULT_CONFIG, save_config
from card_mod_manager.index_db import IndexDB
from card_mod_manager.server import create_app
from tests.conftest import make_synthetic_chara_card


def _setup_client(tmp_path: Path) -> tuple[TestClient, dict]:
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
    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)
    db = IndexDB(tmp_path / "index.sqlite")
    app = create_app(
        cfg_path=cfg_path,
        db=db,
        manual_links_path=tmp_path / "manual_links.json",
        logs_dir=tmp_path / "logs",
    )
    return TestClient(app), cfg


def test_api_end_to_end(tmp_path: Path):
    client, _cfg = _setup_client(tmp_path)

    r = client.get("/api/bootstrap")
    assert r.status_code == 200
    assert r.json()["version"] == __version__
    assert r.json()["config"]["ui"]["theme"] == "light"

    # 准备 1 个测试 zipmod 与 1 张合成女角色卡做 preview-sync -> apply
    zmod = tmp_path / "demo.zipmod"
    with zipfile.ZipFile(zmod, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>api.demo</guid><name>API Demo</name><version>1.0</version><author>Tester</author></manifest>")
        z.writestr("abdata/a.txt", "ok")
    real_f = make_synthetic_chara_card(tmp_path / "src" / "demo_girl.png", sex=1, author="DemoAuthor")

    prev = client.post("/api/import/preview-sync", json={"paths": [str(zmod), str(real_f)]})
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["summary"]["total_items"] == 2

    # 缩略图接口验证
    card_item = next(it for it in pdata["items"] if it["kind"] == "chara_f")
    t_res = client.get(f"/api/import/thumb/{pdata['session_id']}/{card_item['id']}")
    assert t_res.status_code == 200 and t_res.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 查询画廊与缺失接口
    gal = client.get("/api/gallery?type=chara_f")
    assert gal.status_code == 200 and "items" in gal.json()

    miss = client.get("/api/missing/scan")
    assert miss.status_code == 200 and "rows" in miss.json()

    # 添加自定义链接
    ml = client.post("/api/missing/manual-links", json={"guid": "api.demo", "label": "Patreon", "url": "https://www.patreon.com/demo"})
    assert ml.status_code == 200 and ml.json()["ok"] is True

    # 转换预览
    cv = client.post("/api/convert/preview", json={"paths": [str(real_f)], "target": "KK"})
    assert cv.status_code == 200 and len(cv.json()["items"]) == 1

    # 读取/更新设置
    s_get = client.get("/api/settings")
    assert s_get.status_code == 200
    s_put = client.put("/api/settings", json=s_get.json())
    assert s_put.status_code == 200 and s_put.json()["safety"]["never_overwrite"] is True

    # 任务 SSE 仅推轻量进度，结果通过 /result 单独拉取
    job_resp = client.post("/api/import/preview", json={"paths": [str(zmod)]})
    assert job_resp.status_code == 200
    jid = job_resp.json()["job_id"]
    with client.stream("GET", f"/api/jobs/{jid}/events") as sse:
        body = "".join(sse.iter_text())
    assert "data:" in body
    assert '"staging_path"' not in body  # 大结果不塞进 SSE
    res_resp = client.get(f"/api/jobs/{jid}/result")
    assert res_resp.status_code == 200
    assert res_resp.json()["result"]["summary"]["zipmod"] == 1

    # 未预览的外部目录缩略图应被拒绝 (403)
    ext_other = tmp_path / "ext_other"
    ext_other.mkdir(parents=True, exist_ok=True)
    other_card = ext_other / real_f.name
    shutil.copy2(real_f, other_card)
    assert client.get(f"/api/thumb?path={other_card}").status_code == 403

    # 调用 /api/organize/preview 后，该外部源目录缩略图可正常读取 (200 PNG)
    ext_dir = tmp_path / "ext_preview"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_card = ext_dir / real_f.name
    shutil.copy2(real_f, ext_card)
    org_prev = client.post("/api/organize/preview", json={
        "kind": "chara_f",
        "src_dir": str(ext_dir),
        "target_dir": _cfg["paths"]["chara_female_dir"],
        "mode": "copy",
        "recursive": False,
        "scan_scope": "root_only",
        "move_unclassified": False,
    })
    assert org_prev.status_code == 200
    th = client.get(f"/api/thumb?path={ext_card}")
    assert th.status_code == 200 and th.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 手动放入新 zipmod 后，调用 /api/missing/scan?refresh=true 应自动增量入库
    manual_mod = Path(_cfg["paths"]["mods_import_target"]) / "manual_added.zipmod"
    with zipfile.ZipFile(manual_mod, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>manual.added</guid><name>Manual</name><version>1.0</version></manifest>")
        z.writestr("abdata/x.txt", "1")
    miss_ref = client.get("/api/missing/scan?refresh=true")
    assert miss_ref.status_code == 200
    assert miss_ref.json()["stats"]["mods_total"] >= 1

    # 纯 KK 兼容扫描与修复 API 端到端
    kk_mod = Path(_cfg["paths"]["mods_import_target"]) / "[KK] demo_face.zipmod"
    with zipfile.ZipFile(kk_mod, "w") as z:
        z.writestr("manifest.xml", "<manifest><guid>api.kk.face</guid><name>KKFace</name><version>1.0</version><author>i</author><game>Koikatsu</game></manifest>")
        z.writestr("abdata/x.txt", "face")

    p_job = client.post("/api/kk-compat/preview", json={"include_disabled": False, "refresh": True})
    assert p_job.status_code == 200
    p_jid = p_job.json()["job_id"]
    with client.stream("GET", f"/api/jobs/{p_jid}/events") as sse:
        _ = "".join(sse.iter_text())
    p_res = client.get(f"/api/jobs/{p_jid}/result").json()["result"]
    assert p_res["summary"]["safe"] >= 1
    target_path = next(it["path"] for it in p_res["items"] if it["guid"] == "api.kk.face")

    a_job = client.post("/api/kk-compat/apply", json={"paths": [target_path]})
    assert a_job.status_code == 200
    a_jid = a_job.json()["job_id"]
    with client.stream("GET", f"/api/jobs/{a_jid}/events") as sse:
        _ = "".join(sse.iter_text())
    a_res = client.get(f"/api/jobs/{a_jid}/result").json()["result"]
    assert a_res["patched_count"] == 1
    assert a_res["failed_count"] == 0

    # 页面与静态脚本加载冒烟
    idx_resp = client.get("/")
    assert idx_resp.status_code == 200
    idx_html = idx_resp.text
    main_html = idx_html.split("<main", 1)[1].split("</main>", 1)[0]
    assert 'id="global-progress"' not in main_html
    assert 'id="hud-stack"' in idx_html and 'id="global-progress"' in idx_html.split('id="hud-stack"', 1)[1]

    css_resp = client.get("/web/styles.css")
    assert css_resp.status_code == 200
    css_text = css_resp.text
    for needle in (".hud-stack", ".progress-label", "text-overflow: ellipsis", "scrollbar-gutter: stable", "scaleX("):
        assert needle in css_text

    for asset_url in (
        "/web/styles.css",
        "/web/app.js",
        "/web/icons.js",
        "/web/editorial.js",
        "/web/views/import.js",
        "/web/views/gallery.js",
        "/web/views/organize.js",
        "/web/views/missing.js",
        "/web/views/plugins.js",
        "/web/views/convert.js",
        "/web/views/backups.js",
        "/web/views/settings.js",
    ):
        assert client.get(asset_url).status_code == 200


def test_dialog_pick_sta_marshaling(tmp_path: Path, monkeypatch):
    """验证 /api/dialog/pick 在 WinForms InvokeRequired=True 时通过 BeginInvoke 切到 UI 线程。"""
    import card_mod_manager.server as srv

    def _forbid_os_modal(*_args, **_kwargs):
        raise AssertionError("unexpected fallback to OS modal dialog")

    monkeypatch.setattr(srv, "_pick_dialog_fallback", _forbid_os_modal)

    try:
        import webview  # noqa: F401
    except Exception:
        stub_webview = types.ModuleType("webview")
        stub_webview.FileDialog = types.SimpleNamespace(FOLDER=20, OPEN=10)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "webview", stub_webview)

    try:
        import clr  # noqa: F401
        from System import Action  # noqa: F401
    except Exception:
        monkeypatch.setitem(sys.modules, "clr", types.ModuleType("clr"))
        stub_sys = types.ModuleType("System")
        stub_sys.Action = lambda fn: types.SimpleNamespace(Invoke=fn)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "System", stub_sys)

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)
    db = IndexDB(tmp_path / "index.sqlite")

    calls: list[str] = []

    class FakeNative:
        InvokeRequired = True

        def Activate(self):
            calls.append("activate")

        def BeginInvoke(self, action):
            calls.append("begin_invoke")
            action.Invoke()

    class FakeWin:
        native = FakeNative()

        def create_file_dialog(self, dialog_type, directory="", allow_multiple=False, file_types=()):
            calls.append(f"dialog:{dialog_type}:multi={allow_multiple}")
            return (str(tmp_path / "demo.zip"),)

    app = create_app(
        cfg_path=cfg_path,
        db=db,
        manual_links_path=tmp_path / "manual_links.json",
        window_provider=lambda: FakeWin(),
    )
    client = TestClient(app)
    resp = client.post("/api/dialog/pick", json={"kind": "archives", "initial_dir": str(tmp_path)})
    assert resp.status_code == 200
    assert resp.json()["paths"] == [str(tmp_path / "demo.zip")]
    assert "begin_invoke" in calls and "activate" in calls


def test_dialog_pick_powershell_fallback_when_tkinter_missing(tmp_path: Path, monkeypatch):
    """验证便携版裁剪 tkinter 后，/api/dialog/pick 自动回退 Windows WinForms PowerShell 选框。"""
    import builtins

    import card_mod_manager.server as srv

    orig_import = builtins.__import__

    def _no_tk_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "tkinter" or name.startswith("tkinter."):
            raise ImportError("tkinter excluded in portable bundle")
        return orig_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _no_tk_import)
    monkeypatch.setattr(srv.sys, "platform", "win32")

    seen: dict[str, object] = {}

    def _fake_ps_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout="C:\\a.zip\r\nC:\\b.png\r\n",
            stderr="",
        )

    monkeypatch.setattr(srv.subprocess, "run", _fake_ps_run)

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg_path = tmp_path / "config.json"
    save_config(cfg, cfg_path)
    db = IndexDB(tmp_path / "index.sqlite")
    app = create_app(
        cfg_path=cfg_path,
        db=db,
        manual_links_path=tmp_path / "manual_links.json",
        window_provider=None,
    )
    client = TestClient(app)
    resp = client.post("/api/dialog/pick", json={"kind": "archives", "initial_dir": str(tmp_path)})
    assert resp.status_code == 200
    assert resp.json()["paths"] == ["C:\\a.zip", "C:\\b.png"]
    assert seen["cmd"][0] == "powershell.exe"
    assert seen["env"]["KKS_PICK_INIT_DIR"] == str(tmp_path)


def test_cards_set_author_and_persist_across_sync(tmp_path: Path):
    """验证 /api/cards/set-author 支持移库备份、更新卡片/依赖索引，且重扫后保留手动作者。"""
    client, cfg = _setup_client(tmp_path)
    fem_dir = Path(cfg["paths"]["chara_female_dir"])
    dst_card = fem_dir / "_未分类" / "demo_girl.png"
    make_synthetic_chara_card(dst_card, sex=1, author="OrigAuthor")

    # 先同步一次建立卡片索引
    sjob = client.post("/api/index/sync", json={"include_scenes": False}).json()["job_id"]
    with client.stream("GET", f"/api/jobs/{sjob}/events") as sse:
        _ = "".join(sse.iter_text())

    resp = client.post("/api/cards/set-author", json={
        "paths": [str(dst_card)],
        "author": "TestManualAuthor",
        "move_to_folder": True,
    })
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["updated"]) == 1
    new_path = Path(data["updated"][0]["path"])
    assert new_path.is_file() and new_path.parent.name == "TestManualAuthor"
    assert not dst_card.exists()

    # 再次全量同步后，画廊详情仍保留手动作者
    sjob2 = client.post("/api/index/sync", json={"include_scenes": False}).json()["job_id"]
    with client.stream("GET", f"/api/jobs/{sjob2}/events") as sse:
        _ = "".join(sse.iter_text())
    detail = client.get(f"/api/gallery/detail?path={new_path}").json()
    assert detail["author"] == "TestManualAuthor"
    assert detail["folder_name"] == "TestManualAuthor"

    # write_to_card=True：写入卡内 KKEx，备份保留原文件，且全新空库重扫仍能直接从卡内读出作者
    resp2 = client.post("/api/cards/set-author", json={
        "paths": [str(new_path)],
        "author": "EmbeddedAuthor",
        "move_to_folder": False,
        "write_to_card": True,
    })
    assert resp2.status_code == 200
    d2 = resp2.json()
    assert d2["written_count"] == 1
    assert d2["updated"][0]["written_to_card"] is True
    assert Path(d2["backup_session"]).is_dir()

    fresh_db = IndexDB(tmp_path / "fresh.sqlite")
    fresh_db.sync_cards(cfg, include_scenes=False)
    fresh_detail = fresh_db.get_card_detail(str(new_path))
    assert fresh_detail["author"] == "EmbeddedAuthor"
    assert fresh_detail["author_source"] == "authordata"
