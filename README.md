# KKS Studio Desk (`kks-card-mod-plugin-manager`)

简体中文 | [English](README_EN.md)

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/pywebview-Desktop_UI-222222?style=flat-square&logo=windows&logoColor=white" alt="pywebview" />
  <img src="https://img.shields.io/badge/i18n-简中%20%7C%20繁中%20%7C%20EN%20%7C%20日本語-A63D2B?style=flat-square" alt="4 Languages" />
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml"><img src="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/releases"><img src="https://img.shields.io/badge/Release-v2.3.0-blue?style=flat-square" alt="Release v2.3.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" /></a>
</p>

面向 **Koikatsu Sunshine (KKS / 恋活 Sunshine)** 的轻量级一站式桌面工具，集成 **角色卡 / 服装卡 / 场景卡管理、Zipmod 归档与去重、缺失 Mod 诊断与联网补齐、BepInEx 插件管理与手动安全更新、纯 KK 包兼容修复、卡片转换与备份还原中心**。提供**零外部残留的绿色便携可执行版**（支持 `win-x64` / `win-x86` / `win-arm64`）、**四语言界面**与针对入门级笔记本深度调优的毫秒级索引引擎。

---

## 核心功能

1. **一键智能导入（01 Import）**
   - 支持混合拖拽或选择 `.zip` / `.7z` / `.rar`（含嵌套压缩包，自动展开）、散落卡片、`.zipmod` / `.zipmod.xltd` 与 **BepInEx 插件（`.dll` 或含 `BepInEx/` 结构的压缩包）**，并支持 **从 GitHub 仓库/Release 直接拉取插件包预览入库**。
   - 自动还原 `cp437 -> gbk` / `Shift-JIS` 压缩包中文与日文文件名，内置 Zip-Slip 路径穿越防护。
   - 自动按女卡 / 男卡 / 服装卡 / 场景卡 / Zipmod / BepInEx 插件分流，支持作者名别名归一化与日文假名 ↔ 罗马音等价对齐，插件支持预览期编辑目标路径与 GitHub 仓库地址（入库同步绑定）。
   - 预览阶段即计算 **完全重复（跳过）**、**同 GUID 版本冲突（先备份隔离旧版再升级）**、**MaterialEditor 着色器同名冲突软拦截**、**插件防降级保护** 与 **同名不同 GUID（自动编号入库）**。

2. **卡片与依赖画廊（02 Gallery）**
   - 基于 SQLite WAL + 复合覆盖索引与版本守卫缓存的高速增量索引，实测万级 Zipmod 与数千张卡片的筛选/缺失排序仅需数毫秒，配合 WebP/JPEG 轻量网格缩略图缓存（`ETag`/`304`），8 GB 内存与核显笔记本也能流畅翻页。
   - 支持按女卡 / 男卡 / 服装卡 / 场景卡切换、关键词搜索（服装卡同步匹配关联 Zipmod 名称）、作者筛选与「仅看缺失 Mod」。
   - 详情抽屉展示卡片依赖的 Mod GUID 状态，支持手动修改作者并可选**无损写回卡内 `marco.authordata`**，也支持单卡文件名重命名与候选名快捷填充。

3. **库内整理与去重（Organize & Dedup）**
   - 支持按作者目录一键整理卡片与 Zipmod。
   - **Sideloader 安全红线**：`zipmod` 同库整理强制锁定 `move`、禁止 `copy`，防止 Sideloader 加载重复 GUID 导致游戏异常。
   - 提供 **内容 SHA-256 重复**、**同 GUID 版本冲突** 与 **MaterialEditor 着色器冲突（`shader_conflict`）** 三模式去重，清理前全量备份并隔离到 `backup_root`，永不直接物理删除。
   - 新增 **服装卡智能重命名**：按 `coordinate_dir` 真实磁盘子目录分组（根目录显示为 `(根目录)`），三级置信度推断（卡内真实名称 > 专属主套装 Mod 偏好中文名 > 混搭候选芯片手选），支持可选 `[作者]` 前缀、无损仅改文件名（不改 `.png` 内容）与一键撤销。

4. **缺失 Mod 诊断与按需联网补齐（Missing Mods）**
   - 离线秒扫全库卡片依赖，标记缺失与被 KKS Sideloader 跳过的纯 KK 包。
   - 支持维护本地 `manual_links.json` 核实来源，并可按需联网刷新 **BetterRepack** 与 **KK Archive** 源索引。
   - 下载强制携带总时长 `deadline`、大小上限与 `manifest.xml` 精确 GUID 校验，通过后自动按作者归档。

5. **BepInEx 插件管理与手动更新（05 Plugins）**
   - 纯离线增量扫描 `BepInEx/plugins` 与 `BepInEx/patchers` 下全部 `.dll` / `.dll.disabled`，内置 DLL 元数据缓存与纯 Python PE 版本 / GitHub 地址提取，支持依赖库过滤、默认折叠仓库卡片与「按仓库聚合 / 平铺单 DLL」双视图。
   - 三级 GitHub 仓库识别（用户手动绑定 `runtime/plugin_links.json` > DLL 内嵌地址 > 随包开源目录 `plugin_catalog.json`），直接展示可点击 GitHub 链接并支持行内改绑。
   - **绝不后台自动联网**：仅在用户手动触发时通过四层校验引擎（忽略/已装记录 → 逐资产匹配 → HTTP Range ZIP CRC-32 校验 → 版本对比）查更；更新压缩包时**默认只更新本地已有插件**（含子目录重定位，不擅自加装未安装插件，可按需勾选允许新增）；更新前先检测游戏进程并过滤日志/缓存备份整个 `BepInEx`，保留用户 `BepInEx/config/*.cfg` 并默认开启防降级保护。

6. **纯 KK 包兼容修复与 KK↔KKS 转换（06 KK Compat & Convert）**
   - 扫描 `mods/` 中仅标注 `<game>Koikatsu</game>` 而被 KKS 跳过的 Zipmod，按风险分级（Safe / Caution / Conflict）备份后安全补齐 `<game>Koikatsu Sunshine</game>`。
   - 提供实验性 KK ↔ KKS 角色卡离线转换与回读结构校验（不覆盖原卡）。

7. **备份管理与一键还原（07 Backups）**
   - 自动区分本工具托管备份与外部手动目录，支持单条「加锁永久保留」、抽屉查看过滤统计与文件清单、**一键还原**（还原 `BepInEx` 快照前自动生成 `bepinex_pre_restore` 保护快照）以及默认 30 天移入 Windows 系统回收站的自动清理。

8. **完整系统设置、四语言与调试诊断（08 Settings）**
   - 独立宽屏设置页涵盖「路径一键推导与实时校验」「插件与 GitHub（掩码 Token / 排除规则）」「备份清理周期」「常规与界面（**简体中文 / 繁體中文 / English / 日本語**，默认跟随系统语言自动切换 + 浅色/深色双主题）」「调试与诊断日志（实时日志查看器 + 脱敏 Bug 诊断包导出）」及独立「危险设置专区」（5 项高风险开关默认全关且开启需二次确认）。

## 界面预览

以下截图均由 [`scripts/capture_screenshots.py`](scripts/capture_screenshots.py) 基于全合成示例数据自动生成（**不含任何私人卡片或本机路径**），展示定版后的浅色 / 暗色双主题工作台：

| 卡片画廊（浅色模式） | 服装卡智能重命名（暗色模式） |
| :---: | :---: |
| ![卡片画廊 - 浅色模式](assets/screenshots/gallery-light.png) | ![服装卡智能重命名 - 暗色模式](assets/screenshots/rename-dark.png) |
| **着色器冲突去重（浅色模式）** | **BepInEx 插件管理（暗色模式）** |
| ![着色器冲突去重 - 浅色模式](assets/screenshots/shader-dedup-light.png) | ![BepInEx 插件管理 - 暗色模式](assets/screenshots/plugins-dark.png) |

---

## 安全红线与设计约束

- **永不覆盖已有文件（`never_overwrite = true`）**：任何导入、移动、写回与修复操作均自动避让同名或先创建带时间戳的备份会话。
- **严禁同库复制 Zipmod**：防止 `mods/` 目录内出现双份同 GUID 的 `.zipmod`。
- **仅限本地回环监听**：桌面服务仅绑定 `127.0.0.1` 随机空闲端口，不暴露局域网/公网监听。

---

## 快速开始

### 方式 A：直接下载绿色便携版（推荐，免装 Python）

前往 [GitHub Releases](https://github.com/lemonir/kks-card-mod-plugin-manager/releases) 下载对应架构的便携压缩包：

- `KKS-Studio-Desk-v2.3.0-win-x64-portable.zip`（绝大多数 64 位 Windows 电脑）
- `KKS-Studio-Desk-v2.3.0-win-x86-portable.zip`（32 位 Windows 环境）
- `KKS-Studio-Desk-v2.3.0-win-arm64-portable.zip`（Windows ARM64 笔记本）

解压到**任意可写目录**（例如 `D:\KKS-Studio-Desk`，请勿放入只读的 `Program Files`），双击 `KKS-Studio-Desk.exe` 即可启动：
- **彻底自包含、零外部残留**：`config.json`、`runtime/`、索引、日志、临时解包目录以及 `WEBVIEW2_USER_DATA_FOLDER` 全部留在程序目录内部，绝不往 `%LOCALAPPDATA%`、`%APPDATA%` 或 `%TEMP%` 写入额外文件；删除文件夹即可完全卸载。
- 开源个人发行版未购置商业代码签名证书，如首次启动触发 Windows SmartScreen 提示，可核对 Release 附带的 `SHA256SUMS.txt` 后选择「仍要运行」。

### 方式 B：从源码运行

#### 环境要求

- **操作系统**：Windows 10 / 11（桌面窗壳依赖 Edge WebView2，缺失时自动回退到 Edge `--app` 或系统默认浏览器；`.7z`/`.rar` 解包使用 Windows 自带 `tar.exe`）
- **Python**：**3.12+**

#### 安装与启动

```powershell
git clone https://github.com/lemonir/kks-card-mod-plugin-manager.git
cd kks-card-mod-plugin-manager

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

启动桌面应用（三选一）：

```powershell
# 方式 1：双击或命令行运行（会自动探测 .venv）
.\start_gui.bat

# 方式 2：模块入口启动
python -m card_mod_manager

# 方式 3：只跑无头自检（不弹窗）
python -m card_mod_manager --selftest
```

### 首次配置

首次运行会在 `card_mod_manager/config.json` 自动生成配置（该文件已在 `.gitignore` 中忽略）。打开右上角 **设置**，填入你的游戏目录与 `backup_root` 备份目录即可（字段示例可参考根目录 [config.example.json](config.example.json)）。

### 运行测试

```powershell
# CI / 纯离线模式（使用内置合成卡片夹具，无需本机游戏目录）
pytest -v

# 完整模式（可选：指定本机 KKS 目录以额外跑真实库只读集成测试）
$env:KKS_GAME_DIR = "D:\Games\Koikatsu Sunshine"
pytest -v
```

---

## 路线图（Roadmap）

- [x] **v2.0.0**：角色卡 / 服装卡 / 场景卡 / Zipmod 导入、画廊、整理去重、缺失诊断下载、纯 KK 包兼容修复与 KK↔KKS 转换
- [x] **v2.1.0**：BepInEx 插件管理与手动安全更新、备份管理与一键还原中心、宽屏系统设置与全站双主题 UI 统一
- [x] **v2.2.0**：品牌统一为 **KKS Studio Desk** + 线性 SVG/ICO 徽标、四语言自动适配、仅更新已有插件防护、四层查更与 Debug 诊断包、面向低配笔记本的前后端性能优化及 `x64`/`x86`/`arm64` 零残留绿色便携版发版
- [x] **v2.2.1**：设置页未保存路径实时校验、导入取消按钮与勾选交互优化
- [x] **v2.3.0**：MaterialEditor 着色器同名冲突软拦截与去重、服装卡智能重命名（真实子目录分组 + 三级推断 + 无损改名与一键撤销）及画廊 Mod 名称反推搜索
- [x] **UI 增强**：补充无私人素材的浅色 / 暗色模式示例预览图（[`scripts/capture_screenshots.py`](scripts/capture_screenshots.py)）

---

## 仓库目录结构

```text
.
├── .github/                  # Issue / PR 模板、CI 与三架构 Release 工作流
├── assets/                   # 矢量徽标、多分辨率 Windows .ico 与示例截图
│   └── screenshots/          # 浅色 / 暗色双主题合成示例预览图
├── scripts/                  # 图标生成、截图生成、只读性能基准与绿色便携打包脚本
├── card_mod_manager/         # 主程序包（保留包名兼容既有脚本与配置）
│   ├── web/                  # SPA 前端静态资源（4 语言 i18n + 浅色/暗色双主题）
│   ├── vendor/kktools/       # 内置卡片二进制解析核心（MIT）
│   ├── __main__.py           # python -m card_mod_manager 入口
│   ├── desktop.py            # pywebview 桌面窗壳 + 零残留 WebView2 路径 + --selftest
│   ├── server.py             # FastAPI REST API + SSE 进度流 + WebP/304 缩略图服务
│   ├── index_db.py           # SQLite WAL 增量索引与复合索引查询引擎
│   ├── importer.py           # 一键导入引擎（含着色器冲突软拦截）
│   ├── organizer.py          # 整理与去重引擎（含 shader_conflict 策略）
│   ├── coord_renamer.py      # 服装卡智能重命名与一键撤销引擎
│   ├── missing_mods.py       # 缺失 Mod 诊断与联网下载
│   ├── kk_compat.py          # 纯 KK Zipmod 兼容扫描与修复
│   ├── converter.py          # 实验性 KK ↔ KKS 转换
│   ├── plugins.py            # BepInEx 插件增量扫描、四层查更与安全更新
│   ├── backups.py            # 备份中心、30 天回收站清理与一键还原
│   ├── diagnostics.py        # 严格 Debug 模式、双落盘脱敏日志与诊断包导出
│   ├── plugin_catalog.json   # 开源社区插件 GitHub 仓库目录映射
│   ├── parsers.py            # 卡片 / Zipmod 解析、作者写回与缩略图缓存
│   └── manual_links.json     # 社区核实链接表（按 GUID 匹配）
├── tests/                    # pytest 自动化测试套件（含合成卡片夹具）
├── config.example.json       # 配置文件路径示例
├── pyproject.toml            # Python 包与依赖元数据
├── start_gui.bat             # Windows 一键启动脚本
├── CHANGELOG.md              # 版本更新日志
├── CONTRIBUTING.md           # 贡献指南与协作规范
├── SECURITY.md               # 安全策略
└── LICENSE                   # MIT 开源协议
```

---

## 协作者（Collaborators）

本项目由以下成员共同协作开发与维护：

| 协作者 | 角色 | 说明 |
|---|---|---|
| **lemonir** | 项目发起人与主开发者 | 需求定义、架构拍板、实机验证与库内规则把关 |
| **Antigravity / Gemini** | AI 联合协作者 | 核心引擎实现、前端工作台构建、自动化测试与工程文档（Git 提交附 `Co-authored-by: gemini-code-assist[bot]`） |

---

## 致谢（Credits）

- [kktools](card_mod_manager/vendor/kktools/LICENSE)（by galact-byte，MIT License）— 内置 `kktools_core` 卡片结构读取支持
- [kkloader](https://github.com/great-majority/kkloader) — 角色卡区块读写支持
- [FastAPI](https://fastapi.tiangolo.com/) & [pywebview](https://pywebview.flowrl.com/) — 本地 Web API 与轻量桌面窗壳
- **BetterRepack** & **KK Archive** — 社区 Mod 索引数据源

## 免责声明

本工具为社区辅助管理工具，与 Illusion / ILLGAMES 无任何关联。尽管内置了防覆盖与先备份机制，批量操作前仍建议自行确认备份目录空间充足。

## 开源协议

基于 [MIT License](LICENSE) 开源。
