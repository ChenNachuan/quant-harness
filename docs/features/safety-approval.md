# 安全、审批与二审

## 做什么

拦两个失效形状：

1. **不可逆生产操作没有记录在案的人**——agent 自己决定回刷、DDL、改线上配置
2. **「第二意见」其实是第一意见**——能看见自己先前推理的 reviewer 不会推翻自己（[PAS-848](../postmortems/PAS-848-orphan-gates.md)）

## 怎么实现

### 一、不可逆生产操作：先批后做

**六种操作需要记录在案的人工审批**：

```
backfill · prod_ddl · prod_merge · recalc · live_config · prod_data_write
```

```
bin/prod-approve check <op>    # 执行前预检
bin/prod-approve ops           # 封闭集
```

**审批是前置条件，不是事后补票。** G18 按 seq 顺序分辨「先批后做」和「做完再补」，后者报违规不报许可。两条硬规则：

- agent 不能批自己
- **失败的尝试同样要审批**——风险在尝试本身

### 二、人工逃生舱：门判错了

[`bin/gate-bypass`](../../bin/gate-bypass) 处理「门判错了」：人可以 override，但必须带 `--by` / `--reason` / `--evidence` / `--expires-at`（且必须是未来）。

它**不改写门的判定**：

```
passed: false      ← 审计读这个
effective: pass    ← runner 读这个
```

两者并排，override 是被记录的事实，不是被抹掉的错误。agent 不能用它绕过自己没诊断过的失败。

### 三、二审：ocr 当确定性门，不当 agent

独立性要的是**新上下文**，不是**新座位**。ocr 读 git diff、起自己的 sub-agent、isolated context，天然看不到 dev 的对话，也看不到一审查的推理。

它覆盖什么、不覆盖什么：

| 要做的事 | ocr |
|---|---|
| **缺陷审**：这段 diff 代码对不对、安不安全、有没有 bug | ✅ 强项 |
| **验收审**：有没有满足 AC、一审查 findings 改了没 | ✗ 做不了 |

ocr **故意低 recall**（为了少误报），所以不能独自当关，必须配 AC 覆盖门兜底。

![收口流水线：Review 到 ocr 到 finalize](../images/finalize-pipeline.svg)

```
Review (agent, verdict #1)  →  ocr 门 (verdict #2)  →  finalize H2 吃两个 verdict
```

两个来源天然独立，PAS-848 不复发。

**三个坑**：

1. **一定用 default 模式，别用 delegation 模式**——delegation 会让审查回到 agent 自己的上下文里，独立性当场丧失
2. 低 recall 决定了它**不能独自当关**
3. severity → verdict 的阈值和打回目标要**显式定义并进 trace**

入口：[`bin/third-party-review`](../../bin/third-party-review)。

## 对应哪些门

| 门 | 文件 | 与本文的关系 |
|---|---|---|
| G18 `prod_op_approval` | [`g18_prod_op_approval.py`](../../gates/g18_prod_op_approval.py) | 先批后做，seq 顺序分辨补票 |
| G19 `thirdparty_review` | [`g19_thirdparty_review.py`](../../gates/g19_thirdparty_review.py) | 二审必须独立，severity 映射显式 |
| G24 `finalize_monopoly` | [`g24_finalize_monopoly.py`](../../gates/g24_finalize_monopoly.py) | 收口授权的垄断，见 [finalize](finalize.md) |

规范陈述：rules 的 human escape hatch / G18 / G19 三节。

## 实测证据

- [PAS-848-orphan-gates](../postmortems/PAS-848-orphan-gates.md) — 自审不推翻的那条线，以及编号冲突说明
- G18 的「approval-after-the-fact」夹具：做完再补票必须 FAIL
