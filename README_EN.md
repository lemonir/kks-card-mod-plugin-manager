# KKS Studio Desk (`kks-card-mod-plugin-manager`)

[简体中文](README.md) | English

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/pywebview-Desktop_UI-222222?style=flat-square&logo=windows&logoColor=white" alt="pywebview" />
  <img src="https://img.shields.io/badge/i18n-ZH--CN%20%7C%20ZH--TW%20%7C%20EN%20%7C%20JA-A63D2B?style=flat-square" alt="4 Languages" />
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml"><img src="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/releases"><img src="https://img.shields.io/badge/Release-v2.3.0-blue?style=flat-square" alt="Release v2.3.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" /></a>
</p>

A lightweight, all-in-one desktop workbench for **Koikatsu Sunshine (KKS)**: **Character / Coordinate / Scene card management, Zipmod organization & deduplication, missing mod diagnostics & verified downloading, BepInEx plugin management & manual safe updates, KK-only zipmod compatibility patching, card conversion, and a backup/restore archive center**. Ships as **zero-litter portable Windows builds** (`win-x64` / `win-x86` / `win-arm64`), supports **4 languages**, and is tuned for smooth operation on entry-level laptops.

---

## Features

1. **Smart Batch Import (01 Import)**
   - Drag-and-drop or browse mixed `.zip` / `.7z` / `.rar` archives (including nested archives), loose cards, `.zipmod` / `.zipmod.xltd`, and **BepInEx plugins (`.dll` or archives with `BepInEx/`)**, or **import plugins directly from GitHub repositories/releases**.
   - Restores `cp437 -> gbk` / `Shift-JIS` CJK filenames inside archives and blocks zip-slip path traversal.
   - Routes female/male character cards, coordinate cards, scene cards, zipmods, and BepInEx plugins automatically; normalizes author aliases and Japanese Kana ↔ Romaji equivalents, and binds plugin GitHub repo links on import.
   - Previews **exact duplicates (skip)**, **same-GUID version conflicts (quarantine old before upgrading)**, **MaterialEditor shader-name conflict soft-intercepts**, **plugin anti-downgrade protection**, and **same-filename different-GUID collisions (auto-numbered)**.

2. **Card & Dependency Gallery**
   - Fast SQLite WAL incremental indexer that only re-parses modified files across thousands of zipmods and cards.
   - Filter by card type (female, male, coordinate, scene), keyword (coordinate search also matches linked zipmod names), author, or "missing mods only".
   - Detail drawer shows per-card mod GUID status, supports updating the author with optional lossless writeback to `marco.authordata`, and provides single-card filename rename with quick-fill suggestions.

3. **Library Organizer & Deduplication**
   - Organize cards and zipmods into author folders.
   - **Sideloader safety rule**: zipmod organization inside the same library is locked to `move` (never `copy`) to prevent duplicate GUIDs.
   - Three-mode deduplication (**content SHA-256**, **same-GUID conflict**, and **MaterialEditor shader conflict**); quarantined items are always backed up to `backup_root` rather than permanently deleted.
   - **Coordinate Smart Rename**: Groups coordinate cards by their real disk subdirectory under `coordinate_dir` (root shown as `(Root)`), infers names in 3 confidence tiers (embedded `coordinateName` > dedicated primary outfit zipmod with CJK preference > candidate chips for mix-and-match), supports an optional `[Author]` prefix, performs lossless filename-only renames (zero `.png` payload edits), and offers instant one-click undo.

4. **Missing Mod Diagnostics & On-Demand Download**
   - Instant offline scan across character, coordinate, and optional scene cards, flagging missing GUIDs and KK-only mods skipped by KKS Sideloader.
   - Manage verified custom sources in `manual_links.json` or refresh **BetterRepack** / **KK Archive** indexes on demand.
   - Downloads enforce a total `deadline`, size cap, and strict `manifest.xml` GUID verification before filing by author.

5. **BepInEx Plugin Management & Manual Updates (05 Plugins)**
   - Fast incremental offline scanner for `BepInEx/plugins` and `BepInEx/patchers` (`.dll` & `.dll.disabled`) with cached PE version & embedded GitHub URL extraction, library DLL filtering, default-collapsed repo cards, and Repo-Grouped / Flat DLL views.
   - 3-tier GitHub repository resolution (`user overrides` > `embedded DLL URL` > `bundled open-source catalog`) with clickable repo links and inline editing.
   - **Strictly manual update checks**: never phones home on startup or scan; uses a 4-layer check engine (ignored/installed receipts → per-asset match → HTTP Range ZIP CRC-32 → semver/review). Bundle updates **only update existing local files by default** (with subdirectory relocation and an opt-in checkbox for new files), check running game processes, create a log/cache-filtered `BepInEx` backup snapshot first, preserve `BepInEx/config/*.cfg`, and guard against downgrades.

6. **KK-Only Zipmod Compatibility & KK↔KKS Converter (06 Convert)**
   - Scans `mods/` for zipmods marked only `<game>Koikatsu</game>`, classifies risk (`safe` / `caution` / `conflict`), backs up originals, and patches `<game>Koikatsu Sunshine</game>`.
   - Experimental offline KK ↔ KKS character card converter with read-back structural verification (never overwrites original cards).

7. **Backup Archive & One-Click Restore (07 Backups)**
   - Separates tool-managed backups from external manual folders, supports pin/unpin permanent protection, detail drawer with exclusion metrics, one-click restore (with automatic `bepinex_pre_restore` protection snapshot), and default 30-day cleanup to the Windows Recycle Bin.

8. **Widescreen Settings, 4 Languages & Debug Diagnostics (08 Settings)**
   - One-click path derivation from `game_root` with live validation dots, masked GitHub Token & exclusion rules, backup retention presets, live **4-language switcher (`zh-CN` / `zh-TW` / `en` / `ja`, OS auto-detected by default)**, dual themes, a **Debug & Diagnostics** tab (live log viewer + sanitized `.zip` Bug Bundle export), and a red-zone Danger Settings tab (5 opt-in overrides gated by confirmation modals).

## Screenshots

Generated cleanly by [`scripts/capture_screenshots.py`](scripts/capture_screenshots.py) using 100% synthetic demo data (**zero private cards or local user paths**), showcasing both Light and Dark themes:

| Gallery (Light Theme) | Coordinate Smart Rename (Dark Theme) |
| :---: | :---: |
| ![Gallery - Light Theme](assets/screenshots/gallery-light.png) | ![Coordinate Smart Rename - Dark Theme](assets/screenshots/rename-dark.png) |
| **Shader Conflict Dedup (Light Theme)** | **BepInEx Plugins (Dark Theme)** |
| ![Shader Conflict Dedup - Light Theme](assets/screenshots/shader-dedup-light.png) | ![BepInEx Plugins - Dark Theme](assets/screenshots/plugins-dark.png) |

---

## Safety Guarantees

- **Never overwrite existing files (`never_overwrite = true`)**: All import, move, writeback, and patch operations auto-rename or create timestamped backup sessions first.
- **No duplicate zipmod copies**: Prevents duplicate GUID `.zipmod` files inside `mods/`.
- **Localhost-only server**: Binds strictly to `127.0.0.1` on an ephemeral port.

---

## Quick Start

### Option A: Portable Release (Recommended, No Python Needed)

Download the portable `.zip` for your Windows architecture from [GitHub Releases](https://github.com/lemonir/kks-card-mod-plugin-manager/releases):

- `KKS-Studio-Desk-v2.3.0-win-x64-portable.zip` (standard 64-bit Windows)
- `KKS-Studio-Desk-v2.3.0-win-x86-portable.zip` (32-bit Windows)
- `KKS-Studio-Desk-v2.3.0-win-arm64-portable.zip` (Windows ARM64 laptops)

Extract to any **writable folder** (e.g., `D:\KKS-Studio-Desk`; avoid read-only `Program Files`) and launch `KKS-Studio-Desk.exe`:
- **100% self-contained, zero external litter**: `config.json`, `runtime/`, indexes, logs, temporary staging folders, and `WEBVIEW2_USER_DATA_FOLDER` stay strictly inside the extracted folder (zero writes to `%LOCALAPPDATA%`, `%APPDATA%`, or `%TEMP%`). Delete the folder to uninstall cleanly.
- Because open-source releases are unsigned, verify `SHA256SUMS.txt` if Windows SmartScreen prompts on first launch.

### Option B: Run from Source

#### Requirements

- **OS**: Windows 10 / 11 (uses Edge WebView2 via `pywebview`, falling back to `msedge --app` or default browser; `.7z`/`.rar` extraction uses built-in Windows `tar.exe`)
- **Python**: **3.12+**

#### Setup & Launch

```powershell
git clone https://github.com/lemonir/kks-card-mod-plugin-manager.git
cd kks-card-mod-plugin-manager

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

Launch the desktop app:

```powershell
# Option 1: Launcher script (auto-detects .venv)
.\start_gui.bat

# Option 2: Python module
python -m card_mod_manager

# Option 3: Headless self-test
python -m card_mod_manager --selftest
```

First launch creates `card_mod_manager/config.json` (gitignored). Open **Settings** in the UI to set your game and backup directories (see [config.example.json](config.example.json)).

### Running Tests

```powershell
# CI / offline mode (uses synthetic card fixtures, no game install required)
pytest -v

# Full mode (optional: point to your local KKS install for read-only real-library tests)
$env:KKS_GAME_DIR = "D:\Games\Koikatsu Sunshine"
pytest -v
```

---

## Roadmap

- [x] **v2.0.0**: Card & Zipmod import, gallery, organize & dedup, missing mod diagnostics/download, KK-only compat patcher, and KK↔KKS converter
- [x] **v2.1.0**: BepInEx Plugin Management & Manual Safe Updates, Backup & Restore Center, Widescreen Settings (with Danger Zone), and unified dual-theme UI
- [x] **v2.2.0**: **KKS Studio Desk** rebrand + SVG/ICO emblem, 4-language auto-detected i18n, existing-files-only plugin updates, 4-layer update check + Debug Diagnostics, low-spec performance overhaul, and zero-litter portable builds (`win-x64` / `win-x86` / `win-arm64`)
- [x] **v2.2.1**: Live unsaved path validation in Settings, import cancel button & clearer selection UX
- [x] **v2.3.0**: MaterialEditor shader-name conflict guard & dedup, coordinate smart rename (real subdirectory grouping + 3-tier inference + lossless rename & one-click undo), and Gallery mod-inferred name search
- [x] **UI Polish**: Add clean sample screenshots for light & dark themes ([`scripts/capture_screenshots.py`](scripts/capture_screenshots.py))

---

## Collaborators

| Collaborator | Role | Notes |
|---|---|---|
| **lemonir** | Creator & Lead Maintainer | Product direction, architecture decisions, real-library verification |
| **Antigravity / Gemini** | AI Co-Author | Core engines, web workbench UI, automated tests & documentation (`Co-authored-by: gemini-code-assist[bot]`) |

---

## Credits

- [kktools](card_mod_manager/vendor/kktools/LICENSE) by galact-byte (MIT License) — `kktools_core` binary card reader
- [kkloader](https://github.com/great-majority/kkloader) — character card block serialization
- [FastAPI](https://fastapi.tiangolo.com/) & [pywebview](https://pywebview.flowrl.com/)
- **BetterRepack** & **KK Archive** — community mod index sources

## Disclaimer

This is an unofficial community utility not affiliated with Illusion or ILLGAMES. Always keep backups of your game data before batch operations.

## License

Licensed under the [MIT License](LICENSE).
