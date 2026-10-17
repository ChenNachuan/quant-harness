# 编排：两层模型

## 做什么

拦的失效形状：**层混用与 roadmap 停摆**——把「任务内部步骤」切成子 issue、无 stage 的子任务唤醒不了任何人、阶段全绿却不开下一单。

实测停摆见 [roadmap-stall](../experiments/roadmap-stall.md)。

## 怎么实现

这是本项目最容易记混的一处，先分清层级：

| 层 | 切什么 | 机制 |
|---|---|---|
| **roadmap 层** | 下一个施工单是哪个 | 真 `--parent` + `--stage`，Multica 原生 stage 屏障 |
| **issue 内层** | 一个施工单内部怎么推进 | `mr_iteration` + `depends_on_mr` + `compute_next_iteration` |

![两层编排模型](../images/orchestration-layers.svg)

**子 issue 只用来切「roadmap 的下一段施工」，不用来切「一个任务的内部步骤」。** 两者混用是早期踩过的坑：把一个任务拆成 N 个子 issue，每个都要跨 barrier + 重新 assign，handoff 成本 ×N，而且终态归属不清（谁写 done？）。

### roadmap 层的推进

是平台白送的：子任务带上 `--stage N`（按 roadmap 阶段分，S1→1、S2→2…），**某个 stage 的子任务全部完成时父 assignee 被唤醒**。

父 issue 是 roadmap tracker（`task_type=roadmap`），它醒来做的事是：读产品仓 `docs/ROADMAP.md` 的阶段表 + `bin/mc children`，开出下一阶段的子任务。

> 注意：这里的 `docs/ROADMAP.md` 是**产品仓**的文件，不是本仓 `docs/` 下的文档。

**无 stage 的子任务不会唤醒任何人。** 所以 [`mc issue-create`](../../bin/mc.py) 拒绝无 `--stage` 的子任务。

### issue 内层的推进

由 `bin/orch-reconcile compute-next-iteration` 推进：

> 一个 iteration 完成 = `review_verdict ∈ APPROVED*` **且** `merge_commit_sha` 非空。

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G25 `plan_before_work` | [`g25_plan_before_work.py`](../../gates/g25_plan_before_work.py) | 派单前必须有 plan——判据是缺失 |
| G23 `assignment_dispatched` | [`g23_assignment_dispatched.py`](../../gates/g23_assignment_dispatched.py) | 已有的 allocation 必须派下去 |
| G28 `roadmap_advanced` | [`g28_roadmap_advanced.py`](../../gates/g28_roadmap_advanced.py) | 阶段全绿却没开下一单 |
| G13 `blocked_reason` | [`g13_blocked_reason.py`](../../gates/g13_blocked_reason.py) | 阻塞必须给理由和去向 |

规范陈述：rules 的 orchestration reconcile 一节。对账机制见 [reconcile](reconcile.md)。

## 实测证据

- [roadmap-stall](../experiments/roadmap-stall.md) — 11 个 unstaged 子任务把 QUANT-3 停死
- [uncommitted-diff](../postmortems/uncommitted-diff.md) — `skipping Plan` 的那一半
