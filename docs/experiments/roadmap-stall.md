# 实验：roadmap 停摆（QUANT-3）

| | |
|---|---|
| **日期/版本** | QUANT-3 时期 |
| **假设** | 把一个大目标切成子 issue，子任务做完 roadmap 就会推进 |
| **设置** | QUANT-3 作为 roadmap tracker（`task_type=roadmap`），下挂开发子任务；观察 stage 屏障是否唤醒父级 |
| **结果** | 见下 |
| **结论** | **无 stage 的子任务不会唤醒任何人** |
| **原始数据** | `g28_roadmap_advanced.py` 自检夹具名即失效形状（`qu-3-stopped-after-s3`） |

## 结果

| 指标 | 观测值 |
|---|---|
| 子任务数 | **11 个** |
| 子任务 stage | 全部 `unstaged` |
| 父级唤醒 | **0 次** |
| roadmap 进度 | **停在 S4** |

平台的 stage 屏障机制是：子任务带上 `--stage N`，**某个 stage 的子任务全部完成时父 assignee 被唤醒**。没有 stage 的子任务不参与这套屏障，也就没有任何东西会叫醒父级去开下一阶段。

## 结论

1. **roadmap 层的推进靠 `--parent` + `--stage`，不靠自觉。** 父 issue 是 tracker，它醒来才开下一阶段的子任务（读产品仓 `docs/ROADMAP.md` 的阶段表 + `bin/mc children`）。
2. **`issue-create` 因此拒绝无 `--stage` 的子任务**——无 stage 是死路，不该被创建出来。
3. **G28 `roadmap_advanced` 拦「阶段全绿却没开下一单」**，让停摆本身成为可见故障，而不是安静地卡住。

两层模型的完整说明见 [orchestration](../features/orchestration.md)。
