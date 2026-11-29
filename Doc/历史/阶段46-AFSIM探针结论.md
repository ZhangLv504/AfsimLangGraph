# 阶段 46：AFSIM 2.9 真引擎探针结论（S46-0）

- **执行日期**：2026-11-28
- **引擎**：本机 `afsim2.9en/bin/mission.exe`，WSF 2.9.0
- **运行方式**：各探针目录内执行 `mission.exe -es main.txt`
- **范围**：只新增 `workspace/experiments/s46_probe/` 探针工程与本结论文档；未修改 `afsim_lg/` 生产代码。
- **总结果**：7 个探针最终全部 `exit code 0`，均产生真实 `output/events.evt`；前 5 项支撑 S46-2/S46-3，探针 6 验证动态 SEAD，探针 7 验证 A射B导中段上行制导与命中。

## 1. 探针总表

| 编号 | 探针 | 最终 exit | 语义结论 | 主要证据 |
|---|---|---:|---|---|
| 1 | 真实航迹字段 | 0 | `reports_side` 后 `SideValid/Side/LocationValid/TargetName/TargetType` 均有效 | `mission.log` 的 `TRACK_FIELD`；`events.evt` 的 `SENSOR_TRACK_INITIATED` |
| 2 | EMCON 开关机 | 0 | `on_initialize2` 直接 `TurnOff` 不可靠；传感器初始 `off` + 更新期定时开关可靠 | `SENSOR_TURNED_ON/OFF`；10 s 前无探测；状态在下一更新 tick 生效 |
| 3 | 长僚数据链航迹共享 | 0 | `BASIC_COMM + report_to_group + internal_link` 可共享航迹，`TargetName` 保留 | 0.85795 s 成对收发；僚机 1 s 时读到 `blue_fighter_1` |
| 4 | 定向目标过滤与交战 | 0 | 按 `TargetName` 可只打指定目标，`CueToTarget → Fire` 成功并命中 | 只对 `blue_fighter_1` 发射；27.7 s `WEAPON_HIT Result: KILLED` |
| 5 | 空中平台动态机动 | 0 | `GoToLocation` 与 `TurnToHeading` 都真实改变运动状态 | 遥测显示转向、偏离原航路；`events.evt` 无连续轨迹事件 |
| 6 | 动态 SEAD 频率驱动闭环 | 0 | ESM 航迹 `SignalFrequency()` 可驱动四参 `StartJamming`；最大 `Noise_J/N=47.3555 dB` | `mission.log` 的 `SEAD_SIGNAL/SEAD_START`；31 条 `JAMMING_ATTEMPT` |
| 7 | A射B导中段上行制导与命中 | 0 | A 雷达全程关闭、B 真实雷达持续跟踪、显式 `WSF_UPLINK_PROCESSOR` 上行、导弹无完美跟踪器并命中 | 30 次上行；40.83604 s `WEAPON_HIT`；`Miss_Distance=1.82969 m` |

## 2. 探针 1：真实航迹字段

### 2.1 构型

- 红方 `RED_AIR_RC`：`WSF_RADAR_SENSOR` + `WSF_TRACK_PROCESSOR` + `WSF_SCRIPT_PROCESSOR`。
- 雷达开启 `reports_location / reports_velocity / reports_bearing / reports_side`。
- 蓝方 `blue_fighter` 在雷达包线内飞行。
- 脚本每秒遍历 `PLATFORM.MasterTrackList()`，输出 `TargetName / SideValid / Side / LocationValid / TargetType`。

### 2.2 真实结果

`mission.log`：

```text
TRACK_FIELDS 0 count=1
TRACK_FIELD 0 name=blue_fighter side_valid=1 side=blue location_valid=1 type=BLUE_AIR_RC
```

`output/events.evt`：

```text
0.00000 SENSOR_TRACK_INITIATED red_fighter blue_fighter Sensor: radar TrackId: red_fighter.1 \
  Start_Time: 0.00000 Update_Time: 0.00000 Update_Count: 0 Quality: 0.5 Domain: air Type: M \
  Target_Truth: Name: blue_fighter Type: BLUE_AIR_RC Side: blue \
  ...
  Side_ID: blue
```

### 2.3 结论

1. `reports_side` 是本机雷达形成可判别敌我航迹的必要配置；缺失时不能假设 `SideValid()` 为真。
2. `TargetName()` 返回真实平台名，可直接用于定向目标选择。
3. `TargetType()` 返回平台类型名，可过滤 `MISSILE`；`CategoryMemberOf("WEAPON")` 属于平台对象，不是 `WsfTrack` 的已确认接口。
4. 本场景开局即建立有效航迹，说明最小几何与雷达参数配置正确。

## 3. 探针 2：EMCON 开关机

### 3.1 首次构型与发现

首次在 `on_initialize2` 中调用：

```text
PLATFORM.Sensor("radar").TurnOff()
```

真实日志为：

```text
EMCON_INIT 0 turn_off=0 is_on=0
EMCON_STATE 0 is_on=1 tracks=1
```

即：调用返回 `0`，随后引擎仍把传感器置为开机，并产生探测与航迹。**不能把 `on_initialize2` 直接 `TurnOff` 当作可靠 EMCON 初始化。**

### 3.2 可靠构型

改为：

- 传感器定义中直接写 `off`；
- 更新处理器在 10 s 调 `TurnOn()`；
- 20 s 调 `TurnOff()`。

真实事件：

```text
10.00000 SENSOR_TURNED_ON red_fighter Sensor: radar Type: WSF_RADAR_SENSOR \
 LLA: 30:01:06.81n 120:00:00.00e 8000 m Heading: 0.000 deg Pitch: 0.000 deg Roll: 0.000 deg \
 Speed: 205.778 m/s * [ 1.000 0.000 -0.000 ] Acceleration: 0.000 m/s2 * [ 0.000 0.000 -0.000 ]
```

```text
20.00000 SENSOR_TURNED_OFF red_fighter Sensor: radar Type: WSF_RADAR_SENSOR \
 LLA: 30:02:13.61n 120:00:00.00e 8000 m Heading: 0.000 deg Pitch: 0.000 deg Roll: 0.000 deg \
 Speed: 205.778 m/s * [ 1.000 0.000 -0.000 ] Acceleration: 0.000 m/s2 * [ 0.000 0.000 -0.000 ]
```

### 3.3 语义结果

- 10 s 前 `SENSOR_DETECTION_ATTEMPT` 数量为 0。
- 首次探测与首次 `SENSOR_TURNED_ON` 均在 10.00000 s。
- 20 s 关机后不再产生新的探测尝试。
- 已有航迹在关机后仍保留在 `MasterTrackList`，因此“停雷达”不等于“清空航迹”。

### 3.4 编译器与验收建议

1. 初始 EMCON 应直接渲染传感器 `off`，不要依赖 `on_initialize2` 的 `TurnOff`。
2. 动态开关放在 `on_update`，按仿真时间触发。
3. `TurnOn/TurnOff` 返回成功只表示命令已接受；`IsTurnedOn()` 在下一更新 tick 才反映新状态。
4. 验收使用 `SENSOR_TURNED_ON/OFF` 与 `SENSOR_DETECTION_ATTEMPT`，不要用调用后同一 tick 的 `IsTurnedOn()` 作为唯一证据。

## 4. 探针 3：长僚数据链航迹共享

### 4.1 构型

- 长机 `red_fighter_1`：雷达 + `track_proc` + `BASIC_COMM`。
- 僚机 `red_fighter_2`：无雷达，`track_proc` + `BASIC_COMM`，脚本读取 `MasterTrackList`。
- 双方 `group_join RED_NET`，`comm internal_link track_proc`。
- 长机 `track_proc` 配置 `report_to_group RED_NET via datalink`。
- 僚机配置 `command_chain ARMY red_fighter_1`。

### 4.2 真实消息

```text
0.85795 MESSAGE_TRANSMITTED red_fighter_1 System: datalink Number: 26 DataTag: 3.000000000000000000 Type: WSF_TRACK_MESSAGE Size: 0 bits \
 TrackId: red_fighter_1.1 Update_Time: 0.00000 Update_Count: 0 Quality: 0.5 Type: M
0.85795 MESSAGE_RECEIVED red_fighter_2 System: datalink Number: 26 DataTag: 3.000000000000000000 Type: WSF_TRACK_MESSAGE Size: 0 bits \
 TrackId: red_fighter_1.1 Update_Time: 0.00000 Update_Count: 0 Quality: 0.5 Type: M
```

僚机脚本：

```text
WINGMAN_TRACKS 0 count=0
WINGMAN_TRACKS 1 count=1
WINGMAN_TRACK 1 name=blue_fighter_1 side_valid=1 side=blue location_valid=1
```

### 4.3 结论

1. `BASIC_COMM + report_to_group + internal_link` 可实现长机到僚机的航迹共享。
2. 消息 `Number` 与 `TrackId` 可用于收发配对和因果追溯。
3. 僚机在 1 s 更新时读到共享航迹，`TargetName` 保留为 `blue_fighter_1`。
4. 本探针证明的是“航迹共享”，不是“任务自动下发”；`command_chain` 未被证明会自行产生任务消息。
5. S46-3 的 `wingman_cover` 可复用此通信底座，但 `AssignTask` 仍需独立探针。

## 5. 探针 4：定向目标过滤与交战

### 5.1 构型

- 红方只有雷达与 `aam`，不挂默认真值 `shooter`。
- 脚本遍历 `MasterTrackList`，只选择 `TargetName()=="blue_fighter_1"` 且 `TargetType()!="MISSILE"` 的航迹。
- 发射前调用 `wpn.CueToTarget(trk)`，再调用 `wpn.Fire(trk)`。
- 蓝方 `blue_fighter_2` 距离更近，用于验证不会误选最近目标。

### 5.2 真实开火与命中

```text
0.00000 WEAPON_FIRED red_fighter blue_fighter_1 red_fighter_aam_1 Engagement: 1 Start_Time: 0.00000 \
 Launch: LLA: 30:00:00.00n 120:00:00.00e 8000 m Heading: 0.000 deg Pitch: 0.000 deg Roll: 0.000 deg \
 ...
 Target: LLA: 30:07:12.00n 120:07:12.00e 8000 m Heading: 0.000 deg Pitch: 0.000 deg Roll: 0.000 deg \
 ...
```

```text
27.70000 WEAPON_HIT red_fighter blue_fighter_1 red_fighter_aam_1 Engagement: 1 Start_Time: 0.00000 \
 Intercept_Pk: 0.8 Pk_Degrade: 1 Pk: 0.8 Pk_Drawn: 0.383442 INTENDED_TARGET Damage_Factor: 1 Result: KILLED \
 Extended_Result: Target_proximity \
 ...
```

### 5.3 结论

1. `TargetName()` 可直接绑定具体目标实例，避免“最近敌”或“第一条航迹”误选。
2. 本次只产生 1 条 `WEAPON_FIRED`，目标为 `blue_fighter_1`；没有向更近的 `blue_fighter_2` 开火。
3. `CueToTarget → Fire` 可完成真实导引并在 27.7 s 命中。
4. `TargetType()!="MISSILE"` 可作为当前武器类别过滤；若编译器需要通用 `WEAPON` 类别判断，应通过 `WsfSimulation.FindPlatform(TargetName)` 再调用平台级 `CategoryMemberOf`，但这条路径带真值解析，只适合探针/特殊模板，不宜作为通用行为语义。
5. S46-2 的 `targeted_attack` 与 `detect_and_counterattack` 已具备真实引擎基础。

## 6. 探针 5：空中平台动态机动

### 6.1 构型

- `red_go` 沿东向巡逻，5 s 调用 `GoToLocation(30.25, 120.25, 8000)`。
- `red_turn` 沿东向巡逻，5 s 调用 `TurnToHeading(180)`。
- 每 2 s 输出平台经纬度、高度、速度、航向。

### 6.2 真实遥测

```text
AIR_GOTO 5 ok=1
AIR_TURN 5 ok=1
```

`red_go`：

```text
AIR_TELEM 4 name=red_go lat=30.0074 lon=120 alt=8000 speed=205.778 heading=2.09917e-13
AIR_TELEM 6 name=red_go lat=30.0111 lon=120 alt=8000 speed=205.778 heading=16.3833
AIR_TELEM 30 name=red_go lat=30.0444 lon=120.034 alt=8000 speed=205.778 heading=42.3278
```

`red_turn`：

```text
AIR_TELEM 4 name=red_turn lat=30.0111 lon=120.05 alt=8000 speed=205.778 heading=-9.04872e-12
AIR_TELEM 16 name=red_turn lat=30.0093 lon=120.035 alt=8000 speed=205.778 heading=179.993
AIR_TELEM 30 name=red_turn lat=29.9833 lon=120.035 alt=8000 speed=205.778 heading=179.993
```

### 6.3 结论

1. `GoToLocation` 与 `TurnToHeading` 均返回 `1`，并真实改变平台轨迹。
2. `GoToLocation` 使平台偏离原经线航路并转向东北；`TurnToHeading` 使平台完成约 180° 转向并开始向西/南偏离。
3. 本探针的 `events.evt` 只有 `PLATFORM_ADDED`，没有连续轨迹或航向变化事件。
4. 机动验收必须依赖周期性坐标/航向采样、`event_pipe` 或额外 observer，不能只查现有事件计数。

## 7. 对后续切片的准入结论

| 后续能力 | 当前结论 | 依据 |
|---|---|---|
| S46-2 定向攻击、发现后反击 | **可进入实现** | 探针 1、4 通过；`reports_side`、`TargetName`、`CueToTarget/Fire` 均已实测 |
| S46-2 EMCON | **可进入实现，但必须采用可靠构型** | 探针 2 通过；初始 `off` + 更新期开关，禁止依赖 `on_initialize2 TurnOff` |
| S46-3 航迹共享 | **可进入实现** | 探针 3 通过；消息与航迹关联证据完整 |
| S46-3 僚机机动掩护 | **可进入简单原型** | 探针 5 通过；但复杂队形保持、任务下发仍未验证 |
| 动态 SEAD | **频率驱动闭环已证实；S46-5 已生产实现为 approximated** | 探针 6 读取 900 MHz 航迹频率并触发 `StartJamming`，最大 `Noise_J/N=47.3555 dB`；生产实现使用 ESM 原始航迹测频、固定/手动带宽与 J/N 验收，真实带宽读取仍未实现 |
| A射B导 | **硬门禁已通过；S46-7 已生产实现为 exact** | 探针 7 证明 A 雷达全程关闭、B 真实雷达持续跟踪、显式 uplink processor、无完美跟踪器、30 次中段更新与真实命中；生产代码要求至少两次上行更新先于命中 |
| `AssignTask` 强协同 | **仍需独立探针** | 本 S46-0 未测试任务消息格式与接收端执行 |
| 动态速度剖面 | **仍需独立探针** | 已验证航路点速度语法，未验证运行中切换 |
| 航迹关联、通信干扰、卫星中继、轨道机动 | **保持 unsupported** | 本 S46-0 未覆盖，不能凭类型存在升级 |

## 8. 工程调试记录

首轮运行暴露并修正了以下加载语法问题，最终工程均已跑通：

1. 雷达探针缺少 `SEARCH_ANTENNA` 定义，引擎报 `Bad value for: antenna_pattern`。
2. 长僚共享探针缺少 `comm BASIC_COMM WSF_COMM_TRANSCEIVER` 定义，引擎报 `Could not find comm BASIC_COMM`。
3. 空中机动探针最初在平台实例上直接写 `mover`，引擎报 `Unknown mover: mover`；改为从 `platform_type RED_AIR_RC` 继承 mover。
4. 动态 SEAD 探针最初在 `technique` 内加入 `mitigation_class_name/default_on`，引擎报 `Unknown command: end_technique`；移除这两行后按项目现有 `WSF_JAMMER_POWER_EFFECT` 块加载成功。
5. 动态 SEAD 探针首次运行因缺少 `output/` 目录报 `Unable to open event_output file`；创建目录后 exit=0。

这些修正只涉及探针工程，不改生产代码。

### 8.1 告警说明

- 探针 1、2、4 的本地 `WSF_TRACK_PROCESSOR` 会提示 `Track processor will not report tracks as it has no external communication links`。这些探针只读取本机 `MasterTrackList`，不需要对外上报，告警属于预期，不影响航迹字段与交战验证。
- 探针 4 的导弹 `WSF_GUIDED_MOVER` 会提示未选择 `compute_all_forces_each_substep` 的积分精度告警；本次仍完成真实导引、命中和毁伤，不影响本探针结论。
- 7 个探针均没有 `Platform part unable to link` 断链告警；探针 6、7 最终日志无 ERROR/FATAL。

## 9. 产物清单

- `workspace/experiments/s46_probe/01_track_fields/main.txt`
- `workspace/experiments/s46_probe/02_emcon/main.txt`
- `workspace/experiments/s46_probe/03_wingman_track_share/main.txt`
- `workspace/experiments/s46_probe/04_targeted_engagement/main.txt`
- `workspace/experiments/s46_probe/05_air_maneuver/main.txt`
- `workspace/experiments/s46_probe/06_dynamic_sead/main.txt`
- `workspace/experiments/s46_probe/07_cooperative_engagement/main.txt`
- `workspace/experiments/s46_probe/07_cooperative_engagement/analyze.py`
- `workspace/experiments/s46_probe/07_cooperative_engagement/summary.json`
- 各目录下的运行日志与 `output/events.evt`
- 本结论文档

---

## 10. 探针 6：动态 SEAD 频率驱动闭环（S46-4 追加）

### 10.1 构型

- 红方 `jammer`：`WSF_ESM_SENSOR` + `WSF_TRACK_PROCESSOR` + `WSF_RF_JAMMER`，与蓝方雷达相距约 4.824 km。
- 蓝方 `ew_radar`：`WSF_RADAR_SENSOR`，发射频率 900 MHz。
- 脚本每秒遍历 `PLATFORM.MasterTrackList()`，读取 `trk.SignalFrequency(0)`，首次调用：
  `jammer.StartJamming(freq, 3.e6, "noise_jamming", trk)`。
- 带宽使用固定 3 MHz；本机 `WsfTrack` 脚本接口没有 `Bandwidth()` 或 `SignalBandwidth()`。

### 10.2 真实日志

`mission.log`：

```text
SEAD_TRACKS 0 count=1
SEAD_SIGNAL 0 target=ew_radar index=0 freq=9e+08
SEAD_START 0 ok=1 target=ew_radar freq=9e+08 bw=3e+06
```

`output/events.evt`：

```text
0.00000 SENSOR_TRACK_INITIATED jammer ew_radar Sensor: esm TrackId: jammer.1 \
  Start_Time: 0.00000 Update_Time: 0.00000 Update_Count: 0 Quality: 0.5 Domain: land Type: M \
  Target_Truth: Name: ew_radar Type: EW_RADAR_PLATFORM Side: blue \
  ...
  Frequency: [ (900 MHz 900 MHz) ]
0.00000 JAMMING_ATTEMPT jammer ew_radar Xmtr: jammer BeamNumber: 1 Rcvr: radar \
  ...
  Noise_J/N: 47.3555 dB
```

项目 `parse_evt()` 复核结果：

```text
detections=1
jamming_attempts=31
max_noise_jn_db=47.3555
first_detection_time=0.0
first_jamming_time=0.0
```

### 10.3 结论与准入边界

1. **已证实**：ESM 建立的 `WsfTrack` 能通过 `SignalFrequency()` 读出 900 MHz，脚本把该频率传入四参 `StartJamming` 后返回 `1`，引擎持续产生 `JAMMING_ATTEMPT`。
2. **已证实**：真实 `Noise_J/N` 可解析，31 条事件均为 **47.3555 dB**，超过 10 dB 门槛。
3. **未证实**：`WsfTrack` 没有脚本带宽接口；本次带宽是固定常量，不是从航迹读取或推算所得。
4. **时序边界**：探测、读取频率、启动干扰都发生在 0 s 同一更新 tick；`mission.log` 证明读取先于调用，但 `events.evt` 时间戳无法再细分 tick 内顺序。
5. **准入决定**：用户已明确接受固定 3 MHz 作为当前阶段的工程近似，记录在根目录 `遗留问题.md` 的 LEG-001；S46-5 已完成生产实现并准入为 `approximated`，支持固定默认与手动带宽来源披露，未来再按干扰机型号配置或从航迹读取真实带宽。

### 10.4 产物

- `workspace/experiments/s46_probe/06_dynamic_sead/main.txt`
- `workspace/experiments/s46_probe/06_dynamic_sead/mission.log`
- `workspace/experiments/s46_probe/06_dynamic_sead/output/events.evt`

## 11. S46-5 生产回归补充

- 生产编译器使用 `PLATFORM.MasterRawTrackList()`，只读取 `SensorType()=="WSF_ESM_SENSOR"` 的原始航迹；`MasterTrackList()` 的融合航迹会丢失传感器名称/类型，不能用于证明频率来自 ESM。
- 混合雷达 + ESM 的真实引擎测试通过：雷达航迹先出现也不会触发动态 SEAD，只有 ESM 原始航迹进入 `SignalFrequency()` → `StartJamming` 路径。
- NLU gold `g135-dynamic-sead` 生产运行：`mission.ok=true`，31 次 `JAMMING_ATTEMPT`，最大 `Noise_J/N=94.0487 dB`，带宽 3 MHz（固定默认），行为干扰验收通过。
- 报告：`workspace/nlu/20261128-231448/report.md`；运行产物：`workspace/runs/nlu-g135-dynamic-sead/`。

## 12. 探针 7：A射B导中段上行制导与命中（S46-6）

### 12.1 构型

- A / `shooter`：保留雷达对象但初始 `off`；无任何 `TurnOn` 脚本，91 个审计样本均为 `on=0`，且没有 A 雷达探测或开机事件。
- B / `tracker`：真实 `WSF_RADAR_SENSOR` 持续开机，1 s 帧周期，向 A 与导弹提供目标航迹。
- B 显式声明 `WSF_UPLINK_PROCESSOR`，脚本在导弹出现后用本机雷达航迹调用 `StartUplinking(weapon, track)`。
- 导弹使用 `WSF_STRAIGHT_LINE_MOVER`、`guidance_mode lead_pursuit`、`guide_to_truth false` 与 `WSF_WEAPON_TRACK_PROCESSOR.uplink_required true`；没有 `WSF_PERFECT_TRACKER`。
- 导弹 comm 同时接入 `track_mgr`、消息审计 processor 与 `weapon_manager`，确保上行消息进入制导处理器。
- 目标在发射后转弯，用于验证持续中段更新场景下仍能完成命中；本探针不做无上行对照，不据此单独证明每次机动响应的因果贡献。

### 12.2 真实时间线

```text
10.03604 s  A 发射，WEAPON_FIRED shooter -> target
10.5     s  B 的 WSF_UPLINK_PROCESSOR 建立上行
11.0     s  导弹收到第 1 次上行，originator=tracker
40.0     s  导弹收到第 30 次上行，update_count=41
40.836   s  UPLINK_DROPPED
40.83604 s  WEAPON_HIT，Result: KILLED，Extended_Result: Target_proximity
```

`events.evt` 关键行：

```text
10.03604 WEAPON_FIRED shooter target shooter_wpn-1_1 Engagement: 1 ...
40.83604 WEAPON_HIT shooter target shooter_wpn-1_1 Engagement: 1 ...
  Result: KILLED Extended_Result: Target_proximity Miss_Distance: 1.82969 m
```

`mission_stdout.log` 关键行：

```text
COOP_UPLINK_INIT 10.5 sender=tracker receiver=shooter_wpn-1_1 target=target originator=tracker
MSL_UPLINK 11 missile=shooter_wpn-1_1 target=target originator=tracker update_time=11 update_count=12
MSL_UPLINK 40 missile=shooter_wpn-1_1 target=target originator=tracker update_time=40 update_count=41
MSL_TARGET 40.036 missile=shooter_wpn-1_1 target=target update_time=40 update_count=30
COOP_UPLINK_DROP 40.836 sender=tracker receiver=shooter_wpn-1_1 target_valid=1
COOP_UPLINK_PASS
```

### 12.3 因果验收

`analyze.py` 的 21 项检查全部通过：

- A 雷达 91/91 样本关闭，A 雷达探测与开机事件均为 0；
- B 雷达 91/91 样本开机，产生 40 次 `SENSOR_TRACK_UPDATED`；
- 上行消息收发各 30 次，导弹本地航迹更新 30 次；
- `WSF_WEAPON_TRACK_PROCESSOR` debug 记录 30 次完整来源块：`Platform=shooter_wpn-1_1`、`Processor=weapon_manager`、`Update track=tracker.*`、`Originator=tracker`；
- 导弹 `CurrentTargetTrack.UpdateTime/UpdateCount` 从 11 s 到 40 s 持续递增；
- 命中发生在最后一次上行之后，`Result: KILLED`、`Target_proximity`、`Miss_Distance=1.82969 m`。

### 12.4 结论与边界

1. **硬门禁已通过**：A 无雷达照射、B 真实雷达持续探测、显式 `WSF_UPLINK_PROCESSOR`、无 `WSF_PERFECT_TRACKER`、中段上行持续更新并最终命中，均在同一真实运行中成立。
2. **生产状态**：S46-7 已实现 `cooperative_engagement` 生产宏、编译器、渲染与验收，当前准入为 `exact`；仅覆盖单 shooter/tracker 与单目标。
3. **溯源限制**：融合后的 `CurrentTargetTrack.OriginatorName()` 保留发射时来源，但 `UpdateTime/UpdateCount` 随上行递增；制导处理器 debug 与 `LOCAL_TRACK_UPDATED.Source_TrackId=tracker.*` 共同证明更新来源为 B。
4. **未覆盖**：多目标、通信丢包、干扰、相控阵扫描/视场限制、不同弹种、复杂任务下发与多平台协同；不得据本探针声明这些场景已支持。

### 12.5 产物

- `workspace/experiments/s46_probe/07_cooperative_engagement/main.txt`
- `workspace/experiments/s46_probe/07_cooperative_engagement/mission_stdout.log`
- `workspace/experiments/s46_probe/07_cooperative_engagement/output/events.evt`
- `workspace/experiments/s46_probe/07_cooperative_engagement/analyze.py`
- `workspace/experiments/s46_probe/07_cooperative_engagement/summary.json`
