# 阶段 47 R9-IADS-P3 P0 探针：目标航路参数化、单营多目标与双营协同

- 日期：2026-12-17（Asia/Shanghai）
- 分支：`main`
- 基线提交：`8dca9611`（`fix(阶段47-A1): 收紧 FORMATION_RE 英文单位词尾边界防 min/ms 误匹配`）
- 性质：**纯 P0 证据探针**（不改生产代码、不改官方 demo、不提升能力 `support_level`）
- 状态：**P0 探针已完成，待用户确认后进入 P3 生产接入**
- 提交：`docs(阶段47-R9): IADS 目标航路参数化与多目标/双营 P0 探针证据`（提交号回填：`d61d242f`）

## 目标

在 `afsim_lg/` 与 `afsim2.9en/` 均不修改的前提下，用真实 `mission.exe` 验证三件事，为后续 P3 生产接入提供证据：

1. **Case 1 · 目标航路参数化**：生产单链六节点在非默认方位 / 距离 / 高度（正北 180 km / 6000 m / 420 kts；正西 250 km / 12000 m / 460 kts）下，EW/TAR/TTR 是否存在方位/俯仰/距离盲区，能否走通「建迹 → cue → 分配 → Wilco/Firing → 发射 → 命中/未命中」。
2. **Case 2 · 单营多目标**：单个六节点链 + 单发射器（8 枚 SAM）能否对 2 架目标分别创建分配、分别发射与终端结算；是否出现 `BM_CANTCO_ASSIGNMENT`、重复分配或单通道阻塞。
3. **Case 3 · 双防空营协同**：1 个上级指挥所 + 1 部预警雷达 + 2 个空间分离的防空营（各有独立 TAR/TTR/SAM 与独立营内通信网，上级共连指挥网）+ 2 架分别来袭目标下，BM 分配拓扑、两营链路完整性与最小通信/指挥链配置。

## 证据来源

### 官方参考 demo 与插件（只读，未修改）

| 文件 | 路径 | SHA-256 |
|---|---|---|
| 官方主入口 | `afsim2.9en/demos/iads_c2_demos/basic_iads.txt` | `3a4b29beeb3b6bb5a8d1b480683660ef837151d6b737a5ee5dc989aa699c0099` |
| 单 SAM 链 | `afsim2.9en/demos/iads_c2_demos/scenarios/single_sam_chain.txt` | `1a04403e7e2a969f0540f0deed56ab603d6daa329476dc50bc437c5d7ec7ade9` |
| 四目标场景 | `afsim2.9en/demos/iads_c2_demos/scenarios/four_ucavs.txt` | `462d80cb66206f0b6ab087198f9de8ae0d53ed2147ddcdcea587888b066c685c` |
| 多雷达多营布势 | `afsim2.9en/demos/iads_c2_demos/scenarios/iads_laydown_asv_full_bm.txt` | `bf43d5ebd6c37a4073d57db3b5b4c7b0f3ade1963c29afd7a7a39bf50501353d` |
| BM 委派 | `afsim2.9en/demos/iads_c2_demos/delegate_battle_manager.txt` | `870578af616b1839c7de080c17e68e3225872b5bbed7412fdf27c7126c389cd7` |
| 分配优先级 | `afsim2.9en/demos/iads_c2_demos/assignment_priority.txt` | `36a0f2ec35e76a30a9aac2600e8b8deb5418fffa5e26fc33eb43a0aebd6fe2c3` |
| 事件语法 | `afsim2.9en/swdev/src/wsf_plugins/wsf_iads_c2_lib/grammar/wsf_iads_c2_unclass.ag` | `b03c7351c9badcef26a361151353f970065e59ed33a146ab18578e72b730dd4c` |
| 事件输出实现 | `afsim2.9en/swdev/src/wsf_plugins/wsf_iads_c2_lib/source/WsfBMEventResults.cpp` | `0b7b93ed3de24c421b4434c0411062cde3e9fa29e6b00ee307aa73a58e492812` |
| IADS C2 插件 | `afsim2.9en/bin/mission_plugins/wsf_iads_c2.dll` | `15df4ebe1e93fac8d645e9f107c9a33dcbe1231613aeced99ee459baac608c3f` |

- 生产模板来源（只读导入，未修改）：`afsim_lg/laydown/build_ir/iads.py` 的 `iads_globals()`、`_iads_cmdr_block()`、`_sam_battalion_block()`、`_ew_radar_block()`、`_acq_radar_block()`、`_ttr_block()`、`_sam_launcher_block()`、`_ucav_block()`；BM 处理器文本来自 `afsim_lg/catalog/components/iads.py` 的 `iads_battle_manager`。
- 事件字段口径：`BM_ASSIGNMENT_CREATION` 的 C++ 实现把 **assigning platform 打印两次**（第 1、4 个 token），**被分配平台由 `TrackId` 前缀 `<platform>:<n>` 给出**；`BM_ASSIGNMENT_STATUS` 格式为 `<status> <assigned> <target> (<side>) <assigning> (<side>)`。

### 可复现命令

```bash
.venv/Scripts/python.exe scripts/probe_iads_multi.py --force
# 或只跑某个 case：
.venv/Scripts/python.exe scripts/probe_iads_multi.py --case case3a_commander_bm --force
```

- 默认输出根：`workspace/experiments/r9_iads_multi_probe/`（`workspace/` 已被 `.gitignore` 忽略，不进入提交）。
- 每个 case 目录含：`main.txt`、`mission.log`、`mission_stdout.log`、`output/events.evt`、`summary.json`；根目录另有 `index.json`。

## 改动

- 新增 `scripts/probe_iads_multi.py`（纯探针，不改 `afsim_lg/` 与 `afsim2.9en/`）：
  - 复用生产 IADS 平台类型块与全局定义（只读导入），按 case 拼装独立 AFSIM 输入（不依赖官方 demo `include`）；
  - 生成 7 个子用例：`case1a_north_180km`、`case1a_ucav_bm_6000m`、`case1b_west_250km`、`case1b_ucav_bm_12000m`、`case2_two_targets`、`case3a_commander_bm`、`case3b_delegated_bm`；
  - 调用 `afsim_lg.afsim.runner.run_mission()` 真实运行 `mission.exe`，解析完整 `.evt`（含续行拼接），输出逐目标时间线、逐营活动、`BM_ASSIGNMENT_CREATION` 分配拓扑（assigning/assigned 平台）、`BM_CANTCO_ASSIGNMENT` 与 `BM_ASSIGNMENT_CANCEL` 原因，写 `summary.json` 与 `index.json`。
- 实验产物全部位于 `workspace/experiments/r9_iads_multi_probe/`，不暂存。

## 验证（2026-12-17 实测）

### 总览

| Case | 目的 | mission | 错误 | 构件链接告警 | 仿真结束 | 探针结论 |
|---|---|---|---:|---:|---:|---|
| `case1a_north_180km` | 正北 180 km / 6000 m / 420 kts / 900 s（`target_kind=any`） | ok（0.45 s） | 0 | 0 | 900.001 s | **passed**（完整链） |
| `case1a_ucav_bm_6000m` | 同航路但 `target_kind=ucav`（验证 BM 高度带） | ok（0.34 s） | 0 | 0 | 900.001 s | **失败（预期发现）**：仅 EW 建迹，0 分配 |
| `case1b_west_250km` | 正西 250 km / 12000 m / 460 kts / 1200 s（`target_kind=any`） | ok（0.47 s） | 0 | 0 | 1200.001 s | **passed**（完整链） |
| `case1b_ucav_bm_12000m` | 同航路但 `target_kind=ucav`（BM 高度带对照） | ok（0.49 s） | 0 | 0 | 1200.001 s | **passed**（完整链，与 1b 同时间线） |
| `case2_two_targets` | 单营 + 2 目标（正东 150 km，横向相隔 20 km，SAM 8 枚） | ok（0.47 s） | 0 | 0 | 900.001 s | **passed**（两目标均分配/发射/命中，串行） |
| `case3a_commander_bm` | 双营（南北 89 km）+ 仅上级指挥所 BM + 2 目标 | ok（0.50 s） | 0 | 0 | 900.000 s | **passed**（两营各自接战） |
| `case3b_delegated_bm` | 双营 + 营级 BM 委派（上级 pk=0，营 BM `commit_authority=false` / Shoot-1） | ok（0.48 s） | 0 | 0 | 900.000 s | **passed**（两营各自接战，营级 BM 下发 COMMANDED） |

报告与事件文件：
- `workspace/experiments/r9_iads_multi_probe/<case_id>/summary.json`
- `workspace/experiments/r9_iads_multi_probe/<case_id>/output/events.evt`
- 汇总索引：`workspace/experiments/r9_iads_multi_probe/index.json`

### Case 1 · 目标航路参数化

#### 配置

| 子用例 | 起点方位/距离 | 高度 | 速度 | 仿真 | `target_kind` | 说明 |
|---|---|---:|---:|---:|---|---|
| `case1a_north_180km` | 正北（0°）/ 180 km | 6000 m | 420 kts | 900 s | `any` | 隔离传感器行为（all 速度 0–2000 kts / all 高度 0–100000 ft） |
| `case1a_ucav_bm_6000m` | 同上 | 6000 m | 420 kts | 900 s | `ucav` | 验证生产 UCAV BM 高度带 |
| `case1b_west_250km` | 正西（270°）/ 250 km | 12000 m | 460 kts | 1200 s | `any` | 非默认方位 + 高空 + 远距 |
| `case1b_ucav_bm_12000m` | 同上 | 12000 m | 460 kts | 1200 s | `ucav` | 12000 m 落在 UCAV BM high 带内的对照 |

#### 事件时间线（1a / 1b）

| 阶段 | `case1a_north_180km`（6000 m） | `case1b_west_250km`（12000 m） |
|---|---|---|
| EW 首次建迹 | **280.0 s**，Range 119305 m，Bearing 360°(0°)，Elev 2.34° | **400.0 s**，Range 156593 m，Bearing 270.0°，Elev 3.69° |
| TAR 首次建迹 | 668.0 s，Range 35808 m，Bearing 0°，Elev 9.48° | 917.0 s，Range 35880 m，Bearing 270°，Elev 19.38° |
| TTR 首次建迹 | 677.56 s，Range 33775 m，Elev 10.08° | 926.56 s，Range 33759 m，Elev 20.67° |
| 首次 `BM_ASSIGNMENT_CREATION` | 637.0 s：`red_iads_cmdr` → `red_iads_cmdr`（DELEGATE，EW）；638.0 s → `red_sam_battalion`（COMMANDED）；639.0 s → `red_sam_launcher`（COMMANDED） | 886.0 s：`red_iads_cmdr` → `red_iads_cmdr`（DELEGATE，EW）；887.0 s → `red_sam_battalion`（COMMANDED）；888.0 s → `red_sam_launcher`（COMMANDED） |
| 首次 `BM_SENSOR_CUE` | TAR 639.0 s；TTR 670.0 s（第二次 TTR 711.0 s） | TAR 888.0 s；TTR 919.0 s（后续 TTR 959/985 s、TAR 964 s） |
| `BM_ASSIGNMENT_STATUS` | Wilco 639.0 s → Firing 679.0 s → Havco Success 706.0 s；第二次 Wilco 711.0 s → Firing 717.0 s | Wilco 888.0 s → Firing 928.0 s → Havco Success 954.0 s；第二次 Wilco 959.0 s → Firing 992.0 s |
| `WEAPON_FIRE_REQUESTED` | 679.0 s（Qty 2）、679.5 s（Qty 1）；717.0 s（Qty 2）、717.5 s（Qty 1） | 928.0 s（Qty 2）、928.5 s（Qty 1）；992.0 s（Qty 2）、992.5 s（Qty 1） |
| `WEAPON_FIRED`（发射时刻斜距/地面距） | 679.5 s：33562 / 33037 m；684.5 s：32395 / 31849 m；717.5 s：25447 / 24741 m；722.5 s：24372 / 23633 m | 928.5 s：33538 / 31347 m；933.5 s：32327 / 30046 m；992.5 s：20003 / 16019 m；997.5 s：19070 / 14835 m |
| 终端 `WEAPON_HIT/MISSED` | 700.75 s MISSED；705.1 s MISSED；733.65 s MISSED；**738.0 s HIT KILLED** | 949.65 s MISSED；953.95 s MISSED；**1005.5 s HIT KILLED** |
| 事后清理 | 739.0 s `BM_ASSIGNMENT_CANCEL`（target unknown，`No Master Track`）；`BM_CANTCO_ASSIGNMENT`=0 | 1006.0 s CANCEL + 1007.0 s CANTCO（target unknown，`No Master Track`） |

#### 发现

1. **方位覆盖**：`EW_RADAR`（`scan_mode azimuth`，`azimuth_scan_limits -180..180`，360°）、`ACQ_RADAR`（方位 -180..180，俯仰 0..50°）、`TTR`（方位 slews -180..180，俯仰 0..80°）在正北、正西两个方向均无扇区盲区；1a/1b 均走通完整链并取得终端命中（1a 第 4 发命中，1b 第 3 发命中，属于概率杀伤，探针只要求观察到 `WEAPON_HIT` 或 `WEAPON_MISSED`）。
2. **距离/高度与 EW 首次建迹**：1 m² 目标的 EW 标称 `one_m2_detect_range 100 nm`（185.2 km），但实测首次建迹距离为 **119.3 km（6000 m，仰角 2.34°）** 与 **156.6 km（12000 m，仰角 3.69°）**。原因是 EW 天线 `beam_tilt 10°` + 俯仰波束宽 20° 的增益随仰角变化（低高度目标偏离波束中心），并非硬扇区限制；两条用例最终都进入 TAR/TTR 并被拦截。
3. **首次发射距离**：1a 首发斜距 33.56 km（地面距 33.04 km），1b 首发斜距 33.54 km（地面距 31.35 km），与 `SAM_LaunchComputer` 的 `maxTOF=27 s`（约 36.7 km）包线一致。
4. **生产 UCAV BM 高度带是硬门控（关键发现）**：`case1a_ucav_bm_6000m` 只有 EW 在 280.0 s 建迹，之后 **0 条 `BM_SENSOR_CUE`、0 条 `BM_ASSIGNMENT_CREATION`、0 次发射**（`mission.exe` 仍 ok、0 错误、0 链接告警，属于静默不分配）。原因是生产 `iads_battle_manager`（`target_kind="ucav"`）的 `weapon_table` 使用 `target_pref priority 1 "UCAV" "Any" med high 0.7 1 1 0`，其中高度属性只匹配 **high（30000–100000 ft，即 9144–30480 m）**；6000 m = 19685 ft 落在 `med` 高度带，不匹配任何 weapon row，因此 BM 不产生分配。
5. **对照验证**：`case1b_ucav_bm_12000m`（12000 m = 39370 ft，属 high 带）与 `case1b_west_250km`（`target_kind=any`）时间线完全一致（EW 400.0 s、分配 886 s、首发 928.5 s、命中 1005.5 s），证明失败原因是 BM 高度带而非传感器/航路本身；`target_kind="any"` 的 `all_alt 0–100000 ft` / `all 0–2000 kts` 宽带可覆盖 6000 m 目标。

### Case 2 · 单营多目标

#### 配置

- 单链六节点（`red_iads_cmdr` / `red_sam_battalion` / `red_ew_radar` / `red_acq_radar` / `red_ttr` / `red_sam_launcher`），`target_kind="any"`，阵地 34.0°N / 119.0°E。
- 2 架 `UCAV`：均从正东 150 km 飞来，高度 10668 m、速度 460 kts，纬度偏移 ±10 km（横向相隔约 20 km），仿真 900 s。
- 发射器 `weapon sam IADS_SAM_WEAPON quantity 8`，`IADS_SAM_WEAPON` 总弹量同步为 8。

#### 逐目标分配 / 发射 / 终端映射

| 目标 | EW 建迹 | 分配（assigning → assigned） | TAR cue / 建迹 | TTR cue / 建迹 | Wilco / Firing | 发射（时刻：斜距/地面距） | 终端 |
|---|---:|---|---|---|---|---|---|
| `blue_ucav_1` | 80.0 s（132327 m，85.66°） | 467.0 s `red_iads_cmdr`→`red_iads_cmdr`（DELEGATE，EW）；468.0 s →`red_sam_battalion`；469.0 s →`red_sam_launcher` | cue 469.0 s；建迹 498.0 s（35732 m） | cue 500.0 s；建迹 507.89 s（33611 m） | 469.0 s / 509.0 s | 509.5 s：33398 / 31675 m（Eng 1）；514.5 s：32294 / 30506 m（Eng 2） | **530.75 s WEAPON_HIT KILLED**（Eng 1） |
| `blue_ucav_2` | 50.0 s（139382 m，94.11°） | 535.0 s `red_iads_cmdr`→`red_iads_cmdr`（DELEGATE，EW）；536.0 s →`red_sam_battalion`；537.0 s →`red_sam_launcher` | cue 537.0 s；建迹 556.0 s（23871 m） | cue 558.0 s；建迹 563.55 s（22487 m） | 537.0 s / 565.0 s | 565.5 s：22308 / 19608 m（Eng 3）；570.5 s：21332 / 18488 m（Eng 4） | **580.0 s WEAPON_HIT KILLED**（Eng 3） |

- 事件计数：`BM_ASSIGNMENT_CREATION=8`、`BM_ASSIGNMENT_STATUS=5`、`BM_ASSIGNMENT_CANCEL=1`、`BM_CANTCO_ASSIGNMENT=2`、`BM_SENSOR_CUE=5`、`WEAPON_FIRE_REQUESTED=4`、`WEAPON_FIRED=4`、`WEAPON_HIT=2`、`WEAPON_MISSED=0`。
- 两架目标均被命中击毁；每架目标发射 2 枚（Shoot-2），但每架只有第 1 发产生终端事件（第 2 发在目标已被击毁后无终端事件），4 发中 2 发 `WEAPON_HIT`、0 发 `WEAPON_MISSED`。

#### 发现

1. **两目标均能分别创建分配、分别发射与终端结算**：目标 1（`Eng 1/2`）与目标 2（`Eng 3/4`）各有独立的三级分配记录与发射请求；单发射器 8 枚弹量足够。
2. **单营单发射器是串行接战，不是并行**：目标 2 的首次分配在 535.0 s，比目标 1 的首次分配（467.0 s）晚 **68 s**，且发生在目标 1 被击毁（530.75 s）后约 **4.25 s**。也就是说，单 TTR / 单发射器 / 单 BM 通道在目标 1 交战期间没有同时给目标 2 建分配；两目标在 900 s 内先后完成，但未观察到同时双目标并行接战。如生产需要并行接战，需增加 TTR/发射器通道（本轮未验证多通道）。
3. **无同目标重复分配**：每个目标只有 1 条 launcher 级分配（`assigned_platform=red_sam_launcher`，TrackId 分别为 `red_sam_launcher:1` / `red_sam_launcher:2`），没有重复分给同一发射器或重复分配同一目标；每个目标的三级创建（DELEGATE→cmdr、COMMANDED→battalion、COMMANDED→launcher）是正常层级传播。
4. **`BM_CANTCO_ASSIGNMENT` 均为击杀后清理**：2 条 CANTCO（581.0 s、585.0 s）与 1 条 CANCEL（696.0 s）的 target 均为 `unknown`、原因 `No Master Track`，发生在目标 2 被击毁（580.0 s）之后，**不是分配阶段阻塞**；击杀前 0 条 CANTCO。
5. **未观察到 TTR/发射器单通道预分配阻塞**：两目标都获得了 TAR/TTR cue 与建迹，目标 2 的 TAR/TTR 建迹在目标 1 击杀后才发生，说明阻塞发生在「BM 等待前一交战结束」的调度层，而不是传感器找不到目标。

### Case 3 · 双防空营协同

#### 配置

- 上级指挥所 `red_iads_cmdr` 与预警雷达 `red_ew_radar` 位于中心 34.0°N / 119.0°E。
- 北营 `red_sam_battalion_n`（34.4°N，中心以北约 44.5 km）：`red_acq_radar_n` / `red_ttr_n` / `red_sam_launcher_n` 同点部署；南营 `red_sam_battalion_s`（33.6°N，中心以南约 44.5 km）：`red_acq_radar_s` / `red_ttr_s` / `red_sam_launcher_s` 同点部署；两营相距约 **89 km**。
- 目标 `blue_ucav_n` 从北营正北 150 km 飞来（10668 m / 460 kts）；`blue_ucav_s` 从南营正南 150 km 飞来（10668 m / 460 kts）；仿真 900 s；两营发射器各 8 枚 SAM。
- `case3a_commander_bm`：仅上级指挥所带 `battle_manager`（`commit_authority true`、`shot_doctrine Shoot-2`、`target_kind="any"`）；营沿用生产 `RED_SAM_BATTALION`（无 BM）。
- `case3b_delegated_bm`：上级 BM `scoring_factors pk 0`；两营平台类型在 `RED_SAM_BATTALION` 基础上加入 `battle_manager`（`commit_authority false`、`shot_doctrine Shoot-1`、`target_kind="any"`），参考官方 `delegate_battle_manager.txt`。

#### 3a（仅上级指挥所 BM）：逐目标 / 逐营映射

| 目标 | 下发 `BM_ASSIGNMENT_CREATION` 的节点 | 分配（assigning → assigned） | 接战营 / 发射器 | TAR cue / 建迹 | TTR cue / 建迹 | Wilco / Firing | 发射（时刻：斜距/地面距） | 终端 |
|---|---|---|---|---|---|---|---|---|
| `blue_ucav_n` | `red_iads_cmdr` | 458.0 s →`red_iads_cmdr`（DELEGATE，EW）；459.0 s →`red_sam_battalion_n`；460.0 s →`red_sam_launcher_n`（COMMANDED） | 北营 / `red_sam_launcher_n` | cue 460.0 s；建迹 489.0 s（35713 m，Elev 17.22°） | cue 491.0 s；建迹 497.42 s（33818 m，Elev 18.24°） | 460.0 s / 499.0 s | 499.5 s：33369 / 31644 m（Eng 3）；504.5 s：32250 / 30460 m（Eng 4） | **520.6 s WEAPON_HIT KILLED**（Eng 3） |
| `blue_ucav_s` | `red_iads_cmdr` | 457.0 s →`red_iads_cmdr`（DELEGATE，EW）；458.0 s →`red_sam_battalion_s`；459.0 s →`red_sam_launcher_s`（COMMANDED） | 南营 / `red_sam_launcher_s` | cue 459.0 s；建迹 483.0 s（37005 m，Elev 16.59°） | cue 485.0 s；建迹 489.12 s（35622 m，Elev 17.27°） | 459.0 s / 491.0 s | 491.5 s：35171 / 33542 m（Eng 1）；496.5 s：34046 / 32358 m（Eng 2） | **513.7 s WEAPON_HIT KILLED**（Eng 1） |

- 两营活动：北营 `cue_count=2`（TAR+TTR）、`status_count=2`（Wilco/Firing）、`fire_request_count=2`、`fired_count=2`、`terminal_count=1`、`targets_fired_at=[blue_ucav_n]`、`targets_terminal=[blue_ucav_n]`、`has_full_chain=true`；南营同构（`cue_count=3`，TAR+TTR；`targets_fired_at=[blue_ucav_s]`）。
- 事件计数：`BM_ASSIGNMENT_CREATION=8`（6 条目标分配 + 2 条击杀后 unknown）、`BM_ASSIGNMENT_STATUS=4`、`BM_ASSIGNMENT_CANCEL=2`、`BM_CANTCO_ASSIGNMENT=3`、`BM_SENSOR_CUE=5`、`WEAPON_FIRE_REQUESTED=4`、`WEAPON_FIRED=4`、`WEAPON_HIT=2`、`WEAPON_MISSED=0`；`mission ok`、错误 0、构件链接告警 0。
- 3 条 CANTCO（515/519 s 南营、522 s 北营）与 2 条 CANCEL（521 s 北营、576 s 南营）均为击杀后 `target=unknown`、`No Master Track` 清理；击杀前 0 条。
- **结论（3a）**：只有 `red_iads_cmdr` 这一层下发 `BM_ASSIGNMENT_CREATION`（营没有 BM）；两架目标分别由**两个不同营的发射器**接战（`blue_ucav_n`→北营 `red_sam_launcher_n`，`blue_ucav_s`→南营 `red_sam_launcher_s`），两营各自的 `BM_SENSOR_CUE`、Wilco/Firing、`WEAPON_FIRED`、`WEAPON_HIT` 全部完整。没有出现「全部压到同一个营」。分配自然落到地理上唯一能进入 SAM 包线的发射器（`SAM_LaunchComputer` 射程门限）。

#### 3b（营级 BM 委派）：逐目标 / 逐营映射

| 目标 | 下发 `BM_ASSIGNMENT_CREATION` 的节点 | 分配（assigning → assigned） | 接战营 / 发射器 | TAR/TTR cue / 建迹 | Wilco / Firing | 发射（时刻：斜距/地面距） | 终端 |
|---|---|---|---|---|---|---|---|
| `blue_ucav_n` | `red_iads_cmdr`（DELEGATE）+ `red_sam_battalion_n`（COMMANDED） | 458.0 s `red_iads_cmdr`→`red_iads_cmdr`（DELEGATE）；459.0 s `red_sam_battalion_n`→`red_sam_battalion_n`；460.0 s `red_sam_battalion_n`→`red_sam_launcher_n`（COMMANDED） | 北营 / `red_sam_launcher_n` | cue 460.0/491.0 s；建迹 489.0/497.42 s | 460.0 s / 499.0 s | 499.5 s：33369 / 31644 m（Eng 2，Qty 1） | **520.6 s WEAPON_HIT KILLED** |
| `blue_ucav_s` | `red_iads_cmdr`（DELEGATE）+ `red_sam_battalion_s`（COMMANDED） | 457.0 s `red_iads_cmdr`→`red_iads_cmdr`（DELEGATE）；458.0 s `red_sam_battalion_s`→`red_sam_battalion_s`；459.0 s `red_sam_battalion_s`→`red_sam_launcher_s`（COMMANDED） | 南营 / `red_sam_launcher_s` | cue 459.0/485.0 s；建迹 483.0/489.12 s | 459.0 s / 491.0 s | 491.5 s：35171 / 33542 m（Eng 1，Qty 1） | **513.7 s WEAPON_HIT KILLED** |

- 事件计数：`BM_ASSIGNMENT_CREATION=6`、`BM_ASSIGNMENT_STATUS=6`、`BM_ASSIGNMENT_CANCEL=1`（521.0 s 北营，`No Master Track`）、`BM_CANTCO_ASSIGNMENT=0`、`BM_SENSOR_CUE=4`、`WEAPON_FIRE_REQUESTED=2`、`WEAPON_FIRED=2`、`WEAPON_HIT=2`、`WEAPON_MISSED=0`；`mission ok`、错误 0、构件链接告警 0。
- 两营活动均为 `cue_count=2`（TAR+TTR）、`status_count=3`（Wilco/Firing/Havco Success）、`fire_request_count=1`、`fired_count=1`、`terminal_count=1`、`has_full_chain=true`，各自接战本防区目标。
- **结论（3b）**：`BM_ASSIGNMENT_CREATION` 来自两层——上级 `red_iads_cmdr` 下发 `DELEGATE`，营级 BM `red_sam_battalion_n/s` 下发 `COMMANDED` 到本营与发射器；`Shoot-1` 下单发命中。两营各自接战、链路完整，且击杀后 0 条 CANTCO。

#### 双营所需的最小通信网 / 指挥链配置要点

1. **`command_chain ARMY` 与 `commander`**：
   - `red_iads_cmdr`：`commander SELF` + `command_chain ARMY SELF`；
   - `red_ew_radar`：`commander red_iads_cmdr` + `command_chain ARMY red_iads_cmdr`；
   - 每个 `red_sam_battalion_n/s`：`commander red_iads_cmdr` + `command_chain ARMY red_iads_cmdr`；
   - 每营的 TAR / TTR / 发射器：`commander` 与 `command_chain` 都指向**本营**（`red_sam_battalion_n/s`）。
2. **通信网（无需显式 network_name）**：沿用生产类型块的 `<local:master>` / `<local:slave>`：
   - 上级 `comm sub_net` `<local:master>`（`internal_link track_manager, dissemination`）；
   - 营 `comm cmdr_net` `<local:slave>`（`data_mgr, dissemination`）+ `comm sub_net` `<local:master>`（`data_mgr, dissemination`）；`data_mgr report_to commander via cmdr_net to sub_net`；
   - 预警雷达 `comm sub_net` `<local:slave>`（`internal_link dissemination`），`data_mgr report_to commander via sub_net`；
   - TAR `comm sub_net` `<local:slave>`；TTR `comm datalink` `<local:slave>`（`data_mgr report_to commander via datalink to sub_net`）；发射器 `comm cmdr_net` `<local:slave>`（`data_mgr, dissemination`）。
   - AFSIM 按 `commander` 关系自动生成 `master:<commander平台名>` 网络：两营各自拥有 `master:red_sam_battalion_n` / `master:red_sam_battalion_s` 独立营内子网，同时经 `cmdr_net` 加入 `master:red_iads_cmdr` 上级指挥网。**踩坑点**：若两营 `sub_net` 使用同一个显式 `network_name` 字符串，会合并成一个跨营 mesh 网，破坏「独立营内子网」语义；使用 `<local:master>/<local:slave>` 即可自动按营隔离。
3. **`disseminate_c2` 路由表**：沿用生产配置（`track_updates none`；`assign_track_updates / assignments / assignment_status / assignment_cancel dynamic`；`status commander`），上级、营、TAR/TTR、发射器都保留该处理器；`asset_manager`（`max_assignments 10`、`subord_yellow/red_timeout`）与 `sensors_manager`（`max_tar/ttr_acquisition_time 60 s`、`turn_off_tar/ttr_if_no_tracks true`）沿用生产块。
4. **`battle_manager`**：
   - 3a 仅上级 BM：`commit_authority true`、`shot_doctrine Shoot-2`、`max_firing_time 360 s`、`target_kind any`（`all 0–2000 kts` / `all_alt 0–100000 ft` / `target_pref "Any" "Any"`）；
   - 3b 委派：上级 BM `scoring_factors pk 0`；营 BM 在营类型块中增加 `battle_manager`，`commit_authority false`、`shot_doctrine Shoot-1`（对应官方 `delegate_battle_manager.txt` 的 `add processor battle_manager BM` + `pk 0` 写法）。
5. **实测踩坑点**：
   - `BM_ASSIGNMENT_CREATION` 的第 1/4 token 都是 assigning platform（C++ 实现打印两次），被分配平台要从 `TrackId` 前缀解析；否则会把「上级 DELEGATE 给自己」误读成「只给上级分配」。
   - 生产 UCAV BM（`target_kind="ucav"`）的高度带是硬门控（仅 `high` ≥30000 ft），6000 m 目标静默无分配；需要参数化高度时应改用 `target_kind="any"` 或放宽 weapon_table 高度带。
   - 击杀后 `BM_CANTCO_ASSIGNMENT` / `BM_ASSIGNMENT_CANCEL` 会出现 `target=unknown`、`No Master Track` 的清理事件；验收不能把它们当作击杀前分配失败，应只统计击杀前/具名目标的 CANTCO。
   - `WEAPON_FIRED` / `WEAPON_HIT` 的 `Engagement` 编号看起来是跨同型发射器实例的全局序号（3a 中南营 Eng 1/2、北营 Eng 3/4；3b 南营 Eng 1、北营 Eng 2），不能当单发射器的发射计数。
   - EW 雷达首次建迹距离受仰角增益影响（6000 m 119 km / 12000 m 157 km，1 m² 目标），不要把标称 100 nm 写成硬性首建迹距离。

## 已证实 vs 未证实 / 踩坑边界

### 已证实

1. 生产六节点单链（`target_kind="any"`）在**正北 180 km / 6000 m / 420 kts** 与 **正西 250 km / 12000 m / 460 kts** 两种非默认航路下均走通完整链：EW 建迹 → 上级 BM 分配（DELEGATE→COMMANDED 至营/发射器）→ TAR/TTR cue 与建迹 → Wilco/Firing → `WEAPON_FIRE_REQUESTED` → `WEAPON_FIRED` → `WEAPON_HIT|WEAPON_MISSED`；首发斜距约 33.5 km；错误 0、链接告警 0。
2. EW/TAR/TTR 在正北/正西方向无方位盲区（EW/TAR 360° 方位扫描，TTR 方位 slew ±180°；TAR 俯仰 0–50°、TTR 0–80° 覆盖 6000/12000 m）；EW 首建迹距离受俯仰增益影响。
3. 生产 UCAV BM 高度带门控：`target_kind="ucav"` 下 6000 m（19685 ft）无任何分配/发射，12000 m（39370 ft）完整链通过；`target_kind="any"` 的 all-alt 宽带可覆盖 6000 m。
4. 单营单链 + 单发射器（8 枚 SAM）可对 2 架目标**分别创建分配、分别发射并分别命中**（两目标均 KILLED）；无同目标重复分配、无击杀前 CANTCO。但为**串行**接战：第二架在第一次击杀后才建分配。
5. 双防空营（南北相距 89 km）在 1 个上级指挥所 + 1 部预警雷达 + 每营独立 TAR/TTR/发射器与独立子网下可 0 错误/0 链接告警运行；两目标分别由两个营的发射器接战，两营各自的 cue/Wilco/Firing/fired/hit 完整。
6. 双营下「仅上级 BM」（3a）与「上级 DELEGATE + 营级 BM COMMANDED」（3b）两种 BM 拓扑均可行；3b 用 `pk 0` + 营 BM `commit_authority false`/`Shoot-1` 可将 COMMANDED 分配下沉到营层，两营各以单发命中。
7. `<local:master>/<local:slave>` + `commander` 关系可自动为每个营生成独立子网并共连上级指挥网，无需显式网络名。

### 未证实 / 仍需后续探针或生产切片验证

- **同时双目标并行接战**：单营单 TTR/单发射器未观察到并行；需要多 TTR/发射器通道才能并行接战（本轮未验证多通道拓扑与容量）。
- **更多营/更多目标**：≥3 个营、≥3 架目标、跨营交叉目标（目标进入两营共同射程）、目标机动/多方向同时到达未测。
- **更低高度/更小 RCS/更远距离**：只测了 1 m²、6000/12000 m、180/250 km 起点；<6000 m、<1 m²、>250 km 的 EW/TAR/TTR 包线未系统扫描。
- **通信中断/延迟/丢包、asset 超时（yellow/red timeout）** 对双营分配与状态传播的影响未测。
- **`BM_ASSIGNMENT_CANCEL` / `BM_CANTCO_ASSIGNMENT` 完整语义**：只观察到击杀后 `No Master Track`（target unknown）清理，未构造分配阶段 cantco。
- **`assignment_priority.txt` 的 MEZ/DA zone 附件与分配优先级** 未纳入本探针；`target_kind="any"` 之外的 BM 武器行/优先级组合未测。

## 进入 P3 生产接入的最小切片建议（交用户确认后再开工）

建议**拆成 P3-1 与 P3-2 两个切片**（P3-1 风险更低、可独立验收；P3-2 复用 P3-1 的多实例命名与验收骨架）：

### P3-1：目标航路参数化 + 单营多目标

- **Spec / 抽取**：`IadsFact` 增加目标级参数（方位/距离/高度/速度，支持 2 架独立目标）；`extract_units` 多目标计数已有，需补目标航路参数与高度事实（避免写死 `_TARGET_ALT_M=10668` 与单一 `start_bearing/distance`）。
- **Laydown schema**：`IadsChainSpec` 增加多目标列表（或 `target_specs: list[IadsTargetSpec]`）与目标高度/速度字段；`target_count` 与逐目标路由解耦；保持 `single/blueprint` 渲染兼容。
- **IR / 渲染**：`build_ir/iads.py` 按多目标生成多个 UCAV 实例（独立 route/alt/speed），发射器弹量按目标数 `max(4, total_targets*2)` 保持；BM `target_kind` 由目标高度/类型决定——**6000 m 等低高度目标必须用 `target_kind="any"` 或放宽 `weapon_table` 高度带**（建议参数化 `altitude_attributes` 或直接 any 宽带）。
- **验收**：逐目标时间线检查（EW 建迹→BM 分配→TAR/TTR cue→建迹→Wilco/Firing→fire→terminal）、首发距离检查、击杀前 CANTCO=0、同目标无重复 launcher 分配；多目标按目标名/TrackId 前缀映射；接受串行完成（或若要求并行，另立多通道切片）。
- **gold / 回归**：新增 IADS 多目标 + 6000 m 目标用例；现有 g136–g148 不回归。

### P3-2：双防空营

- **Spec**：`IadsFact` 从「单链五节点」扩展为「多营」（`battalions ≥ 2`，每营 TAR/TTR/发射器计数与位置；上级指挥所 1 + 预警雷达 1）；能力边界仍保持 IADS 现状 `support_level` 不变，仅新增多营族。
- **Laydown schema**：`IadsChainSpec` 扩展为多营列表（或 `chains: list[IadsChainSpec]`），每个营独立 `command_chain ARMY` 指向上级指挥所；`groups/networks/missions` 按营生成独立子网与任务；保留单营字段兼容或迁移。
- **IR / 渲染**：每营实例唯一命名（`*_n`/`*_s` 或序号）；复用同一套 `RED_IADS_CMDR`/`RED_SAM_BATTALION`/`RED_ACQ_RADAR`/`RED_TTR`/`RED_SAM_LAUNCHER` 类型；`<local:master>/<local:slave>` 自动生成独立营子网；默认单上级 BM（3a 已验证足够），如需营级自主可再提供委派模式（3b 的 `pk 0` + 营 BM 类型）。
- **验收**：构件链接告警 0、错误 0；逐目标分配拓扑断言（assigning 节点层、assigned 平台→营映射）、每营 cue/status/fired/terminal 完整性、击杀前 CANTCO=0；后击杀 `No Master Track` 清理不计失败。
- **gold / 回归**：新增双营 2 目标 supported 用例（及必要软拦/近似边界用例）；现有单营 g136–g148 保持不回归。

## 边界

- 本切片为纯 P0 证据探针：**未修改** `afsim_lg/` 生产代码、schema、capability、gold、归一化、IR 渲染或验收逻辑；**未修改** `afsim2.9en/` 官方 demo；**未修改** `架构.md` 与 `基础需求.md`；**未提升**任何能力 `support_level`。
- 探针只证明上述配置下真实 `mission.exe` 的事件可观察与可审计，不等同生产接入或验收口径。
- `workspace/experiments/r9_iads_multi_probe/` 产物已被 `.gitignore` 忽略，不进入提交。

## 回滚

- 回滚点：`8dca9611`。
- 实现提交：`docs(阶段47-R9): IADS 目标航路参数化与多目标/双营 P0 探针证据`（提交号回填：`d61d242f`）。
- 回滚实现提交即可移除探针脚本与文档；实验目录可保留作证据，也可手动删除。
