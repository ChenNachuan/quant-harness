# 实验：token 成本结构

| | |
|---|---|
| **日期/版本** | 历史 run 统计；具体日期不详 |
| **假设** | 成本大头是 prompt 字节，该去压 prompt 长度 |
| **设置** | 单个 issue 的 comment 重读计量：comment 总数、单次唤醒重读量、唤醒次数、累计消耗 |
| **结果** | 见下 |
| **结论** | 成本在**反复重读累积的 comment**，不在 prompt 本身；`ctx brief` 替代全量 comment |
| **原始数据** | 仅有汇总数字 |

## 结果

| 指标 | 观测值 |
|---|---|
| 单 issue comment 总数 | **192 条** |
| 单次唤醒重读量 | **~10M tokens** |
| 唤醒次数 | **166 次** |
| 累计消耗 | **1.65B tokens** |
| 花在哪 | 几乎全部花在读相同内容上 |

补充两组语言成本数据（详见 [`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md) 的语言成本小节）：

- 中文 token 溢价：o200k 约 **+5~12%**，cl100k 约 **+13~46%**；一篇中文占 36% 字符却吃掉 **94% token**
- 输出语言：mixed CoT 在 MATH500 上比 forced-English **高 5.6 分**

## 结论

1. **别把成本预算花在 prompt 字节上。** 复读 comment 才是复利的大头——166 次唤醒每次重读同一批内容，等于把 10M 的上下文付 166 遍。
2. **解法是结构性封顶 + 降本视图**：issue-context 三层封顶（`structured` / `summary` / `recent_comments`）让体积与 issue 存活时长、comment 总数解耦；`ctx brief` 是唤醒时替代读全量 comment 的视图。
3. **输出语言按载体定，不按模型偏好定。** 中文该用就用（终局评论必须中文）；推理性输出用 mixed CoT。

机制见 [context-memory](../features/context-memory.md)；prompt 侧的复利论证见 [prompt-budget](prompt-budget.md)。
