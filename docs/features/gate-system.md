# 门禁系统：28 道可执行硬门

## 做什么

拦的失效形状：**「agent 声称做对了」没有机械检查背书。**

本项目的立场只有一句——**不信任 agent 的自我声明，用可执行的门禁把质量约束机械化。** 门禁只认 `execution_trace.jsonl` 里的事实事件，不认任何 agent 的自评。

三层真相：**`gates/*.py` 是可执行真相**，[`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md) 是逐门规范散文，本文是读者向导览。三者打架时，门是对的。

> 本文**不复述**每道门的 `GATE_STOPS` / `BOUNCE_TARGET` / `check()` 逻辑。逐门规范看 rules，可执行实现看 `gates/*.py`。永不建 `docs/gates/`。

## 怎么实现

每个门一个独立 Python 文件，声明六件事：

| 声明 | 含义 |
|---|---|
| `GATE_ID` | G1…G28，连续 |
| `GATE_NAME` | 短名 |
| `GATE_OWNERS` | 哪些角色的 prompt 必须真的提到它 |
| `GATE_STOPS` | 拦什么 |
| `BOUNCE_TARGET` | 修不好给谁（封闭枚举里指一个接手座位） |
| `check(events, workspace)` / `self_test()` | 判据 / 内置夹具 |

CLI 契约（见 [`gates/_lib.py`](../../gates/_lib.py)）：

```
exit 0  过
exit 1  挂（打印 bounce_to）
exit 2  拒（输入不合法）
```

**每道门必须回答三个问题：拦什么、谁来修、修不好给谁。只拦不路由的门是墙，不是门。**

一个需要网络、登录或 LLM 的检查**不是门**——门必须是纯函数 + CLI 入口，可单测。

### 门的分区索引

| 区段 | 门 |
|---|---|
| 任务形状 | G1 task_type · G2 pr_lifecycle · G3 metadata_writeback · G4 checklist_completeness |
| 防自欺 | G5 loop_breaker · G6 ac_completeness · G7 verdict_external · G8 phase_sequence |
| 计划与差异 | G9 plan_vs_diff · G16 plan_feasibility · G23 assignment_dispatched · G25 plan_before_work |
| 交付 | G10 pr_target · G14 test_authenticity · G26 delivery_shipped · G27 branch_cleaned |
| 门禁自身 | G11 no_orphan_gates · G12 gates_wired · G21 prompt_budget · G22 contract_wired |
| 编排 | G13 blocked_reason · G17 ctx_coverage · G20 dispatch_mention · G28 roadmap_advanced |
| 安全 | G18 prod_op_approval · G19 thirdparty_review · G24 finalize_monopoly |

**逐门「拦什么 / 怎么实现」→ [`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md)。** 这张表只是索引。

### 几道门拦的失效形状

- **G11 / G12** 拦「定义了没人调的门」和「散文里提了但没真跑」——两次孤儿门事故的直接产物。详见 [PAS-848-orphan-gates](../postmortems/PAS-848-orphan-gates.md)。
- **G25** 拦「没人规划就开工」。判据是**缺失**：worker 席位的派单之前必须有 `plan_finalized` 或 plan 写的 `assignment`。
- **G26** 拦「改完就交卷」。**改动没人能取回就不是改动，是一句声明。** 详见 [uncommitted-diff](../postmortems/uncommitted-diff.md)。
- **G27** 拦「合并了不删分支」——产品仓曾积了 16 个已合并 PR 留下的 `agent/*` 分支。
- **G28** 拦「阶段全绿却没开下一单」。详见 [roadmap-stall](../experiments/roadmap-stall.md)。
- **G24** 拦「自己给自己收口」，详见 [finalize](finalize.md)。

### Hook 与 Gate 的分工

| 维度 | Hook | Gate |
|---|---|---|
| 触发 | 被动——runtime 生命周期事件自动触发 | 主动——被 prompt / checklist 显式调用 |
| 表达力 | 二选一：放行 / 阻断 | 丰富：`code` + `repair_hint` + 建议 |
| 粒度 | 粗（整个 session 停在这一刻） | 细（某个 phase、某个字段） |
| 可测性 | 差——只能端到端模拟 | 好——纯函数 + CLI 入口，可单测 |
| 判定内容 | 只能判「有没有」 | 能判「对不对」 |

![Hook 与 Gate 的分工边界](../images/hook-vs-gate.svg)

**Gate 管「你交的对不对」，Hook 管「你到底交没交、能不能溜」。** 互补不是竞争。

质量控制要的是细粒度、可测、能指路——全是 gate 的强项，所以 30 道门全是 gate。但 gate 是主动门，防不住「agent 根本不调用它就跑路」（[PAS-848](../postmortems/PAS-848-orphan-gates.md)）。这个唯一缺口由 hook 的唯一长处（强制触发）补：一个 Stop hook（[`require-context.sh`](../../hooks/require-context.sh)）守住「没产出就不许退出」。

hook 只配一份逻辑、三份配置（plugin / 本地 settings / codex runtime），保证 agent 在哪个 runtime 被拉起都挂着同一道守卫。

### 自检与夹具

**每个门都带夹具。夹具名写失效形状，不是写预期值**——`orchestrator-skipped-plan` 必须 FAIL、`qu-18-changed-docs-and-shipped-nothing` 必须 FAIL。读者从夹具名就能知道这道门在防什么。

```bash
python3 gates/gNN_name.py --workspace .      # exit 0 pass · 1 fail · 2 refused
python3 gates/gNN_name.py --self-test        # 内置夹具
python3 gates/verdict.py  --workspace . --out .multica/task/verdict.json
python3 gates/finalize.py --workspace .      # --no-gh offline
```

门禁套件在 `scripts/verify.sh` 里被 CI 强制：28 个自检 + id 连续性 + G11/G12/G21/G22 真树。完整验证清单见 [docs/README.md](../README.md#验证)。

## 对应哪些门

本文即门禁体系本身。全部 G1–G28 的实现都在 [`gates/`](../../gates/)。

## 实测证据

- [PAS-848-orphan-gates](../postmortems/PAS-848-orphan-gates.md) — 写好的门没人调用
- [uncommitted-diff](../postmortems/uncommitted-diff.md) — 没门时，声明冒充交付
- [roadmap-stall](../experiments/roadmap-stall.md) — 没门时，停摆静默发生
