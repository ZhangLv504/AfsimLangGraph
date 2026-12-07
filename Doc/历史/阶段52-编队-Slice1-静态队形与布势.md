# 阶段 52：编队 Slice 1 — 静态队形与大规模同型布势（F1）

- 日期：2026-12-07
- 前置：Slice 0（a229f179，统一偏移 helper，0 diff）
- 设计与决议：根目录 `编队与多同型装备分布.md` §5–§6、§10（10 项已拍板决议）

## 1. 本次交付

1. **静态初始队形（supported）**：需求写横队/纵队/楔形/菱形/梯队时，t=0 按真实几何摆位。
   形状在长机航向参考系中定义（横队居中、纵队向后、楔形左右交替 45°、梯队斜向后、
   菱形仅 4 机标准站位其余退化楔形并留痕）。原 `formation_shape` 近似已拆分：
   静态队形升 `supported`，动态保持单列 `formation_holding`（approximated）。
2. **大规模同型布势（supported）**：显式集结地域等词按 100 m 网格以锚点为中心展开；
   无关键词时仅地面 ≥8 台且未指定间距才套网格默认（`ceil(sqrt(N))` 列）并写 `auto_notes`，
   空中/海上与地面小规模保持旧直线展开。地面地形按决议只加 `ground_terrain_unverified`
   warning，不硬拦截。
3. **数据模型**：`PlatformSpec.layout: LayoutSpec`（输入）+ `formation_slots`（局部
   `(forward_m, right_m)`，长度 = 波次展开总数）+ `formation_leader_index`，
   统一写进 `Laydown`；新字段不开放给模型输入 schema、不进 v1 子集导出。
4. **唯一实现**：`afsim_lg/laydown/layout.py` 新增形状纯函数、参考航向推导与局部槽位
   放置；渲染/蓝图/CZML/IADS/几何规则/验收全部经同一 helper。无槽位时旧极坐标
   路径不变（L2 原 24 份 0 diff）。
5. **归一化 Pass**：`domain/rules/formation.py` 的 `apply_formation_shape`
   （管线第 21 位，`apply_formation_spacing` 之后）；需求抽取新增
   `extract_formation.py` + `FormationFact`（形状词/附近间距含米/`每排 N`）。

## 2. 验收证据

| 门禁 | 结果 |
|---|---|
| 全量 pytest | **1119 passed**（含 `tests/test_formation.py` 新增 8 项：四形状站槽、菱形网格、抽取、楔形管线、坦克网格显式/默认、航路平移一致性、幂等、形状感知验收） |
| L2 快照 | **30 份一致**；原 24 份逐字节不变（快照文件仅新增 584 行、0 删除），新增 6 份队形快照（横队/纵队/楔形/菱形/梯队/坦克网格） |
| 幂等审计 | `scripts/audit_idempotent.py`：**1230/1230 通过**（失败 0） |
| import-linter | **5 kept / 0 broken** |
| 引擎实跑 | 本机 `mission.exe`：楔形夹具 `ok=True, PLATFORM_ADDED=4`；30 辆坦克网格夹具 `ok=True, PLATFORM_ADDED=30`（`workspace/probes/slice1-*`） |
| gold | g17/g45/g115 由 approximated 升 supported；新增 g144（集结网格）/g145（横队）/g146（纵队）supported + g147（动态保持）approximated 负例；能力边界计数断言同步 33→31 |

## 3. 边界（不变）

- 动态队形保持（F2）：`WSF_FORMATION_FLYER` 探针仍待做（Slice 2 / P0-A），当前报 `formation_holding` 近似。
- 六自由度/精确/密集队形（F3）：`formation_6dof` hard-block 保持。
- 不做跨声明编组、道路寻路、地形通行性、随机抖动、卫星星座套布势（轨道逻辑独立）。

---

## 4. Slice 1.1 审查修复（2026-12-07）

针对 Slice 1 审查中发现的 5 处问题完成集中修复并同步刷新 6 份队形夹具与快照（原 24 份旧快照保持 0 diff）：

1. **4 机菱形边长修正**：`compute_layout_offsets("diamond", 4, d)` 改为半轴 `d * cos(45°)`，使相邻站位距离精确等于 `d`（修正原 $\sqrt{2}\,d$ 导致 `laydown-formation-diamond` 验收 `ok=False` 的假绿快照）。
2. **0 间距 / 每排 0 辆防崩溃**：`FormationFact.spacing_m` 放宽为 `ge=0`、`_nearby_files` 忽略 `<=0`，让 Pass 层 0 间距告警分支可达而不抛 `ValidationError`。
3. **防自验自与 `spacing_km` 同步**：`_apply_platform_layout` 同步回写 `platform.spacing_km`（米转公里）；`_geometry_checks` 在校验 `formation_slots` 最小间距时同时对照 `spec.formation` / `spec.relations` 需求间距，并消除外层 `points` 变量遮蔽。
4. **`formation_holding` 插词正则补齐**：拦截“保持楔形队形/保持横队编队/全程保持/转弯保持”等写法，防止动态保持漏判为 `supported`。
5. **`GroupSpec` 元数据同步**：`GroupSpec.formation` 扩展至包含 `diamond`/`grid`，`_project_v2_entities_spec` 在存在 `platform.layout` 时同步写入实际 `shape` 与 `formation_leader_index` 对应的 `leader`。

- **真模型实测补充**：`g115-diamond-formation` 经 `scripts/eval_nlu.py` 真模型 + 真引擎复跑 **1/1 `passed`**（`mission.ok=true`，项覆盖率 100%，报告见 `workspace/nlu/slice1-1-diamond/report.md`）。

## 5. Slice 1 真模型封口（2026-12-07，Task A）

- **受影响 gold 子集**（g17/g45/g115/g144/g145/g146/g147，真模型解析 + 引擎）：
  报告 `workspace/nlu/20261207-233819/report.md`，**7/7 通过（pass@1 100%）**；
  supported 6/6（g17 楔形、g45 梯队、g115 菱形、g144 坦克集结网格、g145 横队、g146 纵队），
  g147 动态保持如实报 `approximated`（1/1，静态站位已摆、动态未建模）；7 案 `mission.ok` 全过，
  分项覆盖 sides/entity/quantity/duration 7/7、position 1/1、spacing 2/2。
- **L3 回归**（`python -m afsim_lg.cli regress`，固定 27 案）：首跑 24/27，3 个失败
  （`laydown-behavior-pair-fire`、`laydown-wingman-cover`、`laydown-iads-iff`）经查均为
  **过期期望**而非编队回归：三案冲突源于 `expected_status="approximated"`，但实际
  `status=passed`、全部检查通过、指标达标。根因是阶段49 提交 `ecaf4183` 已将这些能力
  全数转 passed（确定性扫描现为零近似标记：pair-fire=`per_unit_salvo` exact、
  wingman=`wingman_cover` 等全 exact、iads-iff 中立目标已闭环），回归固定集期望未同步，
  且 2026-12-01 后无全量 L3 复跑。最小修复：`afsim_lg/regression.py` 同步三案期望为缺省
  passed（附注依据），未改任何能力判定逻辑。
- **复跑结果**：`workspace/regressions/20261207-235041/report.json`，**27/27 通过（100%）**，
  avg generations 1.0；其中编队相关 `laydown-formation` 通过。修复后 `tests/test_regression.py` 7 passed。
