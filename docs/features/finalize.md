# 收口：finalize 硬门 + AC 主判

## 做什么

拦的失效形状：**自己给自己收口**——自报完成、未合入的 MR、洗掉的交付范围。

`finalize` 是**唯一能 merge、唯一能写 done** 的角色（人手工关单记为 `human`，诚实且可审计）。在它落笔之前，整条链路的产物必须经得起机械核验。

三层真相照旧：可执行真相在 [`gates/finalize.py`](../../gates/finalize.py)，规范在 [`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md)，本文是导览。

## 怎么实现

分两层，**顺序严格**：

1. **Layer 1 硬门**——任一直接 `reject`，不问 LLM
2. **Layer 2 AC 主判**——仅当七道硬门全 PASS 才轮到

### Layer 1：七道硬门

| 门 | 核什么 | FAIL 条件 |
|---|---|---|
| H1 `mr_status` | MR 合法且已合入 | url 不匹配 / `merge_commit_sha` 为空 / 合进 `main` |
| H2 `review_verdict` | 两个独立 verdict 都 approved | 出现显式负面 verdict |
| H3 `metadata_complete` | 按 `task_type` 查必填字段 | development 缺 `task_type`/`mr_url`/`impl_plan` |
| H4 `no_open_blocked` | 最新阶段 verdict 非 fail/blocked | dev/test/review 任一不在 OK 集 |
| H5 `loop_iteration` | `dev_iteration_count ≤ 3` | 超过 3 轮 |
| H6 `kb_writeback_complete` | KB 回写待办已完成 | `actual_path` 未填 |
| H7 `terminal_intent_consistency` | **反洗单** | 声称无代码交付却已有合入 MR |

### 判据里值得单说的四条

- **H1 是唯一硬事实，绝不放宽。** 有没有真 merge 零妥协。
- **H2 的核心是缺证据 ≠ 反证据。** `review_verdict is None`（从未走过 review）可接受，标 `relaxed=True` 留痕；**显式**负面 verdict 在任何模式下都 FAIL。两个 verdict 来自 [二审流水线](safety-approval.md#二审ocr-当确定性门不当-agent)。
- **`unclear = reject`。** AC 主判证据不足就打回补证据，不放行不确定项——finalize 是写 done 前最后一道闸。
- **如实声明验收强度**：`verification_level` 为 `full` / `merge_only` / `description_only`。放宽不能藏起来，伪填 `full` 等于销毁审计线索。

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| H1–H7 | [`gates/finalize.py`](../../gates/finalize.py) | Layer 1 硬门本体 |
| G15 `finalize_hard` | [`g15_finalize_hard.py`](../../gates/g15_finalize_hard.py) | finalize 声称的收口难度必须诚实 |
| G24 `finalize_monopoly` | [`g24_finalize_monopoly.py`](../../gates/g24_finalize_monopoly.py) | `pr_merged` 只能来自 `finalize` 或 `human`；`status=done` 只能来自 `finalize` |

**G24 是收口垄断**：agent 自称完成不算。人手工关单记为 `human`，诚实且可审计。

规范陈述：rules 的 finalize / G24 / G15 小节。

## 实测证据

- [uncommitted-diff](../postmortems/uncommitted-diff.md) — 没有 H1/G26 之前，未提交的 diff 也能走完流程
- G24 没有独立复盘文件——它防的是「以后可能出现的自我收口」，不来自单一事故
