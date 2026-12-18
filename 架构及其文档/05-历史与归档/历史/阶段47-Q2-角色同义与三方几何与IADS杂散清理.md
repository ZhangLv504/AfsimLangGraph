# 阶段 47-Q2：清零 156 基线剩余 3 条失败根因（角色同义清洗 + 三方相对几何落位 + IADS 同义杂散平台清理）

- 日期：2026-12-18（Asia/Shanghai）
- 分支：`main`
- 基线提交：`bf227dec`（阶段 47 R9与Q1后全量基线实测文档提交）
- 性质：聚焦的失败根因清零切片（只修基线条目 g56 / g98 / g155 暴露的 3 处确定性缺陷）
- 状态：已完成（3 笔修复提交 + 单测 + 全部门禁 + 真模型/真引擎 + 相邻回归子集；门禁全绿）

## 目标与根因

| 用例 | 基线失败现场 | 根因 |
|---|---|---|
| g56 `rocket-artillery` | 模型输出 `red_rocket`（`role="rocket"`、`domain="surface"`、无装备、count=2）＋`blue_command_post`；`apply_roles` 判 `rocket` 未知回退 `default_surface` 并记 `DEFAULT_FALLBACK`（状态 degraded）；`_complete_declared_units_spec` 因模型没给 `rocket` 装备、角色也不识别，又补一台 `red_mlrs`（需求 3 实例实部署 5） | `parse.py::_sanitize_payload` 未做角色同义纠偏，管线到 `apply_roles` 才回退 |
| g98 `three-side-mix` | `spec.relations` 有两条隐式同阵营事实（blue awacs 90°/80 km、green ew 0°/60 km），`spec.positions` 只有 red fighter (30,120)；`_apply_requirement_geometry_facts` 只取了 `_select_cross_relation` 选中的 blue 一条，green 完全没被重算，保留模型自造 `lat=30.3` 或 `relative.anchor=blue_awacs`；随后 `_avoid_formation_overlap` 用 80 km 把 green 外推 | 多从属阵营关系只落位第一条；防重叠外推也只看单条关系 |
| g155 `iads-dual-battalion` | `spec.units` 只有官方 IADS 六节点与 blue uav（12 实例），模型多生 `red_command_post`(1)＋`red_sam_site`(2, 带 `sam`) 共 15 实例；`red_sam_site` 触发额外开火/重分配；相关 auto_notes 残留 | `iads.py::_apply_iads_chain_spec` 杂散清理白名单只有 `uav` |

## 改动

### 1. g56 角色别名纠偏（`rocket → mlrs`）— 提交 `e9c1941d`

- `afsim_lg/laydown/roles.py`
  - 新增 `ROLE_SYNONYMS = {"rocket": "mlrs"}`：只收“模型把装备名当角色写”的等值同义表，**不进** `ROLES` 目录、`ROLE_BY_ALIAS`、`ROLE_BY_KEY`（41 种角色目录、prompt 清单、`role_mentioned` 与 `role_by_name` 子串推断不变）。
  - 新增 `role_synonym(raw_role) -> Role | None`：去空白/小写后等值查表再 `role_by_key`，未命中返回 None。
- `afsim_lg/laydown/parse.py`
  - `_sanitize_payload()` 在 `recon`/`transport` 纠偏之后追加一支：`role` 命中 `role_synonym` → 写回 `platform["role"] = synonym.key`、`platform["domain"] = synonym.domain`，并在 payload `auto_notes` 去重追加一条归一说明（`red_rocket_1 角色「rocket」按装备同义归一为 mlrs（域修正为 ground）`）。`parse_laydown`、重试与 `repair.py` 均经 `_sanitize_payload`，自动同享。
  - 未知角色分支与 `equipment.py::_apply_roles` / `default_role_for` / `DEFAULT_FALLBACK_ROLES` 不动：真正胡编角色仍按原口径回退 `default_*` 并标 `degraded`。
- `tests/test_stage47_q2_fixes.py`
  - 同义表窄口径断言（`rocket/ Rocket ` 命中，未知/空值返回 None，`role_by_key("rocket") is None`，`ROLES`/`ROLE_BY_KEY` 仍为 41）；
  - `_sanitize_payload` 归一与重复清洗不重复追加说明；
  - FakeGateway 复现 g56 现场：`red_rocket` 归一为 `mlrs/ground`、补 `rocket` 装备、不生成 `red_mlrs`、`default_fallbacks == []`、无默认角色留痕、blue 指挥所按 0°/25 km 摆到 red 侧；
  - 守卫：未知角色 `mech_walker` 清洗层不改写，`run_pipeline` 仍回退 `default_ground_*` 并写 `default_fallbacks`。

### 2. g98 三方/多条相对关系几何落位 — 提交 `0c5ae4b7`

- `afsim_lg/domain/rules/geometry.py`
  - `_apply_requirement_geometry_core(...)` 新增 keyword-only `anchor_platform: str | None = None`：指定时把该平台排在锚点侧首位并强制作为 `relative` 锚点（`anchor_ok` / `anchor_route_i` / `RelativePlacement(anchor=…)` 均以此为准）；默认 None 时与改前逐行等价。
  - 新增 `_is_implicit_primary_relative(fact)`（排除 `_is_explicit_same_side`；`anchor_side` 缺省或等于自身；带 `distance_km`）与 `_place_subordinate_side_relations(...)`：三方及以上时，把除主跨阵营关系外的隐式从属阵营关系逐条锚回主锚点侧（主锚点侧优先取 `declared_position_sides ∩ sides`，否则沿用 `_select_cross_relation` 的 anchor_side）；同一从属阵营只处理一次；有显式坐标的阵营以显式坐标为准。
  - `_apply_requirement_geometry_facts(..., *, declared_position_sides=None)`：定向攻击分支、`_select_cross_relation` 优先级与同阵营事实逻辑原样保留，主关系落位后调用 `_place_subordinate_side_relations`。
  - `_apply_requirement_geometry_spec`：由 `spec.positions`（`kind in {"point","region"}` 且带 `side`）得出 `declared_position_sides` 传入；legacy `_apply_requirement_geometry` 用 `iter_declared_points` + `_side_before` 同口径得出，保证 parity。
  - `_avoid_formation_overlap_from_facts`：除 `anchor_side` 外存在 ≥2 个隐式从属 `subject_side`（且无 `has_same_side_offset`）时，按其中最小 `distance_km` 兜底、不叠加单条关系的方位提示；单关系 / 显式同阵营（#81）/ 定向攻击（g131）现行逻辑不动。
- `afsim_lg/laydown/pipeline.py`：`apply_requirement_geometry` 的 `reads` 增 `spec.positions`（Pass 顺序与其余 Pass 依赖不变）。
- `tests/test_laydown.py`：`test_pipeline_order_and_spec_reads_are_stable` 的 `expected_reads["apply_requirement_geometry"]` 同步加 `spec.positions`。
- `tests/test_stage47_q2_fixes.py`
  - 复现①：green 自造 `lat=30.3`、无 relative → 平移落位到 red 的 0°/60 km；
  - 复现②：green `relative` 错挂 `blue_awacs 65°/80 km` → 改写为 `anchor=red_fighter 0°/60 km`；
  - 断言 red(30,120)、blue≈80 km/90°、green≈60 km/0°；`_geometry_checks`「需求间距」「需求方位」「初始间距」全 ok；
  - 防重叠已落位后不二次推歪（坐标逐点不变、无“队形展开后”留痕）；
  - legacy 与 Spec 版 `_apply_requirement_geometry` / `_avoid_formation_overlap` 在两个复现形态上 `model_dump()` 完全一致；
  - 守卫：两阵营单条相对关系（150 km/正北）行为不变。

### 3. g155 IADS 未声明同义杂散平台清理 — 提交 `72c40e7c`

- `afsim_lg/domain/rules/iads.py`
  - `_apply_iads_chain_spec`：把既有 uav 清理扩为 `stray_roles = {"uav", "command_post", "sam_site"} - {spec.units 中该 side 的 role_key}`；移除 `platform.side == side and platform.role in stray_roles` 的声明并同时收集 `platform.name` 与 `platform_instance_names(platform)`（覆盖 count=2 的 `_1/_2` 残留说明），位置保持在 `fact.dual_battalion` 分支之前（单链 / 双营共用）。
  - 单链路径：`iads_names` 并入 `removed_names`（既有 auto_notes 过滤自然清掉关联说明）；derived group/network 由 `valid_instances` 过滤、mission 由 `mission_names` 重建。
  - `_apply_dual_iads_chain(..., *, stray_names=None)`：并入 `cleanup_names`；调用处传入 `removed_names`。
  - 仅当实际清掉 `command_post`/`sam_site` 时追加一条不含平台名的汇总说明 `IADS 链清理 red 方需求未声明的杂散平台（防空指挥所/防空阵地同义角色）`：避开按平台名过滤旧 note 时误删自身，且二次 `run_pipeline` 不再触发、不重复不丢失。
  - 需求原文与 `spec.units` 显式声明 `command_post`/`sam_site` 时不清；`_ensure_platform` 与双营候选逻辑不变。
- `tests/test_stage47_q2_fixes.py`
  - 复现 g155 双营现场（`red_command_post`×1、`red_sam_site`×2 带 `sam` 装备）：断言两者及其实例名全部移除、总实例 12、官方双营节点完整、相关 auto_notes 清掉且汇总说明恰好 1 条、mission/chain/groups/networks 无悬挂引用、二次 `run_pipeline` `model_dump()` 严格一致；
  - 守卫：需求显式声明 `command_post`/`sam_site` 时保留且幂等；
  - 单链同构清理（总实例 7）且二次 `run_pipeline` 幂等。

## 实测验证（2026-12-18）

| 门禁 | 命令 | 实跑结果 | 留痕 |
|---|---|---|---|
| import-linter | `.venv\Scripts\lint-imports.exe` | **9 kept / 0 broken** | `workspace/stage47-q2/lint-imports.txt` |
| L2 黄金快照 | `.venv\Scripts\python.exe scripts\update_golden.py` | **34 份快照一致，0 diff** | `workspace/stage47-q2/update-golden.txt` |
| 幂等审计 | `.venv\Scripts\python.exe scripts\audit_idempotent.py --output-dir workspace\stage47-q2\idempotent` | **检查 1394 项，失败 0** | `workspace/stage47-q2/audit-idempotent.txt`、`workspace/stage47-q2/idempotent/report.md` |
| Spec 对比 | `.venv\Scripts\python.exe scripts\compare_spec.py --out workspace\stage47-q2\compare-spec` | 处理 **156/156**；人工 gold 一致 **138/140（98.57%）**；待人工归因 5 条（g21/g81/g140/g141/g156）；**R1 门禁 True**；**residual 1**（仅 `g123-c2-chain`）；退出码 1 与基线一致 | `workspace/stage47-q2/compare-spec/report.md`、`workspace/stage47-q2/compare-spec.txt` |
| 离线回归单测 | `.venv\Scripts\python.exe -m pytest tests/test_checks.py tests/test_laydown.py tests/test_directed_attack_geometry.py tests/test_iads.py tests/test_iads_nonucav.py tests/test_iads_p3_param_multi.py tests/test_iads_p3_dual_battalion.py tests/test_rules_no_raw_text.py tests/test_default_fallback.py tests/test_role_fallback_f5.py tests/test_role_fallback_f5r.py tests/test_stage47_q2_fixes.py tests/test_pipeline_audit.py -q` | **489 passed / 0 failed**（耗时 467.32 s） | `workspace/stage47-q2/pytest-offline.txt` |
| 真引擎全量 | `.venv\Scripts\python.exe -m pytest -m engine -q` | **24 passed / 1905 deselected**（耗时 65.18 s） | `workspace/stage47-q2/pytest-engine.txt` |
| 目标 3 用例 ×3（真模型+真引擎） | `.venv\Scripts\python.exe scripts\eval_nlu.py --case g56-rocket-artillery --case g98-three-side-mix --case g155-iads-dual-battalion --repeat 3 --out workspace/nlu/stage47-q2-fix --run-prefix s47q2` | **3/3 案例达预期、9/9 次运行通过**（`case_run_pass_rate 1.0`）、`supported_item_coverage 1.0`、`flaky_cases []`、`failed_at_k []`；sides 9/9、entity 36/36、quantity 36/36、position 9/9、duration 9/9；9 次全部 `status=passed`、`default_fallbacks []` | `workspace/nlu/stage47-q2-fix/report.json` / `report.md`、`workspace/stage47-q2/eval-nlu-target.txt`、`workspace/runs/s47q2-*` |
| 相邻回归子集 ×3 | `.venv\Scripts\python.exe scripts\eval_nlu.py --case g57-rocket-long --case g93-north-relative --case g94-southwest-relative --case g95-south-relative-sub --case g131-targeted-attack --case g136-iads-chain --case g153-iads-north-6000m --case g154-iads-two-targets-param --repeat 3 --out workspace/nlu/stage47-q2-adjacent --run-prefix s47q2-adj` | **8/8 案例达预期、24/24 次运行通过**（`case_run_pass_rate 1.0`）、`supported_item_coverage 1.0`、`flaky_cases []`、`failed_at_k []`；无副作用 | `workspace/nlu/stage47-q2-adjacent/report.json`、`workspace/stage47-q2/eval-nlu-adjacent.txt`、`workspace/runs/s47q2-adj-*` |

关键实跑结果摘录：

- g56（r1–r3）：`platforms = [red_rocket, blue_command_post]`，`red_rocket` → `role=mlrs / domain=ground / count=2`，`red_rocket_1 角色「rocket」按装备同义归一为 mlrs（域修正为 ground）`、`red_rocket 角色为火箭炮，补齐 rocket`、`blue_command_post 按需求摆到 red_rocket 的 0° / 25 km`；无 `red_mlrs`，无默认角色回退。
- g98（r1–r3）：`blue_awacs` → `relative anchor=red_fighter 90°/80 km`；`green_ew_aircraft` → `relative anchor=red_fighter 0°/60 km`（不再挂 `blue_awacs`、不再保留 `lat=30.3`）。
- g155（r1–r3）：12 个平台，无 `red_command_post`/`red_sam_site`；`IADS 链清理 red 方需求未声明的杂散平台（防空指挥所/防空阵地同义角色）` 各 1 条；官方双营节点完整。

## 边界 / 不做项

- 未修改 `架构及其文档/01-架构与设计/架构.md`、`基础需求.md`、`tests/nlu/gold.json`（含 `expected_status`）、任何能力 `support_level`。
- 不放宽未知角色 `DEFAULT_FALLBACK`；`ROLE_SYNONYMS` 仅 `rocket → mlrs`；未新增角色/装备/组件/IADS 模板。
- 未改 Pass 顺序与 `decisions.json` 结构（仅 `apply_requirement_geometry` 增加一条声明的 `spec.positions` 读依赖）。
- 未重跑 156 条全量 gold 与全量非引擎 pytest（1893 项口径保留基线），只跑本切片指定离线回归 + 真引擎 + 3 条目标 + 8 条相邻子集；未 `git push`；未暂存 `workspace/`、`.box-agent/`、`.vscode/`、`.workbuddy-ai/`。

## 回滚

- 基线：`bf227dec`。
- 三个修复各自独立提交，可逐个 `git revert`：`e9c1941d`（g56）、`0c5ae4b7`（g98）、`72c40e7c`（g155）；整体回退 `git reset --hard bf227dec`（文档提交一并回退）。