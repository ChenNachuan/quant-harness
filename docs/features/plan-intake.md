# plan intake

## 做什么

拦的失效形状：**`plan` 从自由散文里猜需求** —— 描述体没有约定段名时，plan 看不出哪句是验收标准、哪句是边界，于是自己编一份 `ac_checklist`，而下游没有任何东西能看出来那是编的。

round-2 要解决的是它的**上游**：人开的顶层单经常六段不全，plan 拿不到东西读，就更容易去编。本工具把「缺什么」机械地算出来，变成**一轮**清单问人——而不是让 plan 边猜边写。

两个硬约束决定了它必须是工具、不是 prompt 散文：

1. **G21 塞不下。** 实测 `plan` assembled **10052B / 10240B，只剩 188B**（`dev` 更紧，剩 19B）。这套流程是「读描述体 → 能推的推 → 缺的汇总成一张中文清单 → 发终局评论 → 等人 → 回来写全」的多步流程，要几百字节。
2. **人持有写入权。** 描述体的读者是人，所以它归人写、归人改。工具**只读不写**。

三层真相照旧：本文是读者导览，契约由 `scripts/verify.sh` 的 `plan intake` 段钉死，填写判据在 [`templates/issue-description.md`](../../templates/issue-description.md)。

## 怎么实现

`bin/plan-intake` 是薄 trampoline，实现在 [`bin/plan_intake.py`](../../bin/plan_intake.py)。三个纯函数，其余是 IO：

| 函数 | 干什么 |
|---|---|
| `parse_sections(text)` | 按 `## <段名>` 切六段。**只认契约段名**，别的 `##` 当自由散文：它终止上一段，自己的正文丢弃 |
| `section_status(body)` | `missing`（空）· `placeholder`（还有模板占位）· `filled` |
| `build_checklist(parsed)` | 对每个**必填**段的缺口出一行中文；可选段永不出现 |

**段名契约是它的全部判据。** `## 完成判据` 不是 `## 完成定义`——工具报缺口，而不是从不认识的标题里编出一份验收清单。这正是 [issue-template](issue-template.md) 存在的理由。

占位判定有一条容易被忽略的规则：**只要还有一处占位，整段就算没填完。** 因为原封不动贴一份模板，会带着「逐条**可验证**……」这类说明散文，旁边是 `<判据>` 的占位行——若按「有一行实内容就算填了」判，一个**没填的模板**会被判成填好了。那是本项目最恨的假绿，冒烟测试当场抓到过一次（只报 2 条缺口，漏了 3 条）。

退出码沿用门的约定：**0** 全填 · **1** 有缺口 · **2** 用法/IO 错。Step 4 那道门可以直接调它拿判定，不必重推一遍规则。

**不做的事**（都写进了 `scripts/verify.sh` 的断言）：

- **不写描述体。** 读完 `cksum` 不变是断言之一。
- **不替人判断。** 只报缺口，不填内容。能定的由 plan 写进 metadata，定不了的进清单。
- **不多轮往返。** 一轮清单，人答完即回。

**别把两件事混成一件。** 「人贴描述体」和「plan 的两层 writeback」是正交的，服务不同读者：

| 谁 | 写什么 | 给谁读 |
|---|---|---|
| 人 | 描述体原文 | 人 |
| plan | 六项元数据 | 机器（两层：`bin/mc metadata set` + `trace_writer emit --action writeback`） |

人贴完描述体**不等于**活干完了——plan 仍要回来把六项两层写补上，`plan_finalized` 才落，orch 才可派单。只写一层等于没写（gates 读的是 trace 那层）。流程图最后两步是「plan 写六项 + `plan_finalized` → orch 可派单」，别被「人贴完就齐活了」的叙述带过去。

## 对应哪些门

无独立 G 号。`scripts/verify.sh` 的 `plan intake` 段钉四条：纯函数夹具 21 条 · trampoline 能到 `--self-test` · **改了段名读作缺口** · **读不改描述体** · 全填退出 0。

下游的门在 [issue-template](issue-template.md) 那侧：G16 `plan_feasibility` 拦 plan 编出来的工时估算，G25 `plan_before_work` 拦「没规划就开工」。本工具让它们有东西可核。

## 实测证据

- **真单对拍 QUANT-18**（描述体 2143B，写得算全的一条）：只判出 `## 红线` 是 filled，另外四段全报 `整段缺失`。原因是它写的是 `## 背景` / `## 要做的是` / `## 完成判据`——**同义写法漂移**的现场。工具没有把 `完成判据` 当成 `完成定义`，而是如实报缺口。这与 [issue-template](issue-template.md) 记的实测吻合：`完成定义` 15 次 vs `验收标准` 2 次、`完成判据`/`DoD`/`验收标准` 各写各的。
- **模板骨架自测**：原封不动喂 `templates/issue-description.md`，五条必填段全报「仍是模板占位」——未填模板不再假绿。
- **G21 预算**：改动前 `plan` 10052B/余量 188B；加一行指针后 **10148B/余量 92B**。`dev` 未动，仍是 10221B（余量 19B，是既有状况）。
- **21 条纯函数夹具**，标签写失效形状：`a renamed section is free prose`、`template prose under a placeholder still counts as unfilled`、`a real line does not excuse an unfilled sibling`、`the optional section is never asked for`。
