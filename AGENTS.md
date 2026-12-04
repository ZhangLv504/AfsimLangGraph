# 工作区规则

## 默认提交约定

- 每次完成代码修改或数据更新并通过对应测试验证后，默认执行本地 `git commit` 提交本次任务修改的文件。
- 只暂存与本次任务直接相关的文件（如 `afsim_lg/`、`tests/`、`equip_data/` 等）；`equip_data/` 语料快照默认随任务提交。
- 禁止将无关未跟踪文件（如 `AfsimLangGraph.code-workspace`、临时实测报告或运行产物）一并暂存。
- 提交信息沿用仓库中文 Conventional Commits 风格（如 `feat(...): ...`、`fix(...): ...`、`docs(...): ...`）。
- 除非用户明确要求，否则只做本地 `git commit`，不自动执行 `git push`。
