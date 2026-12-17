# 阶段 47-Q1：Gold `passed` 评测口径修复 + L3 自由脚本单实例命名纠偏

- 日期：2026-12-18（Asia/Shanghai）
- 分支：`main`
- 基线提交：`17a14c94`（P3-2 文档提交；代码基线 `ca7a2051`）
- 性质：聚焦的基线清零切片（修关账报告记录的两处既有失分 + P3-2 1 处聚合文案）
- 状态：已完成（实现 + 测试 + 真模型/真引擎 + L3 全量回归 + 文档；门禁全绿）

## 目标

1. **Gold `expected_status="passed"` 口径对齐**：修复 `scripts/eval_nlu.py` 中 5 条标注 `passed` 的用例被误落入 unsupported 分支的评测缺陷；在不削弱 `supported` / `approximated` / `unsupported` 既有严苛判定的前提下，要求 `status == "passed"`、`mission_ok` 且全项检查通过；同步 `scripts/merge_nlu_reports.py` 的镜像汇总口径并覆盖合批测试。
2. **L3 自由脚本单实例 `_1` 误写收敛**：针对 `laydown-fire`、`laydown-behavior-close-fire` 中 7B 模型把单实例 `red_fighter` 写成 `red_fighter_1`，增加确定性定向归一化（严格限定单实例与精确引用位置），不放松白名单安全门禁；`check_fragment` 直接调用仍 fail-closed 并给出精准提示。
3. **P3-2 文案修正**：`afsim_lg/acceptance/iads_checks.py` 聚合检查 `IADS 分配` 详情改用实际被分配平台 `_assigned_platform(assignment)`，避免双营最早分配属第二营时错显第一营。

硬约束遵守：未修改 `架构.md`、`基础需求.md`；未改动任何能力 `support_level`；未改 `tests/nlu/gold.json` 标注与能力边界；未 `git push`；未暂存 `workspace/`、`.box-agent/`、`.vscode/`、`.workbuddy-ai/`。

## 改动

### 1. Gold `passed` 评测口径与合批汇总
- `scripts/eval_nlu.py`
  - `_case_ok` 增加 `expected == "passed"` 分支：`result["status"] == "passed"` 且 `bool(result.get("mission_ok"))` 且 `all(check["ok"] for check in result.get("checks", []))`；`supported`/`approximated`/`unsupported` 分支与判定顺序保持不变。
  - `_aggregate` 增加 `passed_cases`、`passed_cases_passed`、`passed_cases_passed_at_k`（仅统计 `expected_status == "passed"`），原有 `supported_cases*`、`approximated_cases_unreported`、`unsupported_cases_silently_passed`、`failed_at_k`、`case_run_pass_rate` 口径不变。
  - `report.md` 增加 `expected=passed` 案例行；`main()` 返回码同时校验 `supported` 与 `passed` 两组是否全部达到 `pass@k`。
- `scripts/merge_nlu_reports.py`
  - `_summary` 镜像新增同名 `passed_cases` / `passed_cases_passed` / `passed_cases_passed_at_k` 字段，与 `eval_nlu._aggregate` 同口径。
- `tests/test_eval_nlu.py`
  - 新增 `passed` 正反例（failed 状态、mission_ok 缺失/False、任一 check 失败、approximated/unsupported 状态均判 False）；
  - 新增混合四类预期（passed/supported/approximated/unsupported）汇总测试，断言 `_summary == _aggregate`、passed 统计字段、静默不支持仍为 0、`failed_at_k` 行为正确。

### 2. L3 自由脚本单实例 `_1` 纠偏
- `afsim_lg/laydown/behavior.py`
  - 新增 `_known_instance_names`、`_single_instance_alias_map`、`normalize_single_instance_aliases(text, laydown)`：
    - 仅当平台 `instance_names(platform) == [platform.name]`（count==1 且真实实例名即原名 `X`）且 `X_1` 不在场景全部已知实例名中时，建立 `X_1 → X` 映射；
    - 仅替换 `edit platform X_1` 块头（`_EDIT_PLATFORM_LINE_RE`）与 `WsfSimulation.FindPlatform("X_1")` / `'X_1'` 精确引用（`_FIND_PLATFORM_CALL_RE`），不改普通变量、自由字符串、槽位名；
    - 多实例平台（`count>1`）不进入映射：基名仍被 `check_fragment` 拒绝、超界 `_3` 仍被拒绝；未声明平台仍严格拒绝。
  - `generate_behavior`、`repair_behavior` 在 `_strip_code_fence` 后、`check_fragment` 前应用该归一化；`generation_attempt.py`（L3 legacy 入口）与 `generation_repair.py`（`repair_behavior` 修复闭环）均经这两个函数，无需各自重复实现。
  - `check_fragment` 保持严格 fail-closed；对未知平台名若命中“单实例 `X` 的 `_1` 误写”则返回精准提示（`X_1 是单实例平台 X 的 _1 误写，请改用 X`）。
  - `BEHAVIOR_SYSTEM` 与 `REPAIR_BEHAVIOR_SYSTEM` 明确区分单实例写原名（禁止 `_1`）与多实例写带序号实例名（禁止基名）。
- `tests/test_behavior.py`
  - 正例：单实例 `red_fighter_1` → `red_fighter`（块头与双/单引号 `FindPlatform`），`generate_behavior` 与 `repair_behavior` 单次调用即返回规范化片段并通过校验；直接 `check_fragment` 仍拒绝且带精准提示；
  - 反例：单实例 `red_fighter_2`、未声明 `ghost_1` 不改写且拒绝；多实例 `red_pair` 的真实 `red_pair_1` 放行、基名与 `red_pair_3` 拒绝且归一化不介入；脚本内 `writeln("red_fighter_1", red_fighter_1)` 等普通字符串/变量不被误改。

### 3. P3-2 聚合文案
- `afsim_lg/acceptance/iads_checks.py`
  - 聚合 `IADS 分配` 成功详情改为 `_assigned_platform(assignment)`；失败文案不变。
- `tests/test_iads_p3_dual_battalion.py`
  - 双营正例断言最早分配属于第二营时详情为 `分配 red_sam_launcher_2 使用 sam`。

## 实测验证（2026-12-18）

| 门禁 | 命令 | 实跑结果 |
|---|---|---|
| import-linter | `.venv\Scripts\lint-imports.exe` | **9 kept, 0 broken**（Analyzed 196 files, 789 dependencies） |
| L2 黄金快照 | `.venv\Scripts\python.exe scripts/update_golden.py` | **34 份快照一致**（0 diff） |
| 幂等审计 | `.venv\Scripts\python.exe scripts/audit_idempotent.py` | **检查 1394 项，失败 0**；报告 `workspace/nlu/20261218-004243-idempotent/report.md` |
| 受影响离线单测 | `.venv\Scripts\pytest.exe tests/test_eval_nlu.py tests/test_behavior.py tests/test_behavior_acceptance.py tests/test_behavior_compiler.py tests/test_iads_p3_dual_battalion.py tests/test_iads_p3_param_multi.py tests/test_iads.py tests/test_iads_nonucav.py -q -m "not engine"` | **263 passed / 7 deselected** |
| 真引擎全量 | `.venv\Scripts\pytest.exe -m engine -q` | **24 passed / 1893 deselected**（收集总数 1917） |
| 5 条 `passed` gold 真模型+真引擎 | `.venv\Scripts\python.exe scripts/eval_nlu.py --case g92-bomber-escort --case g125-wingman-cover --case g134-low-alt-target-variant --case g135-dynamic-sead --case g142-iads-iff-neutral --out workspace/nlu/stage47-q1-passed --run-prefix s47q1` | **5/5 案例 `passed`、`passed_cases=5`、`passed_cases_passed=5`、`passed_cases_passed_at_k=5`、`failed_at_k=[]`**，全项检查 46/46 通过、`mission_ok` 全通过；报告 `workspace/nlu/stage47-q1-passed/report.json` / `report.md` |
| L3 双火控用例复跑 | `.venv\Scripts\python.exe -m afsim_lg.cli regress --case laydown-fire --case laydown-behavior-close-fire` | **2/2 passed（laydown+behavior 2/2）**；生成片段块头均为 `edit platform red_fighter`；报告 `workspace/regressions/20261218-004426/report.json` |
| L3 全量回归 | `.venv\Scripts\python.exe -m afsim_lg.cli regress` | **27/27 passed（pass_rate 1.0）**：laydown 22/22、laydown+behavior 4/4、blueprint 1/1；耗时 423.8s；报告 `workspace/regressions/20261218-004534/report.json` |

## 边界

- 归一化只覆盖单实例 `X` 的 `_1` 别名，且仅作用于 `edit platform` 块头与 `WsfSimulation.FindPlatform` 精确引用；`_2/`_3`、多实例基名、未声明平台仍拒绝，`check_fragment` 直接调用保持 fail-closed。
- 不改 L3 生成模型/参数与行为编译器逻辑，不把行为修复预算或验收条件放宽；若 7B 后续产生其它错误仍按原失败路径处理。
- `expected_status="passed"` 仅对历史 5 条标注生效；未改 `gold.json` 条目、未改能力边界与 `support_level`，未重跑全量 156 条 gold。
- 双营聚合文案修正不改变任何事件判定条件。

## 回滚

- 回滚点：`17a14c94`（P3-2 文档提交；代码基线 `ca7a2051`）。
- 实现提交：`fix(阶段47-Q1): 对齐 gold passed 判定与 L3 单实例 _1 纠偏并修正 IADS 分配文案`（`8b29faf`）。
- 文档提交：`docs(阶段47-Q1): 归档 Q1 切片文档并回填提交号`（单独回填）。
- 回滚方式：反向 `git revert` 两笔提交，或 `git reset --hard 17a14c94`（会同时丢弃本次文档；`workspace/` 报告不入库可保留或手动清理）。

## 附录：给 `架构.md` 的建议 diff（由用户决定是否合入）

> 本次未修改 `架构.md`。建议仅补充评测口径与 L3 行为入口边界：

```diff
--- a/架构及其文档/01-架构与设计/架构.md
+++ b/架构及其文档/01-架构与设计/架构.md
@@
-| 验收 | 契约检查（结构自检）+ 功能检查...+ 行为检查... | 任一检查项 `ok=false` 即 `failed` |
+| 验收 | 契约检查（结构自检）+ 功能检查...+ 行为检查...；L3 自由脚本在 `generate_behavior` / `repair_behavior` 对单实例 `X_1` 做定向归一化（仅块头与 `FindPlatform` 精确引用），`check_fragment` 仍严格 fail-closed | 任一检查项 `ok=false` 即 `failed` |
@@
-| `scripts/eval_nlu.py` | gold 评估：实体/数量/位置/时长/波次与状态统计 |
+| `scripts/eval_nlu.py` | gold 评估：`supported/approximated/unsupported` 与历史 `expected_status="passed"`（要求 `status=passed`、`mission_ok`、全项通过）统计；`merge_nlu_reports._summary` 保持同口径 |
```

> 说明：不改旧数字与历史口述；若需合入由用户维护。
