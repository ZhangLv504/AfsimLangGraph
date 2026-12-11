# 阶段 47：AAM-01 角色空空导弹策略

## 目标

修掉 `测试想定.md` 第二组 2-14 / 2-29 的阻塞点：需求写“发现目标后迎击”，模型没给战斗机挂导弹，行为编译器只能 fail-closed。策略按用户 2026-12-01 决策采用 **V1 需求门控**，暂不新增 `attacker` 角色。

## 三档策略

| 档位 | 语义 | 角色 |
|---|---|---|
| `default` | 角色默认装备里就有 aam，但纯部署需求仍按“未提及”裁掉 | `fighter` |
| `explicit` | 默认不挂，需求要求火力时按域兜底补 | `ew_aircraft`、`helicopter` |
| `never` | 永不补；模型误配的 aam 移除；空战 `engage_target` 交行为编译器 fail-closed | `awacs / bomber / uav / tanker / transport / recon_aircraft / asw_aircraft`、全部非空中角色、未知角色 |

“需求要求火力”的词表新增 `迎击 / 拦截 / 抗击 / 空对空`：没有这几个词时，`fighter` 的默认 aam 仍会被 `_prune_equipment` 当作“需求未提及”裁掉，纯巡逻场景产物不变。

`never` 档的唯一例外是需求显式点名“空空导弹 / 空对空导弹”：此时保留并写 `auto_notes`，避免把用户明确要求的挂载静默删除。

## 改动

- `afsim_lg/laydown/roles.py`：`Role` 新增 `aam_policy`（默认 `never`）；`fighter` 默认装备加 `aam`、档位 `default`；`ew_aircraft`、`helicopter` 标 `explicit`；新增 `aam_policy_for()`。
- `afsim_lg/domain/rules/equipment.py`：
  - 新增 `_role_aam_policy()`、`_drop_illegal_aam()`，Spec 与 legacy 两条入口共用；
  - `_apply_fire_equipment(_spec)`：选到 `aam` 且角色为 `never` 时不补，写 `auto_notes`；
  - `_prune_equipment(_spec)`：`never` 档移除模型给的 aam，显式点名时保留；
  - `EQUIPMENT_TERMS["aam"]` 补 `迎击 / 拦截 / 抗击 / 空对空`；新增 `EXPLICIT_AAM_TERMS`、`EXPLICIT_AAM_PHRASES`。
- `afsim_lg/domain/requirement/raw.py`：抽取层 `EQUIPMENT_TERMS["aam"]` 同步上述词，保证 Spec 的 `requested` 能保留默认 aam。
- `afsim_lg/laydown/behavior_compiler.py`：未改；`_weapon_for` 的 fail-closed 原文案保留。
- 测试：新增 `tests/test_aam_policy.py` 9 条；`tests/test_laydown.py::test_semantic_check_catches_missing_side` 的平台补 `role="fighter"`——该用例验的是“需求要火力要补装备”，未知角色现在按 `never` 拦截。

## 验证

| 项 | 结果 |
|---|---|
| pytest | **906 passed**（897 + 9），1 条 `PytestUnhandledThreadExceptionWarning` 来自 `test_layering` 调用 `lint-imports.exe` 的子进程输出解码，非本 slice 引入 |
| L2 快照 | **24 份一致、0 diff**（快照直接渲染 fixture，不跑归一化，故不受角色默认影响） |
| 幂等审计 | **936/936**，报告 `workspace/nlu/20261201-210156-idempotent/report.md` |
| import-linter | **4 kept / 0 broken** |
| L3 回归 | **27/27**，报告 `workspace/regressions/20261201-210824/report.md` |
| gold 子集（10 条） | supported **6/6**、项覆盖率 **1.0**、approximated 未报告 **0**、unsupported 静默通过 **0**；报告 `workspace/nlu/20261201-211453/report.json`（g19/g48/g60/g61/g100/g101/g125/g128/g131/g134） |
| `测试想定.md` 第二组 | 本轮 **26/32**（基线 25/32）；2-14 **3/3**；2-29 三次单例 **1/3** 后本轮通过，失败原因为 `WEAPON_FIRED` 不足而非缺武器 |

标准组剩余 6 条失败中：

- 2-18 / 2-21 / 2-24 仍是 Stage-2 行为抽取问题（幻觉 `source_quote='蓝方战斗机低空突防'`、把“仿真 300 秒”当未映射行为），与本 slice 无关；
- 2-16 / 2-19 / 2-26 为定向攻击/优先打击的射程与接近几何波动（同一需求在不同轮次互有通过），未做修复。

## 边界

- `fighter` 的 aam 是“默认挂载 + 需求门控”，不是无条件常挂：纯巡逻、纯侦察仍会被裁剪，L2 与既有 gold 行为不变。
- `never` 档只约束 `aam`；`sam / arm / atgm` 的同类策略不在本 slice。
- `never` + 显式“空空导弹”保留，属于“需求是事实”的例外，未标 `approximated`，后续若要严格化需另开 slice。
- 未新增角色、未改能力边界文档中的角色/机型/装备数量。
- 未知角色（含平台没给 role 且名字推不出）按 `never` 处理：空战需求会 fail-closed，这是有意收窄。

## 回滚

- 回滚点：`6bee28cf`（DMS 坐标文档提交）。
- 代码 + 测试 + 本文档为单个提交，`git revert` 即可；`Doc/当前能力边界.md` 与 README 的说明在后续文档提交中。

## 提交

- 实现：`e374a064` `feat(阶段47): 增加AAM角色策略与fighter默认空空导弹`
- 文档：本文件
