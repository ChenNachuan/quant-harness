# 贡献指南

## 快速开始

```bash
git clone <repo>
cd quant-harness
bash scripts/verify.sh        # 确认基线全绿
```

不需要 Multica 登录，不需要额外依赖。

## 提 PR 前

```bash
make test                      # = bash scripts/verify.sh + 单元测试
```

**必须全绿才能提 PR。** CI 在 Linux 和 macOS 上跑的也是这两个：`verify.sh` 和 `python3 -I -m unittest discover tests`。

## 改 agent 模板

`agents/` 下的目录是模板（review source of truth），`scripts/sync-agents.py` 推到 Multica。

```bash
python3 scripts/sync-agents.py --dry-run   # 预览
python3 scripts/sync-agents.py             # 推送
```

sync-agents 是 **update-only**——它不会创建 Multica 记录，只更新已有的。这是 `daemon-harness.sh` 的合约。

## 路径引用规则

产品目录在仓库根目录（`agents/`、`gates/`、`bin/` 等）。prompt 里写**装配后**的相对路径（`gates/g01_task_type.py`、`bin/ctx`），`sync-agents.py` 在推送时自动改写成 `$HARNESS_ROOT/…`。

不要手动写 `$HARNESS_ROOT/…`，也不要写 `harness/` 前缀。

## 不要做的事

1. 不要移动 `harness/setup.sh` 或 `harness/daemon/`
2. 不要把 `gates/` 改成 `gate/`
3. 不要把 `pyproject.toml` 做成真包（运行时是 `python3 -I` trampoline）
4. 不要提取 `verify.sh` 里的行为测试（那 2155 行是合约测试）
