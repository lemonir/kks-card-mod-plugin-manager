# Gemini Code Assist 审查规范（kks-card-mod-plugin-manager）

审查所有 PR 时，请重点核查以下项目红线：

1. **零覆盖与备份优先**：任何写入、移动、改写卡片或修复 Zipmod 的逻辑必须走 `safety.safe_target` 与 `safety.make_backup_session`；`config.py` 中 `safety.never_overwrite` 必须保持强制为 `True`。
2. **严禁同库复制 `.zipmod`**：禁止在 `mods/` 内产生同 GUID 双份文件，库内整理必须锁定 `move`。
3. **仅限本地回环监听**：`desktop.py` / `server.py` 只能绑定 `127.0.0.1`，禁止改为 `0.0.0.0`。
4. **防空路径误扫当前目录**：处理 `cfg["paths"]` 时必须过滤空字符串，避免 `Path("")` 解析为工作目录 `.`。
5. **无个人隐私路径**：源码、默认配置、测试与前端模板中严禁出现本机盘符、真实用户名或个人目录。
6. **Windows `.bat` 规范**：`.bat` 脚本必须使用 `CRLF` 行尾并仅输出纯 ASCII 字符。
