# issue 描述体模板

## 做什么

拦的失效形状：**`plan` 从自由散文里猜需求** —— 描述体没有约定段名时，`plan` 看不出哪句是验收标准、哪句是边界，于是自己编一份 `ac_checklist`，而下游没有任何东西能看出来那是编的。

**适用于所有 issue**——人开的顶层单、agent 开的子单、roadmap tracker。实测里顶层反而更薄（`QUANT-1` 描述体 0B），而子 issue 中位 4439B；两边共用同一套段名，只是同义写法漂移得厉害（`完成判据`/`DoD`/`验收标准` 指同一件事）。

模板不发明形状。20 份真实 issue 里，六个段名已经自发成型（`完成定义/验收` 32 次、`边界` 21 次、`目标`/`交付物`/`红线` 各 16 次），本模板把它们钉下来、同义折叠掉，并按「对人说话不用行话」的要求把 `DoD` 归到多数写法「完成定义」。

三层真相照旧：本文是读者导览，段名契约由 `scripts/verify.sh` 钉死，填写判据在 [`templates/issue-description.md`](../../templates/issue-description.md)。

## 怎么实现

骨架六段，前五段必填：

| 段 | 必填 | 判据 | `plan` 读它写什么 |
|---|---|---|---|
| `## 目标` | 是 | 一两句话说清范围 | `delivery_mode`（切不切、怎么切） |
| `## 交付物` | 是 | 逐条文件或产物，带路径 | `assignment` 的 task 切分 |
| `## 完成定义` | 是 | 每条都有可跑命令与期望输出 | `ac_checklist` 的 `desc` |
| `## 边界` | 是 | 至少一条「不做什么」 | 防 plan 越权切单 |
| `## 红线` | 是 | 至少一条绝对禁令 | 转成 plan 的约束 |
| `## 实施时定稿项` | 否 | 未决点 + 默认值 + 定稿去处 | `recommended_mode_reason` 的输入 |

**段名是契约，不是标题风格。** 段名一改，`plan` 就把那段当自由散文跳过，于是它自己编验收标准，下游看不出来。所以段名由 `scripts/verify.sh` 断言，不靠自觉。

模板管**内容**。agent 开子单时 [`bin/mc issue-create`](../../bin/mc.py) 另管**形状**（必须 `--parent`、必须 `--stage`、父不能再有父）；人开顶层单没有这层约束，更依赖模板本身。

填写判据与三条易错见 [`templates/issue-description.md`](../../templates/issue-description.md)。

## 对应哪些门

无独立 G 号。段名契约由 `scripts/verify.sh` 的 `issue template` 段强制（夹具名写失效形状：`issue-template-missing-acceptance`、`issue-template-uses-jargon`）。

相关的门在下游：G25 `plan_before_work` 拦「没规划就开工」，G16 `plan_feasibility` 拦 `plan` 编出来的工时估算。本模板让它们有东西可核。

## 实测证据

- 20 个真实 issue 的描述体统计：子 issue 中位 **4439B**、`<200B` 的 **0/15**；顶层更薄，最小的 `QUANT-1` 是 **0B**。缺口从来不是「子 issue 薄」，是**段名漂移**（`完成定义` 15 次 vs `验收标准` 2 次）和 **`plan` 六项 metadata 全 0/15**
- 顶层独有写法 `完成判据`/`要做的是`/`任务`/`期望产出` 与子 issue 的 `完成定义`/`交付物` 指同一件事——同义折叠是模板的主要工作
- `DoD（逐条跑命令，贴输出）` 这个标题在真实描述体里出现过 14 次，是本模板要退休的行话
