# Quant Platform Harness

量化交易平台的 **agent 团队装配层**。它不实现交易逻辑，它管的是：一群 agent 在 Multica 上协作交付代码时，怎么让产物可核验、可路由、可追责。

核心工程思想只有一句：**不信任 agent 的自我声明，用可执行的门禁把质量约束机械化。**

---

## 简介

### 它解决什么问题

一个 agent 说「我做完了」，和它真的做完了，是两件事。让多个 agent 接力开发时，这句话会变成一串：

- dev 说改完了 → 改动其实还躺在一个会被丢弃的 workdir 里
- review 说通过了 → 它看的是一个没提交的 diff
- orchestrator 说派下去了 → mention 发成了纯文本，谁也没被唤醒
- 有人说「小改动不用规划」→ 链路跳过第一环，下游全部照常报绿

这些都不是模型态度问题，是**缺少会说不的机械检查**。这套 harness 的全部工作就是把这些检查做成可执行、可单测、会指路的门禁。

### 三条设计原则

**1. 事实进 trace，判断进 comment，两者不混。**
「跑过 `uv run pytest` 且退出码 0」是事实；「这个改动质量不错」是判断。事实只能由 `tools/trace_writer.py` 写入 append-only 的事件流，判断由 comment 承载。门禁只认前者。

**2. 每道门必须回答三个问题：拦什么、谁来修、修不好给谁。**
`GATE_STOPS` 说拦什么，`BOUNCE_TARGET` 从封闭枚举里指一个接手座位。**只拦不路由的门是墙，不是门。**

**3. 文档与代码打架时，门禁是对的。**
散文可以写「只有 finalize 能写 done」写三年；只要没有门在拦，它就只是句子。凡是设计里说「必须」的地方，都要有对应的可执行检查。

---

## 项目结构

```
harness/
├── setup.sh                      # daemon 按精确路径执行的入口
├── daemon/
│   ├── daemon-harness.sh         # 装配：clone、copy、物化配置
│   ├── _COMPONENTS(.example)     # name|repo|ref|plugin-subpath|build-cmd
│   ├── CLAUDE.md                 # 团队规则，拷进 claude-config/
│   ├── settings.json             # hook 接线；@HOOKS_DIR@ 装配时替换
│   └── env                       # wrapper 约定；拷成 harness-env.sh
├── agents/<name>/                # 七个角色，每份三件
│   ├── agent.yaml                #   server_name / squad / role / tiers / skills
│   ├── instructions.md           #   该角色自己的 prompt（拼在 prefix 之后）
│   └── contract.yaml             #   inputs_required / produces_required / hand_off_to
├── squads/dev-team.{yaml,md}     # leader + members；这个 squad 怎么分工
├── prompts/
│   ├── _prefix.core.md           # tier 1：证据纪律、工具硬规则、门禁索引
│   ├── _prefix.worker.md         # tier 2：一次一件、证据即命令
│   └── _prefix.dev.md            # tier 3：写码角色、PR 生命周期
├── bin/                          # agent 能用的全部命令
│   ├── ctx  ->  ctx.py           # issue 上下文记忆
│   ├── mention  ->  mention.py   # mention markdown + 裸 @ 门
│   ├── post-comment              # 唯一合法的评论路径
│   ├── orch-reconcile            # 无状态对账：扫-判-动
│   ├── mc  ->  mc.py             # 封闭 verb 的 multica 门面
│   ├── gate-bypass               # 人工逃生舱（只有人能用）
│   ├── prod-approve              # 高危生产操作的人工审批
│   └── third-party-review        # 二审：跑 ocr，emit 独立 verdict
├── hooks/
│   ├── guard-command.py          # 命令位匹配器（单点锁定，带夹具）
│   ├── guard-mention.sh          # PreToolUse：拒裸 multica、拒裸 @Name
│   └── require-context.sh        # Stop：没留记录不许收工
├── schemas/issue-context.schema.json
├── tools/trace_writer.py         # execution_trace.jsonl 的唯一写入口
├── gate/
│   ├── _lib.py                   # GateResult / Case / trace 读取 / CLI 契约
│   ├── g01…g28                   # 28 道可执行硬门，G01..G28 连续
│   ├── verdict.py                # 从 trace 反推单轮 verdict
│   ├── finalize.py               # 整体验收：硬门 + AC 主判
│   └── contract.py               # 开工前置 / 收尾契约校验
└── rules/agent-quantities-principles.md   # 每道门拦什么、怎么实现

scripts/
├── sync-agents.py                # 模板 -> 线上 Multica 记录（只 update 不 create）
└── verify.sh                     # CI 强制的契约，不需 multica 登录即可跑
```

**`harness/agents/` 与 `harness/squads/` 是模板。** Multica 不读它们；`scripts/sync-agents.py` 把拼好的 prompt 推到线上记录。

### 角色

| 角色 | 职责 | 出口 |
|---|---|---|
| `orchestrator` | squad leader。每次醒来先对账，再按 `assignment` 发 mention | `handoff_enqueued` |
| `plan` | **固定第一站**。决定怎么切、谁来做，写进 `assignment` | `plan_finalized` + 6 项 metadata |
| `dev` | 交付一个完整、可复跑验证的改动 | `code_changed` + `pr_created` |
| `dev-debug` | 失败进来，定位根因后回到主序列 | `code_changed` |
| `test` | 独立复跑验证，不看 dev 的自评 | `test_run` |
| `review` | 审改动与 AC 覆盖，产出 verdict #1 | `review_verdict` |
| `finalize` | **唯一能 merge、唯一能写 done** | `pr_merged` + `branch_deleted` |

---

## 功能

### 一、评论治理：读者决定语言和形状

只有两种 comment，**不可互换**：

| | 中间评论（agent→agent） | 终局评论（agent→human） |
|---|---|---|
| 读者 | 下一个 agent | 要做决定的人 |
| 语言 | 英文 | **中文** |
| `## TL;DR` | **禁止** | **必填** |
| 内容 | 谁 / 什么 / 结论，一两行 | 需要人拍板的那个决定 |
| 字节上限 | test 600 / review 2000 / orchestrator 800 / 其他 1200 | 同左 |
| 派单（`--delegate`） | **400B，禁代码块** | — |

`bin/post-comment` 双向强制：终局缺中文拒，中间带中文拒，非终局出现 `## TL;DR` 拒。派单另加 400B 硬顶——**说明书在 issue description 和 plan 的 metadata 里，不在派单评论里**。

为什么不靠「请简洁点」：历史上派单评论 4KB 起步、每条都顶着 `## TL;DR`、31 条里 28 条没有中文。**先分读者，形状才有意义。**

### 二、门禁系统：28 道可执行硬门

每个门一个独立 Python 文件，声明 `GATE_ID` / `GATE_NAME` / `GATE_OWNERS` / `GATE_STOPS` / `BOUNCE_TARGET` / `check(events, workspace)` / `self_test()`。CLI 契约：`exit 0` 过、`1` 挂、`2` 拒，失败时打印 `bounce_to`。

| 区段 | 门 |
|---|---|
| 任务形状 | G1 task_type · G2 pr_lifecycle · G3 metadata_writeback · G4 checklist_completeness |
| 防自欺 | G5 loop_breaker · G6 ac_completeness · G7 verdict_external · G8 phase_sequence |
| 计划与差异 | G9 plan_vs_diff · G16 plan_feasibility · G23 assignment_dispatched · G25 plan_before_work |
| 交付 | G10 pr_target · G14 test_authenticity · G26 delivery_shipped · G27 branch_cleaned |
| 门禁自身 | G11 no_orphan_gates · G12 gates_wired · G21 prompt_budget · G22 contract_wired |
| 编排 | G13 blocked_reason · G17 ctx_coverage · G20 dispatch_mention · G28 roadmap_advanced |
| 安全 | G18 prod_op_approval · G19 thirdparty_review · G24 finalize_monopoly |

几道专门说一下它们拦的失效形状：

- **G11** 拦「定义了没人调的门」——门的 `GATE_OWNERS` 里每个角色的 prompt 都必须真的提到它。G12 拦「散文里提了但没真跑」。这两道是本项目早期两次事故（三个完整的 phase gate 写好了，dev prompt 从没调用过）的直接产物。
- **G25** 拦「没人规划就开工」。一个两行文档订正里，orchestrator 写下 *"skipping Plan"* 直接派 dev，全绿通过。G23 只查「已有的 allocation 有没有派下去」，没有 allocation 时它报 `no allocation on record` 然后放行。**所以 G25 的判据是缺失**：worker 席位的派单之前必须有 `plan_finalized` 或 plan 写的 `assignment`。
- **G26** 拦「改完就交卷」。同一轮里 dev 改了文件、报告 done、没 commit、没 push、没 PR，review 对着未提交的 diff 判了 pass。**改动没人能取回就不是改动，是一句声明。**
- **G27** 拦「合并了不删分支」。产品仓积了 16 个已合并 PR 留下的 `agent/*` 分支。
- **G28** 拦「阶段全绿却没开下一单」。QUANT-3 的 11 个子任务全在 `unstaged`，roadmap 就此停住。
- **G24** 拦「自己给自己收口」。`pr_merged` 只能来自 `finalize` 或 `human`；`status=done` 只能来自 `finalize`。人手工关单记为 `human`，诚实且可审计；agent 自称完成不算。

### 三、收口：finalize 硬门 + AC 主判

分两层，顺序严格：**Layer 1 硬门**任一 FAIL 直接 reject，不问 LLM；全 PASS 才轮到 **Layer 2 AC 主判**。

七道硬门：

| 门 | 核什么 | FAIL 条件 |
|---|---|---|
| H1 `mr_status` | MR 合法且已合入 | url 不匹配 / `merge_commit_sha` 为空 / 合进 `main` |
| H2 `review_verdict` | 两个独立 verdict 都 approved | 出现显式负面 verdict |
| H3 `metadata_complete` | 按 `task_type` 查必填字段 | development 缺 `task_type`/`mr_url`/`impl_plan` |
| H4 `no_open_blocked` | 最新阶段 verdict 非 fail/blocked | dev/test/review 任一不在 OK 集 |
| H5 `loop_iteration` | `dev_iteration_count ≤ 3` | 超过 3 轮 |
| H6 `kb_writeback_complete` | KB 回写待办已完成 | `actual_path` 未填 |
| H7 `terminal_intent_consistency` | **反洗单** | 声称无代码交付却已有合入 MR |

几个判据值得单说：

- **H1 是唯一硬事实，绝不放宽。** 有没有真 merge 零妥协。
- **H2 的核心是缺证据 ≠ 反证据。** `review_verdict is None`（从未走过 review）可接受，标 `relaxed=True` 留痕；**显式**负面 verdict 在任何模式下都 FAIL。
- **`unclear = reject`。** AC 主判证据不足就打回补证据，不放行不确定项——finalize 是写 done 前最后一道闸。
- **如实声明验收强度**：`verification_level` 为 `full` / `merge_only` / `description_only`。放宽不能藏起来，伪填 `full` 等于销毁审计线索。

### 四、编排：两层模型

这是本项目最容易记混的一处，先分清层级：

| 层 | 切什么 | 机制 |
|---|---|---|
| **roadmap 层** | 下一个施工单是哪个 | 真 `--parent` + `--stage`，Multica 原生 stage 屏障 |
| **issue 内层** | 一个施工单内部怎么推进 | `mr_iteration` + `depends_on_mr` + `compute_next_iteration` |

**子 issue 只用来切「roadmap 的下一段施工」，不用来切「一个任务的内部步骤」。** 两者混用是早期踩过的坑：把一个任务拆成 N 个子 issue，每个都要跨 barrier + 重新 assign，handoff 成本 ×N，而且终态归属不清（谁写 done？）。

**roadmap 层的推进**是平台白送的：子任务带上 `--stage N`（按 roadmap 阶段分，S1→1、S2→2…），**某个 stage 的子任务全部完成时父 assignee 被唤醒**。父 issue 是 roadmap tracker（`task_type=roadmap`），它醒来做的事是：读 `docs/ROADMAP.md` 的阶段表 + `bin/mc children`，开出下一阶段的子任务。

无 stage 的子任务不会唤醒任何人——这是实测结论：11 个子任务全在 `unstaged`，roadmap 就此停在 S4。

**issue 内层**由 `bin/orch-reconcile compute-next-iteration` 推进：一个 iteration 完成 = `review_verdict ∈ APPROVED*` **且** `merge_commit_sha` 非空。

### 五、对账：无状态 CLI

reconciler 不是常驻进程，是 orchestrator 每次醒来必跑的预处理。三个子命令各管一段：

```
bin/orch-reconcile reconcile-mr-merged      # 什么在我们睡着时合了
bin/orch-reconcile maybe-dispatch-finalize  # 什么可以收口了
bin/orch-reconcile stuck-scan               # 谁没动静了
```

三条工程硬点，是它和「让 LLM 自己看着办」的区别：

1. **幂等靠 metadata 闩**，不靠 agent 记性。`finalize_dispatch_sha` 记着已派过哪个 sha。
2. **限流有上限**。单轮派单数封顶，超了就升人，不无限重试。
3. **查询失败是错误，不是「没事可做」**。非零退出码必须冒出来。

### 六、上下文与记忆

每个 issue 一个 JSON（`issue-context/<key>.json`），形状由 schema 强制。**三层结构性封顶**，体积与 issue 存活时长、comment 总数完全解耦：

| 层 | 谁写 | 更新方式 | 封顶 |
|---|---|---|---|
| `structured` | `bin/mc ctx distill`（机械，零 LLM） | 从 trace + metadata 抽事实，原地覆盖 | 一键一值 |
| `summary` | agent | 写判断，`--human-decision` 原文保留 | global ≤100 / per_agent ≤80 字 |
| `recent_comments` | `ctx recent` | 滚动窗，人类行留更久 | ≤8 行、单条 ≤500 字 |

**成本的大头从来不是 prompt 字节，是反复重读累积的 comment。** 实测一个 issue 192 条 comment，每次唤醒重读 ~10M tokens，166 次唤醒烧掉 1.65B tokens 几乎全花在读相同内容上。`ctx brief` 就是唤醒时替代读全量 comment 的降本视图。

G17 强制「干了活就必须留下判断」：有 work 事件却没写 `summary.per_agent.<me>` 也没写 `agents.<me>.notes` 的 run 直接 FAIL。

### 七、安全与审批

**六种不可逆生产操作需要记录在案的人工审批**：`backfill` / `prod_ddl` / `prod_merge` / `recalc` / `live_config` / `prod_data_write`。

```
bin/prod-approve check <op>    # 执行前预检
bin/prod-approve ops           # 封闭集
```

**审批是前置条件，不是事后补票。** G18 按 seq 顺序分辨「先批后做」和「做完再补」，后者报违规不报许可。agent 不能批自己。失败的尝试同样要审批——风险在尝试本身。

**人工逃生舱 `bin/gate-bypass`** 处理「门判错了」：人可以 override，但必须带 `--by` / `--reason` / `--evidence` / `--expires-at`（且必须是未来）。它**不改写门的判定**——`passed: false` 与 `effective: pass` 并排，审计读前者、runner 读后者。agent 不能用它绕过自己没诊断过的失败。

### 八、CLI 封锁

`bin/mc` 是 agent 能碰的**唯一** multica 面。封闭 verb 集，越界 `exit 2`：

```
issue-get · comment-list · children · issue-create · status · assign
metadata · activity · runs
```

**allow-list 而不是 deny-list**——deny 列表每当地方 CLI 加一个 verb 就多一个洞。

`metadata` 的形态是 `mc metadata <issue> set|del --key <k> [--value <v>]`：**issue 号和 metadata 键是两个东西**，前者是位置参数、后者是 `--key`。两者曾共用同一个 argparse dest，flag 静默覆盖了位置参数，于是每一次写入都写错地方——这条夹具现在钉着 argv 形状本身。

`issue-create` 是唯一能造记录的 verb，窄到三重拒绝：

1. **不带 `--parent` → 拒**。顶层 issue 由人开，不由 agent 开。
2. **不带 `--stage` → 拒**。无 stage 的子任务永远不会唤醒父级。
3. **parent 自己还有 parent → 拒**。这是无限嵌套的入口。

`--assignee` 故意不收（建完再 `mc assign`，两步走）；`--allow-duplicate` 保持不可达。

`hooks/guard-command.py` 在命令位上拒绝裸 `multica <verb>`。它是整个锁定的单点，带双向夹具：拒 `multica issue status …`、放 `grep multica README.md`、放 `bin/mc status …`。

---

## 实现

### 装配契约（daemon 侧）

**装配只做磁盘装配，绝不创建 skill / agent / squad。** `daemon-harness.sh` 全文唯一的 `multica` 用法是 `command -v`（给 `quant-context.env` 写二进制路径）。`sync-agents.py` 只 update 已存在的记录，缺记录就 `SyncError("create it first")`——**这条是契约不是巧合**，`verify.sh` 静态 grep 兜底，改一行就红。

装配产物：

| 产物 | 消费方 |
|---|---|
| `<root>/plugins.conf` | Claude 启动的 `--plugin-dir` |
| `<root>/harness-components.json` | 每个组件的装配结果 |
| `<root>/claude-config/{CLAUDE.md,settings.json}` | `CLAUDE_CONFIG_DIR`（与 `~/.claude` 隔离） |
| `<root>/{bin,hooks,schemas,prompts,tools,gate,rules}` | **copy 不是 symlink**——harness 更新不能从在跑的 run 脚下抽地毯 |
| `<root>/quant-context.env` | `QUANT_{BIN,HOOKS,SCHEMA,TOOLS,GATE,PROMPTS,RULES}` 路径 |

组件按 resolved commit 浅 clone 到 `.versions/<name>/<sha>/`，活软链指过去，保留最近 3 个 + 活的那个。写入一律 `atomic_write`（`mktemp` + `rename`），整体**幂等**（重跑是 no-op）且**增量**（一个组件失败是警告不是致命）。`__pycache__` 装配时删掉，不随包分发。

**路径解析。** agent 的 cwd 是每次 run 新建的 workdir，里面只有 `CLAUDE.md` 和产品仓。prompt 里的 `bin/` / `gate/` / `tools/` / `rules/` / `schemas/` 在 `sync-agents.assemble_prompt` 里被重写成 `$HARNESS_ROOT/…`，`HARNESS_ROOT` 钉成绝对根。

这一条是实测教训：路径留成相对的时候，dev 找不到 `bin/mc`，于是**照 prompt 的描述自己造了一份 933B 的仿制品**（`case` 语句 + 写死的 multica 路径，自称 read-only 却含写操作），而真实的 `bin/mc` 是 trampoline 到 `mc.py`、带 `--no-start` 默认和封闭 argparse。`post-comment` 的语言门、`trace_writer`、G01–G24 全程零执行，所有检查仍报绿。装配后仍有裸相对路径或未替换 token，直接 `SyncError`。

### 信息载体：四类记录，各管一件事

| 载体 | 记什么 | 性质 | 谁消费 |
|---|---|---|---|
| `execution_trace.jsonl` | 做过的事实事件流 | append-only、不可改 | gate（机器读） |
| `issue metadata` | 关键结论的静态快照 | 可覆盖的 key-value | orchestrator / gate / 下游 |
| `issue comment` | 给人或下游看的结论摘要 | 按读者分语言与形状 | human + 下游 agent |
| `workspace task/` 产物 | 原始证据、日志 | 文件 | gate 取证、human 排查 |

**trace 是过程事实，metadata 是结论快照，comment 是人读摘要，`task/` 是原始证据。**

写入侧四道强制校验：action 不在枚举 → `exit 2`；data 缺必填字段 → `exit 2`；写入路径不在 `{workspace}/task/` → `exit 2`；`seq` 由 writer 分配、`--seq` 收到即忽略。append-only 意味着错了不能删，只能让 gate 看到 `retry_attempt` 后紧跟一条成功事件——**不可篡改 + 可回放**。

数据流闭环：

```
agent 执行
  ├─ 原始输出      ──→  task/*.log, result.json       （证据层）
  ├─ trace_writer  ──→  execution_trace.jsonl         （事实层）
  ├─ writeback     ──→  issue metadata                （结论快照）
  └─ comment       ──→  issue comment (+@mention)     （人读摘要 / 唤醒）
         ↓                    ↓                            ↓
   gates/*.py 读 trace    orch-reconcile 读 metadata    human / 下游 agent
   推导 verdict / 验收    幂等派单、推进 iteration      读结论、按指针取证
```

### Hook 与 Gate 的分工

| 维度 | Hook | Gate |
|---|---|---|
| 触发 | 被动——runtime 生命周期事件自动触发 | 主动——被 prompt / checklist 显式调用 |
| 表达力 | 二选一：放行 / 阻断 | 丰富：`code` + `repair_hint` + 建议 |
| 粒度 | 粗（整个 session 停在这一刻） | 细（某个 phase、某个字段） |
| 可测性 | 差——只能端到端模拟 | 好——纯函数 + CLI 入口，可单测 |
| 判定内容 | 只能判「有没有」 | 能判「对不对」 |

**Gate 管「你交的对不对」，Hook 管「你到底交没交、能不能溜」。** 互补不是竞争。

质量控制要的是细粒度、可测、能指路——全是 gate 的强项，所以 28 道门全是 gate。但 gate 是主动门，防不住「agent 根本不调用它就跑路」。这个唯一缺口由 hook 的唯一长处（强制触发）补：一个 Stop hook 守住「没产出就不许退出」。

hook 只配一份逻辑、三份配置（plugin / 本地 settings / codex runtime），保证 agent 在哪个 runtime 被拉起都挂着同一道守卫。

### 二审：ocr 当确定性门，不当 agent

独立性要的是**新上下文**，不是**新座位**。ocr 读 git diff、起自己的 sub-agent、isolated context，天然看不到 dev 的对话，也看不到一审查的推理。

但要分清它覆盖什么：

| 要做的事 | ocr |
|---|---|
| **缺陷审**：这段 diff 代码对不对、安不安全、有没有 bug | ✅ 强项 |
| **验收审**：有没有满足 AC、一审查 findings 改了没 | ✗ 做不了 |

ocr **故意低 recall**（为了少误报），所以不能独自当关，必须配 AC 覆盖门兜底。架构是：

```
Review (agent, verdict #1)  →  ocr 门 (verdict #2)  →  finalize H2 吃两个 verdict
```

两个来源天然独立，PAS-848（能看见自己先前推理的 reviewer 不会推翻自己）不复发。

三个坑：**一定用 default 模式，别用 delegation 模式**（delegation 会让审查回到 agent 自己的上下文里，独立性当场丧失）；低 recall 决定了它不能独自当关；severity → verdict 的阈值和打回目标要显式定义并进 trace。

### prompt 分层与预算

`AGENT_PREFIX_TIERS` 是有序列表，最终 prompt = `_prefix.core.md` + `_prefix.worker.md` + `_prefix.dev.md`（按声明）+ `instructions.md`。

G21 管预算：`_prefix.*` ≤ 5120B、`instructions.md` ≤ 4096B、拼接 ≤ 10240B。**prompt 是 cache prefix，每个 agent 每次请求都在付这笔钱，它是复利的。** 超了就剪散文，不抬预算——门禁索引和封闭枚举是承重的，围着它们的叙述不是。

### 验证

`scripts/verify.sh` 是 CI 强制的契约，**不需要 multica 登录就能跑**：契约路径、可执行位、shell 语法 + shellcheck、JSON、`_COMPONENTS` 行、无密钥、装配冒烟、幂等、工具契约、mention 门真 payload、ctx 并发行为与三层封顶、派单扇出 / `/note` / hook 痕迹、prompt 分层、trace_writer 四性质、门禁套件（28 个自检 + id 连续性 + G11/G12/G21/G22 真树）、bounce 路由契约、人工逃生舱、高危生产审批、二审独立性与 severity 映射、orchestrator 对账纯函数夹具、路径解析。

**每个门都带夹具。** 夹具名写失效形状，不是写预期值——`orchestrator-skipped-plan` 必须 FAIL、`qu-18-changed-docs-and-shipped-nothing` 必须 FAIL。

---

## 设计取舍

几条当时有争议、现在有结论的：

| 议题 | 结论 | 理由 |
|---|---|---|
| 子 issue vs 单工单迭代 | **按层级分** | roadmap 层用真 `--parent`+`--stage`；issue 内层用 `mr_iteration`。混用会让 handoff 成本 ×N 且终态归属不清 |
| 二审要不要新 agent | **不要，ocr 当门** | 独立性要的是新上下文不是新座位；外层再套一层 LLM 是纯冗余 |
| 门用 gate 还是 hook | **gate 为主** | 质量控制要细粒度 + 可测 + 能指路；hook 只补「能不能溜」这一个缺口 |
| `backfill` 要不要专门角色 | **不设** | 真要防回刷出事，该加的是 G18 旁边的数据完整性门，不是「一个专门的人」。靠专家这种信任关系，正是本项目反对的 |
| helper 角色 | **不设** | 职责模糊的万能 agent 违反 one-task 原则，契约化编排最怕它 |
| 文档与 gate 打架 | **gate 是对的** | 散文没有后果 |

## 后续方向

- `gates/checklist.py`：从 trace 自动核验 checklist（G4 的完整形态）
- `harness_audit.py`：harness 自审与知识飞轮
- 数据完整性门：回刷前后行数 / checksum / 主键对不上就拒收（G18 的下半场）
- 研究 / 数据 / 运维 / 风控 squad
- 云端 Orbit Pod
