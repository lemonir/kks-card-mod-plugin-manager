# Contributing Guide / 贡献指南

感谢你对 **KKS Studio Desk (`kks-card-mod-plugin-manager`)** 的关注！

## 开发环境搭建

```powershell
git clone https://github.com/lemonir/kks-card-mod-plugin-manager.git
cd kks-card-mod-plugin-manager
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## 运行测试与自检

```powershell
# 1. 运行全部离线自动化测试（使用合成卡片夹具，无需游戏本体）
pytest -v

# 2. 运行桌面后端/前端无头自检
python -m card_mod_manager --selftest

# 3. （可选）如有本机 KKS 游戏目录，可附带跑真实卡片集成测试
$env:KKS_GAME_DIR = "D:\Games\Koikatsu Sunshine"
pytest -v

# 4. （可选）前端 JS 语法与四语言 i18n 对齐检查
Get-ChildItem card_mod_manager\web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }

# 5. （可选）运行只读性能基准、重新生成示例截图或构建绿色便携包
python scripts/bench_perf.py --synthetic
python scripts/capture_screenshots.py
python scripts/build_portable.py --arch x64 --smoke
```

## 必须遵守的安全红线

1. **永不覆盖用户文件**：所有写入目标必须通过 `safety.safe_target` 避让重名，修改/替换/隔离前必须通过 `safety.make_backup_session` 备份。
2. **严禁同库复制 `.zipmod`**：Sideloader 会加载同 GUID 重复包，库内整理必须强制 `move`。
3. **禁止硬编码个人路径**：不要在源码、测试或默认配置中写入本机盘符或用户名。
4. **Windows `.bat` 规范**：所有 `.bat`/`.cmd` 必须保持 `CRLF` 行尾且输出纯 ASCII 字符。

## 提交规范

- 推荐遵循 Conventional Commits：`feat:` / `fix:` / `docs:` / `test:` / `chore:`（亦可附中文说明）
- AI 协助完成的提交请在末尾空一行附带：
  `Co-authored-by: gemini-code-assist[bot] <176961590+gemini-code-assist[bot]@users.noreply.github.com>`
