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

---

## 8. 描述体谁有写入权

**议题：** 人开的顶层单缺 plan 要的六段。让 plan 帮人补吗？

**结论：描述体由人持有写入权。** plan 只读不写；缺什么列成**一轮**清单问人，人不贴就是不补。

**被否掉的方案（两个都认真考虑过）：**

1. **扩 `bin/mc`，让 plan 改人写的描述体。** —— agent 侵入了人持有的载体。
2. **把真相搬进 metadata，描述体给人看个大概。** —— 真相却藏进机器读的层，违反载体分工：metadata 是**结论快照**，不是给人读的完整版。

**理由：** 不是「省代码」，是「**读者决定形状**」这条铁律的延伸。描述体的读者是人，所以它归人写、归人改——与「中间评论给 agent 用英文、终局评论给人用中文」同源。把理由写对很重要：下次有人提「让 plan 自动补描述体多方便」，用「违反读者-持有权」一句能挡，用「省代码」挡不住。

**代价：** 人不贴就真的不贴。原稿把「人确认」和「人贴」赌成同一个动作，会静默滑回残状态——所以必须有一道会说不的门（见 [issue-template](features/issue-template.md)：`plan_finalized` 前描述体真含六段，或 metadata 显式记「人选择不补」）。

**落地位置：** [issue-template](features/issue-template.md) · [plan-intake](features/plan-intake.md)。写入权一句话钉在 [`templates/issue-description.md`](../../templates/issue-description.md)。

---

## 9. plan 的 intake 流程放哪

**议题：** 「读描述体 → 能推的推 → 缺的汇总成一张中文清单 → 发终局评论 → 等人 → 回来写全」这套流程，写进 plan 的 prompt，还是外置？

**结论：外置成 `bin/plan-intake`。** prompt 里只留一行指针。

**被否掉的方案：**

1. **写进 plan 的 prompt 散文。** —— G21 实测 `plan` assembled **10052B / 10240B，只剩 188B**，这套多步流程要几百字节。而且这不是「剪散文」能解决的：散文剪不出来，是**流程本身不属于 prompt**。
2. **做成 skill。** —— 抽段名、算填充率、生成清单是**机械**动作，不是判断；skill 承载的是判断与做法。且 `sync-agents.py` update-only、verify.sh 静态禁止创建 skill/agent/squad。

**理由：** 与「把 orch 调度外置成 `orch-reconcile`、不塞进 orch prompt」是同一个手法——**prompt 只说做什么，工具负责怎么做**。188B 不是让你去剪散文，是信号：这个功能不属于 prompt，属于工具。

**落地位置：** [`bin/plan-intake`](../../bin/plan-intake) · [plan-intake](features/plan-intake.md)。预算验收：`plan` 改后 10148B，余量 92B。

---

## 10. 人答完谁唤醒 plan（**待实测**）

**议题：** plan 问完人之后，人回了话，谁把 plan 叫醒？

**结论：还没测，不编。** 原稿的硬约束「人评论不会唤醒 agent，只有长文本 mention 会」**高度可疑**——Multica/Cowork 里 human comment 有 assignee 兜底。这条若成立，缺口缩小甚至消失；若不成立，才需要 `orch-reconcile` 加对账兜底。

**已知的前置事实（侦察结果）：** 现网 20 个 issue **没有一个 assignee 是 Plan 个体**，全部挂在 `squad:Dev Team`（`b5824432-…`）身上。所以要测的其实是「人类 comment 唤不唤 **squad**」，而 squad 唤醒的是 leader（orchestrator）。评审给的两个选项都默认 assignee 是个体，与实际平台用法对不上。

**实测方法：** 对一个 assignee 活跃的 issue 发一条**人类 comment**（无任何 mention），看 assignee 醒不醒；记 issue 号 + comment id + 耗时。**该假设目前编码在 [`bin/orch_reconcile.py`](../../bin/orch_reconcile.py) 的 `MENTION_RE` 注释里**（「Long-form mention is the only thing that wakes a worker」），实测推翻的话那句注释要改。

**结论落地前，`resume-waiting-plan` 不写。** 不管那条约束真假，「orch 对账兜底」都不会错，只是决定它是主路还是保险——但为一个不存在的坑造机器是浪费。

---

## 11. Mika 代手：身份解析与「不派单」

**议题：** 对着 Mika 聊天就能建顶层单、查进度、改状态/元数据/评论。它算人还是算 agent？派单归谁？

**结论：两层，Mika 当入口，harness 接住。** 身份由**服务端**从 `mat_` task token 反查 `system_key` 解析；Mika **不派单**。

**身份怎么锁的？** `bin/mc issue-create` 的第一重拒绝是「top-level issues are opened by a person, not by an agent」，而 Mika 代人建的正是顶层单，所以这条规则必须能分清「Mika 在代人做」和「dev 想自己开个单」。分辨的依据是 `multica agent whoami` → `GET /api/agents/me`：middleware 从 token 行解出 agent 身份盖进 `X-Actor-Source: task_token` / `X-Agent-ID`，**客户端送来的同名 header 先被剥掉**（MUL-2600 / MUL-3428）。`HUMAN_PROXY_SYSTEM_KEYS = {"mika"}` 只认这个答案；查失败是**拒绝**，不是放行。

**这补上了 #7 的洞。** #7 记着「任何调用方可以 `python3 tools/trace_writer.py emit --actor human`」，身份墙靠路径+封闭集的工程约束。在 Mika 这条路上洞是真补上的：**身份不再是调用方能打出来的字符串**，是服务端从不可伪造的 token 反查出来的。`MULTICA_AGENT_ID` 是 daemon 写、agent 自己的 shell 可改的 env，**一律不信**——verify.sh 里有一条伪造夹具钉着：伪造 `MULTICA_AGENT_ID=mika-id` 但 token 不是 Mika 的，人类级动词必须拒。

**actor 归谁？** `human`。`bin/post-comment` 对不认识的 `--agent` 值回落到 `actor=human`（#7 第 1 问），`mika` 不在团队集合里，所以工具**构造性**落 `human`，不接受自填。Mika 是人的代手，不是团队的第 N 个 agent。

**被否掉的方案：**

1. **认 `MULTICA_AGENT_ID`。** —— env 可自填。dev agent 导出 Mika 的 id 就能骗过自己。
2. **给 Mika 发一张专属长期 token。** —— 客户端持有即可伪造，等于把 #7 的洞重新打开再刷一遍漆。Mika 自己的 `system_key` 范式反着做：物料只在服务端，客户端零持有。
3. **让 Mika 也派单。** —— 绕开 G20/G23/G25。聊天入口替 orchestrator 派，派单纪律就成了建议。
4. **把「不派单」硬写进 Mika 的产品 prompt。** —— `INSTRUCTIONS.md` 是**全局** prompt，服务所有 workspace；非 harness 的 workspace 里 Mika 不派，issue 就躺着没人管。所以规则收进 `multica-harness-ops` skill，prompt 只加一句作用域判断（`$HARNESS_ROOT` 是否在）。**这是本轮唯一一处「按 workspace 分域」**，不是双机制——两种 workspace 各有一条规则，各自只有一个出处。

**代价：** 平台 agent 与团队 harness 耦合，这是选的取舍。耦合面收在**一条**：Mika 的 Bash 能调 `$HARNESS_ROOT/bin/`。harness 侧不 import 平台代码，平台侧不 import harness 代码。`HARNESS_ROOT` 由 daemon 注进 task env（与 `MULTICA_*` 同一批），Mika 的 chat turn 是 `agent_task_queue` 里的真 task，拿得到 token，也拿得到这个变量。

**落地位置：** Multica 侧 `server/internal/handler/agent_identity.go`（`GET /api/agents/me`）· `cmd/multica/cmd_agent.go`（`agent whoami`）· `service/builtin_skills/multica-harness-ops/` · `builtin_agents/mika/INSTRUCTIONS.md`。harness 侧 [`bin/mc.py`](../../bin/mc.py)（`resolve_human_proxy`）· [`harness/daemon/CLAUDE.md`](../../harness/daemon/CLAUDE.md) · verify.sh 身份夹具。
