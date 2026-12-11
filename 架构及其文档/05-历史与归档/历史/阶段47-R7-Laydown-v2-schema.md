# 阶段 47 R7：Laydown v2 schema

## 目标

把 `Laydown` 升级为 v2，在保持“唯一场景事实源”和旧 v1 输入兼容的前提下，增加域判别平台、组件变体引用和一等关系实体。本期只扩展结构表达力，不新增想定能力或 AFSIM 行为。

## 改动

### Schema 与迁移

- `afsim_lg/__init__.py`：`SCHEMA_VERSION = 2`。
- `afsim_lg/laydown/schema.py`：
  - `PlatformSpec` 保留旧构造入口，按 `domain` 分派到 `AirPlatformSpec`、`GroundPlatformSpec`、`SurfacePlatformSpec`、`SubsurfacePlatformSpec`、`SpacePlatformSpec`；`Laydown.platforms` 使用 discriminated union。
  - 公共字段保留在基类；`WaveFields`、`WeaponLoadout` 由域模型继承，`GroundOrgFields` 仅 ground，`SpaceFields` 仅 space。平台变更域时自动重分类，旧规则读取不适用域字段时得到 v1 默认值。
  - 新增 `ComponentRef(family, variant?, params?)`。纯 family 仍序列化为字符串，显式 variant/params 序列化为对象；按 family 去重，保留旧字符串比较、集合和拼接语义。
  - 新增 `GroupSpec`、`NetworkSpec`、`AreaSpec`、`MissionSpec`，覆盖成员、长机/指挥官、队形、间距、圆/多边形区域、执行者、目标和时间窗；校验成员引用、leader/commander 归属、任务窗口和区域引用。
  - 新增 `migrate_v1_to_v2()` 与 `export_v1_subset()`。v1/v2 可读，未来版本拒绝；v1 平台缺省补 `domain=air`，装备字符串规范为 `ComponentRef`。
  - 新增 `model_input_json_schema()`：模型仍看到 v1 平铺字段，`domain` 五选一且默认 `air`，装备只用字符串枚举；不暴露 schema 版本和新实体定义。

### 组件引用接线

- `afsim_lg/laydown/build_ir/common.py`：新增组件引用解析、注册表变体构建和显式组件指纹；未知变体、family/域不匹配、非法参数失败关闭。
- `afsim_lg/laydown/build_ir/platforms.py`、`afsim_lg/blueprint/compose.py`、`afsim_lg/blueprint/catalog.py`：单文件与蓝图统一按 `ComponentRef` 选择 R6 注册表定义。显式 params 覆盖生成参数；行为通道启用时，`reports_side`、`initially_on`、`auto_start`、`cooperative` 由行为编译器优先注入。
- 显式 variant/params 进入 `platform_type` 指纹，防止不同组件体共用类型；纯 family 路径保持旧字节输出。
- `commander=true` 但未显式挂 `comm` 的旧平台继续走默认 comm 组件。

### v2 关系实体投影

- 新增 `afsim_lg/domain/rules/entities.py` 和 `laydown/pipeline.py` 第 37 个 Pass `project_v2_entities`：
  - 多实例编队和 `member_roles` → derived group；
  - `comm/commander` → derived datalink network；
  - 有明确巡逻事实且航路闭环 → derived patrol polygon area；
  - missions 只接受显式输入，作为 R9 挂载点。
- 显式实体保留，derived 实体每次重建；重复执行幂等。新实体本期不参与 AFSIM 渲染。

### 运行期与兼容

- `afsim_lg/laydown/build.py`：manifest 新增 `laydown_summary`，记录 schema 版本和四类实体数量。
- `afsim_lg/ui.py`：摘要新增“Schema / 实体”。
- `afsim_lg/laydown/repair.py`：补丁字段校验覆盖五域字段全集，修复提示改用 v1 子集。
- `scripts/compare_model_port.py`：旧输出按迁移后的 v1 投影比较。
- `afsim_lg/contract.py`：manifest 显式接受版本 1/2，拒绝未来版本。
- 同步 `Doc/部署态JSON字段手册.md`、`Doc/当前能力边界.md`、阶段 47 交接版和 README。

### 附带修复

- gold `g83-attack-helicopter` 暴露 R6 注册表把 `atgm` 可用域误标为仅 `ground`。按既有阶段 36 武装直升机对地武器证据补为 `air/ground`，并补注册表契约断言。没有新增组件、装备或能力级别。

## 验证

- `pytest -q`：**806 passed**（L1 776 / L2 24 / engine 6）。
- L2 黄金快照：**22 份输入全部一致，0 diff**；golden **24 passed**。快照仅有意更新 `contract.schema_version: 1 → 2`，工程文本、statics、checks 不变。
- v1 迁移审计：22 份黄金输入全部通过 `v1 → v2 → 导出 v1 子集` 规范化幂等检查。
- 归一化幂等审计：**836/836**，报告 `workspace/nlu/r7-idempotent/report.md`。
- import-linter：**4 kept / 0 broken**。
- L3 真引擎回归：**25/25**（laydown 20/20、laydown+behavior 4/4、blueprint 1/1），报告 `workspace/regressions/r7/report.md`。
- 旧模型回放：以 R7 前 HEAD 生成的当前 v1 基线回放同一批 12 条旧输出，**12/12 逐字段一致**，JSON/schema 失败均为 0；报告 `workspace/nlu/r7-model-port-current/report.md`。
- gold 全量分四批执行并合并：**134/135**，supported **102/103**，项覆盖率 **0.993**，approximated 未报告 **0**，unsupported 静默通过 **0**；报告 `workspace/nlu/r7-gold-final/report.json`。
  - `g83-attack-helicopter` 首次因 atgm 域元数据失败，修复后单例复跑通过，见 `workspace/nlu/r7-g83-recheck/report.json`。
  - `g113-missile-boats` 首次交战事件为 0，单例复跑通过。
  - 唯一剩余 `g122-mid-speed-mach` 在模型 JSON 解析阶段截断，未进入渲染；单例复跑仍截断，见 `workspace/nlu/r7-g113-g122-recheck/report.json`。属于既有外部模型失败，不以降低门禁或重跑全量的方式掩盖。

## 边界

- 不新增角色、装备族、组件变体、能力级别、射表或仿真行为。
- `groups/networks/areas/missions` 是结构事实和后续挂载点；本期不把关系实体编译成新 AFSIM 行为，不开放给模型直接填写。
- `atgm` 域元数据修正只是对齐既有空中武装直升机能力，不扩大对外支持范围。
- 显式组件变体必须来自 R6 注册表；未知变体、域不符或参数非法失败关闭。
- v1 导出是旧字段子集，不包含 v2 关系实体；显式组件变体无法压成旧字符串，保留兼容对象。
- `架构.md` 由用户维护，本切片只提供增量 diff。

## 回滚

- 代码与测试为一个实现提交，本阶段文档及提交号回填为后续文档提交。
- 实现内保留 v1/v2 读取和 v1 子集导出。整体回滚前先用 `export_v1_subset()` 转存 v2 运行产物，再 revert 实现提交。
- 无数据库迁移；黄金输入未重写，快照只更新契约版本号。

## 提交

- R7 Laydown v2 schema：`7c780e86`。

## 附录：`架构.md` R7 增量 diff

```diff
--- a/架构.md
+++ b/架构.md
@@
+│  ├─ laydown/schema.py           Laydown v2：五域 tagged union / ComponentRef / 关系实体 / v1 迁移
+│  ├─ domain/rules/entities.py    既有事实 → groups / networks / areas 的确定性投影
@@
-| 归一化 | 36 个显式 Pass，只读 RequirementSpec |
+| 归一化 | 37 个显式 Pass，只读 RequirementSpec；末尾投影 v2 关系实体 |
@@
-| 装备 | schema.py 的 Equipment 枚举 → 模板 |
+| 装备 | ComponentRef(family/variant/params) → R6 注册表；纯 family 保持旧字符串路径 |
@@
-| 部署结构 | Laydown v1：平台 / 航路 / 装备 / 波次 / 编制 |
+| 部署结构 | Laydown v2：域判别平台 + ComponentRef + groups/networks/areas/missions；v1 自动迁移 |
@@
+| 报告审计 | manifest.laydown_summary 与 GUI 摘要展示 schema 版本和四类实体数量 |
```
