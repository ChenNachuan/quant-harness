# 装配契约与 prompt 预算

## 做什么

拦三个失效形状：

1. **装配越权**——daemon 装配时顺手创建 skill / agent / squad
2. **运行中抽地毯**——harness 更新把正在跑的 run 的工具抽走
3. **路径相对 / prompt 膨胀**——agent 找不到工具就自己造一个；prompt 作为 cache prefix 每次请求都付钱

第二条和第三条的事故见 [fake-mc-933b](../postmortems/fake-mc-933b.md)。

## 怎么实现

### 一、装配只做磁盘装配

**绝不创建 skill / agent / squad。** [`daemon-harness.sh`](../../harness/daemon/daemon-harness.sh) 全文唯一的 `multica` 用法是 `command -v`（给 `quant-context.env` 写二进制路径）。

[`scripts/sync-agents.py`](../../scripts/sync-agents.py) 只 update 已存在的记录，缺记录就 `SyncError("create it first")`——**这条是契约不是巧合**，`verify.sh` 静态 grep 兜底，改一行就红。

### 二、装配产物

| 产物 | 消费方 |
|---|---|
| `<root>/plugins.conf` | Claude 启动的 `--plugin-dir` |
| `<root>/harness-components.json` | 每个组件的装配结果 |
| `<root>/claude-config/{CLAUDE.md,settings.json}` | `CLAUDE_CONFIG_DIR`（与 `~/.claude` 隔离） |
| `<root>/{bin,hooks,schemas,prompts,tools,gate,rules}` | **copy 不是 symlink**——harness 更新不能从在跑的 run 脚下抽地毯 |
| `<root>/quant-context.env` | `QUANT_{BIN,HOOKS,SCHEMA,TOOLS,GATE,PROMPTS,RULES}` 路径 |

![装配产物与路径解析](../images/assembly-paths.svg)

组件按 resolved commit 浅 clone 到 `.versions/<name>/<sha>/`，活软链指过去，保留最近 3 个 + 活的那个。写入一律 `atomic_write`（`mktemp` + `rename`），整体**幂等**（重跑是 no-op）且**增量**（一个组件失败是警告不是致命）。`__pycache__` 装配时删掉，不随包分发。

### 三、路径解析

agent 的 cwd 是每次 run 新建的 workdir，里面只有 `CLAUDE.md` 和产品仓。prompt 里的 `bin/` / `gates/` / `tools/` / `rules/` / `schemas/` 在 `sync-agents.assemble_prompt` 里被重写成 `$HARNESS_ROOT/…`，`HARNESS_ROOT` 钉成绝对根。

**装配后仍有裸相对路径或未替换 token → 直接 `SyncError`。**

这是实测教训：路径留成相对时，dev 找不到 `bin/mc`，于是照 prompt 的描述造了个 933B 仿制品，而 `post-comment` 语言门、`trace_writer`、G01–G24 全程零执行、检查仍报绿。

### 四、prompt 分层与预算

`AGENT_PREFIX_TIERS` 是有序列表，最终 prompt = `_prefix.core.md` + `_prefix.worker.md` + `_prefix.dev.md`（按声明）+ `instructions.md`。

| 预算项 | 上限 | 门 |
|---|---|---|
| `_prefix.*.md` | ≤ 5120B | G21 |
| `instructions.md` | ≤ 4096B | G21 |
| 最终拼接 | ≤ 10240B | G21 |

**prompt 是 cache prefix，每个 agent 每次请求都在付这笔钱，它是复利的。** 超了就剪散文，不抬预算——门禁索引和封闭枚举是承重的，围着它们的叙述不是。复利论证见 [prompt-budget](../experiments/prompt-budget.md)。

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G21 `prompt_budget` | [`g21_prompt_budget.py`](../../gates/g21_prompt_budget.py) | 三层字节上限 |
| G22 `contract_wired` | [`g22_contract_wired.py`](../../gates/g22_contract_wired.py) | 契约声明了必须接上 |
| G12 `gates_wired` | [`g12_gates_wired.py`](../../gates/g12_gates_wired.py) | 真树检查 |

## 实测证据

- [fake-mc-933b](../postmortems/fake-mc-933b.md) — 路径缺位的直接后果
- [prompt-budget](../experiments/prompt-budget.md) — 预算上限与「不抬预算」的结论
