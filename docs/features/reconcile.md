# 对账：无状态 CLI

## 做什么

拦的失效形状：**醒来时世界已经变了**——PR 在睡着时被合了、有人卡住了、该收口的没收口，而 orchestrator 对着过期的图景做决定。

## 怎么实现

reconciler 不是常驻进程，是 **orchestrator 每次醒来必跑的预处理**。入口 [`bin/orch-reconcile`](../../bin/orch-reconcile)，实现 [`orch_reconcile.py`](../../bin/orch_reconcile.py)。三个子命令各管一段：

```
bin/orch-reconcile reconcile-mr-merged      # 什么在我们睡着时合了
bin/orch-reconcile maybe-dispatch-finalize  # 什么可以收口了
bin/orch-reconcile stuck-scan               # 谁没动静了
```

三条工程硬点，是它和「让 LLM 自己看着办」的区别：

1. **幂等靠 metadata 闩**，不靠 agent 记性。`finalize_dispatch_sha` 记着已派过哪个 sha。
2. **限流有上限**。单轮派单数封顶，超了就升人，不无限重试。
3. **查询失败是错误，不是「没事可做」**。非零退出码必须冒出来。

## 对应哪些门

orch-reconcile **本身不是门**——它是 orchestrator 的预处理工具。相关门在派单侧：

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G23 `assignment_dispatched` | [`g23_assignment_dispatched.py`](../../gates/g23_assignment_dispatched.py) | 对账后派下的 assignment 必须真发出去 |
| G28 `roadmap_advanced` | [`g28_roadmap_advanced.py`](../../gates/g28_roadmap_advanced.py) | 对账要发现停摆 |

规范陈述：rules 的 orchestration reconcile 一节。

## 实测证据

无独立复盘文件。幂等闩与限流行为在 `scripts/verify.sh` 的 orchestrator 对账纯函数夹具里钉着。
