#!/usr/bin/env python3
"""Build a self-contained portable Windows release of KKS Studio Desk.

Outputs:
  <out-dir>/KKS-Studio-Desk/                       PyInstaller --onedir bundle
  <out-dir>/KKS-Studio-Desk-v<ver>-win-<arch>-portable.zip

Usage:
  python scripts/build_portable.py [--arch x64|x86|arm64] [--smoke]
                                   [--skip-icon] [--out-dir dist]
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "KKS-Studio-Desk"
ICON_REL = Path("assets") / f"{APP_NAME}.ico"

README_PORTABLE = """KKS Studio Desk — 便携版使用说明 / Portable Edition
==================================================

1. 解压位置
   将整个压缩包解压到任意可写目录（推荐例如：D:\\KKS-Studio-Desk）。
   请勿放入 Program Files 等需要管理员权限的只读目录。

2. 启动方式
   双击文件夹内的 KKS-Studio-Desk.exe 即可启动。

3. 数据位置
   全部配置、运行时数据、日志以及 WebView2 缓存都严格保存在本文件夹内部：
     - config.json
     - runtime/
   程序不会向 %LOCALAPPDATA%、%APPDATA% 或 %TEMP% 写入任何额外文件。

4. 卸载方式
   直接删除整个 KKS-Studio-Desk 文件夹即可完成卸载，无任何注册表或系统残留。

--------------------------------------------------
1. Unzip anywhere writable (e.g. D:\\KKS-Studio-Desk).
2. Double-click KKS-Studio-Desk.exe to launch.
3. All config/runtime/logs/WebView2 cache stay strictly inside this folder
   (zero %LOCALAPPDATA%/%TEMP% litter).
4. Delete this folder to uninstall.
"""


def read_version() -> str:
    init_py = ROOT / "card_mod_manager" / "__init__.py"
    if init_py.is_file():
        text = init_py.read_text(encoding="utf-8")
        m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.MULTILINE)
        if m:
            return m.group(1).strip()
    pyproject = ROOT / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8")
        m = re.search(r"""^\s*version\s*=\s*["']([^"']+)["']""", text, re.MULTILINE)
        if m:
            return m.group(1).strip()
    raise SystemExit("ERROR: unable to determine version from __init__.py or pyproject.toml")


def detect_arch() -> str:
    machine = (platform.machine() or "").lower()
    bits, _linkage = platform.architecture()
    if machine in ("arm64", "aarch64") or "ARM64" in bits.upper():
        return "arm64"
    # 32-bit x86 Python running under WOW64 on 64-bit Windows still reports machine == "AMD64"
    if sys.maxsize <= 2**32 or "32" in bits:
        return "x86"
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("x86", "i386", "i686", "i86pc"):
        return "x86"
    return "x64"


def ensure_icon(skip_icon: bool) -> Path | None:
    icon = ROOT / ICON_REL
    if icon.is_file():
        return icon
    if skip_icon:
        print("[build] icon missing but --skip-icon set; building without icon")
        return None
    make_icon = ROOT / "scripts" / "make_icon.py"
    print(f"[build] icon missing; generating via {make_icon}")
    subprocess.run([sys.executable, str(make_icon)], cwd=str(ROOT), check=True)
    if not icon.is_file():
        raise SystemExit(f"ERROR: failed to generate icon at {icon}")
    return icon


def has_webview() -> bool:
    try:
        import webview  # noqa: F401

        return True
    except Exception:
        return False


def write_entry_script() -> Path:
    build_dir = ROOT / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    entry = build_dir / "pyi_entry.py"
    entry.write_text(
        "from card_mod_manager.desktop import main\n"
        "\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    return entry


def run_pyinstaller(arch: str, out_dir: Path, icon: Path | None, version: str) -> Path:
    entry = write_entry_script()
    build_dir = ROOT / "build"
    distpath = out_dir
    workpath = build_dir / "pyinstaller-work"
    specpath = build_dir / "pyinstaller-spec"

    # PyInstaller --add-data uses os.pathsep (';' on Windows, ':' elsewhere)
    data_specs = [
        (ROOT / "card_mod_manager" / "web", "card_mod_manager/web"),
        (ROOT / "card_mod_manager" / "vendor" / "kktools", "card_mod_manager/vendor/kktools"),
        (ROOT / "card_mod_manager" / "plugin_catalog.json", "card_mod_manager"),
        (ROOT / "card_mod_manager" / "manual_links.json", "card_mod_manager"),
    ]
    for src, _dst in data_specs:
        if not src.exists():
            raise SystemExit(f"ERROR: required bundle source missing: {src}")

    hidden_imports = [
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "multipart",
        "python_multipart",
        "kktools_core",
        "kktools_core.kk_card",
        "kktools_core.scene_card",
    ]
    webview_ok = has_webview()
    if webview_ok:
        hidden_imports.append("webview")
        print("[build] pywebview detected; including webview/pythonnet/clr_loader assets")
    else:
        print("[build] pywebview not importable; building with Edge --app fallback only")

    excludes = [
        "pytest",
        "_pytest",
        "tkinter",
        "unittest",
        "pydoc",
        "doctest",
        "matplotlib",
        "numpy",
        "scipy",
        "pandas",
        "httpx",
    ]

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--noconsole",
        "--name",
        APP_NAME,
        "--distpath",
        str(distpath),
        "--workpath",
        str(workpath),
        "--specpath",
        str(specpath),
        "--paths",
        str(ROOT),
        "--paths",
        str(ROOT / "card_mod_manager" / "vendor" / "kktools"),
    ]
    if icon is not None:
        cmd += ["--icon", str(icon)]
    cmd += ["--collect-submodules", "kktools_core"]
    if webview_ok:
        cmd += ["--collect-all", "webview", "--collect-all", "pythonnet", "--collect-all", "clr_loader"]
    for src, dst in data_specs:
        cmd += ["--add-data", f"{src}{os.pathsep}{dst}"]
    for mod in hidden_imports:
        cmd += ["--hidden-import", mod]
    for mod in excludes:
        cmd += ["--exclude-module", mod]
    cmd += [str(entry)]

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    print(f"[build] building {APP_NAME} v{version} ({arch}) into {distpath}")
    # Ensure PyInstaller can resolve the package from the entry script location
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    subprocess.run(cmd, cwd=str(ROOT), env=env, check=True)

    app_dir = distpath / APP_NAME
    if not app_dir.is_dir():
        raise SystemExit(f"ERROR: PyInstaller did not produce {app_dir}")
    return app_dir


def write_portable_readme(app_dir: Path) -> None:
    (app_dir / "README_PORTABLE.txt").write_text(README_PORTABLE, encoding="utf-8")


def make_zip(app_dir: Path, out_dir: Path, version: str, arch: str) -> Path:
    zip_path = out_dir / f"{APP_NAME}-v{version}-win-{arch}-portable.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(app_dir.rglob("*")):
            arcname = Path(APP_NAME) / path.relative_to(app_dir)
            if path.is_dir():
                # Preserve empty directories as entries
                zf.writestr(arcname.as_posix() + "/", b"")
            else:
                zf.write(path, arcname.as_posix())
    return zip_path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _dir_names(key: str) -> set[str]:
    base = os.environ.get(key)
    if not base:
        return set()
    p = Path(base)
    if not p.is_dir():
        return set()
    try:
        return {c.name for c in p.iterdir() if c.is_dir()}
    except OSError:
        return set()


def _is_forbidden_dir_name(name: str) -> bool:
    low = name.lower()
    return (
        ("kks" in low)
        or ("studio desk" in low)
        or ("cardmod" in low)
        or ("pywebview" in low)
        or ("ebwebview" in low)
    )


def run_smoke(zip_path: Path) -> None:
    print(f"[smoke] extracting {zip_path.name} to a temporary directory")
    temp_root = Path(tempfile.mkdtemp(prefix="kks-smoke-"))
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(temp_root)

        app_dir = temp_root / APP_NAME
        exe = app_dir / f"{APP_NAME}.exe"
        if not exe.is_file():
            raise SystemExit(f"SMOKE FAIL: executable missing after extraction: {exe}")

        local_before = _dir_names("LOCALAPPDATA")
        roaming_before = _dir_names("APPDATA")
        temp_dir = Path(tempfile.gettempdir())
        temp_before = {p.name for p in temp_dir.iterdir()} if temp_dir.is_dir() else set()

        env = os.environ.copy()
        env["KKS_GAME_DIR"] = ""
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        print(f"[smoke] running {exe.name} --selftest")
        proc = subprocess.run(
            [str(exe), "--selftest"],
            cwd=str(app_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        print("[smoke] selftest output:\n" + output.strip())
        if proc.returncode != 0:
            raise SystemExit(f"SMOKE FAIL: selftest exited with code {proc.returncode}")

        pass_lines = [ln for ln in (proc.stdout or "").splitlines() if "[PASS]" in ln]
        fail_lines = [ln for ln in (proc.stdout or "").splitlines() if "[FAIL]" in ln]
        if fail_lines:
            raise SystemExit(f"SMOKE FAIL: selftest reported failures: {fail_lines}")
        if not pass_lines:
            raise SystemExit("SMOKE FAIL: no [PASS] lines found in selftest output")

        # Also verify truly consoleless detached execution (matches Explorer double-click where sys.stdout/stderr are None)
        print(f"[smoke] running detached consoleless {exe.name} --selftest")
        det_flags = getattr(subprocess, "DETACHED_PROCESS", 0)
        det_proc = subprocess.run(
            [str(exe), "--selftest"],
            cwd=str(app_dir),
            env=env,
            stdin=None,
            stdout=None,
            stderr=None,
            creationflags=det_flags,
            timeout=180,
        )
        if det_proc.returncode != 0:
            raise SystemExit(
                f"SMOKE FAIL: detached consoleless selftest exited with code {det_proc.returncode}"
            )

        # Verify data isolation: config.json and runtime/ inside app dir
        if not (app_dir / "config.json").is_file():
            raise SystemExit("SMOKE FAIL: config.json was not created inside the portable folder")
        if not (app_dir / "runtime").is_dir():
            raise SystemExit("SMOKE FAIL: runtime/ was not created inside the portable folder")

        # Verify no new folders leaked into LOCALAPPDATA / APPDATA
        for label, key, before in (
            ("%LOCALAPPDATA%", "LOCALAPPDATA", local_before),
            ("%APPDATA%", "APPDATA", roaming_before),
        ):
            after = _dir_names(key)
            new_names = sorted(n for n in (after - before) if _is_forbidden_dir_name(n))
            if new_names:
                raise SystemExit(
                    f"SMOKE FAIL: new app-like folder(s) appeared in {label}: {new_names}"
                )

        # Verify no app temp files leaked into system %TEMP%
        temp_after = {p.name for p in temp_dir.iterdir()} if temp_dir.is_dir() else set()
        leaked_tmp = sorted(
            n for n in (temp_after - temp_before)
            if n != temp_root.name and _is_forbidden_dir_name(n)
        )
        if leaked_tmp:
            raise SystemExit(f"SMOKE FAIL: app temp entry leaked into %TEMP%: {leaked_tmp}")

        print("[smoke] PASS: selftest ok, config.json & runtime/ present, no LOCALAPPDATA/APPDATA/%TEMP% litter")
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Build portable KKS Studio Desk release")
    ap.add_argument(
        "--arch",
        default="auto",
        help="Target architecture: x64, x86, arm64 (default: auto-detect)",
    )
    ap.add_argument("--smoke", action="store_true", help="Run post-build smoke test on the zip")
    ap.add_argument("--skip-icon", action="store_true", help="Do not generate icon if missing")
    ap.add_argument("--out-dir", default="dist", help="Output directory (default: dist)")
    args = ap.parse_args()

    host_arch = detect_arch()
    arch = args.arch.lower()
    if arch in ("auto", "detect", ""):
        arch = host_arch
    if arch not in ("x64", "x86", "arm64"):
        raise SystemExit(f"ERROR: unsupported --arch {args.arch!r} (expected x64, x86, or arm64)")
    if arch != host_arch:
        raise SystemExit(
            f"ERROR: requested --arch {arch} does not match current Python interpreter arch ({host_arch}). "
            f"Run with a native {arch} Python interpreter to avoid shipping a mislabeled binary."
        )

    version = read_version()
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = (Path.cwd() / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    icon = ensure_icon(args.skip_icon)
    app_dir = run_pyinstaller(arch, out_dir, icon, version)
    write_portable_readme(app_dir)
    zip_path = make_zip(app_dir, out_dir, version, arch)

    size = zip_path.stat().st_size
    digest = sha256_file(zip_path)
    print(f"[done] {zip_path}")
    print(f"[done] size:   {size} bytes ({size / (1024 * 1024):.2f} MiB)")
    print(f"[done] sha256: {digest}")

    if args.smoke:
        run_smoke(zip_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
