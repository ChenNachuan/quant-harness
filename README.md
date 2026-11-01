# Quant Platform Harness

[![CI](https://github.com/ChenNachuan/quant-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/ChenNachuan/quant-harness/actions/workflows/ci.yml)

量化交易平台的 **agent 团队装配层**。它不实现交易逻辑，它管的是：一群 agent 在 Multica 上协作交付代码时，怎么让产物可核验、可路由、可追责。

核心工程思想只有一句：**不信任 agent 的自我声明，用可执行的门禁把质量约束机械化。**

---

## 简介

### 它解决什么问题

一个 agent 说「我做完了」，和它真的做完了，是两件事。让多个 agent 接力开发时，这句话会变成一串：

- dev 说改完了 → 改动其实还躺在一个会被丢弃的 workdir 里
- review 说通过了 → 它看的是一个没提交的 diff
- orchestrator 说派下去了 → mention 发成了纯文本，谁也没被唤醒
- 有人说「小改动不用规划」→ 链路跳过第一环，下游全部照常报绿

这些都不是模型态度问题，是**缺少会说不的机械检查**。这套 harness 的全部工作就是把这些检查做成可执行、可单测、会指路的门禁。

### 三条设计原则

**1. 事实进 trace，判断进 comment，两者不混。**
「跑过 `uv run pytest` 且退出码 0」是事实；「这个改动质量不错」是判断。事实只能由 `tools/trace_writer.py` 写入 append-only 的事件流，判断由 comment 承载。门禁只认前者。

**2. 每道门必须回答三个问题：拦什么、谁来修、修不好给谁。**
`GATE_STOPS` 说拦什么，`BOUNCE_TARGET` 从封闭枚举里指一个接手座位。**只拦不路由的门是墙，不是门。**

**3. 文档与代码打架时，门禁是对的。**
散文可以写「只有 finalize 能写 done」写三年；只要没有门在拦，它就只是句子。凡是设计里说「必须」的地方，都要有对应的可执行检查。

---

## 项目结构

```
harness/                          # 仅 daemon 契约，daemon 按精确路径调用
├── setup.sh                      #   入口，不可移动
└── daemon/
    ├── daemon-harness.sh         #   装配：clone、copy、物化配置
    ├── _COMPONENTS(.example)     #   name|repo|ref|plugin-subpath|build-cmd
    ├── CLAUDE.md                 #   团队规则，拷进 claude-config/
    ├── settings.json             #   hook 接线；@HOOKS_DIR@ 装配时替换
    └── env                       #   wrapper 约定；拷成 harness-env.sh

agents/<name>/                    # 七个角色，每份三件
├── agent.yaml                    #   server_name / squad / role / tiers / skills
├── instructions.md               #   该角色自己的 prompt（拼在 prefix 之后）
└── contract.yaml                 #   inputs_required / produces_required / hand_off_to

squads/dev-team.{yaml,md}         # leader + members；这个 squad 怎么分工

prompts/
├── _prefix.core.md               # tier 1：证据纪律、工具硬规则、门禁索引
├── _prefix.worker.md             # tier 2：一次一件、证据即命令
└── _prefix.dev.md                # tier 3：写码角色、PR 生命周期

bin/                              # agent 能用的全部命令
├── ctx  ->  ctx.py               # issue 上下文记忆
├── mention  ->  mention.py       # mention markdown + 裸 @ 门
├── post-comment                  # 唯一合法的评论路径
├── orch-reconcile                # 无状态对账：扫-判-动
├── plan-intake  ->  plan_intake.py  # 描述体按段名抽洞，出一轮清单
├── mc  ->  mc.py                 # 封闭 verb 的 multica 门面
├── gate-bypass                   # 人工逃生舱（只有人能用）
├── prod-approve                  # 高危生产操作的人工审批
└── third-party-review            # 二审：跑 ocr，emit 独立 verdict

hooks/
├── guard-command.py              # 命令位匹配器（单点锁定，带夹具）
├── guard-mention.sh              # PreToolUse：拒裸 multica、拒裸 @Name
└── require-context.sh            # Stop：没留记录不许收工

schemas/issue-context.schema.json

tools/trace_writer.py             # execution_trace.jsonl 的唯一写入口

gates/
├── _lib.py                       # GateResult / Case / trace 读取 / CLI 契约
├── g01…g30                       # 30 道可执行硬门，G01..G30 连续
├── verdict.py                    # 从 trace 反推单轮 verdict
├── finalize.py                   # 整体验收：硬门 + AC 主判
└── contract.py                   # 开工前置 / 收尾契约校验

rules/agent-quantities-principles.md   # 每道门拦什么、怎么实现

scripts/
├── sync-agents.py                # 模板 -> 线上 Multica 记录（只 update 不 create）
└── verify.sh                     # CI 强制的契约，不需 multica 登录即可跑

tests/                            # 单元测试（python3 -I -m unittest discover tests）
```

**`agents/` 与 `harness/squads/` 是模板。** Multica 不读它们；`scripts/sync-agents.py` 把拼好的 prompt 推到线上记录。

### 角色

| 角色 | 职责 | 出口 |
|---|---|---|
| `orchestrator` | squad leader。每次醒来先对账，再按 `assignment` 发 mention | `handoff_enqueued` |
| `plan` | **固定第一站**。决定怎么切、谁来做，写进 `assignment` | `plan_finalized` + 6 项 metadata |
| `dev` | 交付一个完整、可复跑验证的改动 | `code_changed` + `pr_created` |
| `dev-debug` | 失败进来，定位根因后回到主序列 | `code_changed` |
| `test` | 独立复跑验证，不看 dev 的自评 | `test_run` |
| `review` | 审改动与 AC 覆盖，产出 verdict #1 | `review_verdict` |
| `finalize` | **唯一能 merge、唯一能写 done** | `pr_merged` + `branch_deleted` |

---

## 功能与实现

细节在 [`docs/`](docs/)，这里是索引。每篇固定四段：**做什么 · 怎么实现 · 对应哪些门 · 实测证据**。

| 主题 | 文档 |
|---|---|
| 评论治理 | [docs/features/comment-governance.md](docs/features/comment-governance.md) |
| 门禁系统（含 Hook/Gate 分工、自检） | [docs/features/gate-system.md](docs/features/gate-system.md) |
| 收口 finalize | [docs/features/finalize.md](docs/features/finalize.md) |
| 编排两层模型 | [docs/features/orchestration.md](docs/features/orchestration.md) |
| 对账 reconcile | [docs/features/reconcile.md](docs/features/reconcile.md) |
| 上下文与记忆 | [docs/features/context-memory.md](docs/features/context-memory.md) |
| 安全、审批与二审 | [docs/features/safety-approval.md](docs/features/safety-approval.md) |
| CLI 封锁 | [docs/features/cli-lockdown.md](docs/features/cli-lockdown.md) |
| 装配契约与 prompt 预算 | [docs/features/assembly.md](docs/features/assembly.md) |
| 信息载体（四类记录） | [docs/features/information-carriers.md](docs/features/information-carriers.md) |
| 设计取舍 | [docs/decisions.md](docs/decisions.md) |
| issue 描述体模板 | [docs/features/issue-template.md](docs/features/issue-template.md) |
| plan intake（描述体抽洞 + 一轮清单） | [docs/features/plan-intake.md](docs/features/plan-intake.md) |

## 实验与复盘

| 类型 | 主题 | 文档 |
|---|---|---|
| 实验 | comment 形状基线 | [docs/experiments/comment-shape.md](docs/experiments/comment-shape.md) |
| 实验 | token 成本结构 | [docs/experiments/token-cost.md](docs/experiments/token-cost.md) |
| 实验 | roadmap 停摆（QUANT-3） | [docs/experiments/roadmap-stall.md](docs/experiments/roadmap-stall.md) |
| 实验 | prompt 预算复利 | [docs/experiments/prompt-budget.md](docs/experiments/prompt-budget.md) |
| 复盘 | PAS-848/850 孤儿门 | [docs/postmortems/PAS-848-orphan-gates.md](docs/postmortems/PAS-848-orphan-gates.md) |
| 复盘 | QUANT-18 仿冒 bin/mc | [docs/postmortems/fake-mc-933b.md](docs/postmortems/fake-mc-933b.md) |
| 复盘 | QUANT-18 未提交 diff / 跳过 Plan | [docs/postmortems/uncommitted-diff.md](docs/postmortems/uncommitted-diff.md) |

---

## 后续方向

- `gates/checklist.py`：从 trace 自动核验 checklist（G4 的完整形态）
- 知识飞轮的回流管道（`scripts/harness_audit.py` 已落地：harness 自审，六维合规）
- 数据完整性门：回刷前后行数 / checksum / 主键对不上就拒收（G18 的下半场）
- 研究 / 数据 / 运维 / 风控 squad
- 云端 Orbit Pod
