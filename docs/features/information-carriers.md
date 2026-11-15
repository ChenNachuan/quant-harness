# 信息载体：四类记录，各管一件事

## 做什么

拦的失效形状：**「agent 说自己做了」和「有机器可读的证据」被混为一谈。**

一个 run 的全部产出必须落到四种互相不替代的载体上，每种有唯一写入路径、唯一消费方。谁也不能替谁背书：comment 写「测试通过」不是事实，trace 里那条 `test_run` 事件才是。

三层真相的规矩同样适用：`gates/*.py` 是可执行真相，[`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md) 是规范散文，本文是读者导览。打架时门赢。

## 怎么实现

| 载体 | 记什么 | 性质 | 谁消费 |
|---|---|---|---|
| `execution_trace.jsonl` | 做过的事实事件流 | append-only、不可改 | gate（机器读） |
| `issue metadata` | 关键结论的静态快照 | 可覆盖的 key-value | orchestrator / gate / 下游 |
| `issue comment` | 给人或下游看的结论摘要 | 按读者分语言与形状 | human + 下游 agent |
| `workspace .multica/task/` 产物 | 原始证据、日志 | 文件 | gate 取证、human 排查 |

**trace 是过程事实，metadata 是结论快照，comment 是人读摘要，`.multica/task/` 是原始证据。**

### trace 的写入契约

唯一写入口是 [`tools/trace_writer.py`](../../tools/trace_writer.py)。写入侧四道强制校验，任一不过 `exit 2`：

1. `action` 不在封闭枚举
2. `data` 缺必填字段
3. 写入路径不在 `{workspace}/.multica/task/`
4. `seq` 由 writer 分配——`--seq` 收到即忽略

append-only 意味着错了不能删，只能让 gate 看到 `retry_attempt` 后紧跟一条成功事件。结果是**不可篡改 + 可回放**。

### 数据流闭环

![四类记录数据流](../images/information-carriers.svg)

```
agent 执行
  ├─ 原始输出      ──→  .multica/task/*.log, result.json       （证据层）
  ├─ trace_writer  ──→  execution_trace.jsonl         （事实层）
  ├─ writeback     ──→  issue metadata                （结论快照）
  └─ comment       ──→  issue comment (+@mention)     （人读摘要 / 唤醒）
         ↓                    ↓                            ↓
   gates/*.py 读 trace    orch-reconcile 读 metadata    human / 下游 agent
   推导 verdict / 验收    幂等派单、推进 iteration      读结论、按指针取证
```

相关契约文件：

- [`tools/trace_writer.py`](../../tools/trace_writer.py) — 事实层唯一写入口
- [`schemas/issue-context.schema.json`](../../schemas/issue-context.schema.json) — issue-context 形状
- [`bin/post-comment`](../../bin/post-comment) — comment 唯一合法路径

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G3 `metadata_writeback` | [`g03_metadata_writeback.py`](../../gates/g03_metadata_writeback.py) | 交付的结论必须回写到 issue 记录 |
| G17 `ctx_coverage` | [`g17_ctx_coverage.py`](../../gates/g17_ctx_coverage.py) | 干了活就必须在 context 里留下判断 |
| G26 `delivery_shipped` | [`g26_delivery_shipped.py`](../../gates/g26_delivery_shipped.py) | `.multica/task/` 与 git 产物要能被取回 |

规范陈述：[`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md) 的 trace contract 一节。

## 实测证据

- [fake-mc-933b](../postmortems/fake-mc-933b.md) — 仿制品不写真 trace，于是 G01–G24 全程零执行、所有检查仍报绿。**绿是空的绿。**
- [uncommitted-diff](../postmortems/uncommitted-diff.md) — 没有可取回的产物时，「我改完了」只是一句声明。
