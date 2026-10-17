# 评论治理：读者决定语言和形状

## 做什么

拦的失效形状：**评论当垃圾桶**——体积失控、读者错位、语言错配、把说明书塞进派单评论。

治理前的基线见 [comment-shape](../experiments/comment-shape.md)：派单 4KB 起步、每条顶着 `## 结论`、31 条里 28 条没有中文。**先分读者，形状才有意义。**

三层真相照旧；本文的「门」不在 `gates/`，而在 [`bin/post-comment`](../../bin/post-comment) 的内部校验。

## 怎么实现

只有两种 comment，**不可互换**：

| | 中间评论（agent→agent） | 终局评论（agent→human） |
|---|---|---|
| 读者 | 下一个 agent | 要做决定的人 |
| 语言 | 英文 | **中文** |
| `## 结论` | **禁止** | **必填** |
| 用词 | 可用术语 | **平语，不说行话** |
| 内容 | 谁 / 什么 / 结论，一两行 | 需要人拍板的那个决定 |
| 字节上限 | test 600 / review 2000 / orchestrator 800 / 其他 1200 | 同左 |
| 派单（`--delegate`） | **400B，禁代码块** | — |

`bin/post-comment` 是**唯一合法的评论路径**，双向强制：

- 终局缺中文 → 拒
- 中间带中文 → 拒
- 非终局出现 `## 结论` → 拒
- 派单超 400B 或含代码块 → 拒

**对人说话不用行话。** `DoD` / `TL;DR` / `PRD` / 裸 `AC` 都是圈内黑话，人不该为读懂一句话先查缩写表。写「六项验收标准」，不写 `DoD`。这条由提示词约束（`prompts/_prefix.core.md`、`harness/daemon/CLAUDE.md`、`agents/finalize/instructions.md`），因为「是否行话」需要判断，不是正则能拦的。

**说明书在 issue description 和 plan 的 metadata 里，不在派单评论里。** 派单只需要：谁、什么、结论。

语言不是可选风格，是载体的属性——这在 rules 的「language is a property of the carrier」一节有更完整的论证。

## 对应哪些门

| 位置 | 与本文的关系 |
|---|---|
| [`bin/post-comment`](../../bin/post-comment) | 形状与语言的强制点（无独立 gNN） |
| G20 `dispatch_mention` | 派单必须真的唤醒目标，而不是发一段纯文本 |
| G21 `prompt_budget` | 同属「载体体积」纪律 |

规范陈述：rules 的 language / results-not-process 两节。

## 实测证据

- [comment-shape](../experiments/comment-shape.md) — 治理前基线数字与「先分读者」的结论
