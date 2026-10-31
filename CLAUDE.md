# CLAUDE.md

本文件是**仓库开发规则**，给在这个仓库上工作的开发者和 AI agent 读的。
与 `harness/daemon/CLAUDE.md`（agent 团队运行规则）是两个完全不同的文件——那个会拷进装配后的工作区，这个不会。

## 硬约束

1. **不要移动或重命名 `harness/setup.sh`。** Multica daemon 按精确路径调用它。移动 = 所有 agent run 都起不来。
2. **不要移动或重命名 `harness/daemon/`。** 装配脚本和团队规则的合约路径。
3. **不要把 `gates/` 改成 `gate/`。** 包名是 `gates`，所有 Python import 和 prompt 路径引用都依赖这个。
4. **不要在 `harness/` 下再建产品目录。** 产品目录在根目录（`agents/`、`gates/`、`bin/` 等）。

## 交付前必做

```bash
bash scripts/verify.sh    # 或 make verify — 必须全绿
```

verify.sh 是 CI 的唯一入口，覆盖 30 道门的自测、装配冒烟、路径断言等 16 个 section。

## daemon 合约摘要

- `harness/setup.sh` — daemon 入口，按精确路径 `<clone-root>/harness/setup.sh` 调用
- `harness/daemon/_COMPONENTS` — 组件清单，行格式 `name|repo|ref|plugin-subpath|build-cmd`
- `harness/daemon/settings.json` — hook 接线，`@HOOKS_DIR@` 装配时替换
- `harness/daemon/CLAUDE.md` — 拷进 `claude-config/CLAUDE.md`，verify.sh §7 逐字节校验
- 装配后布局：`bin/`、`gates/`、`hooks/`、`tools/`、`rules/`、`schemas/`、`prompts/` 落到 workspaces root

## 目录布局

```
harness/                  仅 daemon 契约（setup.sh + daemon/）
agents/                   七个角色模板（agent.yaml + contract.yaml + instructions.md）
bin/                      agent 唯一 CLI 面
gates/                    30 道门 + 共享库（gates 包）
hooks/                    PreToolUse / Stop 钩子
prompts/                  prompt 前缀（_prefix.{core,worker,dev}.md）
rules/                    门禁规范散文
schemas/                  issue-context schema
squads/                   squad 模板
tools/                    trace_writer.py
scripts/                  verify.sh、sync-agents.py
```

改 agent 模板后用 `python3 scripts/sync-agents.py --dry-run` 预览变更再推。
