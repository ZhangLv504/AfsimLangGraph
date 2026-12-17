# 阶段 47 R9-IADS-P3-2：双防空营生产接入（P0 Case 3b 委派模板）

- 日期：2026-12-17（Asia/Shanghai）
- 分支：`main`
- 基线提交：`417b1e0b`（`fix(阶段47-R9): 区分 IADS 二轮补射重分配与并发重复并修正去向介词起飞方位`，git 短号 `417b1e0`）
- 性质：P3-2 生产接入切片（只做 P0 Case 3b 双防空营委派模板）
- 状态：已完成（实现 + 测试 + gold + 文档；门禁全绿）

## 目标

基于 [阶段47-R9-IADS-P3 多营与参数化航路 P0 探针](阶段47-R9-IADS-P3-多营与参数化航路-P0-探针.md) 的已证实 Case 3b，生产接入双防空营：

1. **能力边界**：放开精确双防空营（`1 个防空指挥所 + 1 部预警雷达 + 2 个防空营 × 各自搜索/跟踪雷达与 SAM 发射器 + 2 架敌方 UCAV 目标`）；`g140-iads-multi`（2 营但仅 1 套雷达/发射器/1 目标）、3 营及以上、多指挥所/分布式 C2、双营但目标数 ≠ 2 继续显式 `iads_multi` 软拦，不静默降级；`iads_multi_target` 口径不变。
2. **Spec / Schema / 归一化**：`IadsFact` 增加目标总数并支持双营精确拓扑；`IadsChainSpec` 增加可选第二营 `battalions`；`apply_iads_chain` 将模型可能给出的 `count=2` 声明确定性拆成主营原名 + 第二营 `_2` 两个 `count=1` 平台，两营默认中心南北 `±0.4°`（约 89 km），目标分别自北营正北 150 km、南营正南 150 km 来袭，二次 `run_pipeline` 严格幂等；单营单链既有行为与快照 0 回归。
3. **IR / 组件 / 双格式**：按 P0 Case 3b 实测文本生成双营委派 BM：上级 `RED_IADS_CMDR` `score_pk 0`（仍 `commit_authority true` / `Shoot-2` 下发 DELEGATE），营类型 `RED_SAM_BATTALION_BM` 增加 `battle_manager`（`commit_authority false`、`shot_doctrine Shoot-1`、`target_kind any`）；两营 `commander/command_chain ARMY` 指向上级指挥所，各营 TAR/TTR/发射器指向本营并沿用 `<local:master>/<local:slave>` 自动隔离营内子网；两发射器默认各 8 枚并与 `IADS_SAM_WEAPON` 全局弹量同步；`single` 与 `blueprint` 双格式静态检查/真引擎均通过。
4. **验收**：保留既有单链聚合检查与 IFF 负向验收；双营新增逐营 `IADS 营链 <battalion>`、逐目标 `IADS 目标链 <target>`、`IADS 分配拓扑 <target>`（上级 DELEGATE → 营级 COMMANDED → 本营发射器，禁止跨营发射器）、逐目标分配去重、击杀前具名目标 CANTCO 与逐营目标首点参数校验。

## 改动

### 1. Spec、能力与 Schema

- `afsim_lg/domain/requirement/model.py`
  - `IadsFact` 增加 `targets: int`（由单位事实聚合），拆分 `single_chain` / `dual_battalion` 属性；`complete` 同时接受单链与精确双营（`battalions == 2`、`acquisition_radars == 2`、`tracking_radars == 2`、`launchers == 2`、`targets == 2`、`target_role == "uav"`）；`multiple` 保持原有“任一节点 >1”语义。
- `afsim_lg/domain/requirement/extract_iads.py`
  - 提取目标总数（延迟导入 `extract_units`，与 parse/验收同源），供双营精确拓扑校验。
- `afsim_lg/domain/requirement/extract_capability.py`
  - `_iads_flags`：精确双营放行；`fact.multiple and not fact.dual_battalion` 时仍报 `iads_multi` 软拦：双营但目标数量/类型不符给出明确原因（要求 2 架敌方 UCAV），其余多营/多指挥所给出完整模板原因；`g140` 软拦不变。
- `afsim_lg/laydown/schema.py`
  - 新增 `IadsBattalionSpec`（`battalion / acquisition_radar / tracking_radar / launcher / target` + 可选目标四参数）；`IadsChainSpec` 增加 `battalions: list[IadsBattalionSpec]`（`max_length=1`，默认空）与 `effective_battalions()`；校验所有营节点同阵营、所有目标异阵营、所有 launcher 列入 `executors`；重复序号名归一化同步重映射 `battalions` 内引用。

### 2. 归一化规则

- `afsim_lg/domain/rules/iads.py`
  - 新增双营辅助：`_select_dual_candidates` / `_ensure_dual_ground_platforms` / `_reset_ground_platform` / `_ensure_dual_target_platforms` / `_reset_air_target_platform`。
  - `_apply_iads_chain_spec` 在 `fact.dual_battalion` 时进入 `_apply_dual_iads_chain`：
    - 对 `sam_battalion / acq_radar / ttr / sam_launcher` 把模型可能输出的 `count=2` 平台拆成主营 `{side}_{role}` 与第二营 `{side}_{role}_2` 两个 `count=1` 平台（多余同角色平台剔除并计入 `auto_notes` 清理），主营位置 `lat+0.4°`、第二营 `lat-0.4°`；
    - 目标拆分/复位为 `count=1` 的 `blue_ucav`（沿用已有基名）与 `blue_ucav_2`（或模型已有基名 + `_2`），航路分别相对北营正北 150 km、南营正南 150 km，独立高度/速度；
    - 每发射器默认 8 枚、`bm_target_kind="any"`（按 P0 Case3b 固定，单营保持 P3-1 自动判定）；
    - 生成 C2 组/网（含两营）与两套营级组/网（`*_iads_battalion`、`*_iads_battalion_2` 及对应 `_net`），任务 `executors` 含两发射器、`target` 为主目标、`battalions` 挂第二营；（Target 与营的引用）全部纳入幂等清理。

### 3. IR、组件与双格式

- `afsim_lg/catalog/components/iads.py`
  - `iads_battle_manager` 参数化 `commit_authority`（bool，默认 `true`）、`shot_doctrine`（`Shoot-1/Shoot-2`，默认 `Shoot-2`）、`score_pk`（0–1，默认 `1`）；默认输出逐字节不变。
- `afsim_lg/laydown/build_ir/iads.py`
  - `_iads_cmdr_block` 支持 `pk_zero`（双营传 `score_pk=0`）；`_sam_battalion_block` 支持 `with_bm` 追加营级 BM（`commit_authority false` / `Shoot-1` / `target_kind any`）；双营营类型标签 `RED_SAM_BATTALION_BM`；
  - 类型去重（两营共用同一营类型/雷达/发射器类型），实例按双营生成指挥关系与独立子网；目标遍历主/第二/中立目标；`IADS_SAM_WEAPON` 全局弹量取全部发射器最大值；
  - 蓝图 `blueprint/compose.py` 复用同一套族接口自动支持双营（全局定义入 `globals.txt`，模板块与实例入 `main.txt`）。
- `afsim_lg/acceptance/iads_checks.py`
  - 泛化 `evaluate_iads_chain` 为 `effective_battalions()` 驱动：单链既有检查名称/语义保持；
  - 新增双营逐营 `IADS 营链 <battalion>`（TAR/TTR 建迹、TAR/TTR cue、本营发射器级分配、Wilco/Firing、开火请求、发射、终端）；
  - 新增逐目标 `IADS 分配拓扑 <target>`（上级 DELEGATE → 本营 COMMANDED → 本营发射器，检出跨营发射器分配/缺层；若事件无 `assigning` 字段则仅校验本营归属与无跨营，兼容最简合成事件）；
  - 目标链/分配去重/CANTCO/目标航路按营与目标分别校验；P2-1 的“同轮重复 vs 结算后二轮补射”逻辑继续复用。

### 4. 测试与 gold

- 新增 `tests/test_iads_p3_dual_battalion.py`（10 项：8 离线 + 2 真引擎）：
  - 抽取/能力放行与 g140、3 营、多指挥所、双营目标数 1/3 软拦；
  - 双营结构、两营坐标/目标航路 150 km、groups/networks/executors、幂等；模型 `count=2` 拆分与二次幂等；
  - `single`/`blueprint` 双格式渲染、静态检查与 P0 Case3b 关键文本（`pk 0` / `commit_authority false` / `Shoot-1` / `Any` / `RED_SAM_BATTALION_BM` / `<local:master>` / `<local:slave>` / 弹量 8）；
  - 合成事件逐营/逐目标/拓扑正例与反例（跨营、缺 DELEGATE、缺终端的南营）；
  - 真引擎：单格式与蓝图格式双营完整链（`mission ok`、0 错误、0 链接告警、`evaluate_iads_chain` 全项通过、至少 2 次发射）。
- `tests/test_capability.py`：边界核对计数 30→31（新增 `g156` 三营软拦）。
- `tests/nlu/gold.json`：新增 `g155-iads-dual-battalion`（supported）、`g156-iads-three-battalions`（unsupported 软拦）；gold 154→156（supported 120 / unsupported 20 / approximated 11 / passed 5）。

## 实测验证（2026-12-17）

| 门禁 | 命令 | 实跑结果 |
|---|---|---|
| import-linter | `.venv\Scripts\lint-imports.exe` | **9 kept, 0 broken**（Analyzed 196 files, 789 dependencies） |
| L2 黄金快照 | `.venv\Scripts\python.exe scripts/update_golden.py` | **34 份快照一致**（单链 0 diff） |
| 幂等审计 | `.venv\Scripts\python.exe scripts/audit_idempotent.py` | **检查 1394 项，失败 0**；报告 `workspace/nlu/20261217-232930-idempotent/report.md` |
| Spec 对比 | `.venv\Scripts\python.exe scripts/compare_spec.py` | 处理 156/156；**R1 分类指标门禁 `True`**；residual **1 条**（仅 g123 behavior，未回升）；人工 gold 一致 **138/140（98.57%）**（g155 一致）；待人工归因 5 条（既有 g21/g81/g140/g141 + 新增 g156），退出码 1 源自待归因而非回归；报告 `workspace/spec/20261217-232834-spec/report.md` |
| IADS 定向离线 | `.venv\Scripts\pytest.exe tests/test_iads_p3_dual_battalion.py tests/test_iads_p3_param_multi.py tests/test_iads.py tests/test_iads_nonucav.py tests/test_rules_no_raw_text.py tests/test_pipeline_audit.py -q -m "not engine"` | **103 passed / 7 deselected** |
| 主线相关离线 | `.venv\Scripts\pytest.exe tests/test_laydown.py tests/test_checks.py tests/golden/test_render_snapshot.py -q -m "not engine"` | **326 passed** |
| 关联离线 | `.venv\Scripts\pytest.exe tests/test_requirement_spec.py tests/test_capability.py tests/test_evt.py tests/test_blueprint.py tests/test_stage47_a1_spec_coverage.py tests/test_component_registry.py -q -m "not engine"` | 首次 **149 passed / 1 failed**（`test_scan_spec_matches_gold_boundary_statuses` 计数 30→31 预期更新）；更新断言后单测复跑 **1 passed**（`test_scan_spec_matches_gold_boundary_statuses`） |
| 真引擎全量 | `.venv\Scripts\pytest.exe -m engine -q` | **24 passed / 1889 deselected**（含双营单格式与蓝图 2 项；收集总数 1913） |
| 新增 gold 真模型+真引擎 | `.venv\Scripts\python.exe scripts/eval_nlu.py --case g155-iads-dual-battalion --case g156-iads-three-battalions --repeat 3 --out workspace/nlu/stage47-iads-p3-2 --run-prefix s47iads32` | **2/2 案例达预期、6/6 次运行通过**：`g155` 3/3 `passed`（17 项检查全通过，项覆盖率 1.0）；`g156` 3/3 `unsupported` 如实报告、静默通过 0；flaky 0、failed_at_k 空；报告 `workspace/nlu/stage47-iads-p3-2/report.json` / `report.md` |

## 边界

- 只支持 P0 Case 3b 双防空营委派模板：`1 个上级指挥所 + 1 部预警雷达 + 2 个防空营（每营 1 部 TAR/TTR/发射器）+ 2 架敌方 UCAV`；目标按固定默认北/南向（北营正北 150 km、南营正南 150 km）来袭，未做逐营独立目标参数/位置解析。
- 双营委派 BM 固定 `target_kind="any"`（P0 Case3b 实证）；不把 `ucav+营级 BM` 未探针组合纳入 supported；单链仍按 P3-1 自动判定。
- 3 营及以上、多指挥所/分布式 C2、双营目标数 ≠ 2、双营非 UCAV 目标仍按 `iads_multi` 软拦；`iads_multi_target`（同时并发/超 8 架）口径不变。
- 双营 IFF 未经专门探针验证（沿用现有近似的 IFF 分支，未作为新增 supported 声明点）。
- 不修改 `架构.md`、`基础需求.md`；`workspace/`、`.box-agent/`、`.vscode/`、`.workbuddy-ai/` 未暂存。

## 回滚

- 回滚点：`417b1e0b`（`417b1e0`，P3-1 复核修复提交）。
- 实现提交：`feat(阶段47-R9): IADS P3-2 双防空营生产接入`（`ca7a205`）。
- 文档提交：`docs(阶段47-R9): 归档 IADS P3-2 文档并回填提交号与 P3-1 复核修复`（单独回填）。
- 回滚方式：对上述两笔本地提交反向 `git revert`，或 `git reset --hard 417b1e0b`（会同时丢弃本次文档；`workspace/` 报告不入库，可保留或手动清理）。

## 附录：给 `架构.md` 的建议 diff（由用户决定是否合入）

> 未修改 `架构.md`；建议补充以下口径（按当前行号校准后合入）：

```diff
--- a/架构及其文档/01-架构与设计/架构.md
+++ b/架构及其文档/01-架构与设计/架构.md
@@
-│  │  ├─ build_ir/iads.py         IADS 单链模板与 IR：目标参数化航路、BM 目标带自动判定、全局弹量同步
+│  │  ├─ build_ir/iads.py         IADS 单链/双防空营模板与 IR：目标参数化航路、BM 目标带自动判定、双营委派 BM、全局弹量同步
@@
-| IADS 目标 | 单链六节点支持目标参数化航路（方位/初始距离/高度/速度，缺项沿用 90°/400 km/10668 m/460 kts）；UCAV 低空（< 9144 m）/速度带外或非 UCAV 自动改用 BM `target_kind="any"`；单营 ≤8 目标串行接战并逐目标验收（建迹→发射器级分配→发射→终端）、无重复分配、击杀前具名目标无 CANTCO；`single` 与 `blueprint` 双格式兼容 | 缺节点/多营/并发/超 8 架仍按能力边界软拦 |
+| IADS 目标/双营 | 单链六节点支持目标参数化航路（方位/初始距离/高度/速度，缺项沿用 90°/400 km/10668 m/460 kts）；UCAV 低空（< 9144 m）/速度带外或非 UCAV 自动改用 BM `target_kind="any"`；单营 ≤8 目标串行接战并逐目标验收；P3-2 支持 P0 Case3b 双防空营委派模板（1 指挥所 + 1 预警雷达 + 2 营各 TAR/TTR/发射器 + 2 UCAV；上级 `pk 0` DELEGATE、营级 BM `commit_authority false/Shoot-1/any`、两营独立 `<local:master>/<local:slave>` 子网），逐营 `IADS 营链`、逐目标 `IADS 目标链`/`IADS 分配拓扑` 验收；`single` 与 `blueprint` 双格式兼容 | 3 营及以上、多指挥所/分布式 C2、双营目标数≠2、缺节点/并发/超 8 架仍按能力边界软拦 |
```

> 说明：本次未直接修改 `架构.md` 与 `基础需求.md`；如需同步，只补充上述 IADS 目标参数化/双营与验收口径，不改旧数字与历史口述。
