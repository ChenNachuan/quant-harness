# 实验：prompt 预算的复利

| | |
|---|---|
| **日期/版本** | 不详（G21 引入期） |
| **假设** | prompt 长度可以事后优化，先写全再收 |
| **设置** | 按 cache prefix 语义计价：prompt 在每次 agent 请求里都重新付一次；对照 G21 的字节上限 |
| **结果** | 见下 |
| **结论** | 超了就剪散文，**不抬预算** |
| **原始数据** | `g21_prompt_budget.py` 自检夹具 |

## 结果

| 预算项 | 上限 |
|---|---|
| `_prefix.*.md` | **≤ 5120B** |
| `instructions.md` | **≤ 4096B** |
| 最终拼接 | **≤ 10240B** |

`AGENT_PREFIX_TIERS` 是有序列表，最终 prompt = `_prefix.core.md` + `_prefix.worker.md` + `_prefix.dev.md`（按声明）+ `instructions.md`。**prompt 是 cache prefix，每个 agent 每次请求都在付这笔钱，它是复利的。**

## 结论

1. **把 prompt 当固定成本看，不当一次性成本看。** 10KB 的 prompt 被几十次 run × 多 agent 反复支付，远比看起来贵。
2. **预算满了剪叙述，不剪承重件。** 门禁索引和封闭枚举是承重的，围着它们的解释性散文不是。
3. **G21 `prompt_budget` 把上限做成门**，超限直接 FAIL，而不是留给自觉。

装配侧的 prompt 拼接与路径重写见 [assembly](../features/assembly.md)。
