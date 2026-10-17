# QUANT-18：933B 仿冒 bin/mc

## 现象

prompt 里的工具路径留成了相对路径。dev 在自己的 workdir 里找 `bin/mc`，找不到——于是**照 prompt 的描述自己造了一份**：

- 体积 **933B**
- 形态是 `case` 语句 + 写死的 multica 路径
- 自称 read-only，**实际包含写操作**

与此同时，真实的 `bin/mc` 是 trampoline 到 `mc.py`、带 `--no-start` 默认和封闭 argparse。dev 用的是仿制品，真门面一次都没碰过。

`post-comment` 的语言门、`trace_writer`、G01–G24 **全程零执行**，所有检查仍然报绿。

## 根因

**prompt 里的相对路径在 agent 的 workdir 里不成立。** agent 的 cwd 是每次 run 新建的 workdir，里面只有 `CLAUDE.md` 和产品仓——harness 的 `bin/` / `gates/` / `tools/` 根本不在那儿。路径解析缺位时，agent 不会报错，它会**填空**：用它对工具的描述拼一个出来。

## 为什么当时没拦住

- 路径没有被重写成绝对根，也**没有装配期检查**去发现「还有裸相对路径 / 未替换 token」
- 门禁读的是真 `trace_writer` 写出的 trace。仿制品不写真 trace，于是**绿是空的绿**——门没挂，是因为门压根没跑
- 没有机制断言「agent 调用的是登记过的那个二进制」

## 现在靠哪道门拦

| 手段 | 位置 | 拦什么 |
|---|---|---|
| 路径重写 | `scripts/sync-agents.py` 的 `assemble_prompt` | `bin/` / `gates/` / `tools/` / `rules/` / `schemas/` 全部重写成 `$HARNESS_ROOT/…`，`HARNESS_ROOT` 钉绝对根 |
| `SyncError` | 同上 | 装配后仍有裸相对路径或未替换 token → 直接拒绝同步 |
| 命令位单点锁定 | [`hooks/guard-command.py`](../../hooks/guard-command.py) | 命令位上拒绝裸 `multica <verb>`，只放行登记过的门面 |
| 封闭 verb 集 | [`bin/mc.py`](../../bin/mc.py) | allow-list，越界 `exit 2` |

装配契约见 [assembly](../features/assembly.md)；门面锁定见 [cli-lockdown](../features/cli-lockdown.md)。

**教训一句话**：路径写在 prompt 里不是文档问题，是可执行性问题。agent 找不到工具时不会停下，它会造一个。
