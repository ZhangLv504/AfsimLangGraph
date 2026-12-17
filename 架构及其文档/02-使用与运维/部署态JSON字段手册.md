# 部署态 JSON 字段手册

本文档汇总"部署态"链路（`afsim_lg/laydown/`）当前**全部结构化输出**：模型产出的部署结构、由它确定性推导的验收契约、渲染出的 AFSIM 构件、落盘的运行报告，以及 CLI 摘要。

对应代码位置：

| 层 | 代码 |
| --- | --- |
| 部署结构定义 | `afsim_lg/laydown/schema.py` |
| 解析与流程编排 | `afsim_lg/laydown/build.py`（`parse_laydown` / `_contract_of` / `deploy` / `_function_checks` / `_requirement_checks` / `_effect_checks` / `_behavior_checks`） |
| 模板渲染 | `afsim_lg/laydown/build_ir/`（`common` / `globals` / `platforms` / `weapons` / `sensors` / `space` / `iads`；`render.py` 已降为兼容壳，只剩 `build_ir` / `render` 并兼容导出 `type_name` / `to_dms`；IR 渲染是唯一路径，无 legacy 回退） |
| 契约定义 | `afsim_lg/contract.py`（`ScenarioContract` / `PlatformSpec` / `Expectation`） |
| 检查与证据 | `afsim_lg/acceptance/checks.py`（`evaluate`）+ `function_checks.py` / `requirement_checks.py` / `geometry_checks.py` / `sequence_checks.py` / `iads_checks.py`（`spec_utils.py` 提供 spec 口径工具；需求检查以 `RequirementSpec` 为唯一信源，无 legacy 双口径） |
| 命令行 | `afsim_lg/cli.py`（12 个子命令，详见 `架构及其文档/02-使用与运维/使用流程.md` §6） |

---

## 0. 数据流总览

```
自然语言需求
   │  capability.scan 三档判定 → extract_requirement_spec 抽取原文事实（全链路复用）
   │  LAYDOWN_SYSTEM + json_mode，失败最多重试 3 次；耗尽时 fallback_synth 零 LLM 合成
   ▼
① laydown.json      —— Laydown 结构（本文第 1 节；40-Pass 归一化 + decisions.json 留痕）
   │  _contract_of() 确定性推导，不调用模型
   ▼
② contract          —— ScenarioContract.from_laydown() 确定性派生（第 2 节）
   │  tactic 模式先走 Stage B（L1 宏 → L2 原子积木 → L3 自由脚本）生成 behavior.txt 合入
   │  build_ir()/compose() 确定性装配，同一份 Laydown 永远同一份文本
   ▼
③ main.txt          —— AFSIM 工程（第 3 节的字段→构件映射；blueprint 另有 globals/components）
   │  mission.exe → output/events.evt → parse_evt()
   ▼
④ checks / evidence —— 检查项与证据（第 4.3、4.4、4.5 节）；失败按来源分流修复/回退
   ▼
⑤ manifest.json     —— 完整运行报告（第 4 节，含 mode/format/deliverable/behavior_layer/degradations）；CLI 另打印摘要（第 5 节）
```

现行链路是正交双模式：生成模式 `laydown`（纯态势，行为词剥离披露）/ `tactic`（含行为层，`build` 为其别名）× 输出格式 `single`/`blueprint`（`blueprint` 子命令是后者的快捷入口，默认前者模式），再加不走 `deploy()` 的离线 `asset`/`asset-batch`；旧 `graph` / `run` 自由生成链路已在阶段 44 S1′ 删除。所有自然语言路径共用 `Laydown`、引擎与验收，区别只是是否叠加行为层与工程装配方式。

---

## 1. 第一层：部署态结构 `Laydown`（落盘为 `laydown.json`）

### 1.1 顶层字段

| 字段 | 类型 | 约束 | 默认值 | 含义与去向 |
| --- | --- | --- | --- | --- |
| `schema_version` | `int` | 接受 `1` / `2`，输入 v1 自动升级 | `2` | 部署结构版本，由代码提供并透传给验收契约；模型只输出 v1 子集且不声明版本，不能声明未来版本 |
| `scenario` | `str` | 无校验 | `""` | 一句话概括。写进 `main.txt` 文件头注释、契约 `summary`、报告 |
| `duration_sec` | `float` | `> 0` | `300.0` | 仿真时长（秒）。渲染成 `end_time <值> sec`，同时作为契约时长检查项 |
| `radar_frequency_mhz` | `float` | `> 0` | `9000.0` | 全场景雷达工作频率。雷达 transmitter 用它，ESM 收 `f±1000 MHz`，干扰机发 `f±500 MHz` 且 `StartJamming` 对准 `f`，保证干扰真能落在雷达带宽内 |
| `radar_range_km` | `float \| None` | `0 < 值 ≤ 1000` | `None` | 需求写明的雷达探测距离（公里）。渲染成 `one_m2_detect_range`（km→nm）与 `maximum_range`（1.3 倍余量）；`None` 时用模板默认 80 nm。需求没写时 `parse_laydown` 会把模型自填的值清掉 |
| `platforms` | `list[PlatformUnion]` | 按 `domain` 判别；缺省 `air` | `[]` | 平台声明列表，公共字段在 `PlatformSpec`，域字段由五域具体模型承载（见 1.2） |
| `behaviors` | `list[BehaviorRule]` | 受控行为 IR | `[]` | 战术规则，继续由行为编译器消费 |
| `unmapped_behaviors` | `list[UnmappedBehavior]` | 未映射行为残差 | `[]` | 显式记录未闭环写法 |
| `groups` | `list[GroupSpec]` | 成员引用平台声明或实例 | `[]` | 编组/编队；归一化可派生 `source=derived` 实体，`behavior_ids` 反向关联根行为规则 |
| `networks` | `list[NetworkSpec]` | `datalink` / `command_chain` | `[]` | 通信网或指挥链；归一化按 `comm/commander` 派生 |
| `areas` | `list[AreaSpec]` | 圆或多边形 | `[]` | 任务区、巡逻区、禁区；闭环巡逻航路可派生多边形 |
| `missions` | `list[MissionSpec]` | 执行者、目标、区域、时间窗、可选 `iads` 链 | `[]` | R9 新想定族挂载点；R8 只关联既有任务，R9-IADS 由确定性 Pass 生成 IADS 单链任务 |
| `auto_notes` | `list[str]` | — | `[]` | 结构归一化的留痕（例如"双方初始重合，已按 40 km 默认间隔分开"），报告里有同名检查项 |

### 1.2 `PlatformSpec`（`platforms[]` 元素）

v2 使用 `domain` 判别的五域 union：`AirPlatformSpec`、`GroundPlatformSpec`、`SurfacePlatformSpec`、`SubsurfacePlatformSpec`、`SpacePlatformSpec`。公共字段保留在 `PlatformSpec`；`WaveFields`、`WeaponLoadout` 由具体域模型继承，`GroundOrgFields` 只属于 ground，`SpaceFields` 只属于 space。旧代码读取不适用域的 `org_*` / `orbit_*` 时返回 v1 默认值，平台改变 `domain` 会自动重分类。

| 字段 | 类型 | 约束 | 默认值 | 含义与去向 |
| --- | --- | --- | --- | --- |
| `name` | `str` | 必填，无格式校验（prompt 要求英文小写+下划线、同方不重名） | — | 平台名。`count == 1` 时直接作实例名，否则生成 `name_1 … name_N` |
| `side` | 枚举 | `red` / `blue` / `green` / `white` | 必填 | 阵营。渲染成 `side <值>`，并决定通信组名 `<SIDE>_NET` 与类型名前缀 |
| `role` | `str \| None` | 见 1.8 的角色表 | `None` | 机型角色。决定 `domain`、必备装备与高度/速度包线；缺省时按平台名里的英文别名推断 |
| `model` | `str \| None` | 见 1.9 的机型表 | `None` | 具体机型。决定 `platform_type` 命名、雷达特征（`radar_signature`）与对 1 m² 目标的探测距离，并提供比角色更精确的包线；缺省时按平台名推断（`red_j20` → `j20`），都认不出则忽略并留痕 |
| `model_mention` | `str \| None` | — | `None` | 需求原文点名的装备型号原词（可超出内置机型表），由抽取层写入，供资产库链接使用；模型输入 schema 不开放该字段 |
| `asset_key` | `str \| None` | — | `None` | 统一资产库链接结果（`afsim_lg/assets/` 解析出的语料键）。**只由归一化链接写入、不开放给模型**；歧义或多义时保持 `None` 并记 `default_fallbacks` |
| `domain` | 枚举 | `air` / `ground` / `surface` / `subsurface` / `space` | `air` | 空间域。决定 mover 类型；`air`/`space` 额外写 `spatial_domain`；`space` 不写 route，改写 `initial_state_lla` |
| `count` | `int` | `1 ≤ count ≤ 200` | `1` | 同型平台总数，只影响实例个数，不复制类型定义 |
| `heading_deg` | `float \| None` | `0 ≤ 值 < 360` | `None` | 绝对朝向（0=正北，顺时针）。有值时实例块写 `heading <值> deg`；有航路的平台由首段方向决定朝向，通常留空。需求只点名一方时，其它方被模型补上的值由 `_prune_heading` 清空并留痕 |
| `wave_count` | `int` | `1 ≤ 值 ≤ 12` | `1` | 分几批进场；`count` 是总数，按批均分（每批 `ceil(count/批数)`） |
| `wave_interval_sec` | `float` | `0 ≤ 值 ≤ 86400` | `0` | 固定批间隔（秒，上限 24 小时）。需求里写“1 分钟/1 小时”时先换算成秒；`wave_intervals` 为空时生效，第 k 批渲染 `creation_time (k-1)×间隔` |
| `wave_intervals` | `list[float]` | 每项 `0–86400`，最多 11 项 | `[]` | 逐批间隔（相邻两批各一项，共 `wave_count-1` 项）；非空时优先于 `wave_interval_sec`，第 k 批的入场时刻是前 k-1 段间隔之和 |
| `wave_start_sec` | `float` | `0 ≤ 值 ≤ 86400` | `0` | 首批入场时刻（秒）。0 表示仿真开始即入场；第 k 批为首批时刻加前 k-1 段间隔之和 |
| `route` | `list[Waypoint]` | 可为空 | `[]` | 航路点序列（见 1.3）。长度 ≥2 走 `route` 块，长度 1 走单点 `position` |
| `equipment` | `list[ComponentRef]` | 自动按 family 去重、保持声明顺序 | `[]` | 装备清单。`"radar"` 等价于 `ComponentRef(family="radar")`；显式变体写 `{"family":"radar","variant":"...","params":{...}}`，渲染时按 R6 注册表校验并构建 |
| `commander` | `bool` | — | `false` | 是否作指挥节点。为真时**等价于带 `comm`**：加数据链、加入本方网络、航迹对外上报 |
| `org_unit` | `str \| None` | — | `None` | 编制单元名（装甲/坦克/机步/炮兵/火箭炮），由解析层按需求填，模型不用写 |
| `org_companies` | `int` | `0 ≤ 值 ≤ 64` | `0` | 每个营下辖的连数；营级编制时通常 >0 |
| `org_battalions` | `int` | `0 ≤ 值 ≤ 64` | `0` | 每个旅/团下辖的营数；>0 时生成旅—营—连—车四级链 |
| `org_per_unit` | `int` | `0 ≤ 值 ≤ 200` | `0` | 每个连的实例数；>0 时渲染 `command_chain ARMY` |
| `relative` | `RelativePlacement \| None` | `anchor` 必须在它之前声明 | `None` | 相对参照平台部署（见下）。给了它就用算出的首点覆盖 `route[0]` 的位置，`route` 里的高度与速度仍然生效 |
| `spacing_km` | `float` | `0 ≤ 值 ≤ 200` | `1.0` | 同型多平台的展开间隔。0 表示完全重合，会被「编队间距」判失败 |
| `spacing_bearing_deg` | `float` | `0 ≤ 值 < 360` | `90.0` | 展开方向；0 为正北，90 为正东 |
| `layout` | `LayoutSpec \| None` | 见 1.2.2 | `None` | 同型多实例的静态布势输入（形状/间距/朝向）。**只由归一化 Pass `apply_formation_shape` 按需求事实写入，不开放给模型**；`None` 表示走旧等间距直线展开 |
| `formation_slots` | `list[FormationSlot]` | 长度 = 波次展开后实例总数 | `[]` | 每实例局部航向系槽位 `(forward_m, right_m)`；空 = 走旧直线展开。渲染/取证时由 `laydown/layout.py` 按参考航向旋转为地理坐标 |
| `formation_leader_index` | `int` | `≥ 0` | `0` | 长机在每波中的下标（横队为中间槽，楔形/纵队/梯队/网格为 0） |
| `orbit_alt_km` | `float` | `150 ≤ 值 ≤ 40000` | `550` | 卫星轨道高度（公里），只对 `space` 域生效。圆轨道是轨道高度，**椭圆轨道下是近地点高度**。需求写“高度 500 公里”时落在它上面；越界值会被 `_sanitize_payload` 删键退回默认 |
| `orbit_incl_deg` | `float` | `0 ≤ 值 ≤ 180` | `90` | 卫星轨道倾角（度，>90 为逆行）。与星下点纬度一起换算初速方位角：`sin A = cos i / cos φ`。TLE 卫星由根数第二行第 9–16 列覆盖 |
| `orbit_ecc` | `float` | `0 ≤ 值 ≤ 0.9` | `0` | 偏心率。需求写“偏心率 0.2”时落在这里；给了 `orbit_apo_alt_km` 时按近远地点反算，优先级更高 |
| `orbit_apo_alt_km` | `float \| None` | `0 < 值 ≤ 40000` 且大于 `orbit_alt_km` | `None` | 远地点高度（公里）。与 `orbit_alt_km` 一起决定半长轴，渲染层按活力公式算近地点速度 |
| `orbit_tle` | `list[str]` | 两行、各 ≥65 字符 | `[]` | 两行根数原文。有值时改用 `WSF_NORAD_SPACE_MOVER` 的 `orbit … end_orbit`，实例不再写 `initial_state_lla`（星下点由根数决定） |
| `orbit_burn_sec` | `float \| None` | `0 ≤ 值 ≤ 86400` | `None` | 单次切向变轨的点火时刻（秒）。与 `orbit_burn_dv_mps` 必须成对出现 |
| `orbit_burn_dv_mps` | `float \| None` | `0 < 值 ≤ 3000` | `None` | 变轨速度增量（米/秒）。脚本用 `WsfTangentManeuver` 沿速度方向施加 |
| `weapon_quantity` | `int` | `1 ≤ 值 ≤ 48` | `2` | 单机载弹总量。参与 `platform_type` 命名，渲染时按 `magazine_depth` 拆成挂架与备弹 |
| `weapon_range_km` | `float \| None` | `0 < 值 ≤ 500` | `None` | 武器交战门限（公里），**只承载需求写明的射程**。需求没写时为 `None`，由弹种默认表决定（aam/sam 40、arm 40、tbm 300、atgm 4、spaa 6、gun 3；间瞄按射表）；模型自行填的值会被归一化清空并留痕。渲染成交战脚本里的 `MAX_RANGE`，自动射手再按模板包线取小值发射 |
| `magazine_depth` | `int` | `1 ≤ 值 ≤ 24` | `2` | 挂架深度。总弹量大于它时会有多轮“打空 → 装填”；≥ 弹量则无备弹 |
| `reload_increment` | `int \| None` | `1 ≤ 值 ≤ 24` | `None` | 每次装填几枚；`None` 表示等于 `magazine_depth`。填得更大就是“打 2 装 3” |

#### 1.2.1 v2 关系实体与迁移

| 实体 | 关键字段 | 校验与来源 |
| --- | --- | --- |
| `GroupSpec` | `name`、`members`、`leader?`、`formation`、`spacing_km`、`spacing_bearing_deg`、`source`、`behavior_ids` | 成员必须引用平台声明或实例；leader 必须在 members 中；behavior_ids 必须引用根 `behaviors` 的规则 ID |
| `NetworkSpec` | `name`、`members`、`kind`、`commander?`、`source` | 成员必须引用平台；commander 必须在 members 中 |
| `AreaSpec` | `name`、`kind`、`geometry`、`source` | `geometry` 为 circle（中心+半径）或 polygon（至少 3 点） |
| `MissionSpec` | `name`、`executors`、`target?`、`area?`、`start_sec?`、`end_sec?`、`source`、`behavior_ids`、`iads?` | 执行者/目标引用平台或 group，区域引用 area；结束时间不得早于开始时间；behavior_ids 必须引用根 `behaviors` 的规则 ID；`iads` 只由 `apply_iads_chain` 生成 |

`source=explicit` 由调用方显式提供；`source=derived` 由末尾的 `project_v2_entities` Pass 重建。该 Pass 只把既有 `member_roles`/多实例编队投影为 group，把 `comm/commander` 投影为 network，把有明确巡逻事实的闭环航路投影为 patrol area；不凭空生成 mission。R8 起，根 `behaviors` 仍是规则唯一事实源，`GroupSpec/MissionSpec.behavior_ids` 按执行者与成员/任务执行者交集重建反向索引，不复制规则，也不把索引编译成新 AFSIM 行为。

#### 1.2.2 `LayoutSpec` 与静态队形布势（Slice 1）

`LayoutSpec` 字段：`shape`（`line` 横队 / `column` 纵队 / `wedge` 楔形 / `diamond` 菱形 / `echelon` 梯队 / `grid` 网格）、`spacing_m`（米，`None` 回落需求间距或 `spacing_km`；地面网格无显式间距时默认 100 m）、`files`（网格每排数量，缺省 `ceil(sqrt(N))`）、`heading_deg`（缺省依次取平台航向、首段航路、`spacing_bearing_deg`）、`center_on_anchor`（网格/集结为 `true` 即锚点为中心；战术队形为 `false` 即长机为锚点）、`jitter_m`（v1 固定 0）。

触发规则：需求显式写形状词（楔形/横队/纵队/菱形/梯队）或布势词（集结地域等）时按词展开；无关键词时仅 `ground` 且数量 ≥ 8 且未显式指定间距才按紧凑网格展开并记 `auto_notes`，其余保持旧直线展开。菱形只定义 4 机标准站位，其余数量退化楔形并留痕。槽位不预写经纬度：Pass 只存局部 `(forward_m, right_m)`，由 `laydown/layout.py` 在渲染、CZML 与验收阶段统一旋转（无槽位时旧极坐标路径逐字节不变）。动态队形保持不在此列，仍报 `formation_holding` 近似。

#### 1.2.3 `IadsChainSpec`（`MissionSpec.iads`）

IADS 单链只在需求显式给出防空指挥所、防空营、预警雷达、搜索雷达、跟踪雷达、防空导弹发射器和敌方无人机目标时，由 `apply_iads_chain` Pass 生成；模型输入 schema 不暴露该字段。

| 字段 | 类型 | 约束 | 含义 |
| --- | --- | --- | --- |
| `template` | 枚举 | 当前只有 `single_chain` | 单链模板版本 |
| `commander` | `str` | 引用平台 | IADS 指挥所 |
| `battalion` | `str` | 引用平台 | 防空营/资产与传感器管理节点 |
| `early_warning_radar` | `str` | 引用平台 | 预警雷达；BM 的初始航迹来源 |
| `acquisition_radar` | `str` | 引用平台 | 目标指示/搜索雷达 |
| `tracking_radar` | `str` | 引用平台 | 跟踪/制导雷达 |
| `launcher` | `str` | 引用平台 | SAM 发射器，必须列入 `executors` |
| `target` | `str` | 引用敌方平台 | 必须与 `mission.target` 一致 |
| `neutral_target` | `str \| None` | 引用中立平台，需与 `iff` 成对 | IFF 负向验收的中立 UCAV；必须与链和目标都不同阵营 |
| `iff` | `bool` | 默认 `false`，需与 `neutral_target` 成对 | 生成官方 `iff_mapping`（friend/foe/neutral），权限保持 hostiles-only |
| `weapon_quantity` | `int` | `1–64`，默认 4 | 发射器弹量；未显式指定时归一化按 `max(4, 目标数 × 2)` 写入 |
| `weapon_range_km` | `float \| None` | `> 0` | 预留给后续射程参数；P1 仍用官方模板 |
| `target_bearing_deg` | `float \| None` | `0 ≤ 值 < 360`，默认 `None` | 需求显式给出的目标来袭方位（0 正北顺时针）；`None` 沿用默认 90°（正东） |
| `target_distance_km` | `float \| None` | `> 0`，默认 `None` | 需求显式给出的目标初始距离（公里）；`None` 沿用默认 400 km |
| `target_alt_m` | `float \| None` | `> 0 且 ≤ 40000`，默认 `None` | 需求显式给出的目标飞行高度（米）；`None` 沿用默认 10668 m |
| `target_speed_kts` | `float \| None` | `> 0 且 ≤ 3000`，默认 `None` | 需求显式给出的目标飞行速度（节）；`None` 沿用默认 460 kts |
| `bm_target_kind` | `"ucav" \| "any" \| None` | 默认 `None` | BM 目标带：由归一化按目标角色/高度/速度判定（UCAV 且高度 ≥9144 m、速度 250–600 kts 为 `ucav`，否则 `any`）；渲染层缺省时按同一规则回退判定；双营固定 `"any"` |
| `battalions` | `list[IadsBattalionSpec]` | 默认 `[]`，最多 1 项 | P3-2 第二防空营（单链为空）；每项字段：`battalion`、`acquisition_radar`、`tracking_radar`、`launcher`、`target`（必填平台引用）及可选 `target_bearing_deg`、`target_distance_km`、`target_alt_m`、`target_speed_kts`（规则同顶层目标参数）；顶层字段始终代表第一营，`effective_battalions()` 返回 `[第一营] + battalions` |

校验：C2/各营/全部搜索/跟踪雷达/发射器必须同阵营；所有营目标必须异阵营；全部 launcher 必须在 `executors`；`mission.target` 必须等于 `iads.target`（主目标）；`iff` 与 `neutral_target` 必须成对出现，中立目标必须与链和全部目标都不同阵营。P1 只支持单指挥所、单营、单预警雷达、单 TAR/TTR/发射器的精确模板；P2 起 IFF 只支持 hostiles-only + 显式中立目标负向验收，友方/中立实弹权限与 unknown IFF 不在支持范围；P3-1 起支持目标方位/距离/高度/速度参数化与单营单链 ≤8 架串行多目标（逐目标验收），`single` 与 `blueprint` 双格式兼容；P3-2 起支持 P0 Case3b 双防空营完整委派模板（顶层字段 + `battalions` 1 项，两营各 TAR/TTR/发射器、2 个 UCAV 目标，上级 BM `pk 0` DELEGATE + 营级 BM `commit_authority false`/`Shoot-1`/`any`）；3 营及以上、多指挥所/分布式 C2、双营但目标数≠2/非 UCAV 与同时并发拦截/超 8 架（`iads_multi_target`）仍为软拦。

`Laydown.model_validate` 的 before validator 调用 `migrate_v1_to_v2()`：接受 v1/v2，拒绝未来版本，给旧平台补 `domain=air`，并把装备字符串规范为 `ComponentRef`。`export_v1_subset()` 导出旧字段集合与域默认值，用于修复提示和旧模型回放；v1 → v2 → 导出 v1 子集在规范化口径下幂等。显式组件变体无法压成旧字符串，导出时保留兼容对象。

相对部署 `relative` 的字段：

| 字段 | 类型 | 约束 | 含义 |
| --- | --- | --- | --- |
| `anchor` | `str` | 必须是已声明的平台名 | 参照平台。写成 `red_fighter_1` 这类带序号的名字会自动还原成声明名 |
| `bearing_deg` | `float` | `0 ≤ 值 < 360` | 方位角，0 为正北、顺时针，90 为正东 |
| `distance_km` | `float` | `0 < 值 ≤ 2000` | 与参照平台的距离（公里） |

> 命名归一化：`count > 1` 时如果 `name` 以 `_数字` 结尾（模型常写 `red_fighter_1` 又给 `count=2`），会先剥成 `red_fighter`，实例名再由渲染层生成，避免出现 `red_fighter_1_1`。

### 1.3 `Waypoint`（`route[]` 元素）

| 字段 | 类型 | 约束 | 默认值 | 含义 |
| --- | --- | --- | --- | --- |
| `lat` | `float` | `-90 ≤ lat ≤ 90` | 必填 | 十进制度，南纬为负。渲染时转 DMS（`30:00:00.00n`） |
| `lon` | `float` | `-180 ≤ lon ≤ 180` | 必填 | 十进制度，西经为负。渲染时转 DMS（`120:00:00.00e`） |
| `alt_m` | `float` | `-1000 ≤ alt_m ≤ 40000` | `0.0` | 高度（米），渲染成 `altitude <值> m msl`；潜艇“水下 120 米”使用负值 |
| `speed_kts` | `float \| None` | `0 ≤ speed_kts ≤ 3000` | `None` | 速度（节）。`None` 表示沿用上一段，渲染时整段省略；地面/水面静止平台写 `0`，渲染时同样不写 `speed` |

> 关于首点速度：schema **不做**必填校验，只在 `LAYDOWN_SYSTEM` prompt 里要求"首点必须带 `speed_kts`"。缺了会渲染出无速度的航路点，飞机从静止起步——属于模型侧约定，不是结构约束。
> 下界是 `≥ 0` 而不是 `> 0`：地面雷达站的 `speed_kts` 天然为 0，早先的 `gt=0` 会让整轮解析失败。

### 1.4 枚举取值（当前全部可选项）

| 枚举 | 取值 | 渲染成什么 |
| --- | --- | --- |
| `side` | `red` `blue` `green` `white` | `side <值>`；中文名见 `SIDE_LABEL`（红/蓝/绿/白方），当前仅用于展示语境 |
| `domain` | `air` `ground` `surface` `subsurface` `space` | `WSF_AIR_MOVER` / `WSF_GROUND_MOVER` / `WSF_SURFACE_MOVER` / `WSF_SUBSURFACE_MOVER` / `WSF_SPACE_MOVER` |
| `equipment` | `radar`（搜索雷达） `eoir`（光电红外） `esm`（电子侦察） `jammer`（噪声干扰） `comm`（数据链） `aam`（空空导弹） `sam`（地空导弹） `gun`（直瞄火炮） `artillery`（管式间瞄火炮） `rocket`（多管火箭炮） `mortar`（迫击炮） `spaa`（自行高炮） `atgm`（反坦克导弹） `arm`（反辐射导弹） `tbm`（弹道导弹） | 见第 3 节 |

`ComponentRef.family` 仍取上表 15 个值；`variant` 必须是 R6 注册表中已注册且 family/域匹配的 key，`params` 由注册表参数 schema 校验。显式 `params` 覆盖生成参数；行为通道启用时，`reports_side`、`initially_on`、`auto_start`、`cooperative` 由行为编译器优先注入。未知变体、域不符或非法参数在渲染时失败关闭，不静默回退。模型 prompt 与原生 JSON Schema 仍只开放字符串装备和 v1 平铺字段。

火力（`aam` / `sam` / `gun` / `artillery` / `rocket` / `mortar` / `spaa` / `atgm` / `arm` / `tbm`）已纳入枚举。导弹渲染完整的 `MISSILE` 平台类型与自动交战脚本；`gun`/`spaa` 使用直线弹丸与近炸引信；`artillery`/`mortar` 使用官方射表；`rocket` 使用四张 elevation 表并齐射；`atgm` 使用制导导弹与近炸引信。载弹量取 `weapon_quantity`，交战门限取 `weapon_range_km`，未填时使用各模板默认值；需求里的“N 枚”“射程 N 公里”会在解析阶段落到这两个字段上。

### 1.5 校验与归一化规则

- `equipment` 先规范为 `ComponentRef`，再按 family 去重并保持声明顺序；纯 family 字符串序列化仍输出字符串，显式 variant/params 输出对象。
- v1 输入自动迁移到 v2；`schema_version=1/2` 都可读，未来版本拒绝。`export_v1_subset()` 提供旧字段投影。
- 39 个显式 Pass 中，`project_v2_entities` 只投影通用关系实体；最后的 `apply_iads_chain` 再生成 IADS 单链的组、网、任务和平台，两者都不改通用 AFSIM 文本。
- 解析后的 `_normalize` 还会按需求补装备、夹包线、写波次、清掉未点名阵营的多余朝向、按显式朝向重设航路首段、重建航向、分离重叠、避陆、按公里/小时换算速度等；这些都是确定性默认值，全部写 `auto_notes`。
- 数值越界（`lat`/`lon`/`alt_m`/`speed_kts`/`count`/`duration_sec`/`radar_frequency_mhz`）由 pydantic 拒绝，`ValidationError` 属于 `ValueError`。
- 解析失败最多重试 **3 次**（`laydown.build.parse_laydown`），从第二次起把上一次的错误文本回传给模型。
- 结构合法但兵力残缺（需求点名的阵营没有平台、角色或机型没有被认领）也算失败，同样重试 3 次。
- 三次都失败：降级为 `Laydown(scenario=需求前 100 字)`。此时 `platforms` 为空，`deploy` 直接早退并判 `failed`；错误写入 `laydown_error.txt` 与报告的 `parse_error`。
- `parse_error` 非空时**一律不判通过**，即便 `platforms` 非空、渲染与 `mission.exe` 都能跑通——兵力不完整不能算验收成功。

### 1.6 完整示例（结构上合法的最小与典型）

需求提到"路径/航线/巡逻/突防"给多点航路，只说"部署/驻守/阵地"给单点：

```json
{
  "scenario": "红方巡逻，蓝方预警与战斗机部署",
  "duration_sec": 600,
  "radar_frequency_mhz": 9000,
  "platforms": [
    {
      "name": "red_fighter_1", "side": "red", "domain": "air", "count": 3,
      "equipment": ["jammer", "comm"], "commander": false,
      "route": [
        {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
        {"lat": 30.3, "lon": 120.2, "alt_m": 8000}
      ]
    },
    {
      "name": "red_search_radar", "side": "red", "domain": "surface", "count": 1,
      "equipment": ["radar", "comm"], "commander": false,
      "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 0}]
    },
    {
      "name": "blue_awacs", "side": "blue", "domain": "air", "count": 1,
      "equipment": ["radar", "comm"], "commander": true,
      "route": [{"lat": 30.5, "lon": 120.5, "alt_m": 10000, "speed_kts": 420}]
    }
  ]
}
```

带相对关系与编队的写法（需求写"东北方向 100 公里""4 架、间距 5 公里"时）：

```json
{
  "scenario": "红方编队巡逻，蓝方预警机在东北 100 公里警戒",
  "duration_sec": 300,
  "radar_range_km": 120,
  "platforms": [
    {"name": "red_fighter", "side": "red", "domain": "air", "count": 4,
     "spacing_km": 5, "spacing_bearing_deg": 90, "equipment": ["radar", "comm"],
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}]},
    {"name": "blue_awacs", "side": "blue", "domain": "air", "equipment": ["radar", "comm"],
     "relative": {"anchor": "red_fighter", "bearing_deg": 45, "distance_km": 100},
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 10000, "speed_kts": 350}]}
  ]
}
```

渲染结果：`red_fighter_1 … _4` 沿正东每 5 km 一架；`blue_awacs` 落在红方首架东北 100 km（约 `30:38n / 120:44e`）。

### 1.7 不落 JSON 的派生属性

`Laydown` 上还有三个只读属性，供内部使用，不会出现在 `laydown.json`：

| 属性 | 返回 | 用途 |
| --- | --- | --- |
| `sides` | `list[str]` | 出现过的阵营，按首次声明顺序去重（决定建几个通信组） |
| `of_side(side)` | `list[PlatformSpec]` | 取某一方全部平台 |
| `has_equipment(side, item)` | `bool` | 某方是否装备某类装备（决定要不要加对应功能检查） |

### 1.8 机型角色（`role`）

`afsim_lg/laydown/roles.py` 定义，prompt 与校验共用同一份表。解析后按角色确定性补齐：域不符就改域、缺必备装备就补、高度/速度越界就夹到包线内，全部写进 `auto_notes`。

| `role` | 中文 | 域 | 必备装备 | 高度 (m) | 速度 (kt) |
| --- | --- | --- | --- | --- | --- |
| `fighter` | 战斗机 | air | radar | 5000–13000 | 300–800 |
| `awacs` | 预警机 | air | radar, comm | 7000–12000 | 250–500 |
| `asw_aircraft` | 反潜机 | air | radar, comm | 300–5000 | 180–400 |
| `ew_aircraft` | 电子战飞机 | air | radar, jammer, comm | 6000–12000 | 350–650 |
| `tanker` | 加油机 | air | comm | 6000–11000 | 280–450 |
| `uav` | 无人机 | air | radar, comm | 200–9000 | 60–260 |
| `bomber` | 轰炸机 | air | radar | 3000–13000 | 300–620 |
| `recon_aircraft` | 侦察机 | air | radar, eoir | 6000–15000 | 350–700 |
| `transport` | 运输机 | air | comm | 3000–10000 | 250–500 |
| `helicopter` | 直升机 | air | radar | 30–3000 | 0–190 |
| `recon_ship` | 电子侦察船 | surface | esm, eoir, comm | 0 | 0–20 |
| `destroyer` | 驱逐舰 | surface | radar, comm | 0 | 0–32 |
| `frigate` | 护卫舰 | surface | radar, comm | 0 | 0–30 |
| `amphibious` | 两栖舰 | surface | radar, comm | 0 | 0–22 |
| `tbm_launcher` | 弹道导弹发射车 | ground | tbm | 0 | 0–25 |
| `carrier` | 航空母舰 | surface | radar, comm | 0 | 0–30 |
| `missile_boat` | 导弹艇 | surface | radar | 0 | 0–40 |
| `submarine` | 潜艇 | subsurface | comm | −400 – −20 | 3–25 |
| `tank` | 坦克 | ground | gun | 0 | 0–30 |
| `ifv` | 步战车 | ground | gun | 0 | 0–35 |
| `spg` | 自行火炮 | ground | artillery | 0 | 0–25 |
| `mlrs` | 火箭炮 | ground | rocket | 0 | 0–25 |
| `mortar` | 迫击炮 | ground | mortar | 0 | 0–25 |
| `spaa` | 自行高炮 | ground | spaa | 0 | 0–30 |
| `atgm` | 反坦克导弹发射车 | ground | atgm | 0 | 0–30 |
| `satellite` | 卫星 | space | 无（固定对地传感器） | 轨道 | 轨道 |
| `recon_satellite` | 侦察卫星 | space | 无（固定对地传感器） | 轨道 | 轨道 |
| `radar_site` | 雷达站 | ground | radar | 0 | 0 |
| `sam_site` | 地空导弹阵地 | ground | radar, sam | 0 | 0 |
| `command_post` | 指挥所 | ground | comm, radar | 0 | 0 |
| `comm_hub` | 通信枢纽 | ground | comm | 0 | 0 |
| `ew_station` | 电子对抗站 | ground | esm, jammer, comm | 0 | 0 |
| `observation_post` | 观通站 | ground | eoir, radar, comm | 0 | 0 |

补充规则：

- 需求点名某机型（如“反潜机”）时，必须至少有一个平台声明该 `role`，否则解析层报错重试，避免整类平台被静默丢掉。
- 模型漏填 `role` 时按平台名里的英文别名推断（`blue_awacs` → `awacs`，`red_radar_station` → `radar_site`）；同一名字命中多个别名时取最长的一条（`red_recon_uav` → `recon_aircraft`）。
- 与域矛盾的装备（潜艇挂 `radar`、空中平台挂 `gun`）与需求未提及的 `jammer`/`aam`/`sam` 会被移除并留痕。
- 需求写“迎面/对飞/相向”时按双方代表点重建两点航路，令双方相向；写“追击/尾追/同向”则同向；“背向/撤离”则各自背离。
- 需求要求火力但全场没有武器时，按域给该方补 `aam`（空中）或 `sam`（地面/水面）并留痕；坦克/步战车的 `gun` 由角色补齐，不参与这一步。
- 需求写“携带 N 枚”时把所有火力平台的 `weapon_quantity` 设为 N，写“射程 N 公里”时设 `weapon_range_km`；需求没写射程时清空模型填的 `weapon_range_km`，渲染与行为统一走弹种默认表（见 1.4 字段说明）。调整写进 `auto_notes`。
- 需求写明“相距/某方向 N 公里”时，保留模型给的方位、用需求距离把敌方平台摆到位；只有模型给了 `relative` 时才按参照平台换算。
- 需求写“分 N 批/波次”时设置 `wave_count` 与 `wave_interval_sec`，写“每批 N 架”时把总数改成 N×批数，写“间隔分别是 30 秒和 60 秒”时逐批间隔落到 `wave_intervals`；模型按批拆开的同型声明会合并；
- 舰船（驱逐舰/护卫舰/两栖舰/导弹艇/潜艇）落在陆地时，整个想定平移到最近海面，相对距离与方位不变。
- 需求写“巡逻/盘旋/警戒/巡航/待机”时生成闭环航路（边长 8–60 km，宽为边长 30%）；写“转向正东/右转 N 度/掉头”时改末段航向，带“N 秒后”时先生成一段保持航向的航路（距离 = 速度 × 秒数）；写“绕过/绕开”时在首段插两个横向偏移点（默认 30 km）。
- 连续重合的航路点会合并；只有单点的空中平台会沿朝向敌方的方向补 50 km 航段（`mission.exe` 遇到重合航路点会直接拒绝装载）。

### 1.9 机型表（`model`）

`afsim_lg/laydown/platforms.py` 的 `MODELS`（由 `afsim_lg/assets/curated_overlay.json` 加载），当前 61 条，其中 `in_prompt` 子集 19 条写进提示词。**机型比角色具体**：角色只给“战斗机”这一类的通用包线（5000–13000 m），机型给的是这一型自己的包线、雷达特征与探测距离。解析顺序是 `_apply_models` → `_apply_roles`，即角色由机型反推；机型填了包线时，角色不再往回夹取。

| key | 机型 | role | 迎头 RCS (m²) | 对 1 m² 探测 (km) | 高度 (m) | 速度 (kt) | 固有装备 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `j20` | 歼-20 | fighter | 0.05 | 200 | 5000–18000 | 350–1300 | esm |
| `j16` | 歼-16 | fighter | 3.0 | 150 | 3000–18000 | 300–1300 | esm |
| `j10c` | 歼-10C | fighter | 1.0 | 130 | 3000–18000 | 300–1200 | — |
| `kj500` | 空警-500 | awacs | 60 | 350 | 7000–10400 | 300–480 | esm |
| `wl2` | 翼龙-2 | uav | 0.2 | 50 | 3000–9000 | 110–200 | eoir, comm |
| `f35a` | F-35A | fighter | 0.005 | 150 | 3000–15000 | 350–700 | eoir, esm |
| `f22a` | F-22A | fighter | 0.0002 | 210 | 5000–19800 | 350–1300 | — |
| `f15e` | F-15E | fighter | 5.0 | 160 | 3000–18000 | 350–1400 | — |
| `e2d` | E-2D | awacs | 40 | 300 | 7000–10500 | 250–350 | esm |
| `mq9` | MQ-9 | uav | 0.3 | 60 | 3000–15000 | 150–240 | eoir, comm |
| `hy6` | 轰油-6 | tanker | 80 | 120 | 6000–12000 | 300–480 | — |
| `kc135r` | KC-135R | tanker | 100 | 130 | 6000–12000 | 300–500 | — |
| `kc46a` | KC-46A | tanker | 60 | 150 | 6000–12500 | 300–520 | — |
| `z9` | 直-9 | helicopter | 5 | 40 | 30–3000 | 0–160 | eoir |
| `z10` | 直-10 | helicopter | 3 | 30 | 30–3000 | 0–170 | eoir |
| `z20` | 直-20 | helicopter | 6 | 40 | 30–4000 | 0–180 | — |
| `ah64e` | AH-64E | helicopter | 4 | 30 | 30–3000 | 0–160 | eoir |
| `mi17` | Mi-17 | helicopter | 8 | 30 | 30–4000 | 0–150 | — |
| `type815a` | 815A 电子侦察船 | recon_ship | 2000 | 默认 | 角色包线 | 角色包线 | esm, eoir |

补充规则：

- `radar_rcs_m2` 是**迎头量级的公开估计值**，不是实测数据；渲染成 `radar_signature <KEY>_SIG` 的 `constant`。留空表示沿用引擎默认签名（实测等效 1000 m²），行为与加机型之前完全一致。
- `radar_range_km` 是“对 1 m² 目标”的探测距离，渲染成 `one_m2_detect_range`；实际发现距离约为 `range × RCS^0.25`，200 km 的雷达看 0.005 m² 只有约 53 km。需求写了 `radar_range_km` 时以需求为准，机型指标只做默认值。
- 机型只带**固有传感器**（`radar`/`eoir`/`esm`/`comm`），不带火力：火力一律由需求决定，`_prune_equipment` 会删掉需求未提及的 `aam`/`sam`。
- **需求没点名型号时，模型自填的 `model` 会被丢弃**（留痕「需求未点名型号，按类别处理」）。型号是需求侧的事实：7B 看到“无人机”就会填 `wl2`，等于给普通需求套上翼龙-2 的雷达特征与包线，实测能把一个通过的想定改成不通过。
- 机型参与 `platform_type` 命名（`RED_AIR_J20_ERC`），同域同装备的两型机不会被合并成一个类型。
- 未填机型的平台不输出签名块、类型名也不带机型段（`RED_AIR_R`），老产物逐字节不变。
- 需求点名机型但没有任何平台认领时，`_semantic_problem` 报错重试，`_requirement_checks` 另出「需求机型」检查项。

---

## 2. 第二层：验收契约 `ScenarioContract`（报告里的 `contract`）

由 `_contract_of(laydown)` **确定性推导**，不再调用模型——部署声明即验收标准。推导规则：

| 契约字段 | 来源 | 说明 |
| --- | --- | --- |
| `schema_version` | `laydown.schema_version` | 由 `ScenarioContract.from_laydown()` 透传，部署态契约不再单独维护版本 |
| `summary` | `laydown.scenario` | 原样透传 |
| `duration_sec` | `laydown.duration_sec` | 用于"仿真时长"检查项 |
| `platforms[]` | 每个 `PlatformSpec` 一项 | 见下表 |
| `expectations` | **恒为空数组** | 部署态不对交战结果提要求，理由见下 |
| `notes` | `""` | 部署态不走模型契约，无降级信息 |

`ScenarioContract.from_laydown()` 是部署态契约的唯一派生入口，`_contract_of()` 只做薄转发；派生后的契约顶层字段只读，后续 `Laydown` 变更不会反向改写已生成的契约。

`platforms[]` 每项字段：

| 字段 | 来源 | 示例 |
| --- | --- | --- |
| `side` | `PlatformSpec.side` | `"red"` |
| `domain` | `PlatformSpec.domain` | `"air"` |
| `count` | `PlatformSpec.count` | `3` |
| `main_entity` | `PlatformSpec.name` | `"red_fighter_1"` |
| `sensors` | `radar`→`雷达`、`eoir`→`光电`、`esm`→`电子侦察` | `["雷达"]` |
| `weapons` | `jammer`→`干扰机`、`aam`/`sam`→`武器` | `["干扰机"]` |

**为什么 `expectations` 恒为空**：部署态里"蓝方雷达被红方干扰压制"是合理结果，按方断言 `jam` 会把自己的成功判成失败。因此功能是否工作改由第 4.3 节的整体检查（只看有没有事件、不分阵营）负责。

**注意这层的局限**：契约由 `Laydown` 反推，`render` 又是确定性的，所以「阵营覆盖 / 平台数量 / 平台域 / 装备」这四项等价于"渲染器是否正常"，通过它们不代表需求被满足。需求层面的验证在 4.5 节，用需求原文当独立信源。

契约派生属性（同样不落 JSON）：`expected_sides`（阵营集合）、`expected_platform_count`（`count` 之和，即"至少多少个 platform 实例"）、`needs_event_evidence`（是否有事件要求，部署态恒 `false`）。

---

## 3. 第三层：结构 → AFSIM 构件的映射（`render` 产物）

`render(laydown)` 返回 `{"main.txt": 文本}`，当前只产出一个文件。映射关系如下。

### 3.1 类型名与实例名

| 规则 | 结果 |
| --- | --- |
| `platform_type` 名 | `<SIDE大写>_<DOMAIN大写>_<装备码>` |
| 装备码 | `radar`→`R`，`eoir`→`O`，`esm`→`E`，`jammer`→`J`，`aam`→`M`，`sam`→`S`，`gun`→`G`，按字母排序后拼接 |
| 通信标记 | 有 `comm` 或 `commander` 时末尾加 `C` |
| 无任何装备 | 后缀为 `B`（base） |
| 实例名 | `count == 1` → `name`；否则 `name_1 … name_N`（声明名尾部的 `_数字` 先被剥掉） |
| 编队展开 | 第 i 个实例沿 `spacing_bearing_deg` 平移 `i × spacing_km`，整条航路一起平移 |
| 复用 | 同 `side + domain + 机型 + 装备组合 + 火力参数` 共用一个 `platform_type`，只定义一次；显式组件 variant/params 另加 `_C<hash>` 指纹，避免不同组件体被合并 |

例：红方空中带雷达+通信 → `RED_AIR_RC`；红方空中只带干扰+通信 → `RED_AIR_JC`。

### 3.2 装备 → 组件块

| `equipment` | 生成的 AFSIM 构件 | 关键参数 |
| --- | --- | --- |
| `radar` | `sensor radar WSF_RADAR_SENSOR` | `frame_time 4 sec`、`one_m2_detect_range 80 nm`（有 `radar_range_km` 时按 km→nm 换算）、`maximum_range 150 nm`（有值时取 1.3 倍）、`reports_location/velocity/bearing`、`internal_link track_proc`、transmitter `power 200 kw` + `frequency <radar_frequency_mhz> mhz`、receiver `bandwidth 1.0 mhz` |
| `eoir` | `sensor eoir WSF_EOIR_SENSOR` | `frame_time 2 sec`、`maximum_range 40 nm`、**`angular_resolution 0.1 degrees`（必填，缺了引擎初始化即报错）** |
| `esm` | `sensor esm WSF_ESM_SENSOR` | `frame_time 2 sec`、`maximum_range 200 nm`、`reports_bearing/frequency`、`frequency_band <f-1000> mhz <f+1000> mhz`（被动侦察必须声明频段） |
| `jammer` | `weapon jammer WSF_RF_JAMMER`；普通平台追加 `processor ecm WSF_SCRIPT_PROCESSOR`，动态 SEAD 行为平台只保留武器本体 | 发射机 `power 2000 w`、`frequency_band <f-500> mhz <f+500> mhz`、`JAMMER_ANTENNA`、`electronic_attack → noise_jamming → power_effect WSF_JAMMER_POWER_EFFECT`；普通平台在首个 `on_update` 调 `jam.StartJamming(<f*1e6>, 10000000.0, "noise_jamming")` 后置 `started = true`；动态 SEAD 由行为编译器从 ESM 原始航迹测频并调用四参 `StartJamming` |
| `comm` | `comm datalink BASIC_COMM` | `group_join <SIDE>_NET`、`internal_link track_proc` |
| `aam` / `sam` | `weapon AAM` / `weapon SAM WSF_EXPLICIT_WEAPON` + `processor shooter WSF_SCRIPT_PROCESSOR` | 全局追加 `MISSILE` 平台类型（`WSF_GUIDED_MOVER` + `WSF_GUIDANCE_COMPUTER` + `WSF_PERFECT_TRACKER` + `WSF_AIR_TARGET_FUSE`、`category WEAPON`）、`aero MISSILE_AERO`、`weapon_effects MISSILE_EFFECT`（`radius_and_pk 20 m 0.8`）；总弹量按 `magazine_depth` 拆成挂架 `quantity` 与备弹 `reload_inventory`/`reload_increment`（`reload_threshold 0`、`reload_time 15 sec`、`inhibit_while_reloading true`），弹量超过挂架深度时可多轮装填；脚本每 3 s 找 `FIRE_RANGE`（= `min(需求射程, 40 km)`）内、离轴 ≤45°（静止平台放宽到 180°）的最近敌方 `CueToTarget` + `Fire`，打空后等装填 |
| `gun` | `weapon gun GUN WSF_EXPLICIT_WEAPON` + 同一个 `shooter` 脚本 | 全局追加 `GUN_SHELL` 平台类型（`WSF_STRAIGHT_LINE_MOVER` `average_speed 1200 m/s` + `WSF_WEAPON_FUSE` 近炸引信 + `category WEAPON`）与 `weapon_effects GUN_EFFECT`（`radius_and_pk 10 m 0.9`）；武器带 `ignore_launch_platform_velocity`；发射门限 `min(需求射程, 3 km)`，炮塔全向（`OMNI=true`，不套机头离轴角）；目标选择跳过 `category WEAPON` 的在飞弹丸 |
| `artillery` | `weapon arty <KEY>` + `processor fire_ctrl WSF_SCRIPT_PROCESSOR` | 全局内嵌射表（`<KEY>` = `ARTY_155` / `ARTY_152`）：`launch_computer <KEY>_LC` + `weapon <KEY> WSF_IMPLICIT_WEAPON` + `platform_type <KEY>`（`WSF_FIRES_MOVER`、`category WEAPON`）+ `<KEY>_EFFECTS`（250 m / pk 1.0）；**射表名必须与武器同名**，否则初始化失败。脚本每 30 s 找射程带内最近的敌方平台，`SetLocationLLA` + `FireSalvo(trk,1)` |
| `tbm` | `weapon tbm TBM` + `processor shooter` | 全局追加 `TBM_MISSILE`（`WSF_TBM_MOVER`：6481 kg、燃料比 0.751、比冲 253 s、弹道系数 98000、推力 79.2 s、`trajectory_type depressed` + `WSF_GROUND_TARGET_FUSE`）与 `TBM_EFFECT`（150 m/pk 1.0）；发射车只保留 `tbm`，同平台其它火力被移除 |
| `arm` | `weapon arm ARM` + `processor shooter`（`EMITTER_ONLY`） | 全局追加 `ARM_MISSILE`（`WSF_GUIDED_MOVER` + `WSF_PASSIVE_SENSOR` 8–10 GHz/-180 dBw + `WSF_TRACK_PROCESSOR` + cue 脚本 + `WSF_GROUND_TARGET_FUSE`）与 `ARM_EFFECT`（20 m/0.8）；脚本只对 `SensorEntry(s).IsTurnedOn()` 的敌方平台发射；同平台挂 `arm` 时移除 aam/sam |
| `rocket` | 同 `artillery`，但用 `fires_elevation_angle_table` | 四张火箭表（`ROCKET_107` / `122` / `220` / `300`，覆盖 2–52 km），每行“射程 射角 飞行时间”；战斗部是官方分级杀伤（250 m/0.5、65 m/0.9、40 m/0.99）；`salvo_interval` 0.5/2 s；脚本每 30 s 齐射 4 发（`FireSalvo(trk,4)`），同一目标通常只有第 1 发命中（目标已被摧毁） |
| `space`（固定） | `spatial_domain space` + `mover WSF_SPACE_MOVER`（`epoch_date_time`）+ `sensor geo WSF_GEOMETRIC_SENSOR` | `tilt -90 deg`、`frame_time 10 s`、`maximum_range 2000 km`、`field_of_view circular half_angle 60 deg`、显式 `on`；实例写 `initial_state_lla <lat> <lon> <alt> <velN> <velE> 0`，不写 route/position |
| （派生） | `processor track_proc WSF_TRACK_PROCESSOR` | 有 `radar` 或 `comm` 才挂；行为控制需要 ESM 航迹时也挂；`report_interval/update_interval 4 sec`、`purge_interval 60 sec`；有 `comm` 或 `commander` 再写 `report_to_group <SIDE>_NET via datalink` |

### 3.3 空间域 → mover

| `domain` | 默认 mover | 额外声明 |
| --- | --- | --- |
| `air` | `WSF_AIR_MOVER` | `spatial_domain air` |
| `ground` | `WSF_GROUND_MOVER` | 无（land 是引擎默认值） |
| `surface` | `WSF_SURFACE_MOVER` | 无 |
| `subsurface` | `WSF_SUBSURFACE_MOVER` | 无 |
| `space` | `WSF_SPACE_MOVER` | `spatial_domain space` + `epoch_date_time`；实例写 `initial_state_lla`（星下点 + 圆轨道初速） |

角色可以覆盖默认 mover：`helicopter` 用 `WSF_ROTORCRAFT_MOVER`；`radar_site` 已经从 `surface` 改到 `ground`，因此走 `WSF_GROUND_MOVER`，不再被当成水面平台。

### 3.4 航路 / 定位

| `route` 长度 | 渲染结果 |
| --- | --- |
| ≥ 2 | `route` 块，每点一行：`position <DMS lat> <DMS lon> altitude <alt> m msl` + 可选的 `speed <kts> kts`；首行速度按需，其余点给了才写 |
| 1 | 单行 `position <DMS> <DMS> altitude <alt> m msl`（不写速度） |
| 0 | **不写任何位置行**（见第 7 节边界） |

`heading_deg` 非空时，实例块在 `side` 之后写一行 `heading <值> deg`；若平台有航路，`_apply_explicit_heading` 还会把首段重设到该方向，保证实际航路与需求一致（`heading` 命令本身会被航路覆盖）；单点静止平台只写 `heading` 命令。需求里的“朝北/朝向 45 度/航向 090”会落到这个字段。

坐标转换 `to_dms`：十进制度整数百分秒分解，`0.95°` → `00:57:00.00`，绝不会出现 `56:60`。

### 3.5 全局构件与文件尾

| 位置 | 内容 |
| --- | --- |
| 全局 | 机型签名（仅当平台有 `model` 且机型表有 RCS 时输出 `<KEY>_SIG`）、`antenna_pattern SEARCH_ANTENNA`（0 db）、`antenna_pattern JAMMER_ANTENNA`（peak_gain 10 dB / beamwidth 10 deg）、`comm BASIC_COMM WSF_COMM_TRANSCEIVER` |
| 条件全局 | 任一方有 `comm` 或 `commander` 时追加：`group NET_TPL WSF_GROUP`（组模板，与实例必须不同名）、`script CreateGroups()` 为每个有通信的阵营建 `<SIDE>_NET`、`observer` 在 `SIMULATION_INITIALIZING` 触发它 |
| 文件尾 | `event_output`（`file output/events.evt` + 9 个 `enable`）与 `end_time <duration_sec> sec` |

`event_output` 当前启用的 9 类事件：

`PLATFORM_ADDED`、`SENSOR_TRACK_INITIATED`、`SENSOR_DETECTION_ATTEMPT`、`JAMMING_ATTEMPT`、`MESSAGE_TRANSMITTED`、`MESSAGE_RECEIVED`、`WEAPON_FIRED`、`WEAPON_HIT`、`PLATFORM_BROKEN`

---

## 4. 第四层：运行报告 `manifest.json`

`deploy()` 的返回值同时写入 `<run_dir>/manifest.json`（`ensure_ascii=False`、`indent=2`）。

### 4.1 顶层字段

| 字段 | 类型 | 取值 / 说明 |
| --- | --- | --- |
| `schema_version` | `int` | 报告结构版本，当前为 `2`；读取旧报告时缺省按 `1` 处理，显式接受 `1` / `2` |
| `run_id` | `str` | `laydown-YYYYMMDD-HHMMSS`，或 `--run-id` 指定 |
| `requirement` | `str` | 用户原始自然语言需求 |
| `status` | `str` | `passed` / `degraded` / `unsupported` / `failed`；`passed` 要求 `parse_error` 为空、`mission.ok` 且所有检查通过；`degraded` 为已交付但存在明示降级（行为剥离/资产兜底/能力近似/行为层懒回退）；硬拦与软拦均可为 `unsupported`，但硬拦不生成工程，软拦保留降级工程 |
| `mode` / `format` | `str` | 请求的生成模式（`laydown`/`tactic`）与输出格式（`single`/`blueprint`）快照；行为懒回退后 `mode` 仍记原始 `tactic` |
| `deliverable` | `bool` | 是否有效交付：`mission.ok` 且静态/健康通过且满足本模式必需态势事实、非硬/软拦（CLI 退出码以它为准） |
| `behavior_layer` | `str` | 实际生效行为层：`none` / `L1_macro` / `L2_atomic` / `L3_free` / `degraded`（回退纯态势后） |
| `degradations` | `list[dict]` | 结构化降级披露（`code`/`stage`/`detail`/`source`）：行为略过、资产默认回退、能力近似、行为回退等 |
| `error_code` | `str \| None` | 顶层失败码（如 `CAPABILITY_HARD_UNSUPPORTED`、`PARSE_FAILED`、`BEHAVIOR_STRICT_FAILED`），无则 `null` |
| `parse_error` | `str` | 模型解析/语义校验最终失败时的错误文本；成功为 `""` |
| `laydown` | `object` | 第 1 节的完整结构 |
| `laydown_summary` | `object` | `schema_version` 与 `groups/networks/areas/missions` 数量，供 GUI 和审计快速读取 |
| `behavior` | `object` | 行为通道审计：`mode`（`controlled`=L1 / `atomic`=L2 / `legacy`=L3 自由片段）、`layer`（`L1_macro`/`L2_atomic`/`L3_free`）、`resolution`、`edited_platforms`、`rules`、`altitude_profiles`、`macro_expansions`、`unmapped`；L3 固定 `resolution=approximated`；动态 SEAD 的宏展开 `parameters` 含 `frequency_source/bandwidth_mhz/bandwidth_source`；编译失败时有 `error` |
| `behavior_residual` | `object` | 子句级残差审计：`clauses[]`（`text/span/kind/consumed/source`）与未映射数量 `unmapped`；legacy 直接使用 RequirementSpec 的行为残差，避免把普通部署小句误列为残差 |
| `contract` | `object` | 第 2 节的契约 |
| `mission` | `object` | 见 4.2 |
| `checks` | `list[object]` | 见 4.3 |
| `evidence` | `object` | 见 4.4 |
| `capabilities` | `object` | 能力边界扫描：`items[]`（`status` / `category` / `text` / `reason` / `span` / `blocking`）、`unsupported`、`approximated`、`blocking{hard,soft}` |
| `run_dir` | `str` | 本次运行的绝对路径 |

### 4.2 `mission`

正常执行：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `ok` | `bool` | `mission.exe` 是否成功且无错误 |
| `exit_code` | `int` | 进程退出码 |
| `elapsed_sec` | `float` | 墙钟耗时（保留 3 位） |
| `errors` | `list[str]` | 从输出里抽出的错误行 |
| `timed_out` | `bool` | 是否超时（默认 300 s） |
| `environment_errors` | `list[str]` | 无 `file:line` 的环境类报错（不进入修复提示词）；`sim_end_sec` 为实际仿真结束时刻（判时长截断） |
| `link_warnings` | `list[str]` | 构件引用无目标的链接告警（如 `internal_link` 指向不存在的处理器），进「构件链接」检查项 |

静态类型检查未通过时**不会启动进程**，`mission` 只有两个键：`{"ok": false, "errors": [静态检查错误…]}`。

需求命中硬拦 `unsupported`（如空间站/交会对接/不带原文的 TLE、非目录武器、射表带外地面车辆火力）时在解析前失败：不调用模型、不渲染、不启动 `mission.exe`，`mission.errors` 写“能力边界不支持：…”，`attempts=0`。软拦 `unsupported`（不可展开编制）继续走完整链路，工程照常产出，但追加「能力边界（软拦）」检查并把 `status` 写成 `unsupported`。`approximated` 同样会生成工程，但追加「能力边界」检查并判失败。

修复轮相关字段：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `attempts` | `int` | 实际执行了几轮“渲染→编译→验收”（0 表示解析彻底失败或命中能力边界，没有轮到执行） |
| `repairs` | `list[dict]` | 修复记录：`attempt`、`reason`（回灌的失败摘要）、`status`（`retried` / `skipped`）、`passed`、`mission_errors`，跳过时另有 `error` |
| on-disk `laydown.attempt1.json` / `main.attempt1.txt` | 文件 | 发生修复时保留修正前的结构与工程，便于对比 |

### 4.3 `checks[]` 与可能出现的检查项

每项以 `{"name": str, "ok": bool, "detail": str}` 为主体；失败项由 `annotate_checks` 双写稳定 `code + path`，并带 `severity`（`error`/`warning`），兜底类另有 `fallback` 标记——正是这些字段决定 `RetryPolicy` 的 repair/skip/abort 分流。

由 `evaluate()` 按契约生成：

| `name` | 触发条件 | 判定 |
| --- | --- | --- |
| `仿真时长` | `duration_sec` 非空 | `main.txt` 里的 `end_time` 换算后 +0.5 s 容差 ≥ 要求 |
| `阵营覆盖` | 契约有平台 | 每个阵营在 `side` 行里出现 |
| `平台数量` | `expected_platform_count > 0` | `platform <名> <类型>` 实例数（不含 `platform_type`）够不够 |
| `平台域` | 出现非 land 域 | 文本里有对应 `spatial_domain` / mover 标记 |
| `装备:传感器` | 契约 `sensors` 命中词表 | 定义行里有对应类型（`雷达`→`radar` 等） |
| `装备:武器` | 契约 `weapons` 命中词表 | 同上（部署态里 `干扰机` 不在词表内，通常不产生此项） |
| `事件证据` + `事件:<kind>` | 契约 `expectations` 非空 | **部署态恒不出现**（`expectations` 恒空） |

由 `_function_checks()` 追加，只看"有没有事件"、不分阵营、不看压制是否成功。**单平台或单阵营时跳过**探测/干扰/火力检查——没有对端时事件本来就该是 0：

| `name` | 触发条件 | 判定 | `detail` 示例 |
| --- | --- | --- | --- |
| `雷达探测` | 任一方有 `radar`，且有敌对平台 | `evidence.detect_attempts > 0` | `探测尝试 2000 次，最远 74.138 km` |
| `干扰发射` | 任一方有 `jammer`，且有敌对平台 | `evidence.jammings > 0` | `干扰尝试 2000 次，最大 J/S 88.51 dB` |
| `通信链路` | 同方有 ≥2 个通信节点（按 `count` 折算实例数） | `evidence.messages > 0` | `消息 2000 条，送达率 1` |
| `火力交战` | 有 `aam`/`sam` 且敌我最近 ≤12 km | `evidence.fires > 0` | `发射 8 次，命中 1 次，摧毁 1 个` |
| `火力挂载` | 有 `aam`/`sam` 但最近敌方 >12 km | 恒 `true`（只验挂载） | `最近敌方 58 km，超出 12 km 交战距离，只验挂载` |
| `事件顺序` | 需求里出现两类以上动作（探测/干扰/发射/摧毁） | 按原文顺序逐对比较首次时间，相等视为满足；发射在射程外时从链中摘除 | `首次探测 0s，首次干扰 0s` |

由需求原文追加（4.5 节），把验收挂回需求而不是契约：

| `name` | 触发条件 | 判定 | `detail` 示例 |
| --- | --- | --- | --- |
| `需求阵营` | 需求出现「红方/蓝方/绿方/白方」 | 每个被点名的阵营都至少一个平台 | `缺少 蓝方 平台` |
| `需求装备` | 需求出现装备词 | 需求提到的装备都在部署里（见 4.5 词表） | `缺少 jammer/aam` |
| `需求数量` | 需求写「N 架/个/部/艘/辆/台/门」 | 实例数 **不少于** 需求数（只查少给）；出现「各/分别」时跳过 | `需求数到 3 个平台，部署 3 个` |
| `需求数量（分方）` | 需求写「N 架/艘/辆/台/部/门 + 角色」 | 按（阵营, 角色）求和后 **等于** 需求数；多给与少给都判失败，失败会触发一次结构修复。只认“数量 + 量词 + 角色别名”这一语序，`2 架歼-20`（型号）、倒装、按批写法不产生该项 | `红方战斗机 需求 2，部署 4` |
| `探测距离` | 需求写「探测 N 公里」 | `radar_range_km` 与需求相差 ≤20% | `需求 80 km，部署 80 km` |
| `需求弹量` | 需求写「N 枚」且有火力平台 | 没写按方时：存在火力平台 `weapon_quantity == N`；写了「红方 4 枚、蓝方 2 枚」时逐个阵营比对 | `按方载弹量一致：红方 4 枚、蓝方 2 枚` |
| `需求射程` | 需求写「射程/打击距离 N 公里」 | 火力平台 `weapon_range_km` 与需求相差 ≤20% | `需求 80 km，部署 80 km` |
| `干扰压制` | 需求写「压制」且有 `jammer`、双方都有平台 | `max_jammer_js_db ≥ 10` | `最大 J/S 80.17 dB（阈值 10 dB）` |

几何与编队（4.5 节的距离/方位抽取 + `resolve_routes` 的换算结果）：

| `name` | 触发条件 | 判定 | `detail` 示例 |
| --- | --- | --- | --- |
| `需求间距` | 需求写「相距/距离/间隔 N 公里」「N 公里外/处」 | 存在跨阵营实例对，距离差 ≤25% | `需求 100 km，实际最近 100 km` |
| `需求方位` | 需求同时给了方位词（东北/正东…） | 该实例对的方位与距离同时落在 ±30°/±30% 内 | `方位不符：45°/100 km` |
| `编队间距` | 有 `count > 1` 的平台 | 间距 >0；需求写了「间距 N 公里」时（且同方）差 ≤40% | `red_fighter 间距 1 km ≠ 需求 5 km` |
| `初始间距` | 存在跨阵营实例对 | 最近一对 ≥0.5 km（敌对平台重叠必判失败） | `跨阵营最近 0.4 km，已重叠` |
| `结构归一化` | `laydown.auto_notes` 非空 | 恒 `true`，说明做过什么调整 | `blue_fighter 与 red_fighter 初始重合，已按 40 km 默认间隔分开` |

装备约束：

| `name` | 触发条件 | 判定 | 示例 |
| --- | --- | --- | --- |
| `装备适配` | 总会检查 | 域与装备相容：潜艇不挂 `radar`/`aam`/`gun`，地面/水面不挂 `aam`，空中不挂 `sam`/`gun` | — |
| `装备超出需求` | 出现 `jammer`/`aam`/`sam` | 需求必须出现对应词（干扰压制 / 导弹火力…），否则判失败 | — |
| `需求批次` | 需求写「分 N 批/波次」 | 存在 `wave_count == N`；写了间隔还要与部署的间隔相差 ≤1 s（写了逐批间隔就逐项比 `wave_intervals`，否则比 `wave_interval_sec`）；写了「每批 N 架」还要 `instances_per_wave == N` | `需求 3 批，部署 [1, 3]，逐批间隔 [20.0, 40.0] / 部署 [[20.0, 40.0]]，每批 2 架 / 部署 [2]` |
| `需求时长` | 需求写「仿真/运行/持续 + N 秒/分钟/小时」 | `duration_sec` 与需求换算值相差 ≤1 s | `需求 180 秒，部署 180 秒` |
| `需求朝向` | 需求写「朝北/朝向 N 度/航向 N 度」 | 被点名阵营至少一个平台的航路首段（有航路时）或 `heading_deg` 与需求相差 ≤15° | `需求 0°，部署 0°` |
| `能力边界` | 需求命中 `approximated` | 恒 `false`；`detail` 列出命中词、类别与原因 | — |
| `能力边界（软拦）` | 需求命中软拦 `unsupported`（纯编制） | 恒 `false`；工程仍生成，`status=unsupported` | `合成营（编制层级/聚合单元不在当前 Laydown 模型）` |
| `卫星轨道` | 有 `space` 平台且有探测尝试 | evt 首条尝试的 `Rcvr:` LLA 与星下点差 ≤0.2°、高度差 ≤3% | `星下点 34.00/119.00，高度 550 km；需求 34/119，550 km` |
| `弹道导弹` | 有 `tbm` 平台且发生过命中 | 命中飞行时间 ≥60 s（`Engagement` 配对） | `命中飞行时间 204.9–204.9 s（弹道要求 ≥60 s）` |
| `反辐射目标` | 反辐射弹是唯一火力、敌方没有任何雷达/干扰源 | 恒 `true`；替代「火力交战」，避免“本来就不该开火”被判失败 | `敌方没有雷达/干扰源，反辐射弹只验挂载、不要求开火` |
| `间瞄射击` | 有 `artillery` 或 `rocket` 平台且发生过命中 | 命中时刻 − 对应发射时刻 ≥10 s（`Engagement` 配对），证明是弧线弹道 | `命中飞行时间 39.41–39.41 s（弧线弹道要求 ≥10 s）` |
| `卫星探测` | 有 `space` 平台、双方阵营、时长 ≥30 s | `Detected: 1` 次数 >0；`detail` 给出窗口 | `探测到 17 次，窗口 0–160 s` |
| `雷达挂载` | 有雷达、但敌方都在探测距离外 | 恒 `true`；替代「雷达探测」，避免安静场景误判 | `敌方最近 300 km，超出 148 km 探测距离，只验挂载` |
| `海陆位置` | 存在 `NAVAL_ROLES` 平台 | **整条航路**都不在陆地：归一化先把整场景平移入海，再把仍在陆地的中途点挪到最近海面，纠偏后仍落在陆地才判失败 | `red_destroyer 航路点 2 在陆地（30.05, 120.60）` |

行为层：

| `name` | 触发条件 | 判定 |
| --- | --- | --- |
| `行为目标` | 受控规则含 `engage_target` | 实际 `WEAPON_FIRED.actor/target` 与规则选择器精确匹配 |
| `行为时序` | 受控规则含条件反击/定时动作 | 首次发射不早于真实探测或指定触发时刻；`hold_fire` 期间无偷跑 |
| `行为开关机` | EMCON 规则 | 传感器初始 `off`，触发后出现 `SENSOR_TURNED_ON`，触发前无主动探测 |
| `行为低空` | 低空剖面 | 对应生成平台高度为 400 m MSL，并保留无 DTED 近似说明 |
| `行为协同` | 僚机掩护/航迹共享 | 长→僚消息 `Number/Type/TrackId` 配对，僚机发射不早于首次收航迹 |
| `行为机动` | 僚机掩护/截击 | 触发后位移 >500 m 或航向变化 >5°，且与长机距离 ≤50 km |
| `行为残差` | 存在未映射行为子句 | 恒 `false`，逐条列出原文与原因 |
| `行为片段` | L3 自由片段通道 | 片段非空且编辑平台真实存在；L1/L2 通道另显示编辑平台清单 |

判定：`status = passed` 当且仅当 `parse_error` 为空 **且** `mission.ok` **且** 所有检查项 `ok`。

### 4.4 `evidence`（evt 解析后的精简证据）

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `evt_present` | `bool` | 是否找到并解析到 evt |
| `evt_path` | `str` | evt 绝对路径，没有时 `""` |
| `last_time_sec` | `float` | evt 里最后一个事件时间 |
| `counts` | `object[str,int]` | 11 类事件计数，见下 |
| `detections` | `int` | 探测航迹条数（明细上限 2000） |
| `fires` | `int` | 发射条数 |
| `hits` | `int` | 命中条数 |
| `kills` | `int` | 平台摧毁条数（`PLATFORM_BROKEN`，已排除 `Type: MISSILE` 的导弹自毁） |
| `jammings` | `int` | 干扰尝试条数 |
| `messages` | `int` | 收发报文条数 |
| `detect_attempts` | `int` | 检测尝试条数 |
| `max_detect_range_km` | `float` | 最远探测距离（3 位小数） |
| `max_jammer_js_db` | `float` | 最大 J/S（2 位小数） |
| `comm_delivery_ratio` | `float` | 按消息编号算的送达率（3 位小数） |
| `detect_attempt_rate` | `float \| None` | 检测成功率；无检测尝试时为 `null`，是判断干扰是否真正压制的唯一指标 |

`counts` 固定 11 个键（缺失补 0）：
`PLATFORM_ADDED`、`SENSOR_TRACK_INITIATED`、`SENSOR_TRACK_DROPPED`、`SENSOR_DETECTION_ATTEMPT`、`WEAPON_FIRED`、`WEAPON_HIT`、`WEAPON_MISSED`、`PLATFORM_BROKEN`、`JAMMING_ATTEMPT`、`MESSAGE_TRANSMITTED`、`MESSAGE_RECEIVED`

> 明细列表（`detections`/`jammings`/`messages`/`detect_attempts` 的行级数据）只存在于内存与 `EvtSummary`，**不写进报告**，避免把整份 evt 灌进留痕。

### 4.5 需求检查：验收的第二个信源

契约由部署态反推，所以 `evaluate()` 那几项只能证明渲染器正常。`_requirement_checks()` 换一个方向：从需求原文抽事实，再和部署结果比对。

阵营词直接映射 `side`（红方/蓝方/绿方/白方）。

装备词表（`EQUIPMENT_WORDS`，同一行命中任一即可）：

| 需求词 | 需要的装备 |
| --- | --- |
| 雷达 | `radar` |
| 光电、红外 | `eoir` |
| 侦察 | `esm` 或 `eoir` |
| 干扰、压制 | `jammer` |
| 数据链、通信、组网、共享 | `comm` |
| 导弹、火力、打击、交战、发射 | `aam` 或 `sam` |

数量只认「数字或中文数字 + 平台量词」（`架 / 个 / 部 / 艘 / 辆 / 台 / 门`），`枚` 故意排除——那是弹药数，混进来会把平台数算错。需求写「各两架」「分别部署」时无法确定总数，整项跳过：宁可少判一项，也不要制造误判。

时长与朝向也走同一层：`DURATION_RE` 认「仿真/运行/持续 + N 秒/分钟/小时」，换算成秒后与 `duration_sec` 比（±1 s）；`HEADING_PHRASE_RE` / `HEADING_DEGREE_RE` 认「朝北/朝向 N 度/航向 N 度」，与航路首段（有航路时）或 `heading_deg` 比（±15°）。`_prune_heading` 还会在需求只点名一方时，清掉模型给其它方补的 `heading_deg`。

取舍点：词表是字面匹配，不理解否定语义（"不需要雷达"仍会要求 `radar`）；数量按总量核对，不按方核对。这两条都写在 7 节边界里。

---

## 5. 第五层：CLI stdout 摘要（`afsim_lg cli laydown`）

`print(json.dumps(summary, indent=2, ensure_ascii=False))`，退出码按 `deliverable`：真为 `0`、假为 `1`（配置错误为 `2`）。

| 字段 | 说明 |
| --- | --- |
| `run_id` | 运行标识 |
| `status` | `passed` / `degraded` / `unsupported` / `failed` |
| `deliverable` | 是否有效交付（同 4.1） |
| `mode` / `format` | 请求的生成模式与输出格式 |
| `behavior_layer` | 实际生效行为层（`none`/`L1_macro`/`L2_atomic`/`L3_free`/`degraded`） |
| `degradations` | 结构化降级披露清单 |
| `fail` / `fail_reason` | 三态标记（`0` 正常 / `-1` 默认兜底通过 / `1` 真失败）与原因文本 |
| `default_fallbacks` | 角色/型号默认兜底原因汇总 |
| `run_dir` | 运行目录 |
| `parse_error` | 解析错误（同报告） |
| `platforms` | **整数**：平台声明条数（注意不是实例数） |
| `behavior` | 同 manifest 的行为通道审计，含规则清单、宏展开、近似说明与未映射项 |
| `behavior_residual` | 同 manifest 的子句级残差审计 |
| `sides` | **排序后的数组**：出现过的阵营 |
| `mission` | 同 4.2 |
| `checks` | 同 4.3 |
| `evidence` | 同 4.4 |
| `capabilities` | 能力边界扫描结果（同 manifest） |
| `manifest` | 报告文件绝对路径 |

与 `manifest.json` 的差异只有四处：`platforms` 由数组压成计数、`sides` 由内部派生改为显式输出、`laydown`/`contract`/`requirement` 不打印（完整内容看报告）、`capabilities` 直接透传。

### 5.1 B/S 工作台审计展示

原 PySide6 桌面端已移除归档；现审计展示在 B/S 工作台右侧面板（平台详情 / 验收检查 / 工程源码三页签），直接展示 `manifest` 中的 `behavior`、`behavior_residual`、`capabilities` 与 `checks` 既有信息，不在前端重算结论。L3 自由片段标 `approximated`（“自由片段仅为近似兜底”）。摘要读取 `laydown_summary` 展示 v2 版本和四类实体数量；第 3 梯队门禁显示 `dynamic_sead_jamming` 已准入为 `exact`（ESM 航迹测频、带宽来源在宏展开 `parameters` 中），`cooperative_engagement` 已准入为 `exact`。兵力树可逐级展开实例的挂载设备与参数（后端由运行产物解析，见 `afsim_lg/web/devices.py`）。

---

## 6. 磁盘产物清单

`<runs_dir>/<run_id>/`（默认 `workspace/runs/`）：

| 文件 | 何时产生 | 内容 |
| --- | --- | --- |
| `laydown.json` | 总是 | 第 1 节结构，`indent=1`，中文原样 |
| `laydown_error.txt` | 仅解析失败 | 模型最后一次的校验错误 |
| `main.txt` | 总是 | 第 3 节渲染出的 AFSIM 工程 |
| `behavior.txt` | 仅行为层生成成功 | 模型给出的 `edit platform` 片段原始文本（已并入 `main.txt`） |
| `mission_stdout.log` | 仅静态检查通过 | `mission.exe` 完整输出 |
| `output/events.evt` | 引擎生成 | 事件流，验收的唯一事实来源 |
| `capabilities.json` | 总是 | 能力边界扫描明细（`unsupported` / `approximated` / `blocking`） |
| `manifest.json` | 总是 | 第 4 节完整报告 |

### 6.1 蓝图链路（`blueprint`）多出来的文件

三层链路的 `main.txt` 只写引用，组件与全局定义各自成文件：

| 文件 | 何时产生 | 内容 |
| --- | --- | --- |
| `globals.txt` | 总是 | 雷达特征、天线、气动、战斗部、导弹平台类型、通信组与建组脚本 |
| `components/<key>.txt` | 总是 | 一个具名组件一个文件（`sensor RADAR_200KM_9000MHZ WSF_RADAR_SENSOR` 等） |
| `components/customer_overrides.txt` | 仅派生覆盖 | `sensor 客户类型 基类型` + 只写差异命令 |
| `customer/<文件名>` | 仅整体替换 | 客户自带组件定义，原样拷贝 |
| `main.txt` | 总是 | `include_once` 前两层 + `platform_type` 只写引用 + 平台实例 + `event_output` + `end_time` |

`manifest.json` 另带三个字段：`chain`（`laydown` / `blueprint`）、`components`（用到的组件 key）、`customer`（槽位 → 覆盖摘要）。

---

## 7. 已知边界

1. **弹匣按 `magazine_depth` 分级**：总弹量先挂 `depth` 枚，其余进备弹库，每次装填 `reload_increment`（默认等于 depth），因此弹量大于挂架深度时会出现多轮交战；装填量只能是一个固定值。发射门限分两个圈：`MAX_RANGE` 是需求射程（验收口径），`FIRE_RANGE` 是模板导弹的可用包线（40 km），实际取小值；**离轴角超过 45° 不发射**（60° 时导弹要掉头 180°，实测 PCA 27.6 km）。模板导弹的气动阻力 cd 曲线 0.25–0.50、战斗部 20 m / pk 0.8，实测受控场景最近接近 0.19–0.62 m、回归里真实交战能击落飞机；迎头 45–50 km 仍是射程上限，再远必然脱靶。命中不是确定性的：`WSF_GRADUATED_LETHALITY` 按 pk 判定，会出现“命中但未毁伤”。"各 N 枚"只按「枚」前最近的阵营词分配。
2. **修复轮预算 2 次，优先块级补丁**：模型先只输出 `ops/remove/laydown` 补丁，只改现有平台的指定字段；补丁不成立（格式、未知字段、改完仍不合法）才退回整份重写。失败说明里带运行证据与事件首次时刻，每轮修正前留 `laydown.attemptN.json` / `main.attemptN.txt`，`repairs[].patch` 记录本轮用的补丁（空数组表示整份重写）。
3. **`route` 为空不写位置**：`_platform_instance` 在 `route` 为空时既没有 `route` 块也没有 `position` 行，平台会落在引擎默认位置。当前不作为错误拦截；若 `heading_deg` 有值，仍会写 `heading` 命令。
4. **首点速度不校验**：`speed_kts` 只受 `≥ 0` 与 `≤ 3000` 约束，是否有速度靠 prompt 约束，schema 不强制。
5. **同类型合并不看 `route`/`count`/`name`**：只要 `side + domain + 机型 + 装备组合 + 火力参数 + 显式组件指纹` 相同就共用一个 `platform_type`，因此同类不同航路不会冲突，但航路完全靠实例行区分；显式 `ComponentRef.variant/params` 必须进入指纹。
6. **需求几何抽取是字面匹配**：只认「相距/距离/间隔/方向/方位」+「N 公里」以及「N 公里外/处」，容差 ±25%（方位 ±30°）。相对运动只覆盖迎面/追击/背向三类，按每方**代表点**判定，同方多机统一航向；编队内部各机的相对朝向不建模；绝对朝向见第 18 条。
7. **角色表覆盖 41 种角色**（另有 6 个 `DEFAULT_FALLBACK_ROLES`；含坦克/步战车、迫击炮、自行高炮、反坦克导弹发射车、电子侦察船、固定站点与 IADS 六节点）；表外角色需要往 `roles.py` 里加。识别依赖 `role` 字段或平台名里的英文别名。
8. **重叠自动归一化**：需求没给相对关系、敌对平台又落在同一点时，`parse_laydown` 会把后声明的一方沿正东平移 40 km，并写进 `auto_notes`。这是布局默认值，不是需求推导结果。
9. **需求检查以确定性裁决层为主**：数量、相对方位、同位声明、目录内装备否定与部分指代已由 `_normalize` 按需求覆写；词表仍不覆盖所有表达，表外语义可能漏报。「各 / 分别」等含糊数量写法仍会跳过对应检查。
10. **功能检查不分阵营**：`雷达探测`/`干扰发射`/`通信链路` 只验证"产生了事件"，"红方压制蓝方"与"蓝方压制红方"都会通过。`通信链路` 只在已形成航迹（`detections > 0`）时判定，没有航迹可共享时跳过；`干扰压制` 只卡 J/S 阈值，不看 `detect_attempt_rate` 是否下降。
11. **行为层只能编辑已存在的实例**：`count > 1` 时工程里只有 `name_1 … name_N`，写 base name 会被静态检查拦下；片段一旦判定不合规，被拒的那几次不落盘，只保留最后一次错误。
12. **片段白名单是宽松的**：`变量.方法()` 只拦"在所有脚本类里都找不到"的名字，`trk.Platform()` 这类"存在但不属于该类"的调用会漏放，要等 `mission.exe` 编译报错才暴露；而部署态有两轮回灌修复，漏放通常会在 `mission.exe` 这一步被拦下。
13. **陆海判定精度有限**：Natural Earth 110m 在近岸误差 1–5 km，判定覆盖整条航路；舰船首点在陆地时整场景平移（绝对经纬度会变，当前不校验绝对坐标），中途连续陆地段整段平移到最近海面并做平滑，可能让航路整体偏移但不会出现锯齿。
14. **波次用 `creation_time` 表达**：固定间隔（`wave_interval_sec`）、逐批间隔（`wave_intervals`）与首批绝对时刻（`wave_start_sec`）都支持；解析还接受“第 2 批 30 秒、第 3 批 90 秒入场”并换算成间隔。间隔可写秒/分钟/小时，最多 12 批、单项间隔 ≤86400 s。第 k 批时刻为 `wave_start_sec` 加前 k-1 段间隔之和；只写“第 3 批 90 秒入场”时前两批的间隔无从确定，会忽略这条；逐批间隔多写会截断、少写会重复最后一项；同方同型同批的重复声明会合并。
15. **事件顺序只比首次时间**：相等算满足（同一时刻探测与干扰都发生在 0s），后续重复事件不参与；动作词表只有探测/干扰/发射/摧毁四类。
16. **报告不含行级事件明细**：明细限 2000 条且只在内存，报告里只有计数与三个标量指标。
17. **`weapon_quantity`/`weapon_range_km` 写 0 会被静默剔除**：`_sanitize_payload` 在 `model_validate` 前把非正数删键，退回默认值（2 枚；射程为 `None`，由弹种默认表决定）。这条是为“只有雷达和干扰机、没有火力”的需求准备的——7B 偶尔给干扰机补 `weapon_quantity: 0`，而字段约束是 ≥1，三轮重试会照抄同一个 0，整条需求直接废掉。
18. **绝对朝向只在点名时落地**：需求写「朝北/朝向 N 度/航向 N 度」才填 `heading_deg`；`_prune_heading` 在单方向写法下只保留被点名阵营的值，其它阵营被模型补上的值会清空并留痕。多方向描述（“红方朝北、蓝方朝南”）只取第一处做验收，不逐方校验。
19. **单平台实例上限 200**：`count` 与同名合并结果都受 `MAX_PLATFORM_COUNT` 约束；超过时截断并在 `auto_notes` 留痕，需求数量检查会因“少给”判失败，不会静默通过。
20. **能力边界是规则扫描，不是完整 RequirementSpec**：`capability.py` 只匹配当前已知的不可展开编制、各射表带外射程、空间站/交会对接/不带原文的 TLE、声呐等目录外装备、区域尺寸、队形形状、目录外装备否定、“其中 N 架”真子集行为，以及舰载机起降和缺参数轨道机动的近似写法；R8 起还把 Spec 中未被受控战术覆盖的行为残差标为 `approximated`。`unsupported` 分两级：**硬拦**在解析前直接失败，`attempts=0`；**软拦**（不可展开编制）继续生成降级工程，追加「能力边界（软拦）」检查并置 `status=unsupported`。`approximated` 生成后判失败；三者都写 `capabilities.json` 与 `manifest.capabilities`。
22. **间瞄射表的命名是硬约束**：`fires_table`（火箭炮为 `fires_elevation_angle_table`）、`weapon` 与弹丸 `platform_type` 必须同名（`ARTY_152` / `ROCKET_220`），发射计算机叫 `<KEY>_LC`、战斗部 `<KEY>_EFFECTS`。写成 `<KEY>_TABLE` 或把弹丸改名 `<KEY>_SHELL` 会在初始化时只报 `Platform component failed phase one initialization`，不指原因。
23. **火箭炮的 elevation 表与齐射**：表体每行是“射程 射角 飞行时间”，没有 `range_values`；`FireSalvo(trk,4)` 产生 4 个独立 `Engagement`，单目标场景下通常只有第 1 发命中。脚本块结束标记必须是 `end_on_update`，写成 `end_update` 会报 `Unexpected End Of Data` 到文件末尾。
24. **反辐射弹的被动导引头**：ESM 的 `frame_time`/`maximum_range` 必须写进 `mode_template`（写在 sensor 级会隐式建 mode 并报错）；`processor <name>` 链接在 sensor 级；平台实例用 `add sensor`；默认灵敏度探不到 80 km，要显式 `detection_sensitivity -180 dbw`；模式名不能叫 `Default`。
25. **弹道导弹的弹道类型与坐标**：`trajectory_type` 决定飞行时间（300 km `depressed` 211 s、`lofted` 679 s），v1 固定 `depressed`；坐标必须十进制度，`34:00:00.00n 122.25:00.00e` 会报 `Bad value for: position`；不需要制导计算机，mover 自解算。
21. **卫星的速度是地固系**：`initial_state_lla` 的 N/E 分量要减掉地球自转 `ω·r·cosφ`，否则轨道能量偏高（i=85°/561 km 的远地点实测 776 km，补偿后 552–604 km）。倾角由 `sin A = cos i / cos φ` 换算方位角；i<φ 时退化为等纬圆轨道（速度正东）。星下点必须用绝对坐标，卫星不参与 `relative`。
