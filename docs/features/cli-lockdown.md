# CLI 封锁

## 做什么

拦的失效形状：**agent 自造 API 面**——臆造工具、写错字段、创建不该创建的记录、绕过唯一门面直接调底层。

最严重的那次见 [fake-mc-933b](../postmortems/fake-mc-933b.md)：dev 找不到 `bin/mc`，自己拼了一个 933B 的仿制品，自称 read-only 却含写操作。门面不是装饰，是承重的。

## 怎么实现

### `bin/mc` 是唯一 multica 面

[`bin/mc`](../../bin/mc)（trampoline → [`mc.py`](../../bin/mc.py)）带封闭 verb 集，越界 `exit 2`：

```
issue-get · comment-list · children · issue-create · status · assign
metadata · activity · runs
```

**allow-list 而不是 deny-list**——deny 列表每当地方 CLI 加一个 verb 就多一个洞。

### `metadata` 的 argv 形状

```
bin/mc metadata <issue> set|del --key <k> [--value <v>]
```

**issue 号和 metadata 键是两个东西**：前者是位置参数，后者是 `--key`。两者曾共用同一个 argparse dest，flag 静默覆盖了位置参数，于是每一次写入都写错地方——这条夹具现在钉着 argv 形状本身。

### `issue-create` 的三重拒绝

它是唯一能造记录的 verb，窄到：

1. **不带 `--parent` → 拒。** 顶层 issue 由人开，不由 agent 开。
2. **不带 `--stage` → 拒。** 无 stage 的子任务永远不会唤醒父级（见 [roadmap-stall](../experiments/roadmap-stall.md)）。
3. **parent 自己还有 parent → 拒。** 这是无限嵌套的入口。

`--assignee` 故意不收（建完再 `mc assign`，两步走）；`--allow-duplicate` 保持不可达。

### 命令位单点锁定

[`hooks/guard-command.py`](../../hooks/guard-command.py) 在命令位上拒绝裸 `multica <verb>`。它是整个锁定的**单点**，带双向夹具：

| 命令 | 判定 |
|---|---|
| `multica issue status …` | 拒 |
| `grep multica README.md` | 放 |
| `bin/mc status …` | 放 |

[`guard-mention.sh`](../../hooks/guard-mention.sh) 同理：拒裸 multica、拒裸 `@Name`。

## 对应哪些门

| 位置 | 与本文的关系 |
|---|---|
| [`hooks/guard-command.py`](../../hooks/guard-command.py) + [`hooks/guard-mention.sh`](../../hooks/guard-mention.sh) | 命令位 / mention 位的强制点 |
| G20 `dispatch_mention` | mention 必须是真 payload，不是纯文本 |
| G10 `pr_target` | PR 目标分支的 hook 规则 |

## 实测证据

- [fake-mc-933b](../postmortems/fake-mc-933b.md) — 门面缺位时 agent 会自己造一个
- metadata argv 的历史 bug 由夹具钉在 `mc.py` 自检里
