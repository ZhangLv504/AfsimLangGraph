# 阶段 54：编队 Slice 3 — 动态保持 F2（WSF_FORMATION_FLYER MVP）

- 日期：2026-12-08
- 前置：Slice 1（72446f6a，静态队形+网格布势，含 Slice 1.1 修复 424fa100）、P0-A 探针（8ca3314c）
- 设计依据：`编队与多同型装备分布.md` §5.6/§7 F2/§10；探针结论见阶段53

## 1. 本次交付（白名单内闭环）

触发条件（全部满足才启用）：需求显式命中动态保持词（`formation_holding`）且同句生成形状事实、
平台 `domain == "air"`、同声明多实例、形状为战术队形（line/column/wedge/diamond/echelon，非 grid）。
其余情形（地面/海上/卫星/grid/无槽位）不启用跟随，由验收“动态编队保持白名单”检查 fail-closed
并明示原因，不静默降级冒充动态保持。

1. **抽取**：`FormationFact.holding`——形状词所在句（。/；分界）内命中保持词且阵营归属一致时置位
   （跨逗号分句的典型写法“楔形编队飞行，间距…，动态保持队形”可命中；他方分句不误归属）。
2. **归一化**：Pass `apply_formation_shape` 置 `PlatformSpec.formation_holding`（仅白名单内为 true，
   每次运行确定性重算）；静态槽位语义不变。字段不开放模型输入、不进 v1 导出。
3. **IR 与类型指纹**：
   - 长机保持原 `WSF_AIR_MOVER` 类型与航路；实例渲染按每波**长机优先**重排（横队居中长机下标 1 亦然），
     保证长机在文件顺序上先于僚机初始化（探针 C：后声明时 `initialize_at_offset` 失效）。
   - 僚机专属 `WSF_FORMATION_FLYER` 类型：`lead_aircraft`（本波长机实例名）、
     `offset_forward/right_from_lead`（槽位）、`offset_down_from_lead 0 m`、`initialize_at_offset`、
     `update_interval 0.1 sec`；限值按长机巡航放宽：`maximum_axial_acceleration 3 g`、
     `maximum_radial_acceleration 3 g`、`maximum_speed = max(巡航×1.5, 650 kts)`
     （巡航取长机航路最大给速，缺失回落角色航速上限/450 kts），并带长机首点位置/高度/速度/航向回落值。
   - `follower_type_label()` 指纹纳入 mover 类型 + 长机名 + 站位偏移摘要（`_FF{hash}`），
     同型不同站位/不同长机僚机不误合并；无跟随参数时旧类型名不变。
   - 僚机实例不输出航路块（初始位置由 `initialize_at_offset` 给出）；长机与僚机类型均内联
     `holding_telem` 处理器（2 s 输出 `AIR_TELEM`），供 AER 验收复算。
4. **验收**：
   - 白名单检查（`geometry_checks`）：命中保持词但无合格平台、或长机下标越界 → 失败明示。
   - AER 精度检查（`checks._formation_holding_check`，挂 `evaluate_behaviors`）：期望站位由长机
     样本经 `offset_point_local` 球面正算，误差用大圆距离（禁用平面近似）；
     直线段（偏离初始航向 ≤15° 且转弯前，t≥起点+10 s）达标率≥95%、转弯后稳定窗
     （航向稳定最终航向 10 s 之外再滞后 20 s）达标率≥80%，达标线 = max(50 m, 10%·间距)。
     无 AER 样本时判证据不足失败。
5. **能力状态不变**：`formation_holding` 继续报 `approximated`（先闭环验证，不升 supported）；
   `formation_6dof` hard-block 不动。蓝图路线不启用跟随 mover（保持静态站位示意），CZML 同为静态初始位——
   权威执行路径为单文件部署态渲染。

## 2. 验收证据

| 门禁 | 结果 |
|---|---|
| 新增单测 `tests/test_formation_holding.py` | 7 passed：抽取同句/异方、Pass 白名单（air 置位、地面/grid 不置位）、楔形指纹与顺序、横队居中长机先行、fail-closed、AER 双窗口合成样本、真引擎 |
| 真引擎（楔形夹具） | `mission.ok=true`、`PLATFORM_ADDED≥4`；AER 91 样本/机，直线段 n=258、最大误差 80 m、≤500 m 达标 100%（夹具航路为直行东向，无转弯窗口）；转弯窗口逻辑由合成样本覆盖，硬转弯实测见阶段53变体 E |
| L2 快照 | **32 份一致**；原 30 份 0 diff（快照文件仅新增 204 行），新增楔形/横队动态保持 2 份 |
| import-linter | **5 kept / 0 broken** |
| 幂等审计 | `scripts/audit_idempotent.py`：**1312/1312 通过**（失败 0） |
| 全量 pytest | **1131 passed** |

## 3. 边界与残余风险

- 硬 90° 转弯瞬态：最外侧僚机峰值误差仍可达数 km（阶段53变体 E 实测），靠航路转弯半径缓解；
  本期验收只裁决直线段与转弯后稳定窗，瞬态峰值在检查详情中如实报告。
- 长机被击毁后僚机停止跟随（源码 `DontFollowThis` 行为），本期未做长机继承，报告状态仍为近似。
- 密集队形（<500 m 间距）未纳入验收承诺；跨声明编组、队形变换命令、`formation_rolls_with_lead` 未做。
- 多波次：每波以本波长机为跟随目标（实例名逐波不同、类型逐波隔离）；创建时刻同波内一致，靠文件顺序保证初始化先后。

## 4. Slice 3.1 审查修复（2026-12-08）

外部审查确认 4 处问题并全部修复，补回归测试（`test_formation_holding.py` 共 10 项）：

1. **AER 检查挂载位置（P0）**：`_formation_holding_check` 原挂在 `evaluate_behaviors()` 内，而
   `build.py` 仅在行为编译命中（`compiled is not None`）时调用它——纯部署态动态保持（如 g147）
   的站位误差验收被彻底跳过。已移至 `build.py` 主链路与 `evaluate_iads_chain` 并列独立调用，
   并补 deploy 主链路真引擎回归测试。
2. **同型一静一动遥测丢失（P0）**：渲染类型按 `render_type_name` 去重时只保留首声明平台，
   同名类型若首声明为非保持平台则缺 `holding_telem`。已改为按类型标签聚合（任一平台启用保持即挂遥测）。
3. **混合场景白名单绕过（P1）**：白名单检查原只判“无合格平台”。现遍历全部 `holding=True` 事实，
   命中非 air/grid/无槽位的多实例平台逐台点名失败，事实无对应平台亦失败。
4. **缺失样本静默跳过（P1）**：个别僚机零 AIR_TELEM 样本时原直接跳过。现置证据不足并在详情中点名缺失实例。

门禁复跑：L2 32 份 0 diff、import-linter 5/0、幂等审计 1312/1312、全量 pytest 1134 passed。能力边界顶部数字同步为幂等 1312 项、L2 32 份输入 / 34 项。

## 5. g147 真模型封口（2026-12-08，Slice 3.1 收口）

- 命令：`scripts/eval_nlu.py --case g147-formation-holding --out workspace/nlu/slice3-1-g147`
  （真模型解析 + 真引擎，报告 `workspace/nlu/slice3-1-g147/report.md`）：**1/1 通过**，
  `expected_status=approximated` 与系统状态 `approximated` 一致、近似已如实报告（未报告 0）、
  `mission.ok=true`、项覆盖率 1.0（sides/entity/quantity/duration 全过）。
- 主链路证据（`workspace/runs/nlu-g147-formation-holding/manifest.json`，共 20 项检查全过）：
  「动态编队保持」检查由 `deploy()` 主链路产出且 `ok=True`——纯部署态（无行为编译）下 AER
  站位误差验收已不再被跳过；详情：门槛 300 m，直线段 n=258、最大误差 96 m、达标 100%（无转弯窗口）。
  同报「动态编队保持白名单」「编队间距」通过与能力边界 warning，整体能力状态仍为
  `approximated`（不升 supported）。
