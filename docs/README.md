# docs 索引

这里是**面向读者**的架构说明、实测记录与事故复盘。它不是运行时文档——agent 不读这个目录。

## 与 `rules/` 和 `gate/` 的边界

三层真相，分工固定：

| 层 | 是什么 | 位置 |
|---|---|---|
| **可执行真相** | 门禁判定，打架时它赢 | `gates/*.py` |
| **规范散文** | 每道门拦什么、怎么实现 | `rules/agent-quantities-principles.md` |
| **读者导览** | 为什么这么设计、跑起来发生过什么 | 本目录（`docs/`） |

三条规矩：

1. **docs/ 不复述逐门规范。** 只给 G 号 + 文件名 + 链回 rules；不抄 `GATE_STOPS` / `BOUNCE_TARGET` / `check()` 逻辑。
2. **证据只引用不内联。** features 留一句 teaser，完整数字在 experiments / postmortems。
3. **永不建 `docs/gates/`。** 逐门深挖看 rules 与 `gate/*.py`。

## 功能与实现

| 主题 | 文档 |
|---|---|
| 评论治理 | [features/comment-governance.md](features/comment-governance.md) |
| 门禁系统（含 Hook/Gate 分工、自检） | [features/gate-system.md](features/gate-system.md) |
| 收口 finalize | [features/finalize.md](features/finalize.md) |
| 编排两层模型 | [features/orchestration.md](features/orchestration.md) |
| 对账 reconcile | [features/reconcile.md](features/reconcile.md) |
| 上下文与记忆 | [features/context-memory.md](features/context-memory.md) |
| 安全、审批与二审 | [features/safety-approval.md](features/safety-approval.md) |
| CLI 封锁 | [features/cli-lockdown.md](features/cli-lockdown.md) |
| 装配契约与 prompt 预算 | [features/assembly.md](features/assembly.md) |
| 信息载体（四类记录） | [features/information-carriers.md](features/information-carriers.md) |
| 设计取舍 | [decisions.md](decisions.md) |
| issue 描述体模板 | [features/issue-template.md](features/issue-template.md) |
| plan intake（描述体抽洞 + 一轮清单） | [features/plan-intake.md](features/plan-intake.md) |

每篇 features 固定四段：**做什么**（拦哪个失效形状）· **怎么实现** · **对应哪些门** · **实测证据**。

## 实验与复盘

| 类型 | 主题 | 文档 |
|---|---|---|
| 实验 | comment 形状基线 | [experiments/comment-shape.md](experiments/comment-shape.md) |
| 实验 | token 成本结构 | [experiments/token-cost.md](experiments/token-cost.md) |
| 实验 | roadmap 停摆（QUANT-3） | [experiments/roadmap-stall.md](experiments/roadmap-stall.md) |
| 实验 | prompt 预算复利 | [experiments/prompt-budget.md](experiments/prompt-budget.md) |
| 复盘 | PAS-848/850 孤儿门 | [postmortems/PAS-848-orphan-gates.md](postmortems/PAS-848-orphan-gates.md) |
| 复盘 | QUANT-18 仿冒 bin/mc | [postmortems/fake-mc-933b.md](postmortems/fake-mc-933b.md) |
| 复盘 | QUANT-18 未提交 diff / 跳过 Plan | [postmortems/uncommitted-diff.md](postmortems/uncommitted-diff.md) |

**实验**固定六段：日期/版本 · 假设 · 设置 · 结果（数字）· 结论 · 原始数据。日期不详就写不详，不编。

**复盘**固定四段：现象 → 根因 → 为什么当时没拦住 → 现在靠哪道门拦。文件名写失效形状。

## 配图

图由 `archify` skill 绘制，SVG 落在 [`images/`](images/)。源文件在 `.archify/`（不进 git）。

| 图 | 用于 |
|---|---|
| `information-carriers.svg` | 四类记录数据流闭环 |
| `finalize-pipeline.svg` | Review → ocr → finalize 流水线 |
| `orchestration-layers.svg` | 两层编排模型 |
| `hook-vs-gate.svg` | Hook 与 Gate 的分工边界 |
| `assembly-paths.svg` | 装配产物与路径解析 |

## 验证

`scripts/verify.sh` 是 CI 强制的契约，**不需要 multica 登录就能跑**。覆盖：

- 契约路径、可执行位、shell 语法 + shellcheck、JSON、`_COMPONENTS` 行、无密钥
- 装配冒烟、幂等、路径解析
- 工具契约、mention 门真 payload
- ctx 并发行为与三层封顶
- 派单扇出 / `/note` / hook 痕迹
- prompt 分层、trace_writer 四性质
- 门禁套件（29 个自检 + id 连续性 + G11/G12/G21/G22 真树）
- bounce 路由契约、人工逃生舱、高危生产审批
- 二审独立性与 severity 映射
- orchestrator 对账纯函数夹具

门禁夹具的命名哲学见 [gate-system](features/gate-system.md#自检与夹具)。
