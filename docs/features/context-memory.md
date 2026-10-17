# 上下文与记忆

## 做什么

拦的失效形状：**上下文无界膨胀**——issue 越久、comment 越多，每次唤醒重读的代价越高；以及反面：**干了活不留下判断**，下一轮谁也不知道前面得出了什么。

成本侧的实测见 [token-cost](../experiments/token-cost.md)：一个 issue 192 条 comment，166 次唤醒烧掉 1.65B tokens，几乎全花在读相同内容上。

## 怎么实现

每个 issue 一个 JSON（`issue-context/<key>.json`），形状由 [`schemas/issue-context.schema.json`](../../schemas/issue-context.schema.json) 强制。

**三层结构性封顶**——体积与 issue 存活时长、comment 总数完全解耦：

| 层 | 谁写 | 更新方式 | 封顶 |
|---|---|---|---|
| `structured` | `bin/mc ctx distill`（机械，零 LLM） | 从 trace + metadata 抽事实，原地覆盖 | 一键一值 |
| `summary` | agent | 写判断，`--human-decision` 原文保留 | global ≤100 / per_agent ≤80 字 |
| `recent_comments` | `ctx recent` | 滚动窗，人类行留更久 | ≤8 行、单条 ≤500 字 |

**成本的大头从来不是 prompt 字节，是反复重读累积的 comment。** `ctx brief` 就是唤醒时替代读全量 comment 的降本视图。

命令入口：

```
bin/mc ctx distill     # 机械抽取，零 LLM
bin/mc ctx brief       # 唤醒时的降本视图
bin/mc ctx recent      # 滚动窗
```

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G17 `ctx_coverage` | [`g17_ctx_coverage.py`](../../gates/g17_ctx_coverage.py) | **干了活就必须留下判断**：有 work 事件却没写 `summary.per_agent.<me>` 也没写 `agents.<me>.notes` 的 run 直接 FAIL |
| G3 `metadata_writeback` | [`g03_metadata_writeback.py`](../../gates/g03_metadata_writeback.py) | 结论快照必须回写到 issue 记录 |

规范陈述：rules 的 three-layer context 一节。

## 实测证据

- [token-cost](../experiments/token-cost.md) — 192 comments / 166 wakes / 1.65B tokens 的完整数字，以及中文 token 溢价
