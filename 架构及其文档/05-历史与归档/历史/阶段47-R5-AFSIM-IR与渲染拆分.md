# 阶段 47 R5：AFSIM IR + 渲染拆分

## 目标

在 `Laydown` 与 AFSIM 文本之间引入不可变中间表示，使单文件和三层蓝图共用同一套结构化节点与精确语法文本岛；保持既有产物字节级不变，并把生成工程的结构校验前移到 IR。

## 改动

- 新增 `afsim_lg/afsim_ir/`：
  - `nodes.py`：`Scenario`、`PlatformType`、`PlatformInstance`、`Component`、`TextBlock`、`BlueprintFile` 等冻结 dataclass；
  - `parse.py`：从平台类型块提取内联组件定义；
  - `serialize_single.py` / `serialize_blueprint.py`：两种序列化入口；
  - `validate.py`：类型引用、重复名称、派生基类型、实例内组件、内置类别等结构校验；
  - `GeneratedFiles` 保持原 `dict[str, str]` 契约，同时携带 IR。
- 将 2402 行 `laydown/render.py` 拆到 `laydown/build_ir/{common,globals,platforms,weapons,sensors,space}.py`；`render.py` 压至 **123 行**兼容壳，默认执行 `serialize_single(build_ir(laydown))`。
- `blueprint/catalog.py` 直接生成 IR `Component`，组件 key 保持旧指纹，同 key 文本冲突仍 fail closed；`blueprint/compose.py` 默认将旧装配结果构建为蓝图 IR，再走 `serialize_blueprint`。
- `config.py` 新增 `AFSIM_RENDER=ir|legacy`，非法值立即失败；单文件与蓝图可同时回退旧文本序列化。
- `build.py::_attempt` 与 `scripts/update_golden.py` 对带 IR 的生成工程先跑 `validate_ir`，行为片段和客户手写文件仍走原文本 statics。
- 新增 `tests/test_afsim_ir.py`，覆盖不可变性、单文件/蓝图字节等价、legacy 回退、组件指纹和结构校验。
- 附带最小修复：`_apply_roles` 在空中平台 `role` 为空时，按装备/名称回填 `jammer→ew_aircraft`、`fighter/plane→fighter`，解决既有 `laydown-radar-jam` 数量分方失败。

## 验证

- `pytest -q`：**787 passed**（L1 757 / L2 24 / engine 6）。
- L2 黄金快照：**22 份输入全部一致，0 diff**；golden **24 passed**。路线图旧稿“24 份快照”已按实际 fixture 数修正。
- 新旧序列化对照：单文件与蓝图均由测试逐文件/逐字节比对旧路径，结果一致。
- 归一化幂等审计：**814/814**，报告 `workspace/nlu/20261129-234255-idempotent/report.md`。
- import-linter：**4 kept / 0 broken**。
- L3 真引擎回归：最终全量 **24/25**，20/20 laydown、3/4 laydown+behavior、1/1 blueprint；唯一失败 `laydown-wingman-cover` 为僚机间距 61 km > 50 km 的模型几何波动，mission 成功，单例复跑 **1/1**。此前 `laydown-radar-jam` 空角色问题已在同轮全量通过。报告 `workspace/regressions/20261129-234237/report.md`、`workspace/regressions/r5-wingman-recheck/report.md`、`workspace/regressions/r5-radar-jam-fixed/report.md`。
- 单文件与蓝图 `laydown-model` 事件统计一致：detections **8**、fires **0**、hits **0**、kills **0**、messages **1914**。
- 受影响 gold 子集：**5/5**（g06/g107/g122/g132/g133），supported 项覆盖率 **1.0**，报告 `workspace/nlu/r5-affected/report.md`。

## 边界

- 不新增组件、装备、能力级别、射表或仿真行为；不改 `Laydown` schema、Pass 顺序、行为词库和验收阈值。
- AFSIM 复杂语法保留为不可变文本岛；结构化节点承担类型/实例/组件引用、指纹和校验职责，序列化不反向读取 `Laydown`。
- 生成工程走 IR 校验；行为片段、客户整体替换和派生文件仍走文本 statics，避免把外部语法错误隐藏进 IR。
- `AFSIM_RENDER=legacy` 至少保留一个阶段；默认 `ir`。
- `架构.md` 由用户维护，本切片只提供增量 diff。

## 回退

设置 `AFSIM_RENDER=legacy` 可同时回退单文件与蓝图序列化；也可按 R5 提交整体 revert。无持久数据迁移，黄金快照未更新。

## 提交

- R5 AFSIM IR + 渲染拆分：`7e511775`。

## 附录：`架构.md` R5 增量 diff

```diff
--- a/架构.md
+++ b/架构.md
@@
-│  ├─ render.py               单文件确定性渲染：mover、传感器、干扰、数据链、火力
+│  ├─ render.py               单文件渲染兼容壳：serialize_single(build_ir(laydown))
+│  ├─ build_ir/               Laydown → 不可变 AFSIM IR（公共/平台/火力/传感器/太空）
+│  ├─ afsim_ir/               不可变 IR、单文件/蓝图序列化与结构校验
@@
-| 渲染 | 单文件链路 `render.py` 按 `side × domain × 机型 × 装备组合 × 火力参数` 复用 `platform_type`；蓝图链路 `compose.py` 各自组织 globals/components/main | 同一 Laydown 两条文本链路由测试固定快照保护 |
+| 渲染 | `build_ir` 生成不可变 IR；`serialize_single` 与 `serialize_blueprint` 分别序列化单文件和三层蓝图；`catalog.py` 生成 IR Component 指纹 | `validate_ir` 校验生成结构，行为/客户文件仍走文本 statics；`AFSIM_RENDER=legacy` 可回退 |
```
