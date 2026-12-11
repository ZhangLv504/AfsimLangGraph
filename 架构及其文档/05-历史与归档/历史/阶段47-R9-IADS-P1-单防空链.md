# 阶段 47 R9-IADS-P1：IADS 单防空链

## 目标

把 P0 的官方 IADS 证据变成一条可由自然语言生成、可加载、可产生真实 BM 交战事件的单防空链，同时保持 `Laydown` 是唯一场景事实源。P1 只做显式六节点单链，不扩展 IFF、多营、多目标或分布式 C2。

## 关键证据修正

P0 使用官方 `basic_iads` 全量 demo，链路能跑通；但把它压成“指挥所 + 防空营 + TAR + TTR + 发射器”五节点后，真实引擎只产生 TAR 航迹，`BM_SENSOR_CUE / BM_ASSIGNMENT_CREATION / WEAPON_FIRED` 全为 0。TAR 常开或换成 `WSF_TRACK_PROCESSOR` 仍不能解决。

按官方 demo 加入 1 部 **预警雷达**（EW_RADAR，`WSF_RADAR_SENSOR` category EW）后，同一真实引擎立即产生：

- `BM_SENSOR_CUE=3`
- `BM_ASSIGNMENT_CREATION=6`
- `WEAPON_FIRE_REQUESTED=4`
- `WEAPON_FIRED=4`
- `WEAPON_HIT=1`
- `WEAPON_MISSED=3`

因此 P1 需求必须显式给出预警雷达，不能退回五节点。

## 支持范围

支持示例：

> 红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒。

节点与别名：

- IADS 指挥所：防空指挥所 / 防空指挥中心 / 防空指挥节点 / IADS 指挥所。
- 防空营：防空营 / 防空导弹营。
- 预警雷达：预警雷达 / 早期预警雷达 / 预警雷达站 / EW 雷达。
- 搜索雷达：搜索雷达 / 警戒雷达 / 目标指示雷达 / 目标捕获雷达。
- 跟踪雷达：跟踪雷达 / 跟踪照射雷达 / 制导雷达 / 火控雷达。
- SAM 发射器：防空导弹发射器 / 地空导弹发射器 / 防空导弹发射车 / 地空导弹发射车 / SAM 发射器。
- 目标：无人机 / UCAV / 无人作战飞机。

## 改动

### 需求事实与能力边界

- `domain/requirement/model.py`：新增 `IadsFact`，记录指挥所、营、预警雷达、TAR、TTR、发射器和目标计数；`complete/multiple` 由代码判定。
- 新增 `domain/requirement/extract_iads.py`：按固定别名和数量抽一条 IADS 链；缺项保留计数，不伪造节点。
- `domain/requirement/extractor.py`、`__init__.py`：接入并导出 IADS 事实。
- `domain/requirement/extract_capability.py`：新增 `_iads_flags()`；完整链不再报组织软拦，缺项报 `iads_chain_incomplete`，多节点报 `iads_multi`，IFF 写法报 `iads_iff` 近似；`_organization_flags()` 跳过 IADS 链 span。
- `domain/requirement/extract_units.py`：防空营映射到 `sam_battalion`，新增六类 IADS 单位；避免 command_post、sam_site 的短别名抢占。
- `laydown/roles.py`：新增 `iads_cmdr`、`sam_battalion`、`ew_radar`、`acq_radar`、`ttr`、`sam_launcher`；`sam_site` 去掉裸“地空导弹”别名，避免误吃发射器。
- `laydown/capability.py`：补充 IADS 类别的 `afsim_side` 与软拦集合。

### Laydown v2 与归一化

- `laydown/schema.py`：新增 `IadsChainSpec`，挂在 `MissionSpec.iads`；模型输入 schema 仍不暴露 missions；校验同阵营、目标异阵营、发射器在 executors、`mission.target == iads.target`；重复实例名同步重映射 IADS 引用。
- 新增 `domain/rules/iads.py`：`_apply_iads_chain_spec()` 确定性生成六节点、两条指挥组、两条指挥网和一条拦截任务；IADS 平台在末尾复位，避免二次归一化被通用规则改写。
- `laydown/pipeline.py`：新增第 38 个 Pass `apply_iads_chain`，`after=project_v2_entities`；`SEED_FIELDS` 增加 `spec.iads`。
- `domain/rules/entities.py`：通用 datalink 网络投影跳过 IADS 平台，避免生成 `blue_network` 等空壳网络。
- `laydown/count_hint.py`、`laydown/parse.py`：完整 IADS 链不要求模型逐节点声明角色，平台由确定性 Pass 生成。

### 组件与 IR

- 新增 `catalog/components/iads.py`：注册 5 个官方处理器组件（asset manager、battle manager、disseminate C2、sensors manager、weapons manager SAM），evidence 指向 P0 探针；生产门禁通过后 support_level 升为 supported。
- 新增 `laydown/build_ir/iads.py`：官方全局信号/数据链/天线/EW/ACQ/TTR 传感器、IADS_SAM 弹、UCAV 类型、六类平台类型与实例。
- `laydown/build_ir/globals.py`：有 IADS 链时追加 IADS 全局定义；通用通信组投影跳过 IADS 平台。
- `laydown/build_ir/__init__.py`、`laydown/render.py`：IADS 平台从通用类型/实例循环排除，单独追加；启用 BM 事件；实例写 `commander` 和 `command_chain`，保证 `<local:master>/<local:slave>` 网络成立。
- `afsim_ir/validate.py`：给 `WSF_UNCLASS_*`、`WSF_SIMPLE_SENSORS_MANAGER` 等官方处理器基类型加最小 allowlist。
- `blueprint/compose.py`：检测到 `MissionSpec.iads` 时 fail closed，明确拒绝“IADS P1 只支持单文件链路”，避免蓝图静默生成不完整工程。

### 事件与验收

- `afsim/evt.py`：新增 `bm_cues`、`bm_assignments`、`bm_statuses`、`fire_requests` 解析。
- 新增 `acceptance/iads_checks.py`：逐链校验传感→cue→分配→Wilco/Firing→开火请求→发射→HIT/MISSED 的顺序、对象和阵营；终端允许脱靶。
- `acceptance/checks.py`、`laydown/build.py`：接入 BM 事件证据和 IADS 验收。
- `regression.py`：新增 L3 `laydown-iads-chain`。
- `laydown/parse.py`：新增 `_lift_route_relative()`，把模型误写进 route 点的 `relative` 或 `anchor/bearing_deg/distance_km` 提升到平台级并丢弃无坐标航路点；这是全量回归中 `g128/g132` 暴露的既有模型输出形状问题，只做最小清洗。

### 测试与语料

- 新增 `tests/test_iads.py`；更新 `tests/test_laydown.py`、`tests/test_capability.py`、`tests/test_model_gateway.py`、`tests/golden/test_render_snapshot.py`。
- L2 新增 `tests/golden/fixtures/laydown-iads-chain.json` 和快照，输入从 22 份增至 23 份。
- gold 新增 `g136`–`g141`：3 条完整链、1 条 IFF 近似、2 条 unsupported。
- README、当前能力边界、当前框架图、部署态 JSON 字段手册、新增想定族操作规程已同步。

## 验证

### 真实引擎事件（L3 `laydown-iads-chain`）

- `mission.exe` 退出码 0，仿真 1800 秒。
- `SENSOR_TRACK_INITIATED=4`、`BM_SENSOR_CUE=3`、`BM_ASSIGNMENT_CREATION=6`、`BM_ASSIGNMENT_STATUS=6`、`WEAPON_FIRE_REQUESTED=4`、`WEAPON_FIRED=4`、`WEAPON_HIT=1`、`WEAPON_MISSED=3`。
- 首个 TAR cue 1522 s；launcher 分配 1522 s（TrackId `red_sam_launcher:1`，Weapon_Type `sam`）；Wilco 1522 s、Firing 1562 s；首发射 1562.5 s；终端 HIT 1619.85 s（KILLED）与 MISSED 1583.55 s。
- L3 报告：`workspace/regressions/20261201-121458/report.md`。

### 门禁

- `pytest -q`：**863 passed**。
- L2：**23 份输入一致，0 diff；25 passed**。
- 归一化幂等：**897/897**。
- import-linter：**4 kept / 0 broken**。
- L3：**26/26**。
- IADS gold 首轮：6/6 达标。
- 三条完整链 3/3 门禁：**9/9**（`workspace/nlu/r9-p1-iads-gate3/report.json`），升级后再跑 **9/9**（`workspace/nlu/r9-p1-final3/report.json`），mission_ok 全为 true，IADS 检查 0 失败。
- 升级后复核：3 supported / 1 approximated / 2 unsupported 全部达标（`workspace/nlu/r9-p1-iads-post-upgrade/report.json`）。
- 全量 gold：四批合并 **139/141**（`workspace/nlu/r9-p1-full/report.json`）；两条既有行为用例 `g128`、`g132` 因模型把 relative 写进航路点失败，最小清洗修复后单例复跑 **3/3、3/3**（`workspace/nlu/r9-p1-recheck-final/report.json`）；不写成为首轮 141/141。
- P0 探针证据：`Doc/历史/阶段47-R9-IADS-P0-探针.md`。

## 边界

- `supported` 仅覆盖显式六节点、单目标、官方 UCAV 几何、固定处理器参数与 Pk=0.7 的单链模板。
- 需求额外写“友方/中立/敌我识别”时，链仍生成，但 P1 未验证 IFF 过滤，整体为 `approximated`。
- 缺节点、多营/多雷达/多发射器、多目标/分批拦截、分布式 C2、分类 HELIOS、传感器融合、自定义 UCAV 几何、非 UCAV 目标均为 unsupported。
- 不生成蓝图 IADS；不新增 `Equipment` 族；不把 IADS 字段开放给模型。
- 概率杀伤与确定性链路分离：终端 HIT/MISSED 都算链路通过，不要求每次必杀。

## 回滚

- 回滚点：`83194507`（P0 文档提交）。
- 实现提交：`738bb341`。
- 回滚实现提交即可移除 IADS 生产链；非 IADS 场景的渲染与既有 L2 快照保持不变。P0 探针脚本与文档不属本切片，不需要回滚。

## 附录：`架构.md` 增量 diff

```diff
+│  ├─ domain/requirement/extract_iads.py   显式 IADS 单链事实
+│  ├─ domain/rules/iads.py                  第 38 个 Pass：IADS 链、指挥组/网/任务
+│  ├─ catalog/components/iads.py            官方 IADS C2 处理器组件
+│  ├─ laydown/build_ir/iads.py              IADS 全局定义/平台类型/实例
+│  └─ acceptance/iads_checks.py             BM 传感→分配→发射→终端验收
+│
+| 归一化 | 38 个显式 Pass；末尾在通用实体投影后生成 IADS 单链 |
+| 部署结构 | MissionSpec 增加可选 IadsChainSpec；仍不开放给模型 |
+| 组件 | 新增 IADS 处理器族，evidence 指向 R9-IADS-P0 探针 |
+| 验收 | 部署态新增 IADS 事件因果检查；L3 增 laydown-iads-chain |
```
