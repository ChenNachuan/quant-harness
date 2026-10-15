# 设计取舍

## 如何读这份文件

每条记录一场当时有争议、现在有结论的讨论：

**议题 · 结论 · 被否掉的方案 · 理由 · 落地位置**

被否掉的方案不是稻草人——它们是真的被认真考虑过、最后没走的路。写下来是为了让后来者不必重新推一遍。

---

## 1. 子 issue vs 单工单迭代

**结论：按层级分。** roadmap 层用真 `--parent` + `--stage`；issue 内层用 `mr_iteration`。

**被否掉的方案：** 把一个任务拆成 N 个子 issue 推进内部步骤。

**理由：** 每个子 issue 都要跨 barrier + 重新 assign，handoff 成本 ×N；而且终态归属不清——谁写 done？层混用还让「下一单开不开」和「这一单走没走完」变成同一个问题。

**落地位置：** [orchestration](features/orchestration.md)。实测后果见 [roadmap-stall](experiments/roadmap-stall.md)。

---

## 2. 二审要不要新 agent

**结论：不要，ocr 当确定性门。**

**被否掉的方案：** 再起一个 review agent 当第二意见。

**理由：** 独立性要的是**新上下文**，不是新座位。外层再套一层 LLM 是纯冗余——它看不到 dev 的对话，也看不到一审查的推理，ocr 用 isolated context 天然做到这一点。而且 ocr 是可确定性执行的，比「再来一个模型」更可控。

**代价：** ocr 故意低 recall（少误报），所以不能独自当关，必须配 AC 覆盖门兜底。

**落地位置：** [safety-approval](features/safety-approval.md) § 二审。

---

## 3. 门用 gate 还是 hook

**结论：gate 为主，hook 只补一个缺口。**

**被否掉的方案：** 用 hook 承担质量检查；或者两套并重。

**理由：** 质量控制要的是细粒度、可测、能指路——全是 gate 的强项（纯函数 + CLI + 自检夹具）。hook 只有二选一的放行/阻断、粒度粗、难单测。

但 gate 是主动门，防不住「agent 根本不调用它就跑路」。这个唯一缺口由 hook 的唯一长处（强制触发）补：Stop hook 守住「没产出就不许退出」。

**落地位置：** [gate-system](features/gate-system.md) § Hook 与 Gate 的分工。事故背景见 [PAS-848-orphan-gates](postmortems/PAS-848-orphan-gates.md)。

---

## 4. `backfill` 要不要专门角色

**结论：不设。**

**被否掉的方案：** 造一个 backfill 专家角色，高危回刷只让它做。

**理由：** 真要防回刷出事，该加的是 G18 旁边的数据完整性门（回刷前后行数 / checksum / 主键对不上就拒收），不是「一个专门的人」。**靠专家这种信任关系，正是本项目反对的。**

**落地位置：** [safety-approval](features/safety-approval.md)；数据完整性门在[后续方向](../README.md#后续方向)里。

---

## 5. helper 角色

**结论：不设。**

**被否掉的方案：** 设一个万能 helper agent，哪儿忙去哪儿。

**理由：** 职责模糊的万能 agent 违反 one-task 原则，契约化编排最怕它——inputs / produces / hand_off 都写不清，出了事 bounce 给谁也不清。

**落地位置：** [README § 角色](../README.md#角色)的七席封闭集。

---

## 6. 文档与 gate 打架

**结论：gate 是对的。**

**被否掉的方案：** 以文档为准，门去修。

**理由：** 散文没有后果。文档可以写「只有 finalize 能写 done」写三年；只要没有门在拦，它就只是句子。凡是设计里说「必须」的地方，都要有对应的可执行检查。

这是 [README 三条设计原则](../README.md#三条设计原则)的第 3 条，在这里再记一次，因为它决定了整个仓库的写作方式：**docs/ 讲为什么和发生了什么，gates/*.py 讲必须怎么做。**
