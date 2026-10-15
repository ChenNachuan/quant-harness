# PAS-848/850：孤儿门

## 现象

`develop.py`、`ac_satisfaction.py`、`realtime_verify.py` 实现了**完整的 phase gate**——判据、输出、失败分支都在。dev 的 prompt **从未调用过它们**。一轮下来，三道门零执行，所有检查仍然报绿。

项目里还有第二条同号事故：一个能看见自己先前推理的 reviewer **不会推翻自己**，二审因此形同虚设。

## 根因

**「定义了」被当成了「接上了」。** 散文里提到某道门、代码里写好了某道门，都不等于 agent 会调用它。门的价值在被调用的那一刻，不在它存在于仓库的那一刻。

第二条线的根因是**独立性要的是新上下文，不是新座位**。同一个 reviewer 的第二次推理建立在第一次推理之上，确认偏误被结构性地锁死。

## 为什么当时没拦住

- **没有「孤儿门」这道检查**——没有任何机制核对 `GATE_OWNERS` 里每个角色的 prompt 是否真的提到它
- **没有「接线门」**——散文里提了但没真跑，和跑过没有区别
- **二审坐在同一上下文里**——看起来是两个人，实际是同一个人又看了一遍

## 现在靠哪道门拦

| 门 | 文件 | 拦什么 |
|---|---|---|
| G11 `no_orphan_gates` | [`g11_no_orphan_gates.py`](../../gates/g11_no_orphan_gates.py) | 门的 `GATE_OWNERS` 里每个角色的 prompt 都必须真的提到它 |
| G12 `gates_wired` | [`g12_gates_wired.py`](../../gates/g12_gates_wired.py) | 散文里提了但没真跑 |
| G22 `contract_wired` | [`g22_contract_wired.py`](../../gates/g22_contract_wired.py) | 契约声明了但没接上 |
| G19 `thirdparty_review` | [`g19_thirdparty_review.py`](../../gates/g19_thirdparty_review.py) | 二审必须是独立上下文（ocr 当门，不当 agent） |

规范陈述见 [`rules/agent-quantities-principles.md`](../../rules/agent-quantities-principles.md) 的 G11 / G12 / G19 小节。二审架构见 [safety-approval](../features/safety-approval.md)。

## 附：编号冲突

代码里 **PAS-848 被两个事故复用**：

| 引用处 | 指哪件事 |
|---|---|
| `g11_no_orphan_gates.py` / `g22_contract_wired.py` / rules 开篇 | 孤儿门：定义了没人调 |
| `g19_thirdparty_review.py` / `finalize.py` | 自审不推翻：能看见自己先前推理的 reviewer 不会推翻自己 |

两件事都真实发生过，只是共用了一个编号。本文件如实记录冲突，**不发明新号**；引用时以所在代码的语境为准。
