# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Planned
- BepInEx plugin management (`BepInEx/plugins/` & `patchers/` scanning, enable/disable toggle, version conflict checks, and backup/quarantine).

## [2.0.0] - 2026-12-15

### Added
- **Smart Import Engine**: Supports mixed `.zip` / `.7z` / `.rar` archives (with nested archive extraction up to 3 levels), `cp437 -> gbk` / `Shift-JIS` filename recovery, zip-slip protection, automatic routing (female/male character, coordinate, scene, zipmod), Kana ↔ Romaji author matching, duplicate/version-conflict detection, and zero-overwrite placement.
- **SQLite WAL Incremental Index & Gallery**: Fast multi-threaded incremental sync for thousands of zipmods and cards, paginated gallery with filtering, dependency inspection, and lossless `marco.authordata` writeback.
- **Organizer & Deduplication**: Author-folder organizer with mandatory `move`-only guard for same-library zipmods, plus content SHA-256 and same-GUID deduplication with backup quarantine.
- **Missing Mod Diagnostics & Downloader**: Offline dependency scanner, persistent `manual_links.json` editor, on-demand BetterRepack & KK Archive source refresh, and deadline-bounded downloads with strict `manifest.xml` GUID verification.
- **KK-Only Zipmod Compatibility & Converter**: Risk-classified `<game>Koikatsu Sunshine</game>` manifest patcher with backup sessions, plus experimental KK ↔ KKS character card conversion with structural read-back verification.
- **Desktop Workbench**: FastAPI + SSE backend with `pywebview` window shell (and `msedge --app` fallback), light/dark themes, and `--selftest` CLI flag.
- **Open-Source Packaging**: Standalone `kks-card-mod-plugin-manager` repository layout, MIT license, synthetic card test fixtures for CI, and bilingual documentation.
