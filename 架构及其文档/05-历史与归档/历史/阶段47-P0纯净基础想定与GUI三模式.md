# 阶段 47：P0 纯净基础想定与 GUI 三模式

## 目标

在不新增生成链路的前提下，给现有 `laydown` / `controlled` 链路加一道 **P0 纯净门禁**：

1. P0 只允许纯部署，任何行为战术、行为残差、`approximated` / `unsupported` 能力都直接失败；
2. 生成前完成预检，预检失败不调用模型、不生成工程；
3. 生成后再审计行为通道、行为规则、残差、高度剖面与近似能力，防止预检遗漏；
4. GUI 从两个模式按钮改成“单生成按钮 + 纯净基础 / 允许自由行为片段两个互斥复选框”，形成三种有效模式。

## 支持范围

### P0 纯净基础

示例需求：

> 红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架预警机在东北方向 100 公里处警戒，仿真 300 秒。

结果：

- `status=passed`；
- `purity.enabled=true`、`purity.level=P0`、`purity.pure=true`；
- `behavior={}`，`capabilities.approximated=0`、`unsupported=0`；
- 不生成 `behavior.txt`。

### P0 拒绝示例

> 红方 1 架战斗机低空突防，仿真 120 秒。

结果：

- 预检直接失败，`attempts=0`；
- 违规项：`behavior_tactic`（`low_alt_penetration`）+ `approximated_capability`；
- 不调用 `parse_laydown`，不调用模型，不生成 `main.txt`。

## 三种有效模式

| 纯净基础 | 允许自由行为片段 | 实际模式 |
|---|---|---|
| 不勾 | 不勾 | 标准自动：`laydown` / `controlled`；`legacy` 残差不生成自由片段 |
| 不勾 | 勾 | 标准自动 + `legacy` 残差由本地模型生成 `edit platform` 片段，标 `approximated` |
| 勾 | 不勾 | P0 纯净基础：只允许纯部署；任何行为、近似或残差直接失败 |
| 勾 | 勾 | UI 禁止；两个复选框互斥 |

## 改动

### 纯净门禁

- 新增 `afsim_lg/purity.py`：
  - `precheck(spec, capability, has_controlled_phrase=...)`：拦截受控战术、行为残差、`approximated` / `unsupported`；
  - `audit(attempt, laydown, capability, residual)`：拦截行为通道、行为规则、未映射行为、Laydown 行为、高度剖面与近似能力；
  - `summary()`：写 manifest / CLI 摘要的 `purity` 字段；
  - `check()`：写 `checks` 的「纯净度」项。

### 部署链路

- `afsim_lg/laydown/build.py`：
  - `deploy(..., pure=False)` 新增 P0 参数；
  - 预检失败调用 `_pure_failure_report()`，写 `capabilities.json`、`laydown.json`、`decisions.json`、`manifest.json`，不调用模型；
  - P0 下强制 `with_behavior=False`，并跳过 `_prepare_behaviors()`；
  - 最终报告增加 `purity`，P0 审计违规时把 `attempt["passed"]` 置 false，结论只能是 `failed`；
  - 需求抽取失败、能力硬拦、解析失败路径在 `pure=True` 时同样带 `purity` 字段。

### CLI 与 GUI

- `afsim_lg/cli.py`：
  - `build --pure`、`laydown --pure`；
  - CLI 摘要按需带 `purity`。
- `afsim_lg/ui.py`：
  - 去掉「部署态 / 部署态 + 行为片段」模式按钮；
  - 单「生成」按钮；
  - 新增「纯净基础（P0：仅部署，不含行为）」与「允许自由行为片段」两个复选框；
  - 两者互斥：勾选一个时取消并置灰另一个；
  - 摘要新增「纯净度」一行，显示通过/不通过与违规数量。
- `使用流程.md`：同步 GUI 三模式、`--pure` 参数与摘要说明。

### 测试

- 新增 `tests/test_purity.py` 7 条：纯部署放行、受控战术拦截、行为残差拦截、`unsupported` 拦截、行为通道审计、P0 预检早退、P0 干净部署通过。
- `tests/test_ui_app.py` 新增 3 条：P0 参数与自由片段置灰、两复选框互斥、纯净度摘要展示。
- `tests/test_cli.py` 新增 1 条：摘要按需暴露 `purity`。

## 验证

### 自动化

- 全量 `pytest -q`：**889 passed**（原 878 + 新增 11）。
- import-linter：**4 kept / 0 broken**。

### 真实引擎 smoke

- 纯净通过：`workspace/runs/pure-smoke`
  - 需求：红方 2 架战斗机巡逻，蓝方 1 架预警机警戒，仿真 300 秒；
  - `status=passed`、`mission.ok=true`、`purity.pure=true`、`behavior={}`。
- 纯净拒绝：`workspace/runs/pure-reject`
  - 需求：红方 1 架战斗机低空突防，仿真 120 秒；
  - `status=failed`、`attempts=0`、`purity.pure=false`；
  - 违规：`behavior_tactic`（`low_alt_penetration`）、`approximated_capability`；
  - 产物只有 `capabilities.json` / `decisions.json` / `laydown.json` / `manifest.json`，没有 `main.txt`。

### GUI

- 原生窗口截图：`workspace/gui-pure-mode.png`；
- 核对：单「生成」按钮、两个互斥复选框、摘要「纯净度」行。

## 边界

- **P0 是零行为纯部署**，不包含“发现后反击、雷达静默”这类 exact 战术；需要基础战术时应另立 P1，而不是放宽 P0。
- 不新增生成链路、不新增 capability、不改变默认 `build` / `laydown` 行为（`pure=False`）。
- 不把概率杀伤改成确定性；P0 只过滤行为与近似能力，不改变现有武器验收口径。
- 自由行为片段仍保留，但只在标准模式且显式勾选时启用；P0 下完全禁用。
- 未新增 gold、未改 Laydown Pass、未重跑幂等审计；本次改动只影响报告与 UI 门禁。
- 未跑 L3 全量；真实引擎验证为两次定向 smoke（1 通过、1 预检拒绝）。

## 回滚

- 回滚点：`ad6d0091`（R9-IADS-P2 文档提交）。
- 实现提交：`e01adaaf`。
- 单提交 revert 即可移除 `purity.py`、`deploy(pure=...)`、CLI `--pure`、GUI 复选框与新增测试；默认链路不受影响。

## 提交

- 实现：`e01adaaf` `feat(阶段47): 增加P0纯净基础想定门禁与GUI三模式`
- 文档：本文件
