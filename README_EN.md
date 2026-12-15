# KKS CardModManager (`kks-card-mod-plugin-manager`)

[简体中文](README.md) | English

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/pywebview-Desktop_UI-222222?style=flat-square" alt="pywebview" />
  <img src="https://img.shields.io/badge/AI-Gemini-8E75B2?style=flat-square&logo=googlegemini&logoColor=white" alt="Gemini" />
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml"><img src="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/releases"><img src="https://img.shields.io/badge/Release-v2.0.0-blue?style=flat-square" alt="Release v2.0.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" /></a>
</p>

An all-in-one desktop manager for **Koikatsu Sunshine (KKS)**: **Character / Coordinate / Scene card management, Zipmod organization & deduplication, missing mod diagnostics & verified downloading, KK-only zipmod compatibility patching, card conversion**, with **BepInEx plugin management** planned next.

---

## Features

1. **Smart Batch Import**
   - Drag-and-drop or browse mixed `.zip` / `.7z` / `.rar` archives (including nested archives), loose cards, and `.zipmod` / `.zipmod.xltd` files.
   - Restores `cp437 -> gbk` / `Shift-JIS` CJK filenames inside archives and blocks zip-slip path traversal.
   - Routes female/male character cards, coordinate cards, scene cards, and zipmods automatically; normalizes author aliases and Japanese Kana ↔ Romaji equivalents.
   - Previews **exact duplicates (skip)**, **same-GUID version conflicts (compare & quarantine old before installing new)**, and **same-filename different-GUID collisions (auto-numbered)**.

2. **Card & Dependency Gallery**
   - Fast SQLite WAL incremental indexer that only re-parses modified files across thousands of zipmods and cards.
   - Filter by card type (female, male, coordinate, scene), keyword, author, or "missing mods only".
   - Detail drawer shows per-card mod GUID status and lets you update the author with optional lossless writeback to `marco.authordata` inside the card.

3. **Library Organizer & Deduplication**
   - Organize cards and zipmods into author folders.
   - **Sideloader safety rule**: zipmod organization inside the same library is locked to `move` (never `copy`) to prevent duplicate GUIDs.
   - Dual-mode deduplication (**content SHA-256** and **same-GUID conflict**); quarantined items are always backed up to `backup_root` rather than permanently deleted.

4. **Missing Mod Diagnostics & On-Demand Download**
   - Instant offline scan across character, coordinate, and optional scene cards, flagging missing GUIDs and KK-only mods skipped by KKS Sideloader.
   - Manage verified custom sources in `manual_links.json` or refresh **BetterRepack** / **KK Archive** indexes on demand.
   - Downloads enforce a total `deadline`, size cap, and strict `manifest.xml` GUID verification before filing by author.

5. **KK-Only Zipmod Compatibility & KK↔KKS Converter**
   - Scans `mods/` for zipmods marked only `<game>Koikatsu</game>`, classifies risk (`safe` / `caution` / `conflict`), backs up originals, and patches `<game>Koikatsu Sunshine</game>`.
   - Experimental offline KK ↔ KKS character card converter with read-back structural verification (never overwrites original cards).

> **UI Screenshots**: Safe sample screenshots (light & dark themes, without private card data) will be added in a future update.

---

## Safety Guarantees

- **Never overwrite existing files (`never_overwrite = true`)**: All import, move, writeback, and patch operations auto-rename or create timestamped backup sessions first.
- **No duplicate zipmod copies**: Prevents duplicate GUID `.zipmod` files inside `mods/`.
- **Localhost-only server**: Binds strictly to `127.0.0.1` on an ephemeral port.

---

## Quick Start

### Requirements

- **OS**: Windows 10 / 11 (uses Edge WebView2 via `pywebview`, falling back to `msedge --app` or default browser; `.7z`/`.rar` extraction uses built-in Windows `tar.exe`)
- **Python**: **3.12+**

### Setup & Launch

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

# Full mode (optional: point to your local KKS install for real-card integration tests)
$env:KKS_GAME_DIR = "F:\Koikatsu Sunshine"
pytest -v
```

---

## Roadmap

- [x] **v2.0.0**: Card & Zipmod import, gallery, organize & dedup, missing mod diagnostics/download, KK-only compat patcher, and KK↔KKS converter
- [ ] **v2.1.0 (Planned)**: **BepInEx Plugin Management** (`BepInEx/plugins/` & `patchers/` scanner, enable/disable toggle, version checks, backup & quarantine)
- [ ] **UI Polish**: Add clean sample screenshots for light & dark themes

---

## Collaborators

| Collaborator | Role | Notes |
|---|---|---|
| **lemonir** | Creator & Lead Maintainer | Product direction, architecture decisions, real-library verification |
| **姐姐 (Antigravity / Gemini)** | AI Co-Author | Core engines, web workbench UI, automated tests & documentation (`Co-authored-by: gemini-code-assist[bot]`) |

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
