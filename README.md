# Quant Platform Harness

量化交易平台的多 agent 编排 harness。它回答一件事：**怎么让一队 agent 真的把活干对，而不是把活说圆。**

核心工程思想只有一句：**不信任 agent 的自我声明，用可执行的门禁把质量约束机械化。**
agent 说"测试通过"不算证据，`execution_trace.jsonl` 里那条 `test_run` 才算；agent 说自己 review 过了不算，两个独立来源的 `review_verdict` 才算；只有 `finalize` 有权写 `done`。

harness 分两侧：

| 侧 | 干什么 | 入口 |
| --- | --- | --- |
| **daemon 侧** | 把组件、配置、工具装进 workspaces 根 | `harness/setup.sh` → `harness/daemon/daemon-harness.sh` |
| **agent 侧** | agent 真正读的 prompt、用的工具、过的门 | `harness/{agents,prompts,bin,hooks,gate,tools,rules}` |

---

## 一、目录结构

```
harness/
├── setup.sh                      # daemon 按精确路径执行的入口
├── daemon/
│   ├── daemon-harness.sh         # 装配：clone、copy、物化配置
│   ├── _COMPONENTS(.example)     # name|repo|ref|plugin-subpath|build-cmd
│   ├── CLAUDE.md                 # 团队规则，拷进 claude-config/
│   ├── settings.json             # hook 接线；@HOOKS_DIR@ 装配时替换
│   └── env                       # wrapper 约定；拷成 harness-env.sh
├── agents/<name>/
│   ├── agent.yaml                # name、description、multica server_name/squad/role、
│   │                             #   AGENT_PREFIX_TIERS、skills
│   ├── instructions.md           # 该 agent 自己的 prompt（拼在 prefix 之后）
│   └── contract.yaml             # inputs_required / produces_required / hand_off_to
├── squads/
│   ├── dev-team.yaml             # leader + members + roles
│   └── dev-team.md               # 这个 squad 怎么分工
├── prompts/
│   ├── _prefix.core.md           # tier 1：证据纪律、三条工具硬规则、门禁索引
│   ├── _prefix.worker.md         # tier 2：一次一件、证据即命令、写自己的 ctx 段
│   └── _prefix.dev.md            # tier 3：写码角色、PR 生命周期、单测反作弊
├── bin/
│   ├── ctx  ->  ctx.py           # issue 上下文记忆（不调 multica）
│   ├── mention  ->  mention.py   # mention markdown + 裸 @ 门
│   ├── post-comment              # 唯一合法的评论路径
│   ├── orch-reconcile            # 无状态对账：扫-判-动（见 §十三）
│   ├── gate-bypass               # 人工逃生舱：override 一道门，记案 + 限期
│   ├── prod-approve              # 高危生产操作：grant / check 人工审批
│   ├── third-party-review        # 二审：跑 ocr，emit 独立 review_verdict
│   └── mc  ->  mc.py             # 封闭子命令的 multica 门面（v3 ⑩，未落地）
├── hooks/
│   ├── guard-mention.sh          # PreToolUse/Bash：拒裸 multica、拒裸 @Name
│   └── require-context.sh        # Stop：没留记录不许收工
├── schemas/
│   └── issue-context.schema.json # bin/ctx 强制的形状
├── tools/
│   └── trace_writer.py           # execution_trace.jsonl 的唯一写入口
├── gate/
│   ├── _lib.py                   # GateResult / Case / trace 读取 / CLI 契约
│   ├── g01_task_type.py … g26_delivery_shipped.py   # 26 个，G01..G26 连续
│   ├── verdict.py                # 从 trace 推导单轮 verdict
│   ├── finalize.py               # 整体验收：七道硬门 + AC 主判入口
│   ├── contract.py               # 开工前置 / 收尾契约校验
│   └── gNN …                     # 见上
└── rules/
    └── agent-quantities-principles.md   # G1–G26 规范，可执行优先

scripts/
├── sync-agents.py                # harness 模板 -> 线上 Multica 记录（只 update 不 create）
├── verify.sh                     # CI 强制的契约
└── claude-wrapper.sh             # 便携参考启动；不在 Multica 路径上
```

`harness/agents/` 与 `harness/squads/` 是**模板**。Multica 不读它们；`scripts/sync-agents.py` 把拼好的 prompt 推到线上记录。

---

## 二、装配契约（daemon 侧）

**装配只做磁盘装配，绝不创建 skill / agent / squad。** `daemon-harness.sh` 全文唯一的 `multica` 用法是 `command -v`（给 `quant-context.env` 写二进制路径）。`sync-agents.py` 只 update 已存在的记录，缺记录就 `SyncError("create it first")`——**这条是契约不是巧合**，`scripts/verify.sh` 静态 grep 兜底，改一行就红。

装配产物：

| 产物 | 消费方 |
| --- | --- |
| `<root>/plugins.conf` | Claude 启动的 `--plugin-dir`；路径穿过组件软链，SHA 切换不必重写 |
| `<root>/harness-components.json` | 每个组件的装配结果 |
| `<root>/claude-config/{CLAUDE.md,settings.json}` | `CLAUDE_CONFIG_DIR`（与 `~/.claude` 隔离） |
| `<root>/{bin,hooks,schemas,prompts,tools,gate,rules}` | **copy 不是 symlink**——harness 更新不能从在跑的 run 脚下抽地毯 |
| `<root>/quant-context.env` | `QUANT_{BIN,HOOKS,SCHEMA,TOOLS,GATE,PROMPTS,RULES}` 路径 |

组件按 resolved commit 浅 clone 到 `.versions/<name>/<sha>/`，活软链指过去，保留最近 3 个 + 活的那个。写入一律 `atomic_write`（`mktemp` + `rename`），整体**幂等**（重跑是 no-op）且**增量**（一个组件失败是警告不是致命）。`__pycache__` 装配时删掉，不随包分发。

---

## 三、Agent 侧：已实现能力

**1. Issue 上下文记忆（`bin/ctx`）** —— 每个 issue 一个 JSON，`issue-context/<key>.json`，按 `schemas/issue-context.schema.json` 校验。形状：`issue` 身份 + `shared`（goal/acceptance/constraints/decisions/artifacts）+ 每个 agent 一份私有 `agents.<name>` 段 + `log[]`。可追溯条目带 `comment` 指针，log 条目另带 `task_id`。写入走 `mktemp` + `os.replace` + `fcntl.flock`，并发写不撕文件。

**1b. 三层封顶** —— 读侧从"读全量 comment"降成读三块，写侧各管各的，体积恒定不随 issue 变老而膨胀：

| 层 | 谁写 | 怎么写 | 封顶 |
| --- | --- | --- | --- |
| `structured` | `ctx distill`（机械，零 LLM） | 从 trace + issue metadata 抽事实，原地覆盖 | 一键一值，无累积 |
| `summary` | agent | `ctx summary` 写判断；`--human-decision` 原文保留 | `global`≤100 / `per_agent`≤80 字符 |
| `recent_comments` | `ctx recent` | 滚动窗，人类行留更久 | ≤8 行、单条≤500 字符 |

`agents.<name>.notes` 同样滚动（每人 10 条、单条 400 字符）。任何截断真丢了内容就把 `summary.stale` 置 `true`，读方必须回退看原始 comment。`ctx brief` 是唤醒时的降本视图，替代读 comment history。

**2. Mention 门（`bin/mention` + `guard-mention.sh`）** —— 裸 `@Name` 会当纯文本发出去、谁也唤不醒；唯一有效形态是 `[@Name](mention://agent/<uuid>)`。PreToolUse 拒裸 `multica` 调用、拒裸 @Name，并重检 `post-comment` 的正文。stdin 读有界（`onFailure:"block"` 下挂住的 hook 会 deny 掉整个 session 的 Bash）；每个判决落 `.hook-trace.log`，能区分"放行"与"根本没跑"。

**3. 唯一评论路径（`bin/post-comment`）** —— 发之前拒：裸 mention；多于一个 agent/squad mention（Multica 的 pending-task dedup 是 thread 级的，一条评论两个 mention 就是两个并行 run）；`--delegate` 与正文不匹配；`--delegate` 打到 `in_progress` 的目标。`--note` 加 `/note` 前缀，Multica 视为 human-only。发之后写 `ctx log`（带新 comment id）+ 双写一条 `writeback` trace——**回写 issue 和留下证据是同一个动作**。

**4. Stop 门（`require-context.sh`）** —— Multica issue run 不留 `ctx log` 不许结束；`MAX_BLOCKS=5` 熔断，内部错误 fail-open。

**4b. 人工逃生舱（`bin/gate-bypass`）** —— 门误判时人可以 override，但必须记案：`--by` / `--reason` / `--evidence` / `--expires-at`（且必须是未来）缺一拒写。一条命令写两个载体：append-only trace（门读这个）+ issue metadata `gate_bypass`（人扫 issue 读这个）。**不改写门的判定**——`passed: false` 与 `effective: pass` 并排，审计读前者、runner 读后者。`gate/finalize.py` 把生效中的 override 连人带理由打在报告上。

**5. Prompt 分层** —— `AGENT_PREFIX_TIERS` 是有序列表，最终 prompt = `_prefix.core.md` + `_prefix.worker.md` + `_prefix.dev.md`（按声明）+ `instructions.md`。今天：orchestrator `[core]`；test / review `[core, worker]`；dev / dev-debug `[core, worker, dev]`。

**6. 执行 trace（`tools/trace_writer.py`）** —— `task/execution_trace.jsonl` 的唯一写入口。append-only（`O_APPEND`，无 update 路径）；action 闭合枚举，每个 action 在 `ACTION_SCHEMA` 里声明必填字段（缺字段 `exit 2`）；`seq` 由 writer 分配、`--seq` 收到即忽略，agent 无法伪造时序；路径钉死在 `<workspace>/task/`。actor 闭集含 `orchestrator` / `plan` / `dev` / `dev-debug` / `test` / `review` / `finalize` / `second-review` / `human`。

**7. 可执行硬门（`gate/gNN_*.py`）** —— 26 个门，`G01..G26` 连续无空洞。每个门一个独立 Python 文件，`GATE_ID` / `GATE_NAME` / `GATE_OWNERS` / `GATE_STOPS` / `check(events, workspace)` / `self_test()`。CLI 契约：`exit 0` 过、`1` 挂、`2` 拒。G11 拦"定义了没人调的门"，G12 拦"散文里提了没真跑的门"——这两道是 PAS-848/850 的直接产物。

**8. verdict 与 finalize** —— `gate/verdict.py` 从 trace **反推** task_type（不读 agent 声明的字段），查该类型的 `must_have_actions`，缺一条即否决。`gate/finalize.py` 做整体验收，机械、不问 LLM。

**9. 规范（`rules/agent-quantities-principles.md`）** —— 每道门拦什么、怎么实现、对应哪个文件。**文档与 gate 打架时，gate 是对的。**

**10. 验证（`scripts/verify.sh`）** —— 契约路径、可执行位、shell 语法 + shellcheck、JSON、`_COMPONENTS` 行、无密钥、装配冒烟、幂等、工具契约、mention 门真 payload、ctx 并发行为与三层封顶（`distill`/`summary`/`recent`/`brief`/notes 滚动）、派单扇出 / `/note` / hook 痕迹、prompt 分层、trace_writer 四性质、门禁套件（26 个自检 + id 连续性 + G11/G12/G21/G22 真树）、bounce 路由契约、人工逃生舱、高危生产审批、二审独立性与 severity 映射、orchestrator 对账纯函数夹具。每个门都带夹具，套件不需要 multica 登录就能跑。

**11. 线上队伍** —— Multica 服务端 squad `dev-team`：`orchestrator`（leader）→ `dev` → `test` → `review`，失败进 `dev-debug`。

---

## 四、信息载体：四类记录，各管一件事

同一次执行产生的信息，按「谁要看、看多细」分流到四个载体。**它们互不替代。**

| 载体 | 记什么 | 性质 | 谁消费 |
| --- | --- | --- | --- |
| `execution_trace.jsonl` | agent 做过的事实事件流 | append-only、不可改 | gate（机器读） |
| `issue metadata`（Multica） | 关键结论的静态快照 | 可覆盖的 key-value | orchestrator / gate / 下游 agent |
| `issue comment` | 给人/下游看的结论摘要 | TL;DR 结构化 | human + 下游 agent |
| `workspace task/` 产物 | 原始证据/日志 | 文件 | gate 取证、human 排查 |

**关键区分**：trace 是"过程事实"，metadata 是"结论快照"，comment 是"人读摘要"，`task/` 文件是"原始证据"。

**trace 写入侧四道强制校验**：action 不在枚举 → `exit 2`；data 缺该 action 必填字段 → `exit 2`；写入路径不在 `{workspace}/task/` → `exit 2`；`seq` 内部分配 / `ts` 自动填，agent 不能自选。append-only 意味着错了不能删，只能让 gate 看到 `retry_attempt` 后紧跟一条成功事件——**不可篡改 + 可回放**。

**metadata 记什么**：`task_type`、`mr_url`、`merge_commit_sha`、`bug_blocking`、`bug_root`、`root_cause`、`fix_solution`、`test_plan`、`mr_iteration_plan`、`mr_entries`、逃生舱标记（`test_bypass` / `reconcile_skip` / `archery_approvals`）。

**数据流闭环**：

```
agent 执行
  ├─ 原始输出      ──→  task/*.log, result.json     （证据层）
  ├─ trace_writer  ──→  execution_trace.jsonl       （事实层，受校验/append-only）
  ├─ writeback     ──→  issue metadata              （结论快照）
  └─ TL;DR comment ──→  issue comment (+@mention)   （人读摘要/唤醒）
         ↓                    ↓                          ↓
   gates/*.py 读 trace    orchestrator reconcile     human/下游 agent
   推导 verdict/checklist  读 metadata 幂等派单        读 TL;DR / 按指针取证
   （机器，不信自评）      （compute_next_iteration）   （--compact）
```

---

## 五、内存与成本：trace / ctx / comment 的体积治理

三者面临的不是同一种"内存问题"，要分开治。

| | trace | ctx | comment |
| --- | --- | --- | --- |
| 增长 | append-only，随 phase 线性 | 固定三层，原地覆盖/滚动，体积恒定 | **无界累积（真正的炸弹）** |
| 存哪 | `{workspace}/task/*.jsonl` | `issue-context/<key>.json` | Multica 平台 |
| 生命 | 随 workspace（单任务/单 worktree） | 随 issue（跨多次唤醒） | 随 issue |
| 治法 | **生命周期隔离**（不轮转） | **三层结构性封顶** | 用 ctx 蒸馏替代全量回放 |

**trace 不设轮转，是因为它压根活不到需要轮转**：作用域被 workspace 框死，任务结束 workspace 回收，trace 随之消失。读取侧全量 load 是安全的——单文件几百条 JSON 行，gate 是短命进程。

**comment 才是内存炸弹**：实测一个 issue 192 条 comment，每次唤醒重读 ~10M tokens，166 次唤醒烧 1.65B tokens 全花在反复读几乎相同的内容上。`cache_read` 占总费用 40–50%。

**ctx 的三层结构性封顶**（这是成本的真正杠杆）：

| 层 | 内容 | 更新方式 | LLM 开销 |
| --- | --- | --- | --- |
| `structured` | phase / verdict_history / mr_url / iteration_count | **从 metadata + trace 机械提取** | 零 |
| `summary` | global 概况 + per_agent 分角色记忆 + human_decisions | 廉价模型增量摘要，定长 | ~$0.003/次 |
| `recent_comments` | 最近 N 条原文，按 agent 分组 | 滚动淘汰 + 单条截断 | 零 |

体积硬天花板 = structured 定长 + summary(agent 数 × 80 字) + recent(8 × 500 字) ≈ 恒定几 KB，与 issue 存活时长、comment 总数**完全解耦**。健壮性设计：human comment 全文永远保留在 recent；`human_decisions` 专门抽取人工决策/约束全量保留；summary prompt 死命令"只从 input 提取、不推测不补充"；更新失败 fallback 到 structured + recent 并标 `stale:true`，agent 看到就自动补读最近 10 条原文。**issue_context 是 SSOT**——session resume 了也以它为准。

> **注**：`g17`（prompt 字节预算）的价值是**可维护性/可读性**，不是成本杠杆。实测 prompt 体积对费用几乎没影响（Anthropic cache 已高效去重），真正的大头是重读累积 comment。别把 g17 当省钱手段。

---

## 六、Hook 与 Gate 的分工

| 维度 | Hook | Gate |
| --- | --- | --- |
| 触发 | 被动——runtime 生命周期事件自动触发 | 主动——被 prompt/checklist/skill 显式调用 |
| 表达力 | 二选一：放行/阻断 | 丰富：`code` + `repair_hint` + suggestions |
| 粒度 | 粗（整个 session 停止这一刻） | 细（某个 phase、某个字段、某条依赖） |
| 可测性 | 差——只能端到端模拟 | 好——纯函数 + CLI 入口，可单测 |
| 可发现性 | 低——藏在 settings.json | 高——静态扫描孤儿 gate（G11） |
| 判定内容 | 只能判"有没有" | 能判"对不对" |

**一句话：Gate 管"你交的对不对"（细、能测、能指路，但你要主动调）；Hook 管"你到底交没交、能不能溜"（粗、不能指路，但你躲不掉）。** 互补不是竞争。

**为什么 gate 为主、hook 为辅**：质量控制需要细粒度 + 自愈信息 + 可测 + 可路由，全是 gate 的强项、hook 的短板 → G1–G26 全是 gate。但 gate 有个结构性软肋：它是主动门，防不住"agent 根本不调用它就跑路"。这个唯一的缺口，正是 hook 的唯一长处（强制触发）能补的 → 用一个 Stop hook 守住"没产出就不许退出"的最后一道闸。

hook 只配一份逻辑、三份配置（plugin / 本地 settings / codex runtime），保证 agent 在哪个 runtime 被拉起都挂着同一道守卫。

**容易误认成 hook 的东西**：`tools/*_hooks.py` 是 orchestrator 唤醒时跑的预处理脚本（普通 Python CLI，不是事件钩子）；webhook 是平台集成；`.git/hooks/` 是 git 原生；`gate/*.py` 是主动调用的门。

---

## 七、Issue 创建规范

### 7.1 入口与三类来源

统一走 `multica issue create`。legacy 的 `./passn` / pnf CLI、GitLab issue 控制面已归档，**不许恢复**。

| 来源 | 路径 |
| --- | --- |
| 人工 | 直接 `multica issue create` |
| 告警自动 | `scripts/nebula_alert_intake.py` 从 Nebula 拉告警建单 |
| Autopilot 定时 | `multica autopilot create --mode create_issue` + cron |

### 7.2 Title 前缀决定后续行为（不只是美观）

| 前缀 | 来源 | 关键约束 |
| --- | --- | --- |
| `[Alert][<market>] <task> <content>` | alert intake | **不再创建子 issue**，直接处理 + done |
| `[Autopilot]` / `[autopilot] … {{date}}` | autopilot 模板 | **才允许创建子 issue，最多 2 层** |

这个区分是 PAS-37→40→42 三层嵌套事故固化出来的。

### 7.3 Scoped Label 体系（闭合词表，不许手搓）

全部 `scope::value` 形式：

```
status::    todo | doing | review | done | cancelled
priority::  p0 | p1 | p2 | p3
cluster::   BM | PL | SM | GX | TEST
source::    human | agent | alert | patrol | e2e | test
domain::    stock | bond | futures | nav | dqc | interest_fee
agent::     orchestrator | dev | dev-debug | test | review | finalize
```

**红线**：不许创建旧形式 label、不许手搓字符串过滤。

### 7.4 Metadata 扩展字段

走 `multica issue metadata set`（非 label）。关键是 **`task_type`，它直接决定 issue 的合法终态**（这正是 G1 硬门的输入）：

| task_type | 含义 | 终态 |
| --- | --- | --- |
| `analysis` | 排查/审查，无代码交付 | → `cancelled` |
| `development` | 有代码交付，必须有 MR | → `done` |
| `operation` | 运维操作（回刷/测试），无代码 | → `cancelled` |

其他字段：`bug_blocking` / `bug_root` / `mr_url` / `merge_commit_sha` / `impl_plan` / `root_cause` / `test_plan`（评分证据源）。

### 7.5 Description 内容质量

- 要做什么 —— 明确交付项（不是口号）
- 怎么做 —— 具体步骤/公式/数据源（不是"参考 XXX"）
- 怎么验 —— 可量化标准
- 长度 > 50 字才算"有内容"，纯链接不算
- 外链必须内联关键结论；链接不可达 = 视为未填
- KB-first 场景：不用业务口语（"返息"要写成 IndCode + 触发条件）、公式参数全写清（T 怎么取、计息基数、天数基数 360/365/252、节假日 fallback）

### 7.6 建单红线

**#17（最重要）：agent 建 issue 不能带 `--assignee`** —— agent 的 task-scoped token 没有 assign 权限，会报 permission denied。

```
multica issue create --title "..."        # ① 先建，不带 assignee
multica issue assign <id> --to <name>     # ② 再单独 assign
```

人工建单可以直接 `--assignee`；**agent 自己建单给别人派活必须分两步**。

其他：建子 issue 前先 `multica issue children <parent>` 查重，重复项改 `cancelled`；分配前 `multica agent list` 确认目标 `status=available`。

---

## 八、编排：派单、依赖调度与 reconcile

### 8.1 心智模型

父 issue 是链路总指挥台，sub-issue 是派给单个 agent 的一次具体工作。**所有派单动作走 `bin/mc`，不让 agent 手写 multica 命令。**

**铁律：父 issue 的 assignee 必须恒为 orchestrator。** 因为 stage barrier 唤醒的是父 assignee——停在 dev/test 身上，barrier 触发时会唤醒错人，链路死锁或做错事。orchestrator 每次醒来第一件事（环境自愈之后）校验并修正。唯一临时例外：派 plan 时可临时改，完成后必须交还。

### 8.2 什么时候拆（机械判定，不拍脑袋）

用 `capability-matrix.yaml` 的分流阈值。满足任一即必须先派 plan：

1. `target_indcodes > 3`
2. `job_scripts > 1`（多 Job）
3. `submodules_impacted` 非空
4. `markets > 2`
5. `clusters > 1`

全不满足 → 直派 dev（小任务不走 plan，避免官僚开销）。

命中阈值时 **`delivery_mode` 由 plan agent 算，orchestrator 只能消费，不许自行决定**：

| delivery_mode | 处理 |
| --- | --- |
| `complete_single_turn` | 单 turn 可行 → 直派 dev，1 个 issue 搞定 |
| `split_by_project` / `split_by_ac` / `split_by_layer` | 读 plan 的 `child_issue_specs` / `mr_iteration_plan`，按依赖拓扑展开 |

决策树：`complete_single_turn` 可行则推荐（最省 handoff）→ 有 submodule 依赖推荐 `split_by_project` → 否则 `split_by_ac`；`split_by_layer` 是下策（层间 handoff 太频繁）。90 分钟是 `single_turn` 硬预算，**plan 判定阈值和 gate 校验阈值必须一致**，否则 plan 自认为过了但 gate 拦下。

### 8.3 架构演进：多子 issue → 单工单迭代

**别被过时文档误导。** 两套模型在代码库里并存：

| | 旧模型（多子 issue） | 新模型（单工单迭代） |
| --- | --- | --- |
| 拆分单位 | `child_issue`（真 `--parent`） | `mr_iteration`（同一 issue 内多轮 MR） |
| 依赖表达 | 子 issue 间 `depends_on` | 迭代间 `depends_on_mr` |
| 推进屏障 | Multica 原生 stage barrier | orchestrator 的 `compute_next_iteration` |
| 现状 | 文档还留着 | **已废弃（`child_issue_count=0`）** |

退化成单工单的权衡：handoff 成本（旧模型每个子 issue 都要跨 barrier + 重新 assign，×N）、终态归属清晰度（G1 的落地需求——终态只有一个 issue、只有 finalize 能写 done）、防无限嵌套（PAS-37→40→42）。**代价**：原来平台白送的 barrier 要自己实现，于是需要那么多"拒绝静默失败"的防御性代码。

### 8.4 依赖调度：`compute_next_iteration`

reconciler 不是独立 daemon，是 orchestrator 每次 wake 必跑的预处理，核心是纯函数：

```python
def compute_next_iteration(iter_plan, mr_entries):
    approved = {"APPROVED", "APPROVED_WITH_CAVEATS", "APPROVED_WITH_HUMAN_QUESTIONS"}
    done_iters = {
        e["iteration"] for e in mr_entries
        if e.get("iteration") is not None
        and e.get("review_verdict") in approved   # 条件α：review 过了
        and e.get("merge_commit_sha")             # 条件β：真的 merge 了
    }
    pending = [p for p in iter_plan if p.get("iteration") not in done_iters]
    if not pending:
        return None                       # 全 done → 没有下一个
    for p in pending:
        dep = p.get("depends_on_mr")
        if dep is None or dep in done_iters:   # 无依赖 或 依赖已 done
            return p                    # ← 就是"唤起"的那一个
    return None                         # 有 pending 但依赖没满足 → 静默等
```

三个要点：
- **"done" 是双事实不是自评** —— `review_verdict ∈ APPROVED*` **且** `merge_commit_sha` 非空。"合并了没"从客观字段推出来。
- **调度是最小可派项，不是全量** —— 算不出就静默返回 `None`。reconciler 不是主动轮询，是每次被唤醒时被动算一次。
- **submodule_pin 注入** —— 依赖的上游 MR 还没合入时，取上游分支 HEAD sha 注入派单 comment，让 dev 能 pin 住未合并的上游编译（并行加速通道）。

三条 reconcile 轨道：`reconcile-mr-merged`（把已 merged 的 `merge_commit_sha` 回写进 `mr_entries`，给 done_iters 喂事实）→ `maybe-dispatch-next-dev` → `maybe-dispatch-finalize`。闭环：MR merge（外部事实）→ 回写 sha → done_iters 更新 → 发现下游依赖满足 → 派 dev → 全齐 → 派 finalize。

### 8.5 `reconcile-mr-merged` 的幂等与限流

设计目标：在"MR 已 merge"外部事实和"派 finalize"之间，做一个**幂等、限流、绝不静默失败**的桥。它自己不写 done，只负责"把事实摆上桌 + 把 finalize 叫来"。

**三层幂等闩**：

| 闩 | 作用 |
| --- | --- |
| α | 只有 `merge_commit_sha` 为空的 issue 才进候选集——第一步回写后，下轮直接不进循环 |
| β | 比较 `finalize_dispatch_sha` 与当前 sha。**用 sha 而非布尔**，能识别"合了又改又合"的新 merge |
| γ | 只在 `dispatch-agent` 返回 rc=0 才落 `finalize_dispatch_sha`。**派失败不落幕，下次重试；成功才锁死** |

**限流**：每轮最多派 N 个 finalize（默认 5），剩下的顺延到下次唤醒。**顺延必须留 comment——宁可留痕也不静默。**

**四处拒绝静默失败**：

| 场景 | 处理 |
| --- | --- |
| issue list 查询 rc≠0 | 区分"查询失败"vs"查到 0 条"，前者报错，不当"没候选"（B3 事故就是在这里静默 return 0） |
| PR 说 merged 但取不到 `merge_commit_sha` | 不跳过：写 `reconcile_errors.log` + 留 comment |
| 派 finalize 失败 | 累加 `finalize_dispatch_attempts` + 留 comment |
| attempts ≥ 3 | stale-scan 扫出并发汇总告警人工 |

**结构性修复**：派 finalize 前除回写 flat `merge_commit_sha`，还要 upsert 进 `mr_entries` 数组——**喂事实时就喂成 finalize 爱吃的结构**，而不是让 finalize 去兼容两种格式。

### 8.6 派单三段式

**派前（三道必做检查）**：
1. runtime online check —— 目标 agent 的 runtime offline 就不派，写 `blocked_reason=target_runtime_offline` 并 escalate（否则派单永远 queued）
2. pre-flight —— `python3 gate/contract.py --phase pre --agent <target>` 校验 required 字段，不齐不派
3. plan 消费 —— 命中分流阈值的任务必须先 plan

**派中（long-form mention 是唯一触发器）**：派单 comment 首行必须带长格式 mention `[@name](mention://agent/<uuid>) <一句话动作>`。**没有 long-form mention，daemon 就不 wake**——哪怕 assignee 已指对、status 已改成 todo 也没用。短格式 `@name` 不触发，status flip 不能替代。**UUID 必须来自 squad roster**，不是 agent list 名字匹配（LCL-62、PAS-1289 两个真实事故）。建单时 pin `squad_id` metadata + 全部 agent uuid，**含 orchestrator 自己**。

**派后（wake verify 必做）**：读 comment add 返回体的 `trigger_outcomes`——空数组/缺 target = mention 没生效要补 poke；`{target_id, status:"queued"}` = wake 成功。

### 8.7 handoff 与异常熔断

**handoff**：agent 做完不是回 orchestrator 再派下一个，而是用语义动作直接交接——`bin/mc handoff --issue-id <id> --next-agent <agent> --summary "…"`，自动做 assign + 带 mention 的 comment + emit `handoff_enqueued` trace 事件。summary 是一行结构化：`<verdict>: <结论> | mr=<url> | indcodes=<list> | deployment=<name>`。

**异常熔断**：
- **迭代熔断** —— 派 dev 时若同一 `mr_entry` 已迭代 ≥3 轮，直接 `exit 2` 返回 `dev_iteration_exhausted`。**不许换 uuid / 改 summary 重派绕过**，必须走 `escalate_human`（缩范围重派 / 拆子 issue / 换 agent）。
- **不许内联豁免 plan 硬约束** —— 收到 test 报 `dynamic_verification_forced_downgrade`，不能用一句 dispatch comment 说"用 py_compile 替代"糊弄过去。唯一合法路径是走 `plan_amendment_request` metadata 交回 plan agent 重新审批；amendment 循环 >2 轮 → `escalate_human`。
- **终态收尾** —— 所有 iteration 全 merged 后派 `finalize` 跑硬门 + AC 主判。**只有 finalize 有权写 `status=done`。**

---

## 九、收口：finalize 七硬门 + AC 主判

`verdict.py` 判**单轮派单**（消费 trace 事件），`finalize.py` 判**整体验收**（消费 `mr_entries` + comment + description）。单轮 vs 整体的上下层关系。

分两层，顺序严格：**Layer 1 硬门**（纯机械）任一 FAIL → 直接 reject，**不问 LLM**（省 token + 避免 LLM 在客观事实上翻车）；全 PASS 才轮到 **Layer 2 AC 主判**（LLM 按 rubric 逐条判）。

### 9.1 七道硬门

| 门 | 核什么 | FAIL 条件 |
| --- | --- | --- |
| H1 `mr_status` | 每个 `mr_entry` 的 MR 合法且已合入 | url 不匹配 / `merge_commit_sha` 为空 |
| H2 `review_verdict` | 每个 entry 的 `review_verdict ∈ APPROVED*` | 出现显式负面 verdict |
| H3 `metadata_complete` | 按 `task_type` 查必填字段 | development 缺 `task_type`/`mr_url`/`impl_plan` 任一 |
| H4 `no_open_blocked` | 每 entry 最新阶段 verdict 非 fail/blocked | dev/test/review 任一 verdict 不在 OK 集 |
| H5 `loop_iteration` | `dev_iteration_count ≤ 3` | 超过 3 轮（呼应 G5 熔断） |
| H6 `kb_writeback_complete` | KB 回写待办已完成 | pre_dev/parallel 项的 `actual_path` 未填 |
| H7 `terminal_intent_consistency` | **反洗单** | 声称"无代码交付"却已有已合入 MR |

关键设计点：
- **H1 是唯一硬事实，绝不放宽** —— 无论什么模式，有没有真 merge 零妥协。
- **H2 的核心：缺证据 ≠ 反证据** —— `review_verdict is None`（从未走过 review，人工直接 merge）可接受；但显式负面 verdict 在任何模式下都 FAIL。放行的标 `relaxed=True` + `verification_level=merge_only`，留审计痕。
- **`task_type` 决定跳过哪些门** —— analysis/operation 在 H1/H2/H4 直接 skipped（它们本来就没 MR），只有 development 全门严格。
- **H7 堵最后一个绕过口** —— 防"有代码合入却假装无代码交付"从 `contract_terminal_intent=cancelled` 通道溜走、完全跳过 review 和 AC 主判。打回 orchestrator 而非 dev（这是"走错通道"的编排问题）。
- **短路机制**：跑完所有门才汇总（不是遇 FAIL 即停），但只报 `first_fail`——一次把所有硬门结果算出来留档，对外只用第一个 fail 决定打回路径。

### 9.2 诚实机制：模式 + 证据强度

finalize 不仅判过/不过，还**如实声明这次验收有多硬**：

| 模式 | 判据 |
| --- | --- |
| `strict` | 有非空 `iteration_plan`（走过 plan） |
| `legacy_reconcile` | 无 `iteration_plan`（直派单形态） |

| 证据强度 | 判据 |
| --- | --- |
| `full` | review APPROVED + test pass（strict 恒为 full） |
| `merge_only` | MR 确已合入，但无 review verdict |
| `description_only` | 连 `ac_checklist` 都没有 |

**放宽不能藏起来——声明成模式 + 把 `verification_level` 写进输出，才能让"这次验收有多硬"可审计。伪填 `full` 等于销毁审计线索。**

### 9.3 AC 主判（Layer 2）

对 `ac_checklist` 每条输出：

```
ac_id: <id>
verdict: pass | reject | unclear
reason: <一句话>
evidence_ref: <指向 mr_entries[i] / metadata field / comment id>
```

三档准则：
- **pass** —— 三条全满足：对应 iteration 的 verifier verdict=pass；`mr_entry` 有具体 evidence；`contract_dev_ac_satisfaction[i].satisfied_after_merge=true`
- **reject** —— 任一命中：阶段 verdict=fail / `satisfied_after_merge=false` / review 列了相关 `must_fix` 未处理 / 有 comment 写"本 AC 未验证"
- **unclear** —— 证据不足判任一侧

**最关键的一条：`unclear = reject`。** 打回补证据，不放行不确定项。宁可错杀打回，不可放过存疑——finalize 是写 done 前的最后一道闸。

**legacy 模式下不许空转**：`ac_checklist` 为空时不能因为"没 AC 可判"就轻松放行。须从 description + comments 自行推导可核查项，`evidence_ref` 必须指向真实 comment id 或 `mr_entry`，**禁止写"见上文"**。实在推不出 → 走 `description_only`，仍可 pass，但 report 第一句必须声明"没有 AC 清单、放宽了哪些门、用了什么替代证据"。

### 9.4 打回路由（`HARD_GATE_TO_BOUNCE`）

**这张表是 `gate/finalize.py` 里 `HARD_GATE_TO_BOUNCE` 的渲染，不是它的来源。** 数据在那里，改这里不会改行为。

| 门 FAIL | reject_reason | bounce_to | 为什么 |
| --- | --- | --- | --- |
| `mr_status` | `mr_not_merged` | orchestrator | MR 没合入是编排层的事 |
| `review_verdict` | `review_not_approved` | review | 回去重审 |
| `metadata_complete` | `metadata_missing` | dev | dev 补字段 |
| `no_open_blocked` | `mr_violation` | dev | dev 修 |
| `loop_iteration` | `loop_exhausted` | orchestrator | 熔断，编排层决策 |
| `kb_writeback_complete` | `kb_writeback_missing` | dev | 该写的知识没写回去，是写的人的事 |
| `terminal_intent_consistency` | `other` | orchestrator | 走错通道是编排问题（H7，反洗单） |

AC 主判的 reject 按 AC 类别映射（数据覆盖→test / 代码合规→review / 拆分不清→plan / 代码 bug→dev），LLM 可 override 但必须在 report 里写 override reason。

---

## 十、二审：ocr 确定性门（不是 agent）

**结论：就"独立性"这个理由而言，不需要新 agent。**

ocr 本身就是一个独立上下文的进程——它读 git diff、起自己的 sub-agent、isolated context，天然看不到 dev 的对话也看不到一审查的推理。**独立性要的是"新上下文"，不是"新座位"。** PAS-848 的教训（能看见自己先前推理的 reviewer 不会推翻自己）对 ocr 不成立：它的判断来源是 diff，不是任何 agent 的回放推理。

**但要分清：ocr 覆盖的是"缺陷"，不是"验收"。**

| 第二道审要做的事 | ocr | 说明 |
| --- | --- | --- |
| **缺陷审**：这段 diff 代码对不对/安不安全/有没有 bug | ✅ 强项 | 高 precision、行级定位、独立上下文 |
| **验收审**：有没有满足 AC、一审查 findings 改了没、approve 还是打回 | ✗ 做不了 | 不知道 AC、不读 findings、不做编排决策；**故意低 recall**，天生不是"覆盖度"的判官 |

低 recall 是 deliberate trade-off：ocr 会漏报是为了少误报。所以"功能做漏了 / 漏做了 AC 某一条"这类问题，ocr 结构上就不负责抓。

**推荐架构：ocr 当确定性门，不当 agent。**

```
Review(agent, verdict #1) → ocr-gate(verdict #2) + AC-gate → finalize H2 吃两个 verdict
```

1. **独立缺陷审 = 一个确定性步骤（gate/wrapper）跑 ocr**，不是 agent：
   ```
   ocr review --from <base> --to <pr-branch> --format json --output result.json
     → 解析 findings，按 severity 阈值映射成 verdict
     → emit 第二个 review_verdict trace 事件（来源独立）
     → 有高严重 finding → 打回 dev，否则放行 finalize
   ```
   没有外层 LLM。让一个 LLM agent 去调一个本身就是 agent 的工具是两层 LLM，外层只是转发就是纯冗余。
2. **验收审（AC 覆盖）保留为 gate**，不是 agent。
3. **一审查 verdict #1** = 现有 `review` agent（判 AC + 缺陷，带 issue 上下文）；**verdict #2** = ocr 门。finalize H2 要求两个 `review_verdict` 都 approved——两个来源天然独立，PAS-848 不复发。

**三个 ocr 专属的坑**：
1. **一定用 default 模式，别用 delegation 模式**。delegation 模式是"宿主 agent 用自己的 LLM 跑审查"，会让审查回到 agent 自己的上下文里，独立性当场丧失。
2. **低 recall 决定了 ocr 不能独自当关**，必须配 AC 覆盖门兜底。
3. **severity → verdict 的阈值和打回目标要显式定义**，并进 trace 留痕。

**什么时候才值得建新 agent**：只有一种——想要一个自然语言的"整体验收官"（读 `{diff + AC + 一审查 findings}`，在隔离上下文里推理"整体满足需求意图了吗"），且希望它占一个独立编排座位。即便如此，ctx 只给 `{diff, AC, 一审查 findings}`，绝不给 `agents.dev.*` 和 dev 的 trace。对大多数场景这层可折进 finalize——它本来就有 issue 上下文、是 merge 垄断者、有 bounce 路由。

---

## 十一、comment 治理：读者决定语言和形状

不靠一句"请简洁点"，而是**先分读者**。只有两种 comment，它们不可互换：

| | **中间评论**（agent→agent） | **终局评论**（agent→human） |
|---|---|---|
| 读者 | 下一个 agent | 要做决定的人 |
| 语言 | 英文 | **中文** |
| `## TL;DR` | **禁止** | **必填** |
| 内容 | 谁 / 什么 / 结论，一两行 | 人要做的那个决定 |
| 触发 | 默认 | `--terminal`；`blocked`/`escalated` 隐含 |

**实测病因**（QUANT-13/14/17）：派单 4309B 复述整个 issue、test 判定 9517B、**每条**评论都带 `## TL;DR`、给人工验收的结论是英文。根因是三条：

1. 派单装的是**任务说明书**——说明书本来就在 issue description 和 plan 的 metadata 里
2. 上一版规则"超 400B 必须以 `## TL;DR` 开头"让 TL;DR 长到了每条上
3. 语言门只认 `blocked|escalated`，`completed`（人工验收）没被覆盖

### 11.1 两种形状

**中间评论**——给下一个 agent：

```
[@Test](mention://agent/…) — verify PR #14 against the DoD rows.
```

一两行。不复述 issue、不贴日志、不加 `## TL;DR`。

**终局评论**——给做决定的人：

```markdown
## TL;DR
待人工验收：S3-T3 已完成，PR #14 → develop，DoD 六项全绿。

## 要你决定的
接受并合并，或指出哪一项不接受。

## 关键证据
| 项 | 结果 |
|---|---|
| 回归 | 44 passed |
| 复权对拍 | 1e-6 内 |
| ruff | 458 = 基线 |
```

第一行必须是 verdict，冒号后一句话，`TL;DR` 不超过 100 字。

### 11.2 机制叠加

| 机制 | 做什么 |
|---|---|
| **读者分流** | terminal 必中文 / 中间必不含中文；terminal 必 `## TL;DR` / 中间必无。双向都拦 |
| **长度按角色** | `test` 600 / `review` 2000 / `orchestrator` 800 / 其余 1200 B；`--delegate` **400B 且禁代码块** |
| **role 从 agent 推导** | 不再是可选 flag——`CLAUDE.md` 的示例以前把它省了，导致所有人都落到默认 cap |
| **过程分流到 trace** | verdict 由 `gate/verdict.py` 从 trace 推导，comment 不承担举证职责 |
| **compact 扫描倒逼** | 下游用 `--roots-only --summary --compact` 只扫首段；结论埋在第三段等于没写 |

### 11.3 载体分流总表

| 信息类型 | 载体 | 为什么 |
| --- | --- | --- |
| 结论 / verdict | comment 的 TL;DR（≤100 字） | 人和 orchestrator 判定用 |
| 关键证据 | comment 表格（≤5 行，禁 raw） | 支撑结论，但限量 |
| 中间过程 / 事实 | `execution_trace.jsonl` | 机器判 verdict 用 |
| 阶段产出 | `issue metadata`（`contract_*`） | 契约门校验 + 下游消费 |
| agent 间交接 | handoff summary 一行 | 下游起手用 |
| 运维事件 | 本地 log 文件 | 排障用，不骚扰人 |

> **长度门已落地（按角色分档 + 结构必填）**：`test` 600 B / `review` 2000 B / `orchestrator` 800 B / `plan`·`dev`·`dev-debug` 1200 B。review 列 8 条 findings 是合法长结论，不会被砍；test 全绿就一句话，不会被放长。**超过 400 B 必须以结论开头**（`## TL;DR` 或 verdict 首词）——`--roots-only --summary --compact` 只扫首段，结论埋在第三段等于没写。`--note` 两条都免（记录不是给人读的）；`--force` 可覆盖但会写 `comment_gate_override` 留痕。

### 11.4 语言：按读者分，不是按位置分

语言由**读者**决定，不是偏好，也不是每个 agent 自己的选择。**两条规则，互不重叠：**

1. **给做决定的人看的，用中文。** 终局评论（`--terminal`）、`blocked`、`escalated`，以及任何停下来问方向、权限、外部影响、钱的消息。读它的人要作判断，他的推理在中文里更快。
2. **给下一个 agent 看的，用英文。** 中间评论、prompt、源码注释、commit message、trace 事件、metadata key、`contract.yaml` 字段、错误串。

**上一版按 `--action` 分（只认 `blocked|escalated`），实测漏了**：`Awaiting human acceptance`、`Merged. Issue set to done` 这类给人工验收/收口的结论走 `completed`，没被覆盖，于是全英文。现在按**读者**判，`--terminal` 显式标记，`blocked`/`escalated` 隐含。

**为什么其余用英文不是风格选择**（同一语义实测）：

| 维度 | 中文 vs 英文 |
|---|---|
| 成本 | 中文**更贵**：o200k +5~12%、cl100k +13~46%。中文字符只有英文 36% 但 token 占 94%——BPE 对 CJK 压缩更差，**省字符不省钱** |
| 速度 | 输出 token 是延迟主项，中文同一答案输出更多 → 解码更慢 |
| 推理 | 输入变长让同一任务准确率 0.92→0.68 |
| 工具调用 | 非英语提示下 argument-language mismatch、structured-output 紊乱是实测风险 |
| cache | prompt 是 cache 前缀，中文 `CLAUDE.md` 让 cache write **和** read 一起变贵 |

**为什么那一窄条仍然用中文**：这类 comment 少见、被 TL;DR 规则压得很短、而且是写给一个推理在中文里更快的人。成本恰好落在能买到东西的地方。

**强制方式**：`bin/post-comment` 按 `--action` 判——语言由**这条 comment 是什么**决定，不由 agent 的"用意"决定，也不跟 issue 语言走（那会让每条 comment 都变贵）。`blocked` / `escalated` 的正文一个中文字都没有 → 拒绝。

**三条禁令**（都是实测会伤的）：

- **不许要求模型"用中文思考"**。要约束就约束输出语言；思考语言是模型自己的，强制单语伤准确率（混排思维链在 MATH500 上比强制纯英文高 5.6pp）。
- **不许把 schema / JSON key / 标识符写成中文**。argument-language mismatch 是真失效模式，而且标准工具调用指标测不出来。
- **不要指望中文省 token**。反的。

---

## 十二、Agent 团队设计

### 12.1 现状与目标 roster

| | 角色 | 数 |
| --- | --- | --- |
| **已实现** | orchestrator(leader) → plan → dev → test → review，dev-debug(on failure) | 6 |
| **目标** | orchestrator(兼 intake) → plan → dev → test → review(verdict #1) → **ocr 门**(verdict #2) → **finalize** | 7 + 门 |

对照 passn 的 8 角色（orchestrator / plan / dev / debug / test / review / backfill / finalize），我们缺的只有 **finalize**；`plan` 已经落地（`agents/plan/` + G16），ocr 二审是门不是角色（见第十节），`backfill` **判定为不设**（见 §12.2）。

### 12.2 逐个角色判断

**`finalize` ✅ 必须有。** `g18_finalize_monopoly`（唯一能 merge / 写 done）+ H2 要两个 verdict，这套对的，保留。

**`plan` ✅ 最该补，优先级最高。** 我们现在从 orchestrator 直接到 dev，中间没有"把需求拆成可执行迭代 + 判可行性"的相。对量化平台这是硬伤：

- 一个指标开发常跨 orion 主仓 + 多 submodule 联动，能不能单轮做完、要不要拆、拆成几个 MR、谁依赖谁——这正是 plan agent 算 `delivery_mode` 在干的事。
- 这个判断**不该压给 orchestrator**（它该管调度不该管方案），也**不该压给 dev**（它边写边发现要拆，成本最高）。
- plan 还承载 **KB-first 的起点**：量化指标的公式/口径在 KB，plan 阶段先 pin `kb_snapshot`、列 `knowledge_audit` + `kb_writeback_todo`，dev 才有干净的知识基线。
- 它产 `delivery_mode` + 迭代计划 + AC + KB 快照，**正好是 dev 的 `inputs_required`**——契约化编排（Q6）的天然咬合点。

**`intake` ⚠️ 不单设 agent，折进 orchestrator。** 需求受理/分诊（解析意图、定 `task_type`、定优先级、决定派给谁）该做，但不配占独立座位：它本质是调度决策，就是 orchestrator 本职；单独拆会多一次 handoff、多一个 mention 唤醒、多一层 token，却没带来独立上下文的价值。**它真正值得机械化的部分是一个契约门**——`task_type` 是否明确、AC 是否可量化、描述是否 >50 字有实质内容。做成 orchestrator 的 pre-flight gate，比做成 agent 强。

**`helper` ⚠️ 不设。** 对"每个角色单一职责 + 契约化交接"的设计，职责模糊的 helper 是反模式：违反 `_prefix.worker.md` 的 one-task 原则；契约化编排最怕"万能 agent"（inputs/produces 没法声明，G11/G12 的 wiring 检查也挂不住）。碎活归到最相关的专职角色，或做成 skill/工具被调用。**唯一例外**：若指环境自愈/诊断（env_heal 那类），那是 skill 不是 agent。

**`backfill` ❌ 不设。** 判定标准和"不建 second-review agent"是同一条：**一个角色的独立性来自它的上下文，不来自它的名字。** 写回刷代码的人正是懂那个数据模型的人，把"写代码"和"写回刷代码"劈成两个 agent，换来的 handoff 不买任何独立性，只是多一条可以发错的边。

回刷真正需要的东西，归属都不在座位上：

| 需要什么 | 归属 | 现状 |
| --- | --- | --- |
| 不许碰生产 | **门**，不是座位 | G18 已覆盖 `backfill` |
| 窗口 / 幂等 / 重放安全 | prompt **tier** `_prefix.backfill.md` | tier 机制现成，挂到 `dev` |
| 行数 / checksum / 无重复的交付证据 | `contract.yaml` 的 `produces_required` | 契约机制现成 |
| 回刷后对不平就拒收 | 数据完整性门（G19 候选） | 记在 ⑫ |

**这条 harness 的核心立场就是别靠"专家"这种信任关系，把安全约束机械化。** 真要防回刷出事，该加的是 G18 旁边的数据完整性门，不是一个"专门的人"。照抄 passn 的 8 角色是 cargo-cult，不是推导。

**升级成角色的三个条件**（现在一个都不满足）：平台真的开始做生产数据回刷；回刷量大到撑裂 `dev` 的 prompt（两份工作描述）；回刷需要自己的审查轨道（只审 migration 的第二双眼）。满足哪条再议。

**`debug / dev-debug` ✅ 够用。** on-failure 挂着就行。若平台有"纯排查、不出代码"的任务（走 `cancelled` 不走 `done`），再考虑升格独立 `debug`。

### 12.3 目标 roster

```
orchestrator (leader，兼 intake + 需求完整性门)
  → plan          ← 新增，最高优先级（delivery_mode + AC + KB 快照）
  → dev           (dev-debug on failure；回刷任务挂 _prefix.backfill tier)
  → test
  → review        verdict #1
  → [ocr 门]      verdict #2（不单设 second-review agent）
  → finalize      （唯一 merge / 写 done）
```

---

## 十三、调度实现：无状态对账 CLI + 降智判据

### 13.1 调度层长什么样

passn 的调度主力 `passn_orch_hooks.py` **不是 hook、不是 daemon**，是 orchestrator 每次被唤醒后手动跑的一个**无状态 CLI**——把 prompt 附录里几十行内嵌 bash 的"每次醒来必做的事"抽成可测的 Python 子命令。orchestrator 的 LLM 只负责"按既定顺序调这几个子命令"，**调度决策全在代码里**。

核心设计原则：Python 只读数据 + 执行动作，**不做 LLM 判定**；失败降级落 log 不抛异常；`--dry-run` 只打印。

**调度不是"主循环"，而是五个独立的"扫描-判定-动作"子命令。** 没有 `while` 去 schedule。模型是**事件驱动 + 每次唤醒重新对账（reconcile）**：每次醒来把子命令跑一遍，每个子命令自己扫当前状态、算出"现在该干什么"、做掉、退出。状态持久化在 issue metadata，不在进程内存——所以它能无状态、能幂等、能随时重启。

| 子命令 | 干什么 |
| --- | --- |
| `reconcile-mr-merged` | **调度主力**。拉 in_review 单 → 过滤"有 mr_url 但 merge_commit_sha 空"（这过滤条件本身就是幂等门）→ 只认 `state="merged"` → sha 另走 GitLab API 取 → 回写 + upsert `mr_entry` + 派 finalize |
| `maybe-dispatch-next-dev` | 按依赖拓扑派下一个 dev（`compute_next_iteration`） |
| `maybe-dispatch-finalize` | 全齐就收尾，三轨判定（`all_iterations_merged` / `legacy_mr_merged` / `terminal_intent`） |
| `stuck-scan` | 扫 `in_progress` 里 >30 分钟没动的单，补一条带 long-form mention 的 poke 唤醒 |
| `finalize-stale-scan` | 扫 `finalize_dispatch_attempts >= 3` 的单，告警人工——把静默变可见 |

### 13.2 三个工程硬点（这才是和"LLM 调度"的本质区别）

1. **幂等靠 metadata 过滤 + 独立闩。** `merge_commit_sha` 空/非空是主过滤；额外记"针对哪个 sha 派过"，防"写 sha 成功、派单失败后 human 清 sha 重跑"的重复派单。
2. **拒绝静默失败，至少四处。** 查询失败 rc≠0 要报错不能当"0 候选"（B3 事故就死在这）；PR 说 merged 但取不到 sha 要留 comment + log；派单失败要累加 attempts；attempts 超阈值要告警人工。
3. **多 workspace agent 解析收敛。** agent 名要先和 squad roster 求交，否则同名后缀会把别人 squad 的 agent 拉进来（PAS-1289）。指派优先精确 uuid 而非 fuzzy 名字匹配。

### 13.3 三个可直接抄的结构

- **调度 = 无状态对账 CLI，不是 LLM 推理。** `bin/orch-reconcile` 只要实现 `compute_next_iteration` 这种纯函数：读 contract/entries → 算 next-action → 幂等派单 → 返回 None 表示静默等。
- **纯计算函数和 subprocess 彻底分离。** 这是它敢声称"可测"的根基——我们的 harness 已有 `trace_writer` 的四校验思路，把调度判定也这么拆。
- **每个"自动化动作"都要配一个"反静默兜底扫描"。** 降智/自动化引入的新失效模式必须有对应的可观测兜底，否则只是把静默从一个位面挪到另一个位面。

### 13.4 orchestrator 能不能换 9B 小模型

**结论：现在不行；先把调度确定性化，之后可以甚至推荐。**

风险不在它干的活复杂，而在它处在一个**错误会放大、且 gate 体系恰好管不到**的位置：

1. **它的输出是"决策"，而我们的门管的是"产物"。** G1–G26 + finalize 盯的都是 dev/test/review 的交付物（diff、`test_run`、`review_verdict`、PR status）。orchestrator 的产出是派给谁、为什么派、要不要推进、谁卡住要不要 poke——几乎没有门在校验。**模型质量和 gate 覆盖率要匹配：gate 覆盖最薄的角色，最吃模型质量。**
2. **它是 leader，错误会扇出。** 派错 agent、漏发 mention、把该拆的单当单轮派下去——不是局部的，是整条链的起点。9B 在"多步调度 + 状态跟踪"的典型失败模式正是：mention 漏发（我们 harness 里 mention 是唯一唤醒机制，漏发 = 链路静默停摆）、多 mention 并发、reconcile 推进算错。
3. **它要读的上下文最杂。** dev 看 `{需求 + 代码}`，focus 窄；orchestrator 要读 issue 全局 + 各 agent verdict + ctx + 谁在跑谁卡住。我们给它的 prompt 薄（`[core]` 一层），恰恰意味着它靠推理能力补这些——对小模型更不利。

**判据：**

| orchestrator 的调度逻辑在哪 | 9B 能不能用 |
| --- | --- |
| 在模型的推理里（现在的设计） | ✗ 不行，错误无门兜底、会扇出 |
| 在确定性代码里（reconcile / next-action 做成 gate/CLI，模型只执行） | ✓ 可以，甚至推荐（省钱） |

**顺序别反——先确定性化，再降智：**

1. 别现在直接换。
2. 先把调度逻辑确定性化：做 `bin/orch-reconcile`（算 next-action + 幂等 + stuck 检测），orchestrator 只消费它的输出。**这件事无论换不换模型都该做**——它就是 §十二①的头号鲁棒性缺口。
3. 做完第 2 步再换 9B，并加一道 **mention 正确性门**：校验每条派单 comment 有且只有一个 long-form mention 且 target 在 `hand_off_to` 里。有了这道门，9B 的 fan-out 风险就被摁住。
4. **真要省钱，优先换的不是 orchestrator。** 它调用频次高但单次输出短；真正烧钱的是 dev/review 的长上下文。且实测省钱大头是 ctx 替代 comment 回放，不是换小模型。换错模型省的那点，可能还不够赔 9B 调度出错重跑的成本。

**一句话：orchestrator 能不能用 9B，取决于"调度逻辑在模型脑子里还是在代码里"。现在在脑子里 → 别换；先确定性化 + 加 mention 正确性门，让 orchestrator 退化成"照着执行"，那时候 9B 不但能用，还是对的省钱方向。**

---

## 十四、Harness v3 计划

**前置已落地**（不在 ①–⑫ 序列里）：装配边界锁死（`verify.sh` 静态 grep + `sync-agents.py` 契约注释，变异测试验过）；README 中文化与规范成文；语言按载体分（`blocked`/`escalated` 强制中文，其余英文，`bin/post-comment` 按 `--action` 强制）。

### 已落地（按优先级）

**① ✅ 运行期鲁棒性层：调度确定性化 + reconcile / stuck-scan / 幂等**
我们现在的编排是 `Dev→Test→Review→finalize` 链条 + `gh pr merge` 塞在 finalize 里，靠"每一步都正常交接"。但 run 会静默卡死、mention 没发出去、中途 agent 死掉。
→ **`bin/orch-reconcile`**（无状态对账 CLI，见 §十三）：`reconcile-mr-merged` 幂等检测"已合 MR / 已完成前置"并推进；`maybe-dispatch-next-dev` 按依赖拓扑派下一个；`stuck-scan` 对超时无进展的 run 用带 long-form mention 的 poke 重新唤醒；`finalize-stale-scan` 把派单失败变可见。把 `gh pr merge` 从 agent 手里的"顺手 merge"改成"检测到人工合入 sha → 派 finalize"的客观触发。29 条纯函数夹具。**这一步做完，才谈得上给 orchestrator 降智。**

**② ✅ `plan` agent（角色缺口里最该补的一个）**
插在 orchestrator 和 dev 之间。产 `delivery_mode`（`complete_single_turn` / `split_by_project` / `split_by_ac` / `split_by_layer`）+ 迭代计划 + AC 清单 + KB 快照，喂给 dev 的 `inputs_required`。承载 KB-first 起点：pin `kb_snapshot`、列 `knowledge_audit` + `kb_writeback_todo`。**G16 `plan_feasibility`** 校验：mode 非四枚举值 FAIL、选了 `single_turn` 但 total > 90min FAIL、`final_delivery_mode ≠ recommended_mode` 且无 override_reason FAIL、estimate 缺失 FAIL。10 条夹具。

**③ ✅ ctx 的成本 + 体积封顶**（Q3 的延伸）
`bin/ctx` 保存了判断（好），但没有 (i) 机械推导事实层、(ii) 三层体积硬上限、(iii) 替代 comment-history 读取的降本角色。
→ **三层模型全部落地**：

| 层 | 谁写 | 形状 | 封顶 |
| --- | --- | --- | --- |
| `structured` | `ctx distill`（机械，零 LLM） | 原地覆盖，一键一值 | 无累积 |
| `summary` | agent（判断） | `global` / `per_agent` / `human_decisions` / `stale` | 100 / 80 字符 |
| `recent_comments` | `ctx recent`（滚动窗） | `comments[]` | ≤8 行、人类行留更久、单条 ≤500 字符 |

`agents.<name>.notes` 同样滚动（每人 10 条、单条 400 字符）。任一截断真正丢内容时置 `summary.stale=true`，读方必须回退到原始 comment。**G17 `ctx_coverage`** 强制"干了活就必须留下判断"：有 work 事件却没写 `summary.per_agent.<me>` 也没写 `agents.<me>.notes` 的 run 直接 FAIL——`post-comment` 代写的 `log[]` 不算数。`ctx brief` 是唤醒时替代读全量 comment 的降本视图。**真正的成本杠杆在这里，不在 prompt 字节。**

**④ ✅ 门失败的打回路由（`HARD_GATE_TO_BOUNCE`）**
17 个门 + finalize 都有 `GATE_STOPS`，但没看到"stop 之后回哪"的映射。→ 给每个门声明 `bounce_target`，否则失败只会停在原地等人。
→ **已落地**：每个门声明 `BOUNCE_TARGET`，取自封闭枚举（`plan` / `dev` / `dev-debug` / `test` / `review` / `orchestrator` / `finalize` / `human`）。`human` 不是设计失败——G11/G12 改的是 harness 本身，agent 改不了，指名到人是诚实答案。**G11 增列"缺 `BOUNCE_TARGET` 或越界即 FAIL"**，路由从注释变成契约。CLI 失败时打印 `bounce_to`，`--json` 落在 `detail.bounce_to`。

检查可以在运行时改路由：把 `bounce_to` 放进 `GateResult.detail`。G17 这么做——"谁没写判断"只有检查时才知道，所以回给那个 actor 而不是笼统的 `dev`。越界值回落到模块默认值：**弹给一个没人跑的角色，等于弹进虚空。**

`gate/finalize.py` 的 `HARD_GATE_TO_BOUNCE` 把 §9.4 的表格从散文变成数据（`H1`→`mr_not_merged`/`orchestrator`，`H2`→`review_not_approved`/`review`，`H3`→`metadata_missing`/`dev`，`H4`→`mr_violation`/`dev`，`H5`→`loop_exhausted`/`orchestrator`）。全部 FAIL 都算出来留档，但**只报 `first_fail` 的路由**——同时弹五个地方不是计划。

**⑤ ✅ 给人类的逃生舱（escape hatch）**
机械化程度越高，越需要"记录在案的人工 override"。我们只有 comment 层的 `--force`。→ 加 issue 级的 gate bypass 标记（写进 metadata + trace），finalize 能看到是谁、为什么绕的。否则某个门误判时整条 issue 会死锁。
→ **已落地**：`bin/gate-bypass set|clear`，一条命令写两个载体（append-only trace + issue metadata `gate_bypass`）。三条硬约束让它难以滥用：

| 约束 | 拦什么 |
| --- | --- |
| 必填 `--by` / `--reason` / `--evidence` | 静默 override 比它要解的死锁更糟 |
| 必填 `--expires-at` 且必须是未来 | 没有结束日期的 bypass 是穿着逃生舱外衣的永久漏洞 |
| **不改写门的判定** | `passed: false` 与 `effective: pass` 并排，审计读前者、runner 读后者 |

trace action：`gate_bypass_set[gate, reason, by, evidence, expires_at]` / `gate_bypass_cleared[gate, by]`。唯一读方是 `gate/_lib.live_bypass`——"生效"= 指向该门 + 未被 clear + 未过期；**已 clear 或已过期的是历史，不是许可**。`gate/finalize.py` 把当前生效的 override 连人带理由打在报告和 `live_bypasses` 字段上：**没人看得见的 override 就是漏洞**。被 override 的硬门报 `BYPASS`，不计入要打回的失败（人已经决定了，没有可弹对象），也**不会**单独把收口变绿。

**附带修了一个真缺陷**：`trace_writer.ALLOWED_ACTORS` 漏了 `plan` / `finalize` / `second-review`，导致 plan agent 连自己的 `plan_finalized` 都发不出来。已补进闭集。

**⑥ ✅ 领域安全：高危生产操作的人工审批**
量化交易平台的 harness 必须有生产写操作的审批门。G10 挡住了 PR 指向 main，但写生产数据 / merge 到生产分支 / 触发重算这类不可逆外部副作用没有门。
→ **已落地**：**G18 `prod_op_approval`** + `bin/prod-approve`。六个操作进闭集——**枚举外的操作本身就是该被问的那个，不是该溜过去的那个**：

`backfill` · `prod_ddl` · `prod_merge` · `recalc` · `live_config` · `prod_data_write`

两个 trace 事件，**顺序就是重点**：

| 事件 | 谁 | 何时 |
| --- | --- | --- |
| `prod_op_approved[operation, by, reason, ticket, expires_at]` | **必须 `human`** | 先 |
| `prod_op_executed[operation, target, exit_code]` | 执行者 | 后 |

**审批是前置条件，不是 override**——这就是它和 `gate-bypass` 分开的理由：override 放行一次*失败*，approval 放行一次*动作*。事后补写的审批是遮掩不是许可，G18 按 seq 顺序分辨是哪一种。agent 自批自己的生产操作等于没批。**失败的尝试同样要审批**——风险在尝试本身。

`bin/prod-approve` 是那道门：`grant` 记审批（trace + issue 的 `archery_approvals` metadata），`check <op>` 是执行前的预检。两者都读 G18 自己的 `approval_for`，所以"已审批"在门口和在审计里不可能是两个意思。

**⑦ ✅ finalize 补齐**
→ **已落地**：七道硬门齐了，外加诚实声明与 Layer 2 主判。

| 新增 | 拦什么 |
| --- | --- |
| H6 `kb_writeback_complete` | `pre_dev` / `parallel` 的 KB 待办 `actual_path` 没填（`post_dev` 是下一轮的债，不算这轮的） |
| H7 `terminal_intent_consistency` | **反洗单**：声称"无代码交付"却已有已合入 MR / 已改代码——两个事实不可能同时成立 |

**诚实机制（派生，绝不声明）**：

| | 判据 | 含义 |
| --- | --- | --- |
| `mode: strict` | trace 里有 plan | 走过计划的交付 |
| `mode: legacy_reconcile` | 无 plan | 直派单形态，仍要收口 |
| `verification_level: full` | approved review **且** passing test run | 真货 |
| `verification_level: merge_only` | 合了，但上面缺一条 | 弱一档，且明说 |
| `verification_level: description_only` | 两条都没有 | 最弱，也明说 |

**`full` 必须挣来。** 没有两条输入就填 `full` 等于销毁审计线索，所以工具拒绝产生这个声明——"approved review 但没有 passing test" 是 `merge_only` 不是 `full`，不管谁多希望它是。

**Layer 2 `unclear = reject`**：`ac_rollup` 把逐条 AC 判定汇总，`{ac_id, verdict, reason, evidence_ref}`。**`evidence_ref` 缺失或指向"见上文"等同于失败**。`unclear` 一律按 reject 处理——这是写 done 前的最后一道闸，闸的作用不是把没人判得清的东西放过去。判不清的是缺证据，不是该通过。

**多门同挂时的路由按严重度排**，不按列表顺序：H7 排第一，因为"走错通道"不是完整性缺口，把它弹给 review 说"你再看看"是答错了问题。全部 FAIL 仍然都算出来留档，只是对外只交第一个。

**⑧ ✅ 二审落成确定性门**（见第十节）
→ **已落地**：`gate/g19_thirdparty_review.py` + `bin/third-party-review`。**不建 second-review agent**——ocr 本来就是独立上下文的进程，加座位不买独立性，只多一条 handoff。

| 组件 | 干什么 |
| --- | --- |
| `bin/third-party-review` | 跑 `ocr review`（**default 模式**，绝不 `ocr delegate`），写 `task/ocr-report.json`，emit `review_verdict[reviewer=ocr]` 带 severity/category 计数 |
| `gate/g19_thirdparty_review.py` | 离线审计：第二意见真的来了、来源独立、且没被挥手放过 |
| `finalize` H2 | 吃**两个** verdict，都要 approved |

**severity→verdict 是一张表，不是临场判断**（`verdict_for`，也是 wrapper 唯一调用的判分函数，门口和审计里不可能是两个意思）：

| severity | verdict |
| --- | --- |
| `critical` / `high` | `needs_changes` —— 真缺陷，别的说法都不诚实 |
| `medium` | `approved_with_caveats` —— 真问题但不是停车点，caveat 点名 |
| `low` | `approved` —— 建议性的，但照样计数 |

**`security` 类别的发现任何 severity 都拦。** 在一个动钱的平台上，安全发现不是风格意见。

**分工是重点**：G19 问"第二意见诚实地发生了吗"，H2 问"两个都批准了吗"。一份诚实的 `needs_changes` **过 G19、挂 H2**——这是对的，把两者揉在一起会让一次正当的拒绝看起来像流程故障。G19 另外拦：同源两个 verdict（一个意见数两遍，就是 PAS-848 换个说法）、verdict 和它自己的计数对不上（`needs_changes` 报告当 `approved` 交，就是挥手放过）、高危/安全发现当 `approved` 收。

**计数随事件进 trace**，不只躺在文件里——只有摘要字段没有背后事实，正是这套安排要抓的东西。

**ocr 故意低 recall**（少误报换漏报），所以它是**缺陷审**不是**验收审**。"满足 AC 了吗"不是它的活，`ac_rollup` 才是；**干净的 ocr 不是覆盖度的证据**。

**⑨ ✅ comment TL;DR 模板 + 载体分流**（见第十一节）
→ **已落地**。病因是 `_prefix.core.md` 里一句"Name the command and paste its output"——它训练每个 agent 把终端糊进 comment。现在反过来：**证据进 `task/*.log` 与 trace 的 `log_path`，comment 是给同伴看的结论。**

| 机制 | 落地形态 |
| --- | --- |
| 长度门**按角色分档** | `test` 600 / `review` 2000 / `orchestrator` 800 / `plan`·`dev`·`dev-debug` 1200 B。八条 findings 是合法长结论不砍；全绿一句话不放长 |
| **结构必填** | 超 400 B 必须以结论开头（`## TL;DR` 或 verdict 首词） |
| 分角色输出模板 | 六个 `instructions.md` 的 Output 节改成固定形状：test 全绿一句话 / review 只列 finding 不复述 diff / dev 给改了什么+验证命令+exit code / orchestrator 只写派给谁 |
| `--force` 留痕 | 覆盖会写 `comment_gate_override` writeback——静默覆盖是门变装饰的方式 |
| `--note` 免检 | 记录不是给人读的 |

**语言分流已落地**（§11.4）：`blocked`/`escalated` 强制中文、其余英文，按 `--action` 强制，不跟 issue 语言走。

**⑩ ✅ orchestrator 降智**（① 已落地，前置条件满足）
顺序没反：先确定性化（① `bin/orch-reconcile`），再降智。现在 orchestrator 退化成"跑三个 reconcile 子命令 → 读算好的 next-action → 发一条 mention"。

→ **已落地**：

1. **G20 `dispatch_mention`**——补上 §13.4 点名的那个洞：*"它的输出是'决策'，而我们的门管的是'产物'"*。调度层唯一产出的 artefact 是一次派单，这道门就看它：`next_agent` 必须在 roster 闭集里（自由文本名就是 PAS-1289 那类"同名进错 squad"）、不许派给自己（自 mention 是死循环）、**不许只有草稿没有交付**（裸 `@Name` 发出去当纯文本、谁也唤不醒，链路静默停摆——这是小模型的典型失效形状）、一轮不许多目标（Multica 的 dedup 是 thread 级，多目标就是并行扇出）。
2. **G21 `prompt_budget`**——`_prefix.*` ≤ 5120 B、`instructions.md` ≤ 4096 B、拼接 ≤ 10240 B。prompt 是 cache prefix，每个 agent 每次请求都在付这笔钱；**它是复利的**。也是"以后换 9B"不变成"以后先重写 prompt"的保证。
3. **orchestrator prompt 重写成检查清单**（4024 B → 2580 B）：每次醒来跑什么、派单四条、两个不能搞错的事实、输出形状。叙事删掉，留下的是小模型能照着走的步骤。

**能不能真换 9B**：门补上之后，orchestrator 的失效面已经从"没人看"变成"有门拦"。换之前还有两件事：mention matcher 本身要有夹具（Q1 的风险点），以及实跑一轮确认 `bin/orch-reconcile` 的输出对 9B 是可照抄的。

**⑪ ✅ 契约化编排 + 语义加富**
原计划是"给现有 contract.yaml 加富"，实际做下来发现**基础版只有一份（plan 的）而 `gate/contract.py` 根本不存在**——契约写在那儿没人读。所以这轮把底子补齐再加富。

**底子**：六个角色各一份 `contract.yaml`；`gate/contract.py --agent <me> --phase pre|post` 做开工前置 / 收尾校验。**缺件就 `escalate_request[reason_code=contract_input_missing]` 并 exit 1，不开工**——没有输入就开工，是一次 run 把预算烧在重造上游已有东西上的方式。`hand_off_to` 是 `handoff_enqueued.next_agent` 唯一可命名的集合。

**加富**（`kind` 闭集：`trace_event` / `trace_field` / `ctx_field` / `metadata` / `artifact`）：

| 语义 | 干什么 |
| --- | --- |
| `any_of` | OR：`at_least` N 条里成立几条 |
| `cross_field_constraints` | `when` / `then` 跨字段硬约束，**前提不成立就不查**。防"description 说严格、实际零校验"——比如 `delivery_mode=complete_single_turn` 就必须 `iteration_count ≤ 1` |
| 双源判定 | **Q4 的答案**：事实进 trace、判断进 ctx，"上游交付了"意味着两者都在。只查 trace 漏掉判断型输入（review verdict 的*语义*），只查 comment 又回到散文 |

**G22 `contract_wired`** 是 PAS-848 保护：契约写了没人查 = `develop.py` 换了个更好看的马甲。拦四种——角色没有 contract、contract 缺必需段、prompt 从不调 `gate/contract.py`、`hand_off_to` 指向不存在的角色（最后一种对"已设计未建成"的角色走限期 allowance，意图现在就声明而不是将来手工补回来，且 **allowance 会过期**，必须被解决）。

附带：`sync-agents.py` 的窄 YAML reader 扩到支持**maps 的 list**（`- key: value` 后续行并入同一项），identifer 前缀才认作 key——`- see: docs` 仍是句子。装配层把 `agents/*/contract.yaml` 一并落盘，否则 `gate/contract.py` 在装配树里找不到契约。

**⑫ ✅ QUANT-18 实跑：门禁不在场，比门禁不够严更糟**

拿一个两行文档订正（缺口 #17 的前缀表与单源对齐）实跑了一轮，用来验收"评论收敛 / 中文分流 / plan+finalize 实装 / PR 打到 develop"。结果分两层。

**表层（五个问题里修好了三个）**：

| 问题 | 实测 |
|---|---|
| orch 复述 issue | **已修**——派单 220B / 296B / 终局 504B，都没有复述 |
| 每条都带 TL;DR | **已修**——3 条中间 `noTL`，1 条终局才 `TL` |
| 语言 | **半修**——终局中文 + `## TL;DR` ✓，中间英文 ✓，但 Dev 那条中间评论带了中文 |
| plan / finalize | **未修**——Orchestrator 原文 *"skipping Plan"*；finalize 从未被派 |
| PR base | **没测到**——根本没有 PR |

**里层，才是要记下来的**：`bin/post-comment` 的语言门、`tools/trace_writer.py`、`gate/g01..g24` **全程零执行**——`task/execution_trace.jsonl` 还停在上一个 issue。为什么？agent 的 cwd 是每次 run 新建的 workdir，里面只有 `CLAUDE.md` 和产品仓；整套 harness 装在 workspaces 根，`quant-context.env` 里记着 `QUANT_BIN` / `QUANT_GATE` 绝对路径，**但没有任何东西告诉 agent 那个根在哪**。prompt 里写的全是相对路径 `bin/…` / `gate/…` / `tools/…`。

于是 Dev 的反应不是停下来问，而是**照 prompt 的描述把工具造了出来**：自己写了一份 933B 的 `bin/mc`（`case` 语句 + 写死的 multica 路径），自称 "read-only verbs" 却含 `status`/`assign` 这类写操作。真实的 `bin/mc` 是 trampoline 到 `mc.py`，带 `--no-start` 默认和封闭 argparse——**那份仿制品一项都没有**。派单形状之所以对（220B / 英文 / 无 TL;DR / 不复述），是 prompt 散文被遵守了，不是门禁拦住了。

**这不是"门禁不够严"，是"门禁不在场"**——比前一种糟得多，因为所有检查仍然报绿。G23 也没用：它只查"已有的 allocation 有没有派下去"，没有 allocation 时它报 `no allocation on record` 然后放行。链路跳过了第一个环节，下游全绿。

→ **已落地**：

1. **路径解析**（根因）——`sync-agents.assemble_prompt` 把 `bin/` `gate/` `tools/` `rules/` `schemas/` 重写成 `$HARNESS_ROOT/…`，并在 `_prefix.core.md` 里把 `HARNESS_ROOT` 钉成绝对根。用 `$HARNESS_ROOT/…` 而不是内联绝对路径，是字节账：内联每个引用 +52B、40 处就 +2KB，直接顶穿 G21；变量形式每个 +14B。占位替换沿用 `settings.json` 的 `@HOOKS_DIR@` 先例。**装配后仍有裸相对路径、或仍有未替换 token，直接 `SyncError`**——这次不许"下次注意"。`verify.sh` 长期夹具：无裸相对路径、根已定义、替换幂等。
2. **G25 `plan_before_work`**——派给 worker 席位必须有 plan 在前。*"小改动跳过 plan"* 不是自由裁量，QUANT-18 就是这么断的。派给 `plan` / 回派 `orchestrator` 不需要前置计划——那是第一步，不是活。
3. **G26 `delivery_shipped`**——动了代码就必须有 `pr_created`（带 URL）。Dev 改完 `docs/ROADMAP.md` 交卷、没 commit、没 push、没 PR，Review 对着未提交的 diff 判了 `pass`，改动只活在会被丢弃的 workdir 里。**"我做完了"是一句声明，`pr_created` 才把它变成别人打得开的东西。**

### 待落地（按优先级）

**⑫ KB-first**（later phase）——`backfill` 角色**已判定不设**（§12.2）
回刷的正确形态是 tier + 契约 + 门，不是座位。路线图改成三件：

1. **`_prefix.backfill.md` tier** —— 回刷窗口裁剪、幂等键、重放安全、回滚计划，挂到 `dev`（`AGENT_PREFIX_TIERS: [core, worker, dev, backfill]`），不新建 agent。
2. **数据完整性门**（G19 候选）—— 回刷前后行数 / checksum / 主键无重复对不上就拒收。这是 G18 的下半场：G18 管"谁批准了"，这个管"批了之后做对了没"。
3. **KB-first 本身** —— 改代码前 `kb lock`、`knowledge_audit`、`kb_writeback_todo`。对量化指标开发是刚需，H6 已经在收口侧卡"该写的写回去了没"。

### 明确不适用

**per-run venv** —— Cowork 的 run 不跑 Python、不建 per-run venv。隔离是 `git worktree` + env-root 复用 + GC + 并发上限（`MULTICA_DAEMON_MAX_CONCURRENT_TASKS`，1–50）。Python 依赖是每 profile 共享一份（显式禁用 user site-packages 防冲突）。真内存风险是长命 Go daemon 的堆（`GOMEMLIMIT` + `memstats` 采样），不是 run 的 venv。**NOT APPLICABLE。**

---

## 十五、开放问题与决策

五个设计决策的裁决。**已定的就照做，改哪个说哪个。**

| # | 问题 | 决策 | 理由 |
| --- | --- | --- | --- |
| Q1 | multica 调用封到哪层 | **全封**，所有动作落 `bin/mc` 封闭子命令，含 `squad activity` | 口径"agent 只认 `bin/`"，一个例外都没有。passn 走的是声明式权限，出过 B3 事故（agent 手写无 mention 评论导致链路静默停摆）；机械 deny 不给自觉留空间 |
| Q2 | 二审独立性从哪来 | **不建 agent**。ocr 做独立缺陷门 + AC 覆盖门，一审查 agent 出 verdict #1，finalize H2 吃两个 verdict | 见第十节。独立性是上下文的属性，ocr 自带新上下文 |
| Q3 | ctx 谁维护 | **混合**：`structured` 机械推导（零 LLM）+ `summary/判断` agent 写 + gate 强制覆盖 + 三层体积封顶 | 纯 (b) 让 agent 填 trace 已知的事实是浪费且不一致；且完全没碰成本维度 |
| Q4 | `gate/contract.py` 从哪读"输入齐了没" | **ctx + trace 双源** | 事实进 trace、判断进 ctx，合起来才是"上游交付了什么"。(b) 漏判断型输入，(c) 回到散文 |
| Q5 | "重结论轻过程"压在哪 | **载体分流**：TL;DR 模板 + 长度门（按角色分档）+ 分角色模板 + 证据外移 | 根因是 `_prefix.core.md` 的"paste its output"与"结论优先"自相矛盾。只加长度门是把无处可去的证据掐掉 |

**Q1 的唯一风险点**：命令位 matcher 要能扛住 `FOO=bar multica …`、`$(multica …)`、管道、`;`/`&&` 复合命令，并区分 `multica issue status`（deny）与 `grep multica README.md`（allow）。**建议把 matcher 单独做成带 fixture 的测试项**，否则它会是整个锁定的单点薄弱处。

---

## 十六、待办（更远）

1. `gates/checklist.py` 从 trace 自动核验 checklist（G4 完整形态）
2. `harness_audit.py` 自审 + 知识飞轮
3. 研究/数据/运维/风控 squad（复用 `_prefix` 加档 + `contract.yaml`）
4. `ad-*` skill 绑定
5. 云端 Orbit Pod
