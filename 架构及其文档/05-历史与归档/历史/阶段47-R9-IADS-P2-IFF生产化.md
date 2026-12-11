# 阶段 47 R9-IADS-P2：IFF 生产化（hostiles-only）

## 目标

把 IFF P0 探针结论落成生产行为，同时守住“探针没证实的语义不升级”的边界：

1. 需求显式写“敌我识别 / IFF / 中立”且给出绿方中立无人机时，生成官方 `iff_mapping`（链阵营 friend、敌方目标 foe、绿方 neutral），BM 权限保持官方 hostiles-only；
2. 新增中立 UCAV 作为负向验收对象：必须被 IADS 雷达跟踪（负向判定要有意义），且不得出现 BM 分配或发射；
3. 只写 IFF 但不给非敌对目标时，链照常生成，但明确报告“未提供非敌对目标，IFF 过滤无法验证”，不再沿用“P1 未验证”的旧理由。

IFF 整体仍保持 `approximated`：友方/中立实弹权限与 unknown 目标未证实；2026-12-01 用户决定严格范围暂不升级为 `supported`。

## 支持范围

示例需求：

> 红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；蓝方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；仿真 1800 秒。

判定规则：

- 中立目标只认**绿方**或**未标阵营但同句写“中立”**的无人机（未标阵营时按绿方落位）；
- 白方属于 unknown，探针未证实，不按中立处理；
- 敌方目标取第一个“非中立、非本链阵营”的无人机，绿方写在前面也不会被误当交战目标；
- 没有 IFF 写法时保持 P1 行为（取首个无人机，不生成映射）。

## 改动

### 需求事实与能力边界

- `domain/requirement/model.py`：`IadsFact` 增加 `neutral_side`。
- `domain/requirement/extract_iads.py`：新增 `_IFF_NEUTRAL_RE`、`_select_targets()`；IFF 写法下区分敌方与中立目标，并保留旧口径回退。
- `domain/requirement/extract_capability.py`：`iads_iff` 近似理由按“有/无中立目标”分支；状态仍为 `approximated`，不扩大边界。

### Schema 与归一化

- `laydown/schema.py`：`IadsChainSpec` 增加 `iff`、`neutral_target`，二者必须成对；`Laydown` 校验中立目标存在、与链和目标都不同阵营；重复实例名重映射覆盖 `neutral_target`。
- `domain/rules/iads.py`：`_ensure_ucav()` 统一敌方/中立靶机生成；中立 UCAV 用 34000 ft、靶路南偏 0.15°（约 16 km），避免与敌方靶机同点起飞被「初始间距」判重叠；`_apply_iads_chain_spec` 写入 `iff/neutral_target` 并同步清理成员全为 IADS 平台的 derived 组/网。
- `domain/rules/entities.py`：通用实体投影排除中立目标。

### 组件与 IR

- `laydown/build_ir/iads.py`：`_iff_mapping()` 输出官方映射；`iads_instances()` 渲染中立 UCAV；`iads_platform_names()` 排除中立目标；`iads_globals(laydown)` 接入映射块。
- `laydown/build_ir/globals.py`：调用点传入 `laydown`。
- `blueprint/compose.py`：拒蓝图文案去掉 P1 字样（IFF 链同样只支持单文件）。

### 事件与验收

- `acceptance/iads_checks.py`：对 `iff` 链新增两项检查——「IADS IFF 中立目标可见」（中立目标被预警/搜索/跟踪雷达跟踪）与「IADS IFF 中立目标不交战」（0 BM 分配、0 发射）。

### 测试与语料

- `tests/test_iads.py`：新增 14 条用例，覆盖抽取、顺序颠倒、同阵营中立被忽略、无中立目标理由、管线与幂等、渲染映射、Schema 成对/阵营校验、负向验收通过与两类失败。
- `tests/test_capability.py`、`tests/test_laydown_v2.py`：gold 边界计数 36→37、L2 fixture 数 23→24。
- `afsim_lg/regression.py`：新增 L3 `laydown-iads-iff`（`expected_status=approximated`，`bm_assignments_min=1`、`fires_min=1`）。
- gold：新增 `g142-iads-iff-neutral`；更新 `g139-iads-iff` 备注（无中立目标 → 过滤无法验证）。
- L2：新增 `tests/golden/fixtures/laydown-iads-iff.json` 与快照，输入 23→24 份；fixture 取自 `workspace/runs/regress-20261201-131115-laydown-iads-iff/laydown.json`。

## 验证

### 真实引擎（L3 `laydown-iads-iff`，最终代码 3/3）

- 三次独立运行全部达标：`workspace/regressions/20261201-131115`、`20261201-131134`、`20261201-131155`。
- 以 `20261201-131115` 为例：`mission_ok=true`，1800 s；`BM_ASSIGNMENT_CREATION=3` 全部指向蓝方目标，绿方中立目标 0 分配、0 发射；`WEAPON_FIRED=2`、`WEAPON_HIT=1`、`MISSED=0`。
- 中立目标被 `red_ew_radar` 跟踪（「IADS IFF 中立目标可见」通过），「IADS IFF 中立目标不交战」通过；完整链的传感→cue→分配→Wilco/Firing→开火请求→发射→终端检查全部通过。
- 唯一失败检查是预期内的「能力边界」（`iads_iff` 近似），按 `expected_status=approximated` 口径通过。

> 初版实现曾因敌方与中立 UCAV 共用航路起点被判「初始间距 0 km，已重叠」（`workspace/regressions/20261201-130544`）；给中立靶路加南向偏移后修复，该次失败不计入门禁。

### gold 子集（g136–g142，7 条）

- 报告 `workspace/nlu/r9-p2-iads-subset/report.json`：**7/7 达标**；supported 3/3；approximated 2 条且未报告数 0；unsupported 2 条且静默通过 0；实体/数量 **36/36**、位置 **5/5**、阵营 **7/7**。
- 未重跑 142 条全量；最近全量仍为 R9-IADS-P1 的 **139/141**。

### 门禁

- `pytest -q`：**878 passed**。
- L2：**24 份输入一致，0 diff；26 passed**（现有 23 份快照 0 变化，新增 1 份 IFF 快照）。
- 归一化幂等：**936/936**。
- import-linter：**4 kept / 0 broken**。
- L3 全量：**27/27**（26 条既有 + `laydown-iads-iff`），首轮通过，报告 `workspace/regressions/20261201-131436`。

## 附带修复

通用实体投影在 IADS Pass 之前执行；若模型给 UAV 挂了 `comm`/编制，会留下成员全是 IADS 平台的 derived 组/网（P1 的 `blue_network` 即同源）。P2 在 `_apply_iads_chain_spec` 内把“成员全在 `iads_names` 内”的 derived 组/网一并清掉，`manifest.entity_summary` 与实际链一致，二次归一化收敛。该修复只影响 IADS 链内实体，不改渲染与验收。

## 边界

- `supported` 仍只覆盖显式六节点、单目标、官方 UCAV 几何、固定处理器参数和 Pk=0.7 的模板。
- IFF 只生产 **hostiles-only + 显式中立目标负向验收**；友方/中立实弹权限、unknown IFF、多目标、多营、分布式 C2 均不在支持范围，多目标/多营仍为 `unsupported`。
- IFF 写法整体保持 `approximated`；2026-12-01 用户决定严格范围暂不升级为 `supported`，保持近似。
- 中立靶路是固定模板（34000 ft、东—西 400 km、南偏 0.15°），不参数化距离/方位，不从需求推导。
- 不生成蓝图链路；不新增 `Equipment` 族；不把 IADS/IFF 字段暴露给模型。

## 回滚

- 回滚点：`4ddd2804`（IFF P0 文档提交）。
- 实现提交：`d6f07c49`。
- 单提交 revert 即可移除 IFF 生产链、L2 第 24 份 fixture/快照与 gold `g142`；非 IFF 场景的渲染与既有 23 份快照不受影响。

## 附录：`架构.md` 增量 diff

```diff
+│  ├─ domain/requirement/extract_iads.py   显式 IADS 单链事实（含 IFF 中立目标）
  │  ├─ domain/rules/iads.py                  第 38 个 Pass：IADS 链、指挥组/网/任务
+│  │                                          （P2：中立 UCAV 与 derived 实体清理）
  │  ├─ catalog/components/iads.py            官方 IADS C2 处理器组件
  │  ├─ laydown/build_ir/iads.py              IADS 全局定义/平台类型/实例
+│  │                                          （P2：iff_mapping 与中立靶机实例）
  │  └─ acceptance/iads_checks.py             BM 传感→分配→发射→终端验收
+│                                             （P2：IFF 中立目标可见/不交战）
  │
  | 归一化 | 38 个显式 Pass；末尾在通用实体投影后生成 IADS 单链 |
-| 部署结构 | MissionSpec 增加可选 IadsChainSpec；仍不开放给模型 |
+| 部署结构 | MissionSpec 增加可选 IadsChainSpec（P2 增加 iff/neutral_target）；仍不开放给模型 |
  | 组件 | 新增 IADS 处理器族，evidence 指向 R9-IADS-P0 探针 |
-| 验收 | 部署态新增 IADS 事件因果检查；L3 增 laydown-iads-chain |
+| 验收 | 部署态新增 IADS 事件因果检查与 IFF 负向检查；L3 增 laydown-iads-chain/laydown-iads-iff |
```
