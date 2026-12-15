## 改动概要

<!-- 简述本次 PR 做了什么、解决了什么问题 -->

## 改动类型

- [ ] 新功能（Feature）
- [ ] Bug 修复（Fix）
- [ ] 文档 / 配置（Docs / Chore）
- [ ] 测试（Tests）

## 关联 Issue

- Closes #

## 自检清单

- [ ] `pytest -v` 全部核心测试通过
- [ ] `python -m card_mod_manager --selftest` 通过
- [ ] 遵守安全红线：永不覆盖用户文件（`never_overwrite`）、同库 zipmod 仅限 `move`、变更前先备份
- [ ] 未提交 `card_mod_manager/config.json`、`card_mod_manager/runtime/` 或任何个人本机路径
- [ ] 若修改了 `.bat` 脚本，已确认保持 CRLF 行尾与纯 ASCII 输出
