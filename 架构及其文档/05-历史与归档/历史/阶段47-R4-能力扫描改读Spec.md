# 阶段 47 R4：能力扫描改读 RequirementSpec

## 目标

把能力边界从“`capability.py` 重新解析需求原文”改为“需求层抽取 `CapabilityFlagFact`，能力层只做级别与理由映射”。保持现有 hard / soft / approximated 判定、AFSIM 侧证据和报告结构完全不变。

## 改动

- 新增 `domain/requirement/extract_capability.py`，迁移能力匹配正则及间瞄/火箭炮/迫击炮/高炮/反坦克/弹道射程、轨道、编制、EMCON 等动态事实抽取。
- `CapabilityFlagFact` 增加可选 `text` 与 `afsim_side`：保留混编编制原文去空白后的展示文本，以及 TLE 缺行时原有的 `afsim_side=unknown` 细节。
- `extract_requirement_spec` 先抽取能力事实，再复用同一列表计算 `platform_count_hint`；`raw.extract_platform_count_hint` 不再反向调用 `capability.scan`。
- `laydown/capability.py` 的 `scan(spec)` 只读 `spec.capability_flags`，按类别映射 hard / soft / none 和 AFSIM 侧证据；字符串入口仅保留给 legacy 调用与既有测试。
- `deploy` 先用能力事实构造能力专用 Spec 做硬拦预检，保留“硬拦先于完整 Spec 抽取”；非硬拦需求抽取完整 Spec 后再次调用 `scan(spec)` 生成最终能力报告。
- 新增测试覆盖：32 条边界 gold 状态一致、扫描不读取 `spec.raw`、抽取层不反向调用 `scan`、硬拦预检消费 Spec、TLE 的 `afsim_side` 细节。

## 验证

- `pytest -q`：**780 passed**（L1 750 / L2 24 / engine 6）。
- L2 黄金快照：**22 份一致，0 diff**；pytest golden **24 passed**。
- 归一化幂等审计：**814/814**，报告 `workspace/nlu/20261129-223402-idempotent/report.md`。
- import-linter：**4 kept / 0 broken**。
- 新旧扫描器逐项比对：全部 **135/135** gold 的 `capabilities.as_dict()` 完全一致，**0 mismatch**。
- Spec 分类指标对比：`r1_metrics_passed=True`，entities 100.00%/99.15%、positions 67.86%/64.41%、duration 98.52%/98.52%、sides 100%/100%；`needs_fix` 状态与 R3 基线完全相同（119/121，3 条既有待人工归因），无新增差异。报告 `workspace/spec/r4-final/report.md`。
- L3 真引擎回归：首次 **24/25**，唯一失败 `laydown-radar-jam` 为既有模型波动（`role=null` 导致数量分方检查失败，mission 成功）；单例复跑 **1/1**、确定性检查 **20/20**。报告 `workspace/regressions/20261129-223427/report.md`、`workspace/regressions/r4-radar-jam-recheck/report.md`。
- 边界 gold 子集：**32/32 符合预期**；approximated 未报告 **0**、unsupported 静默通过 **0**。报告 `workspace/nlu/r4-boundary/report.md`。
- 当前 gold 实测为 18 条 unsupported、14 条 approximated；路线图旧稿“19 条 unsupported”已按当前 `tests/nlu/gold.json` 修正。

## 边界

- 不改变任何能力的 support_level、hard/soft/approximated 级别或 AFSIM 侧证据。
- 不改 `Laydown` schema、渲染器、行为编译器、提示词或模型后端。
- `spec.residual` 仍由行为残差审计消费；R4 不从“未分类残差”自行发明新的能力级别，避免边界外扩。
- 硬拦仍在完整 Spec 抽取前返回；空间站等无可解析单位的边界外需求不会丢失 unsupported 理由。
- `scan(str)` 仅为 legacy 与既有测试入口；生产 `deploy` 传给 `scan` 的都是 `RequirementSpec`。
- `架构.md` 由用户维护，本切片只提供增量 diff。

## 回退

直接 revert R4 提交即可；改动仅涉及代码与文档，无持久数据迁移。能力事实抽取为确定性逻辑，旧扫描行为已通过 135 条 gold 逐项等价复核。

## 提交

- R4 能力扫描改读 Spec：`89a75dc8`。

## 附录：`架构.md` R4 增量 diff

```diff
--- a/架构.md
+++ b/架构.md
@@
-│  ├─ capability.py          需求能力边界扫描：硬拦/软拦/近似
+│  ├─ capability.py          Spec 能力边界判定：级别映射与报告
@@
-| 能力边界 | `capability.scan` 识别编制、火力、空间轨道、声呐、区域尺寸、队形、否定与指代等边界；结果写 `capabilities.json` 与 `manifest.capabilities`（含 `blocking{hard,soft}`） | 硬拦在解析前直接失败；软拦继续生成但整体记 `unsupported`；`approximated` 生成后追加能力边界检查并判失败；三者都不进入修复轮。具体范围以 `Doc/当前能力边界.md` 为准 |
+| 能力边界 | `domain/requirement/extract_capability.py` 从原文抽取 `CapabilityFlagFact`；`capability.scan(spec)` 只做 hard/soft/approximated 与 AFSIM 侧证据映射，结果写 `capabilities.json` 与 `manifest.capabilities` | 能力专用 Spec 先做硬拦预检；非硬拦需求用完整 Spec 生成最终报告。软拦继续生成但整体记 `unsupported`；`approximated` 生成后追加能力边界检查并判失败；三者都不进入修复轮 |
```
