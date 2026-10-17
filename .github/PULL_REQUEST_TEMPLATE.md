## 这个 PR 做了什么

<!-- 一两句话：解决什么问题，为什么这么做。 -->

## 关联 issue

<!-- 没有就删掉这一段。 -->
Closes #

## 变更类型

- [ ] 修复
- [ ] 新功能
- [ ] 重构（无行为变化）
- [ ] 文档
- [ ] 测试
- [ ] CI 与基础设施

## 怎么验证

<!-- 编号列出复现/验证步骤。 -->

1.

## 检查清单

- [ ] `bash scripts/verify.sh` 本地全绿
- [ ] `python3 -I -m unittest discover tests -v` 全绿（或 `make test`）
- [ ] 新行为有对应的门禁或单测
- [ ] 相关文档已同步
- [ ] 不移动 `harness/setup.sh` / `harness/daemon/`，不改 `gates/` 包名
- [ ] 已考虑并写明本改动的风险
