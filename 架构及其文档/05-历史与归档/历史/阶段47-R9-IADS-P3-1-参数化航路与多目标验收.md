# 阶段 47 R9-IADS-P3-1：IADS 目标航路参数化、低空 BM 适配与多目标逐目标验收

- 日期：2026-12-17（Asia/Shanghai）
- 分支：`main`
- 基线提交：`4a0c7e92`（`docs(阶段47-R9): 回填 P0 探针提交号`）
- 性质：P3-1 生产接入切片（**只做 P3-1，不做 P3-2 双防空营**）
- 状态：已完成（实现 + 文档；门禁全绿）

## 目标

按 [阶段47-R9-IADS-P3 多营与参数化航路 P0 探针](阶段47-R9-IADS-P3-多营与参数化航路-P0-探针.md) 已证实的结论，把 IADS 单链从“固定东侧 400 km / 10668 m / 460 kts 的 UCAV 靶路”升级为确定性参数化接入：

1. **Spec 抽取**：从需求显式提取目标来袭方位、初始距离、飞行高度与飞行速度，缺项保持默认；不新增残差。
2. **Schema / 归一化**：`IadsChainSpec` 增加可选目标参数（默认 `None`）与 `bm_target_kind`；`apply_iads_chain` 按参数生成航路、目标首点从「方位+距离」起飞、飞越阵地后向反方向延伸；多目标未写间距时横向 20 km 不重叠；保持二次归一化严格幂等。
3. **IR / 组件**：目标高度低于 UCAV BM 的 high 带（< 9144 m）或速度不在 med 带（250–600 kts）或非 UCAV 目标时自动改用已实证的 `target_kind="any"` 宽带；默认 10668 m / 460 kts 仍走 `target_kind="ucav"`；`IADS_SAM_WEAPON` 全局弹量与发射器 `quantity` 同步；`single` 与 `blueprint` 双格式兼容。
4. **验收**：`BM_ASSIGNMENT_CREATION` 的被分配平台取 `TrackId` 前缀 `<platform>:<n>`；多目标（`count >= 2`）逐目标校验「建迹 → BM 分配 → 发射 → 终端」，无同目标重复发射器级分配；击杀前具名目标 0 条 `BM_CANTCO_ASSIGNMENT`（击杀后 `target=unknown` 的 `No Master Track` 清理不计失败）；显式目标参数时校验目标首点方位/距离/高度/速度。

硬约束保持不变：`extract_capability.py` 的 `iads_multi`（多营）与 `iads_multi_target`（同时并发拦截 / 超 8 架）软拦口径不变；`Laydown` 仍是唯一事实源；模型输入 schema 仍只暴露 v1 子集；`架构.md` 与 `基础需求.md` 未修改。

## 改动

### 1. Spec 与抽取

- `afsim_lg/domain/requirement/model.py`
  - `IadsFact` 增加可选 `target_bearing_deg` / `target_distance_km` / `target_alt_m` / `target_speed_kts`（默认 `None`，不再强制写死 90° / 400 km），以及 `param_refs: list[SourceRef]` 供残差按原文区间认领；`RequirementSpec._validate_sources` 同步校验 `param_refs` 满足 I2 区间不变式。
- `afsim_lg/domain/requirement/extract_iads.py`
  - 从目标所在句确定性提取：方位（正北/正西/东北/西南/东侧…）、与方位配对的公里距离、`高度 N 米/公里`（排除“轨道高度”）、`速度/以 N 节/kts/公里每小时/马赫`；`extract_iads` 仅把显式命中的字段写入 `IadsFact`，缺项保留 `None`。
- `afsim_lg/domain/requirement/extract_residual.py`
  - 事实来源区间纳入 `param_refs`，显式高度/速度/方位写法不再产生未认领残差。

### 2. Schema 与归一化

- `afsim_lg/laydown/schema.py`
  - `IadsChainSpec` 增加可选字段 `target_bearing_deg`、`target_distance_km`、`target_alt_m`、`target_speed_kts`、`bm_target_kind`（均默认 `None`）；`weapon_quantity` 上限由 8 放宽到 64 以容纳多目标备弹（单目标仍为 4）。
- `afsim_lg/domain/rules/iads.py`
  - `_apply_iads_chain_spec`：显式 `IadsFact` 参数优先，缺项回退既有 `spec.relations`（80–400 km）再回退默认 `90° / 400 km / 10668 m / 460 kts`；`_ensure_ucav` 支持 `speed_kts`；终点航段长度取 `max(400 km, start_distance_km)`；多目标默认横向间隔 20 km（沿用 P0 Case 2 布势）且 `spacing_bearing_deg` 垂直于来袭方向；默认弹量继续 `max(4, total_targets * 2)`（单目标 4 枚）；`bm_target_kind` 由目标角色/高度/速度确定性判定并写回链；`iads_names` 清理范围含平台基名，保证多目标二次归一化不残留补装备/夹速度/设航向的 `auto_notes`。
- `afsim_lg/laydown/pipeline.py`、`afsim_lg/laydown/pipeline_audit.py`
  - `apply_iads_chain` 的 `reads` 契约补齐其实际读取的 `spec.relations`、`spec.timing`；Pass 说明与测试引用同步登记 `tests/test_iads_p3_param_multi.py`。

### 3. IR、组件与双格式

- `afsim_lg/laydown/build_ir/iads.py`
  - `_bm_target_kind`：优先使用链上 `bm_target_kind`；未写时（含历史快照 fixture）按目标 `role != uav`、`alt_m < 9144 m`、速度不在 `[250, 600)` 判定 `"any"`，否则 `"ucav"`。
  - `_iads_sam_quantity`：`iads_globals` 中 `weapon IADS_SAM_WEAPON` 的 `quantity` 取所有链发射器 `max(4, weapon_quantity)`（默认 4，多目标与 `_sam_launcher_block` 的 `quantity` 同步）。
- `afsim_lg/blueprint/compose.py`
  - 放开 IADS 蓝图限制：IADS 全局定义经 `_globals → iads_globals` 进入 `globals.txt`；族专属 `platform_type` 模板块与实例由 `iads_platform_types` / `iads_instances` 写入 `main.txt`（IADS 模板不拆客户组件）；`event_output` 追加 `IADS_EVENT_NAMES`；`single` 与 `blueprint` 静态检查与真 `mission.exe` 运行均通过。

### 4. 事件解析与验收

- `afsim_lg/afsim/evt.py`
  - `bm_assignments` 增加 `assigned_platform`，并将 `assigned` 修正为 `TrackId` 前缀 `<platform>:<n>` 对应的被分配平台；新增 `bm_cantcos` 明细解析 `BM_CANTCO_ASSIGNMENT`（含 `assignee/target/assigning/track_id/reason`）与 `to_dict` 导出。
- `afsim_lg/acceptance/iads_checks.py`
  - 保留原有单链聚合检查与 IFF 负向验收；新增：
    - 多目标（`count >= 2`）逐目标 `IADS 目标链 <inst>`：建迹 → 发射器级 BM 分配 → `WEAPON_FIRED` → `WEAPON_HIT/MISSED` 及时间顺序；
    - `IADS 分配去重`：同一目标不得出现多条发射器级分配；
    - `IADS 击杀前 CANTCO`：具名目标在击杀前出现 `BM_CANTCO_ASSIGNMENT` 判失败，击杀后 `target=unknown` 清理忽略；
    - 显式参数时 `IADS 目标航路`：校验目标首点相对发射器阵地的方位/距离/高度/速度。

### 5. 测试与 gold

- `tests/test_iads_p3_param_multi.py`（新增 19 项：17 离线 + 2 引擎）：Spec 抽取（正北 180 km/6000 m/420 kts、正西 250 km/12000 m、公里每小时换算、默认项保持 None、多目标无残差）、归一化幂等、参数化航路/终点延伸、BM `ucav/any` 自动切换、多目标 20 km 横距与弹量、`single`/`blueprint` 双格式渲染与静态检查、全局弹量同步、事件解析、逐目标验收正反例（缺终端、重复分配、击杀前 CANTCO、击杀后 unknown 清理、航路参数不符）、真引擎正北 6000 m 完整链与 2 目标逐目标完整链。
- `tests/test_iads.py`：蓝图用例由“拒绝 IADS”更新为 IADS 蓝图装配断言；#82 多目标假事件补齐 `_2` 实例事件。
- `tests/test_laydown.py`：`apply_iads_chain` reads 契约期望同步。
- `tests/nlu/gold.json`：新增 `g153-iads-north-6000m`、`g154-iads-two-targets-param` 2 条 `supported`（gold 152→154；supported 117→119）。

## 实测验证（2026-12-17）

| 门禁 | 命令 | 结果 |
|---|---|---|
| import-linter | `.venv\Scripts\lint-imports.exe` | **9 kept / 0 broken**（Analyzed 196 files, 788 dependencies） |
| L2 黄金快照 | `.venv\Scripts\python.exe scripts/update_golden.py` | **34 份快照一致**（0 diff） |
| 幂等审计 | `.venv\Scripts\python.exe scripts/audit_idempotent.py` | **检查 1394 项，失败 0**；报告 `workspace/nlu/20261217-214559-idempotent/report.md` |
| Spec 对比 | `.venv\Scripts\python.exe scripts/compare_spec.py` | 处理 154/154；**R1 分类指标门禁 `True`**；residual **1 条**（仍仅 g123 behavior，未回升）；人工 gold 一致 **137/139（98.56%）**（g153/g154 均一致）；退出码 1 来自既有 4 条「待人工归因」（g21/g81/g140/g141），非本次回归；报告 `workspace/spec/20261217-214214-spec/report.md` |
| 定向离线测试 | `.venv\Scripts\pytest.exe tests/test_iads.py tests/test_iads_nonucav.py tests/test_rules_no_raw_text.py tests/test_pipeline_audit.py tests/test_laydown.py tests/test_checks.py tests/golden/test_render_snapshot.py tests/test_iads_p3_param_multi.py -q -m "not engine"` | **419 passed / 5 deselected** |
| 关联离线回归 | `.venv\Scripts\pytest.exe tests/test_requirement_spec.py tests/test_capability.py tests/test_evt.py tests/test_blueprint.py tests/test_stage47_a1_spec_coverage.py -q -m "not engine"` | **145 passed** |
| 真引擎全量 | `.venv\Scripts\pytest.exe -m engine -q` | **22 passed / 1879 deselected**（含新增 IADS P3-1 2 项；收集总数 1901） |
| 新增 gold 真模型+真引擎 | `.venv\Scripts\python.exe scripts/eval_nlu.py --case g153-iads-north-6000m --case g154-iads-two-targets-param --repeat 3 --out workspace/nlu/stage47-iads-p3-1 --run-prefix s47iads31` | **2/2 supported，6/6 次运行通过，pass@3 = 2/2，项覆盖率 1.0，flaky 0，failed_at_k 空**；报告 `workspace/nlu/stage47-iads-p3-1/report.json` / `report.md` |

补充真引擎交叉验证：以 P3-1 生成的正北 180 km / 6000 m 参数化单链按 `blueprint` 双格式渲染后真实运行 `mission.exe`，`mission ok`、0 错误、`evaluate_iads_chain` 10 项检查全通过。

## 复核修复（`417b1e0b`，2026-12-17）

- **提交**：`417b1e0b`（git 短号 `417b1e0`）`fix(阶段47-R9): 区分 IADS 二轮补射重分配与并发重复并修正去向介词起飞方位`。
- **P2-1 验收去重口径**（`afsim_lg/acceptance/iads_checks.py`）：新增 `_start_time_sec` / `_is_concurrent_duplicate`；同一目标相邻两条发射器级分配仅在「`Start_Time` 相同」或「`[prev.time, curr.time]` 内既无该发射器对该目标的 `Havco*` 状态、也无 `WEAPON_HIT/MISSED` 终端事件」时判重复；首轮齐射脱靶/`Havco` 结算后的二轮补射重分配视为合法。逐目标 `IADS 目标链 <inst>` 与 `IADS 分配去重` 检查对单/多目标链统一执行，仍取最早分配/发射/终端事件。
- **P2-2 去向介词起飞方位**（`afsim_lg/domain/requirement/extract_iads.py`）：目标方位/距离正则捕获前缀介词 `prep`；`从/由/自/在/于` 或无介词保持起点方位，`往/向/朝` 表航向时起点方位取 `(deg + 180) % 360`（“向西飞来”→90°、“朝南突防”→0°）；既有 `从正北 180 公里外`、`从正西 250 公里外`、`东北方向` 用例不变。
- **新增单测**（`tests/test_iads_p3_param_multi.py`）：`test_iads_dedup_allows_salvo2_reengagement_after_miss_and_rejects_overlap`（639→700/705 脱靶 + 706 Havco→711 二轮分配→738 命中通过；无结算 639/640 重叠与同 `Start_Time` 反例失败）与 `test_extract_iads_heading_preposition_inverts_entry_bearing`（向西/朝南/从正西/从正北/东北方向）。
- **实测门禁（本次复核修复实跑）**：`lint-imports` **9 kept / 0 broken**（Analyzed 196 files, 788 dependencies）；`update_golden.py` **34 份快照一致**；`audit_idempotent.py` **检查 1394 项，失败 0**（报告 `workspace/nlu/20261217-222054-idempotent/report.md`）；`.venv\Scripts\pytest.exe tests/test_iads_p3_param_multi.py tests/test_iads.py tests/test_iads_nonucav.py tests/test_rules_no_raw_text.py tests/test_pipeline_audit.py -q` **100 passed**（含真引擎用例）。

## 边界

- 只实现 P3-1；**双防空营（P3-2）仍不做**，`iads_multi` 软拦口径保持不变。
- `iads_multi_target` 软拦口径保持不变：单发射器“同时拦截/并发拦截/多方向同时”或多目标总数 > 8 仍为 `unsupported` 软拦；单营单链连续多目标（≤8）按 P0 已证实的**串行接战**放行并逐目标验收，不声明并行接战。
- 目标航路仅支持「方位 + 初始距离 + 高度 + 速度」四参数，不支持任意逐目标航路点/不同目标不同参数（多目标共享同一航路段并横向偏移）。
- BM 高度带自动切换按已实证边界：UCAV 目标默认高度 ≥9144 m 且速度落在 `[250, 600)` kts 走 `"UCAV"` 行，否则走 `"any"` 全宽带；未实测更低高度/更小 RCS/更远距离的包线。
- `blueprint` 下 IADS 模板块保留在 `main.txt`、全局定义入 `globals.txt`，不由客户组件槽位覆盖；非 UCAV 目标仍按通用平台渲染。
- 未修改 `架构及其文档/01-架构与设计/架构.md` 与 `架构及其文档/03-需求与能力边界/基础需求.md`；`workspace/`、`.box-agent/`、`.workbuddy-ai/` 未暂存。

## 回滚

- 回滚点：基线 `4a0c7e92`。
- 实现提交：`feat(阶段47-R9): IADS P3-1 目标航路参数化、低空 BM 适配与多目标逐目标验收`（`4976287`）。
- 文档提交：`docs(阶段47-R9): 归档 IADS P3-1 文档并回填实现提交号`（`ba66d366`）。
- 复核修复提交：`417b1e0b`（`fix(阶段47-R9): 区分 IADS 二轮补射重分配与并发重复并修正去向介词起飞方位`）。
- 回滚方式：按上述两笔本地提交反向 `git revert`，或 `git reset --hard 4a0c7e92`（会同时丢弃本次文档）。实验/报告目录位于 `workspace/`，不参与提交，可保留作证据或手动清理。

## 附录：给 `架构.md` 的建议 diff（由用户决定是否合入）

> 以下只列建议改动点（未修改 `架构.md`；应用前请按该文件当前行号校准）：

```diff
--- a/架构及其文档/01-架构与设计/架构.md
+++ b/架构及其文档/01-架构与设计/架构.md
@@
 ## 2. 目录结构
@@
-│  │  ├─ build.py               解析→归一化→渲染→静态检查→mission→验收→修复
+│  │  ├─ build.py               解析→归一化→渲染→静态检查→mission→验收→修复
+│  │  ├─ build_ir/iads.py       IADS 单链模板与 IR：目标参数化航路、BM 目标带自动判定、全局弹量同步
@@
-│  ├─ domain/rules/                  确定性规则：数量、几何、编制、装备、轨道、时间、IADS
+│  ├─ domain/rules/                  确定性规则：数量、几何、编制、装备、轨道、时间、IADS（含目标参数化）
@@
-│  └─ blueprint/                三层蓝图链路（并行）
+│  └─ blueprint/                三层蓝图链路（并行；IADS 全局定义入 globals、模板块与实例入 main）
@@
 ## 3. 工作流
@@
 | 行为层 | 模型只写 `edit platform` 片段；校验平台名（含多平台实例名）、`PLATFORM.Xxx()` 与变量方法白名单、禁止重写工程；通过后插到 `event_output` 之前 | 片段不合规重试 3 次，仍失败则「行为片段」检查项记失败 |
+| IADS 目标 | 单链六节点支持目标参数化航路（方位/初始距离/高度/速度，缺项沿用 90°/400 km/10668 m/460 kts）；UCAV 低空（< 9144 m）/速度带外或非 UCAV 自动改用 BM `target_kind="any"`；单营 ≤8 目标串行接战并逐目标验收（建迹→发射器级分配→发射→终端）、无重复分配、击杀前具名目标无 CANTCO；`single` 与 `blueprint` 双格式兼容 | 缺节点/多营/并发/超 8 架仍按能力边界软拦 |
@@
 | 验收 | 契约检查（结构自检）+ 功能检查...+ 行为检查... | 任一检查项 `ok=false` 即 `failed` |
+| IADS 验收 | `acceptance/iads_checks.py` 逐链保留原有聚合检查与 IFF 负向验收；新增逐目标链、`IADS 分配去重`、`IADS 击杀前 CANTCO`、显式参数时 `IADS 目标航路`；`evt.py` 解析 `assigned_platform`（TrackId 前缀）与 `bm_cantcos` | 击杀后 `target=unknown` 的 `No Master Track` 清理不计失败 |
```

> 说明：本次未直接修改 `架构.md` 与 `基础需求.md`；如需同步，建议只补充上述四处口径（目录职责、IADS 目标参数化与 BM 适配、逐目标验收项、蓝图兼容），不要改动既有数字与历史阶段口述。
