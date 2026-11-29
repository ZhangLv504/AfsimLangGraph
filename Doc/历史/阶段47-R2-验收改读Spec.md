# 阶段 47 R2：验收层改读 RequirementSpec

## 目标

打破“生成与验收共用同一套原文正则”的自证循环：需求类验收只读 R1 的 `RequirementSpec`，部署态契约仍由 `Laydown` 派生，两者独立对照。

## 改动

- `acceptance/requirement_checks.py`、`geometry_checks.py`、`sequence_checks.py` 的签名改为接收 `RequirementSpec`，内部不再读取需求原文或导入 `domain.rules`。
- 新增 `acceptance/spec_utils.py`，集中验收层纯几何与装备策略，避免继续依赖领域规则。
- `acceptance/function_checks.py` 同步改用 `spec_utils`，满足整个 `acceptance` 包的新导入契约。
- `deploy` 在解析前抽取一次 Spec 并传入每次 `_attempt`；抽取失败会显式增加「需求事实抽取」失败检查，不静默跳过验收。
- 新增 `AFSIM_CHECKS=legacy` 回退；R2 前的三个验收模块保存在 `acceptance_legacy/`。
- `config.py` 增加 `checks_mode`，`pyproject.toml` 增加“验收层不得依赖领域规则”契约。
- `scripts/update_golden.py` 与现有验收测试改为先构造 Spec 再调用检查。
- 新增 `tests/test_spec_acceptance.py`：16 个错误部署用例 + 1 个 legacy 回退用例 + 1 个抽取错误稳定码测试 + 1 个否定交战/导弹语境测试。

## 验证

- `pytest -q`：**631 passed in 8.89s**；独立验收测试 **19 passed**。
- L2 黄金快照：渲染文件与契约 **0 diff**；8 个用例的确定性检查发生有意变化，逐条归因如下，已用 `--write` 更新并复核 0 diff。差异证据：`workspace/tmp/r2-l2.diff`。

| 用例 | 变化 | 归因 |
|---|---|---|
| `laydown-model` | 新增「需求数量（分方）」通过 | Spec 补齐旧规则漏掉的单位数量；Spec 更完整 |
| `laydown-rocket` | 分方数量 1→2；新增「需求装备」通过 | Spec 同时识别火箭炮与指挥所，并识别火箭炮装备；Spec 更完整 |
| `laydown-arm` | 新增分方数量检查通过 | Spec 补齐旧规则漏掉的单位；Spec 更完整 |
| `laydown-tbm` | 分方数量 1→2 | Spec 补齐发射车与指挥所数量；Spec 更完整 |
| `laydown-ground-fire` | 分方数量 1→2 | Spec 补齐火力单位与指挥所数量；Spec 更完整 |
| `laydown-station` | 分方数量 1→2；新增装备检查通过 | Spec 识别电子对抗站装备与预警机数量；Spec 更完整 |
| `laydown-orbit` | 新增分方数量检查通过 | Spec 补齐卫星与地面站数量；Spec 更完整 |
| `blueprint-model` | 新增分方数量检查通过 | Spec 补齐旧规则漏掉的单位；Spec 更完整 |

- 归一化幂等审计：**814/814**（`workspace/nlu/20261129-112939-idempotent/report.md`）。
- import-linter：**3 kept / 0 broken**。
- R1 Spec 对比复核：`workspace/spec/r2-final2/report.md`，entities 仍为 **119/121**，`r1_metrics_passed=True`。
- L3 部署态回归：首次 **24/25**，Spec 抓住主链仍输出的旧 `jammer` 角色键；验收层补充 `jammer → ew_aircraft` 别名映射后复跑 **25/25**（laydown 20 / laydown+behavior 4 / blueprint 1），321.7 s；报告 `workspace/regressions/20261129-110952/report.md`。
- 受影响 gold 子集：**20/20 符合预期**；supported **17/17**、approximated 未报告 **0**、unsupported 静默通过 **0**，supported 项覆盖率 **1.0**；报告 `workspace/nlu/r2-subset-final/report.md`。

## 边界

- 本 slice 只改验收输入与回退开关，不改归一化 Pass、提示词、能力 support_level 或 `Laydown` schema。
- Spec 的确定性抽取仍复用 R1 的现行规则口径；R2 强制验收层不依赖 `domain.rules`，抽取正则的彻底迁出由 R3/R4 完成。
- 功能、效果、通信链路与行为因果验收仍消费原有证据；R2 只切换需求解释信源。
- `AFSIM_CHECKS=legacy` 保留一个阶段；默认 `spec`。
- `架构.md` 仍由用户维护，本 slice 只提供增量 diff。

## 回退

设置 `AFSIM_CHECKS=legacy` 可立即回退原文验收；代码层也可 `git revert <R2 提交号>`。

## 提交

- R2 验收改读 Spec：`554df726`。
- 提交号回填提交：见 `git log`。

## 附录：`架构.md` R2 增量 diff

先保存下方 diff 为 `.patch` 文件，再执行 `git apply --check <文件>` 与 `git apply <文件>`。本次已用 `workspace/tmp/r2-architecture.diff` 校验通过。

```diff
--- a/架构.md
+++ b/架构.md
@@ -38,8 +38,14 @@
 │  ├─ regression.py             端到端回归集与报告（22 条，三类 route）
 │  ├─ router.py                 需求路由：纯态势 or 态势 + 行为片段
 │  ├─ missile_probe.py          受控场景测导弹末端精度（PCA / 命中 / 毁伤）
-│  ├─ acceptance/
-│  │  └─ checks.py              契约检查、事件证据与多层验收
+│  ├─ acceptance/               Spec 驱动验收
+│  │  ├─ checks.py              契约检查、事件证据与多层验收
+│  │  ├─ requirement_checks.py  数量、编制、装备与变速检查
+│  │  ├─ geometry_checks.py     几何与海陆位置检查
+│  │  ├─ function_checks.py     装备功能、效果与通信链路检查
+│  │  ├─ sequence_checks.py     行为片段与事件顺序检查
+│  │  └─ spec_utils.py          验收纯几何与装备策略
+│  ├─ acceptance_legacy/         AFSIM_CHECKS=legacy 回退实现
 │  ├─ issues.py                 稳定错误码、路径与 RetryPolicy 修复分流
 │  ├─ domain/
 │  │  ├─ requirement.py          影子需求事实：原文单位、数量与代码定位来源
@@ -180,7 +186,7 @@
 | 行为层 | 模型只写 `edit platform` 片段；校验平台名（含多平台实例名）、`PLATFORM.Xxx()` 与变量方法白名单、禁止重写工程；通过后插到 `event_output` 之前 | 片段不合规重试 3 次，仍失败则「行为片段」检查项记失败 |
 | 静态检查 | 4 项：平台类型引用、组件类型引用（含派生，按列首位置判定定义）、官方内置类型/类别、实例内不得定义组件 | 不启动 `mission.exe` |
 | 运行 | 在 `run_dir` 里执行 `mission.exe`，超时 300 秒；`output/events.evt` 是验收唯一事实来源 | 退出码、`ERROR/FATAL` 行、超时都影响结果 |
-| 验收 | 契约检查（结构自检）+ 功能检查（探测/干扰/通信/火力）+ 需求原文检查（阵营/装备/数量/机型/探测距离/弹量/射程/批次/时长/朝向）+ 装备适配与超需求 + 海陆位置 + 几何与编队（间距/方位/展开/不重叠）+ 效果（J/S ≥ 10 dB）+ 时序（首次事件顺序）+ 行为检查；蓝图链路可挂 `check_patch` 降级客户组件相关项 | 任一项 `ok=false` 即 `failed`；`parse_error` 非空同样不得通过 |
+| 验收 | 契约检查（结构自检）+ 功能检查（探测/干扰/通信/火力）+ RequirementSpec 检查（阵营/装备/数量/机型/探测距离/弹量/射程/批次/时长/朝向）+ 装备适配与超需求 + 海陆位置 + 几何与编队 + 效果 + 时序 + 行为检查；`AFSIM_CHECKS=legacy` 可回退原文验收 | 任一项 `ok=false` 即 `failed`；`parse_error` 非空同样不得通过 |
 | 修复轮 | 首次验收失败且问题在部署结构时，把 mission 报错、未通过检查、事件时间线回灌模型；先出块级补丁（`ops/remove/laydown`），补丁不成立才整份重写 | 修正结果不合法、仍有语义问题或再次失败时保持原判；记录在 `manifest.repairs` |
 | 落盘 | `laydown.json`、`capabilities.json`、`main.txt`、`mission_stdout.log`、`manifest.json`；发生修复时另留 `laydown.attemptN.json` / `main.attemptN.txt` | — |
 

```
