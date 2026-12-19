# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.3.0] - 2026-12-20

### Added
- **MaterialEditor Shader Conflict Guard**: Upgraded the mods SQLite index schema to v3 (`mod_shaders` + `unity_version`) to extract shader names and Unity versions from `.zipmod` bundles; added soft-intercept warnings in Smart Import (`01`) when an incoming KK/legacy Unity shader zipmod collides by shader name with an installed KKS-native shader (e.g., `KKUTS*`); added a new **Shader Conflict (`shader_conflict`)** strategy in Organize & Dedup (`03`) with safe backup quarantine.
- **Coordinate Card Smart Rename & Gallery Name Inference**: Added the `Organize → Coordinate Smart Rename` tab grouping coordinate cards by their real disk subdirectory under `coordinate_dir` (root `.` shown as `(Root)`), with 3-tier confidence naming (embedded `coordinateName` > dedicated primary outfit zipmod with CJK preference > candidate chips and inline editing for mix-and-match cards), optional `[Author]` prefix toggle, lossless filename-only renaming (zero `.png` payload mutation) with DB rollback on failure, and instant one-click undo. Enhanced Gallery (`02`) to display inferred outfit names for generic `KKCoordeF_*` cards, search linked zipmod names, and rename individual cards from the detail drawer.

## [2.2.1] - 2026-12-19

### Fixed
- **Settings Live Draft Path Validation**: Added `POST /api/settings/validate` so picking, deriving, or typing unsaved directory paths in Settings updates existence badges in real time without clicking Save first (`fbe396a`).
- **Import Cancel & Selection UX**: Added a dedicated `Cancel Import` (`取消导入`) button next to `Confirm Import` in the bottom sticky bar, clarified `Deselect All` / `Deselect Filtered` (`取消全选` / `取消当前勾选`) labels across all 4 languages (`zh-CN` / `zh-TW` / `en` / `ja`), dynamically disabled selection buttons when nothing is selected or selectable, made session discard resilient with filter reset, and fixed origin checkbox state when error items are present.
- **Dynamic User-Agent Version**: Synced HTTP `User-Agent` strings in `missing_mods.py` and `plugins.py` with `card_mod_manager.__version__`.

## [2.2.0] - 2026-12-16

### Added
- **Rebrand to KKS Studio Desk**: Unified display name (`KKS Studio Desk`), subtitle (`CARD · MOD · PLUGIN`), crisp 1.5px geometric SVG brand emblem (fixing the old `CMM` border overflow), multi-resolution `assets/KKS-Studio-Desk.ico`, and `kks-studio-desk` CLI alias (keeping `card_mod_manager` package and legacy `*_CardModManager_*` backup recognition backward-compatible).
- **4-Language i18n & OS Auto-Detection**: Full UI localization for Simplified Chinese (`zh-CN`), Traditional Chinese (`zh-TW`), English (`en`), and Japanese (`ja`), defaulting to the Windows OS UI language (`ui.language = "auto"`) with instant live switching in Settings.
- **Zero-Litter Portable Executables (`win-x64` / `win-x86` / `win-arm64`)**: Added `scripts/build_portable.py` and `.github/workflows/release.yml` to publish self-contained `--onedir` portable `.zip` releases + `SHA256SUMS.txt`. All config, logs, caches, staging temp dirs, and `WEBVIEW2_USER_DATA_FOLDER` stay strictly inside the application folder with zero writes to `%LOCALAPPDATA%` or `%TEMP%`.
- **4-Layer Plugin Update Verification**: Added `ignored`/`installed` receipts, per-asset matching, HTTP Range ZIP Central Directory CRC-32 verification, and `needs_review` states, plus default-collapsed repo cards with visibility filter chips.
- **Strict Debug Mode & Diagnostic Bundle**: Added Settings `Debug & Logs` tab with dual-sink rotating logs (`app.log` + `events.jsonl`), live viewer, redacted Markdown summary, and one-click sanitized `.zip` Bug Diagnostic Bundle export.
- **Performance Benchmark Tooling**: Added read-only `scripts/bench_perf.py` for before/after latency & payload profiling.

### Changed & Optimized
- **Entry-Level Laptop Performance Overhaul**:
  - **SQLite Engine**: Thread-local connection reuse, single-time WAL setup, low-RAM PRAGMAs, composite covering indexes, SQL pushdown + `PRAGMA data_version`-guarded missing-mod caching (reducing real-library `scene` missing sort from ~839 ms to ~4 ms and missing-mod scan from ~181 ms to ~0.5 ms), chunked sync commits, and batched author updates.
  - **Plugin Scanner**: Recursive `os.scandir` + persisted `(rel_path, size, mtime_ns)` DLL metadata cache + `LogOutput.log`/`plugin_catalog.json` mtime caching (reducing repeat plugin tab scans from ~492 ms to ~17 ms).
  - **Thumbnails & Cold Start**: Added `?w=320` WebP/JPEG disk-cached grid thumbnails (cutting transfer size by ~92%) with `ETag`/`304 Not Modified` and cached allowed-root resolution; lazy-loaded `kkloader` and `Pillow`.
  - **Frontend Rendering & Deduplication**: Debounced partial list rendering + container event delegation across Gallery, Plugins, Backups, Missing, and Settings Debug logs; added CSS `content-visibility: auto`, removed idle GPU `will-change` layers and forced reflows, and consolidated shared JS/CSS helpers.
- **Copy Polish**: Refined all Chinese/multilingual UI copy and README documentation to remove awkward phrasing.

### Fixed
- **Existing-Files-Only Plugin Archive Updates**: Updating a plugin from a bundle archive now only updates already-installed files (including cross-subdirectory DLL relocation for HF Patch folder layouts and `.disabled`/`.dl_` states) instead of installing unrelated new plugins by default, with an explicit opt-in checkbox when new files are desired.
- **Unsupported Package Guard**: Blocked `.nupkg` / NuGet package assets and improved `AssimpNetter` dependency library classification across both backend and frontend.
- **Modal & Background Job Stability**: Fixed modal close/cancel click cancellation during pointer drags, and isolated cross-view background jobs so switching tabs never clobbers the active view.

## [2.1.0] - 2026-12-16

### Added
- **BepInEx Plugin Management (`05`)**: Pure-offline local scanner for `BepInEx/plugins` and `BepInEx/patchers` (`.dll` & `.dll.disabled`), pure-Python PE `VS_VERSION_INFO` and embedded GitHub URL extractor, library DLL filter, 3-tier repo mapping (`user > embedded > catalog`), repo-grouped & flat DLL views with clickable GitHub links, inline repo binding (`runtime/plugin_links.json`), on-demand manual update checks (ETag/Token/proxy/rate-limit), filtered `BepInEx` pre-update backup, anti-downgrade protection, `BepInEx/config/*.cfg` preservation, and `.dll.disabled` enable/disable toggles.
- **Unified Plugin Ingestion in Smart Import (`01`)**: Supports `.dll` and `BepInEx/` archives with companion files, inline editable target path & GitHub repo binding (with per-origin batch fill), plus a manual **Import from GitHub Repo/Release** modal flow.
- **Backup Archive & Restore Center (`07`)**: Distinguishes managed sessions (`.cmm_backup.json` / `*_CardModManager_*`) from external unmanaged folders, supports pin/unpin permanent retention, detail inspection drawer with exclusion statistics, one-click restore (`bepinex_snapshot` with automatic `bepinex_pre_restore` snapshot and non-overwriting `quarantine_files` restore), and default 30-day startup/manual cleanup to Windows Recycle Bin (`SHFileOperationW`).
- **Full 5-Tab Settings Workbench (`08`)**: Upgraded from a narrow modal to a widescreen 5-tab settings page (`Paths & Derive`, `Plugins & GitHub`, `Backups & Cleanup`, `Sources / Authors / UI`, and a red-zone `Danger Settings` panel requiring secondary confirmation for each of 5 opt-in overrides, while keeping `never_overwrite` and same-library zipmod `move`-only permanently locked).
- **Unified Archival Editorial UI**: Harmonized all 8 views (`01`–`08`) with shared semantic CSS components, zero-Emoji 1.5px linear SVG icons, and verified light/darkroom contrast.

## [2.0.0] - 2026-12-15

### Added
- **Smart Import Engine**: Supports mixed `.zip` / `.7z` / `.rar` archives (with nested archive extraction up to 3 levels), `cp437 -> gbk` / `Shift-JIS` filename recovery, zip-slip protection, automatic routing (female/male character, coordinate, scene, zipmod), Kana ↔ Romaji author matching, duplicate/version-conflict detection, and zero-overwrite placement.
- **SQLite WAL Incremental Index & Gallery**: Fast multi-threaded incremental sync for thousands of zipmods and cards, paginated gallery with filtering, dependency inspection, and lossless `marco.authordata` writeback.
- **Organizer & Deduplication**: Author-folder organizer with mandatory `move`-only guard for same-library zipmods, plus content SHA-256 and same-GUID deduplication with backup quarantine.
- **Missing Mod Diagnostics & Downloader**: Offline dependency scanner, persistent `manual_links.json` editor, on-demand BetterRepack & KK Archive source refresh, and deadline-bounded downloads with strict `manifest.xml` GUID verification.
- **KK-Only Zipmod Compatibility & Converter**: Risk-classified `<game>Koikatsu Sunshine</game>` manifest patcher with backup sessions, plus experimental KK ↔ KKS character card conversion with structural read-back verification.
- **Desktop Workbench**: FastAPI + SSE backend with `pywebview` window shell (and `msedge --app` fallback), light/dark themes, and `--selftest` CLI flag.
- **Open-Source Packaging**: Standalone `kks-card-mod-plugin-manager` repository layout, MIT license, synthetic card test fixtures for CI, and bilingual documentation.
