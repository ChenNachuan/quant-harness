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

**理由：** **独立性 = 上下文隔离。** 一个能看到一审推理的 reviewer 不会推翻自己——它会系统性地复读一审的错误并给它背书，让 finalize H2 以为拿到了两个独立 verdict，实际是一个 verdict 乘以二。这正是 PAS-848 的教训：防的不是「多一层」，是「污染路径」。ocr 用 isolated context 天然切断上下文，而且可确定性执行。判据是「上下文是否隔离」，不是「是不是多一层」。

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

**结论：不设。但 backfill 是受控动作，必须被契约化。**

**被否掉的方案：** 造一个 backfill 专家角色，高危回刷只让它做。

**理由：** 真要防回刷出事，该加的是 G18 旁边的数据完整性门（回刷前后行数 / checksum / 主键对不上就拒收），不是「一个专门的人」。**靠专家这种信任关系，正是本项目反对的。**

但「不设角色」不等于「没人干」。backfill 工作仍得有 agent 做，而 backfill 是 G18 六种不可逆操作之一。如果把它塞进 dev 的职责而不声明，dev 的契约就得同时覆盖「交付代码改动」和「执行生产回刷」——这恰恰是 helper 那条取舍反对的职责膨胀。正确的做法是：**把 backfill 声明为受控动作（G18 + 数据完整性门双重约束），在哪个角色的 contract.yaml 的 produces_required 里显式声明它必须产出哪些额外 trace 事件（回刷前后行数/checksum/主键）。** 角色不增，但动作的契约边界要被钉死。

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

---

## 7. actor=human 的身份边界

**议题：** 三个控制全押在「人 vs agent」上——`gate-bypass` 只有人能用、`prod-approve` agent 不能批自己、G24 `pr_merged` 只能来自 finalize 或 human。这个边界怎么锁死？

**结论：锁在工具路径上，不是运行时身份认证。**

正面回答三个问题：

**1. `actor=human` 怎么设的？** 由工具硬编码。`bin/prod-approve` 和 `bin/gate-bypass` 在 `trace_writer.py emit` 时写死 `--actor human`。不是 agent 自填的参数——正常 agent 跑不了这两条命令（hook 拦裸 multica，这两条命令本身在 allow-list 外）。`bin/post-comment` 对不认识的 `--agent` 值回落到 `actor=human`。

**2. 能伪造吗？** 技术上能：任何调用方可以 `python3 tools/trace_writer.py emit --actor human`。这是已知限制。防御靠的是分层——hook 拦截裸命令调用、CLI 封闭 verb 集、gate 读 actor 字段。`by` 字段（记录在 data 里）不被 G18 校验——G18 只看 `actor != "human"` 就拒。

**3. 边界在哪？** `gate-bypass` / `prod-approve` 是唯一的 human 入口（工具构造性保证 actor=human）。G18/G24/G27 读 trace 的 actor 字段做准入。如果一个 agent 能直接调 `trace_writer.py emit --actor human`，整个身份墙就塌了——这不是密码学级别的保证，是路径+权限+封闭集合的工程约束。

**为什么不做成密码学认证？** 这是单机 daemon 环境，没有外部 identity provider。强行做 auth 是把单机问题升级成分布式问题。当前模型的假设是：**agent 沙箱内不能任意执行 shell 命令**（hook 拦截 + CLI 封闭集），所以伪造 actor=human 需要先突破沙箱。如果这个假设失效（比如 agent 绕过了 hook 直接调 Python），那问题不是 actor 伪造，是整个沙箱模型要重想。
