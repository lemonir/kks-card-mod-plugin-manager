# KKS CardModManager (`kks-card-mod-plugin-manager`)

简体中文 | [English](README_EN.md)

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/pywebview-Desktop_UI-222222?style=flat-square" alt="pywebview" />
  <img src="https://img.shields.io/badge/AI-Gemini-8E75B2?style=flat-square&logo=googlegemini&logoColor=white" alt="Gemini" />
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml"><img src="https://github.com/lemonir/kks-card-mod-plugin-manager/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/lemonir/kks-card-mod-plugin-manager/releases"><img src="https://img.shields.io/badge/Release-v2.0.0-blue?style=flat-square" alt="Release v2.0.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" /></a>
</p>

面向 **Koikatsu Sunshine (KKS / 恋活 Sunshine)** 的一站式桌面工具，集成 **角色卡 / 服装卡 / 场景卡管理、Zipmod 归档与去重、缺失 Mod 诊断与联网补齐、纯 KK 包兼容修复、卡片转换**，并计划持续扩展 **BepInEx 插件管理** 能力。

---

## 核心功能

1. **一键智能导入（Import）**
   - 支持混合拖拽或选择 `.zip` / `.7z` / `.rar`（含嵌套压缩包，自动展开）、散落卡片与 `.zipmod` / `.zipmod.xltd`。
   - 自动还原 `cp437 -> gbk` / `Shift-JIS` 压缩包中文与日文文件名，内置 Zip-Slip 路径穿越防护。
   - 自动按女卡 / 男卡 / 服装卡 / 场景卡 / Zipmod 分流，支持作者名别名归一化与日文假名 ↔ 罗马音等价对齐。
   - 预览阶段即计算 **完全重复（跳过）**、**同 GUID 版本冲突（对比并支持先备份隔离旧版再升级）** 与 **同名不同 GUID（自动编号入库）**。

2. **卡片与依赖画廊（Gallery）**
   - 基于 SQLite WAL 的高速增量索引，仅重新解析变更文件，支撑万级 Zipmod 与数千张卡片秒级同步。
   - 支持按女卡 / 男卡 / 服装卡 / 场景卡切换、关键词搜索、作者筛选与「仅看缺失 Mod」。
   - 详情抽屉展示卡片依赖的 Mod GUID 状态，支持手动修改作者并可选**无损写回卡内 `marco.authordata`**。

3. **库内整理与去重（Organize & Dedup）**
   - 支持按作者目录一键整理卡片与 Zipmod。
   - **Sideloader 安全红线**：`zipmod` 同库整理强制锁定 `move`、禁止 `copy`，防止 Sideloader 加载重复 GUID 导致游戏异常。
   - 提供 **内容 SHA-256 重复** 与 **同 GUID 版本冲突** 双模式去重，清理前全量备份并隔离到 `backup_root`，永不直接物理删除。

4. **缺失 Mod 诊断与按需联网补齐（Missing Mods）**
   - 离线秒扫全库卡片依赖，标记缺失与被 KKS Sideloader 跳过的纯 KK 包。
   - 支持维护本地 `manual_links.json` 核实来源，并可按需联网刷新 **BetterRepack** 与 **KK Archive** 源索引。
   - 下载强制携带总时长 `deadline`、大小上限与 `manifest.xml` 精确 GUID 校验，通过后自动按作者归档。

5. **纯 KK 包兼容修复与 KK↔KKS 转换（KK Compat & Convert）**
   - 扫描 `mods/` 中仅标注 `<game>Koikatsu</game>` 而被 KKS 跳过的 Zipmod，按风险分级（Safe / Caution / Conflict）备份后安全补齐 `<game>Koikatsu Sunshine</game>`。
   - 提供实验性 KK ↔ KKS 角色卡离线转换与回读结构校验（不覆盖原卡）。

> **界面预览**：后续将补充不含私人卡片数据的安全示例截图（支持浅色 / 暗色双主题）。

---

## 安全红线与设计约束

- **永不覆盖已有文件（`never_overwrite = true`）**：任何导入、移动、写回与修复操作均自动避让同名或先创建带时间戳的备份会话。
- **严禁同库复制 Zipmod**：防止 `mods/` 目录内出现双份同 GUID 的 `.zipmod`。
- **仅限本地回环监听**：桌面服务仅绑定 `127.0.0.1` 随机空闲端口，不暴露局域网/公网监听。

---

## 快速开始

### 环境要求

- **操作系统**：Windows 10 / 11（桌面窗壳依赖 Edge WebView2，缺失时自动回退到 Edge `--app` 或系统默认浏览器；`.7z`/`.rar` 解包使用 Windows 自带 `tar.exe`）
- **Python**：**3.12+**

### 安装与启动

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

# 完整模式（可选：指定本机 KKS 目录以额外跑真实卡片集成测试）
$env:KKS_GAME_DIR = "F:\Koikatsu Sunshine"
pytest -v
```

---

## 路线图（Roadmap）

- [x] **v2.0.0**：角色卡 / 服装卡 / 场景卡 / Zipmod 导入、画廊、整理去重、缺失诊断下载、纯 KK 包兼容修复与 KK↔KKS 转换
- [ ] **v2.1.0（规划中）**：**BepInEx 插件管理**（扫描 `BepInEx/plugins/` 与 `patchers/`、插件启停切换、版本对比与冲突排查、配置备份隔离）
- [ ] **UI 增强**：补充无私人素材的浅色 / 暗色模式示例预览图

---

## 仓库目录结构

```text
.
├── .github/                  # Issue / PR 模板与 GitHub Actions CI
├── .gemini/                  # Gemini Code Assist PR 自动审查配置
├── card_mod_manager/         # 主程序包
│   ├── web/                  # SPA 前端静态资源（浅色 / 暗色双主题）
│   ├── vendor/kktools/       # 内置卡片二进制解析核心（MIT）
│   ├── __main__.py           # python -m card_mod_manager 入口
│   ├── desktop.py            # pywebview 桌面窗壳 + --selftest
│   ├── server.py             # FastAPI REST API + SSE 进度流
│   ├── index_db.py           # SQLite WAL 增量索引
│   ├── importer.py           # 一键导入引擎
│   ├── organizer.py          # 整理与去重引擎
│   ├── missing_mods.py       # 缺失 Mod 诊断与联网下载
│   ├── kk_compat.py          # 纯 KK Zipmod 兼容扫描与修复
│   ├── converter.py          # 实验性 KK ↔ KKS 转换
│   ├── parsers.py            # 卡片 / Zipmod 解析与作者写回
│   └── manual_links.json     # 社区核实链接表（按 GUID 匹配）
├── tests/                    # pytest 自动化测试套件（含合成卡片夹具）
├── config.example.json       # 配置文件路径示例
├── pyproject.toml            # Python 包与依赖元数据
├── requirements.txt          # 运行依赖清单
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
| **姐姐 (Antigravity / Gemini)** | AI 联合协作者 | 核心引擎实现、前端工作台构建、自动化测试与工程文档（Git 提交附 `Co-authored-by: gemini-code-assist[bot]`） |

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
