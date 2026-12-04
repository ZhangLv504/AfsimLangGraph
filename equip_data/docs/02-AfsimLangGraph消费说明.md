# 02 AfsimLangGraph 消费说明

本文说明消费端（AfasimLangGraph 或其替代实现）如何把本包数据变成 AFSIM 场景。
核心接口只有两个：`ComponentRef` 和 `Laydown`。

## 1. 消费链路

```text
equipment_specs.jsonl
    └─> 选择一个装备
            └─> 逐槽位构造 ComponentRef(family, params, slot)
                    └─> PlatformSpec(equipment=[...])
                            └─> Laydown(platforms=[...])
                                    └─> render() → main.txt
                                            └─> mission.exe 加载验证
```

`main.txt` 里的平台模板（mover、track_proc、comm、导弹）由消费端提供，本包只提供装备组合与参数。

## 2. ComponentRef 结构

```python
ComponentRef(
    family = "radar",              # 装备族：radar / esm / eoir / jammer / comm / aam / ...
    variant = None,                # 可选：注册表变体名
    params = {                     # 参数，见第 3 节映射
        "range_km": 370.4,
        "frequency_mhz": 9000.0,
        "power_w": 160.0,
        "azimuth_beamwidth_deg": 2.5,
        "elevation_beamwidth_deg": 2.5,
    },
    slot = "radar",                # 槽位名；同类多槽位必填
)
```

`slot` 是“同类多传感器”的关键：没有它，`radar`、`radar_2` 会因为都是字符串 `"radar"` 被去重成一个。
补丁版渲染器支持 `slot`；基础版不支持（见第 5 节能力矩阵）。

注意：`role.equipment` 不会在渲染时自动补齐，`comm` 与武器都必须显式加入
`PlatformSpec.equipment`；合并顺序与 unmapped 兜底见 `04-消费端适配层契约.md` §2.6。

## 3. 从 spec 到 ComponentRef 的映射

| spec 字段 | 目标 | 说明 |
|---|---|---|
| `role_key` | `PlatformSpec.role` | 渲染器短键；`approximate/unmapped` 见 `04-消费端适配层契约.md` |
| `render_family` | `ComponentRef.family` | 为 `null` 时该组件不由传感器参数路径消费 |
| `slot_id` | `slot` | 唯一实例名，如 `eoir_2` |
| `parameters_normalized.range_km` | `params.range_km` | 雷达探测距离 |
| `parameters_normalized.frequency_mhz` | `params.frequency_mhz` | 雷达/ESM/干扰机频率 |
| `parameters_normalized.power_w` | `params.power_w` | 雷达发射功率（瓦特） |
| `parameters_normalized.azimuth_beamwidth_deg` | `params.azimuth_beamwidth_deg` | 方位波束 |
| `parameters_normalized.elevation_beamwidth_deg` | `params.elevation_beamwidth_deg` | 俯仰波束 |
| `parameters_normalized.prf_hz` | `params.prf_hz` | 暂不建议启用，单位待核验 |
| `parameters_normalized.pulse_width_raw` | `params.pulse_width_us` | 暂不建议启用，单位待核验 |
| `parameters_normalized.scan_interval_sec` | `params.scan_interval_sec` | 导引头/传感器扫描周期 |
| `parameters_normalized.resolution_angle_deg` | `params.resolution_angle_deg` | 角度分辨率 |
| `parameters_normalized.system_noise_db` | `params.noise_db` | 雷达系统噪声系数 |
| `parameters_normalized.resolution_range_raw` | `params.resolution_range_raw` | 暂不建议启用，单位待核验 |

武器 spec 的 `seeker_*` 槽位已带上述参数（雷达型有 `frequency_band_mhz`，红外/激光型没有）。
当前渲染器的导弹模板尚未消费它们，仍用 `WSF_PERFECT_TRACKER`；渲染器支持弹载
`WSF_RADAR_SENSOR`/`WSF_EOIR_SENSOR` 后可直接按槽位构造 `ComponentRef`。

示例代码（伪代码，`render` 与模板由消费端提供）：

```python
import json
from afsim_lg.laydown.schema import ComponentRef, Laydown, PlatformSpec, Waypoint

spec = json.loads(next(open("output/equipment_specs.jsonl", encoding="utf-8")))
equipment = []
for component in spec["components"]:
    family = component["render_family"]
    if not family:
        continue
    normalized = component["parameters_normalized"]
    params = {}
    for key in (
        "range_km", "frequency_mhz", "power_w",
        "azimuth_beamwidth_deg", "elevation_beamwidth_deg",
    ):
        if key in normalized:
            params[key] = normalized[key]
    equipment.append(
        ComponentRef(family, params=params, slot=component["slot_id"])
    )

platform = PlatformSpec(
    name=spec["equipment_id"],
    side="blue",
    domain=spec["domain"],
    equipment=equipment,
    route=[Waypoint(lat=30.0, lon=120.0, alt_m=1000, speed_kts=300)],
)
text = render(Laydown(scenario=spec["name_en"], duration_sec=5, platforms=[platform]))["main.txt"]
```

## 4. 参数到 AFSIM 行的映射

| 参数 | 渲染结果（雷达） |
|---|---|
| `range_km` | `one_m2_detect_range {range_km/1.852} nm`；`maximum_range {range_km*1.3/1.852} nm` |
| `frequency_mhz` | `transmitter / frequency {x} mhz` |
| `power_w` | `transmitter / power {x} w`；缺省保留模板 `200 kw` |
| 方位/俯仰波束 | 生成 `antenna_pattern SEARCH_ANTENNA_B{az}X{el}`（`rectangular_pattern`，峰值 0 dB） |
| `prf_hz` | `pulse_repetition_interval {1e6/prf_hz} usec`；缺省 `350 usec` |
| `pulse_width_us` | `pulse_width {x} usec`；缺省 `1.0 usec` |

其他族（基础版已有能力）：

| 族 | 参数 | 渲染结果 |
|---|---|---|
| `esm` | `frequency_mhz` | `frequency_band (f-1000) (f+1000) mhz`；`maximum_range 200 nm` 固定 |
| `jammer` | `frequency_mhz` | `frequency_band (f-500) (f+500) mhz`；功率固定 `2000 w` |
| `eoir` | 无 | `maximum_range 40 nm`、`angular_resolution 0.1 degrees` 固定 |
| `comm` / `mover` / `processor` | 无 | 由平台模板提供 |

## 5. 能力矩阵（基础版 vs 补丁版）

基础版指 AfsimLangGraph 提交 `e1792b9e`；补丁见 `docs/reference/`。

| 能力 | 基础版 | 补丁版 |
|---|---|---|
| 雷达距离 / 频率 | 支持 | 支持 |
| ESM / 干扰机频率 | 支持 | 支持 |
| 雷达功率 | 不支持（模板 200 kw） | 支持 |
| 雷达波束宽度 | 不支持（全向） | 支持（方向图） |
| 雷达脉宽 / PRF | 不支持 | 支持（数据单位待核验） |
| 同类多槽位（radar_2、eoir_2…） | 不支持（同族去重） | 支持（实例名 = slot） |
| eoir 参数 | 不支持 | 不支持（本轮未做） |
| space 传感器参数 | 不支持（固定几何传感器） | 不支持（同左，equipment 被忽略） |
| 多干扰机 | 不支持 | 不支持（取首个并记录） |
| 声呐装备族 | 不支持 | 不支持 |

**不支持的项不会丢数据**：生成器把未写入场景的参数记录在 manifest 的
`unsupported_params` / `slots_skipped`；本包 `equipment_specs.jsonl` 始终是完整数据。

## 6. 用 cmo-db-inspector 生成场景

```bash
# F-35A 单点
python scripts/generate_afsim_aircraft_files.py \
  --keys f_35a_lightning_ii --out catalog/afsim/_pilot_compose/aircraft

# 舰艇前 10 条
python scripts/generate_afsim_ship_files.py --limit 10 --out catalog/afsim/_pilot_compose/ships
```

生成器会先探测当前渲染器能力：
- 基础版：写入距离/频率，跳过功率/波束/多槽位，并记录；
- 补丁版：功率/波束/多槽位自动生效，无需改生成器。

## 7. F-35A 期望结果

| 项目 | 基础版（C） | 补丁版（B） |
|---|---|---|
| 探测距离 | `200.0 nm` | `200.0 nm` |
| 功率 | `200 kw`（模板） | `160 w` |
| 方向图 | `SEARCH_ANTENNA` | `SEARCH_ANTENNA_B2P5X2P5` |
| 光电实例 | `eoir` ×1 | `eoir / eoir_2 / eoir_3 / eoir_4` |
| ESM 频段 | 19.125–21.125 GHz | 19.125–21.125 GHz |

对照文件：`examples/f_35a_lightning_ii_B_main.txt`、`examples/f_35a_lightning_ii_C_main.txt`。

## 8. 验证

1. 静态检查：平台类型、组件类型、实例内组件、未挂接处理器。
2. `mission.exe` 加载运行：无 `FATAL`、无 `link` 警告。
3. 语义抽查：雷达 `one_m2_detect_range`、`power`、`antenna_pattern`、传感器实例名。

## 9. 已知边界

- CMO 频段为 0/0 时频率回退 9000 MHz（如 AN/APG-81）。
- CMO 距离超过 1000 km 时按 AFSIM 上限截断，真实值保留在 spec。
- PRF、脉宽单位未核验，生成器当前不透传。
- 332 个装备使用无参数通用 `sensor_radar`，只能走模板。
- space 平台走固定几何传感器分支，equipment 被整体忽略；轨道取 `spec.orbit`，
  其中 `perigee_alt_km` 对应 `orbit_alt_km`；`source=boundary_default` 走 fallback，
  有远地点时用 `ecc_derived`；星下点需由需求提供。
- 所有 Profile 仍为 `needs_review`，未人工审校。
