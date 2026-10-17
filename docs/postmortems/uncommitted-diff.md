# QUANT-18：未提交的 diff 与跳过 Plan

同一轮里两件相关的事：交付物不存在，计划不存在。两件事下游都报绿。

## 现象 A：未提交的 diff

dev 改了文件、报告 done，**没 commit、没 push、没 PR**。review 对着**未提交的 diff** 判了 pass。改动躺在一个会被丢弃的 workdir 里，谁也取不回——而全流程宣布成功。

## 现象 B：skipping Plan

一个两行文档订正，orchestrator 写下 *"skipping Plan"*，直接派 dev，全绿通过。plan 是固定第一站，但没有任何检查在「没有 plan」这件事上说不。

## 根因

两件事的根因相同：**散文被当成了门禁**。

- 「改完要交付」写在 prompt 里，但没有检查「产物能不能被取回」
- 「先规划再开工」写在 prompt 里，但没有检查「派单之前有没有 plan」

G23 只查「已有的 allocation 有没有派下去」，没有 allocation 时它报 `no allocation on record` 然后**放行**——所以它防不住「根本没规划」。

## 为什么当时没拦住

| 缺口 | 说明 |
|---|---|
| 没有 G26 | 「改动」只要在 workdir 里存在过就算交付；没人核 commit / push / PR |
| 没有 G25 | 判据缺位。G23 对「无 allocation」是放行语义，不是拦截语义 |
| review 看的是 diff 不是产物 | 一审查的对象错了，判 pass 也只是一句话 |

## 现在靠哪道门拦

| 门 | 文件 | 拦什么 |
|---|---|---|
| G26 `delivery_shipped` | [`g26_delivery_shipped.py`](../../gates/g26_delivery_shipped.py) | **改动没人能取回就不是改动，是一句声明** |
| G25 `plan_before_work` | [`g25_plan_before_work.py`](../../gates/g25_plan_before_work.py) | **判据是缺失**：worker 席位的派单之前必须有 `plan_finalized` 或 plan 写的 `assignment` |
| G23 `assignment_dispatched` | [`g23_assignment_dispatched.py`](../../gates/g23_assignment_dispatched.py) | 已有的 allocation 必须真的派下去 |

夹具名直接写着失效形状：`qu-18-changed-docs-and-shipped-nothing` 必须 FAIL、`orchestrator-skipped-plan` 必须 FAIL。

交付链路见 [finalize](../features/finalize.md)；开工前置见 [orchestration](../features/orchestration.md)。
