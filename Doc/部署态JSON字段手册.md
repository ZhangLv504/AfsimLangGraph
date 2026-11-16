# 部署态 JSON 字段手册

本文档汇总"部署态"链路（`afsim_lg/laydown/`）当前**全部结构化输出**：模型产出的部署结构、由它确定性推导的验收契约、渲染出的 AFSIM 构件、落盘的运行报告，以及 CLI 摘要。

对应代码位置：

| 层 | 代码 |
| --- | --- |
| 部署结构定义 | `afsim_lg/laydown/schema.py` |
| 解析与流程编排 | `afsim_lg/laydown/build.py`（`parse_laydown` / `_contract_of` / `deploy` / `_function_checks`） |
| 模板渲染 | `afsim_lg/laydown/render.py`（`render` / `type_name` / `to_dms`） |
| 契约定义 | `afsim_lg/contract.py`（`ScenarioContract` / `PlatformSpec` / `Expectation`） |
| 检查与证据 | `afsim_lg/graph/checks.py`（`evaluate`） |
| 命令行 | `afsim_lg/cli.py`（`laydown` 子命令） |

---

## 0. 数据流总览

```
自然语言需求
   │  LAYDOWN_SYSTEM + json_mode，失败重试一次
   ▼
① laydown.json      —— Laydown 结构（本文第 1 节）
   │  _contract_of() 确定性推导，不调用模型
   ▼
② contract          —— ScenarioContract（第 2 节）
   │  render() 确定性拼装，同一份 Laydown 永远同一份文本
   ▼
③ main.txt          —— AFSIM 工程（第 3 节的字段→构件映射）
   │  mission.exe → output/events.evt → parse_evt()
   ▼
④ checks / evidence —— 检查项与证据（第 4.3、4.4 节）
   ▼
⑤ manifest.json     —— 完整运行报告（第 4 节）；CLI 另打印摘要（第 5 节）
```

与 `graph` 链路的区别：`graph` 让模型直接写 AFSIM 代码（适合交战小场景）；`laydown` 让模型只填槽位，代码由模板拼出来（适合多平台多装备的初始态势），出错面更小。

---

## 1. 第一层：部署态结构 `Laydown`（落盘为 `laydown.json`）

### 1.1 顶层字段

| 字段 | 类型 | 约束 | 默认值 | 含义与去向 |
| --- | --- | --- | --- | --- |
| `scenario` | `str` | 无校验 | `""` | 一句话概括。写进 `main.txt` 文件头注释、契约 `summary`、报告 |
| `duration_sec` | `float` | `> 0` | `300.0` | 仿真时长（秒）。渲染成 `end_time <值> sec`，同时作为契约时长检查项 |
| `radar_frequency_mhz` | `float` | `> 0` | `9000.0` | 全场景雷达工作频率。雷达 transmitter 用它，ESM 收 `f±1000 MHz`，干扰机发 `f±500 MHz` 且 `StartJamming` 对准 `f`，保证干扰真能落在雷达带宽内 |
| `platforms` | `list[PlatformSpec]` | 无条数限制 | `[]` | 平台声明列表（见 1.2） |

### 1.2 `PlatformSpec`（`platforms[]` 元素）

| 字段 | 类型 | 约束 | 默认值 | 含义与去向 |
| --- | --- | --- | --- | --- |
| `name` | `str` | 必填，无格式校验（prompt 要求英文小写+下划线、同方不重名） | — | 平台名。`count == 1` 时直接作实例名，否则生成 `name_1 … name_N` |
| `side` | 枚举 | `red` / `blue` / `green` / `white` | 必填 | 阵营。渲染成 `side <值>`，并决定通信组名 `<SIDE>_NET` 与类型名前缀 |
| `domain` | 枚举 | `air` / `ground` / `surface` / `subsurface` | `air` | 空间域。决定 mover 类型；`air` 额外写 `spatial_domain air` |
| `count` | `int` | `1 ≤ count ≤ 24` | `1` | 同型平台数量，只影响实例个数，不复制类型定义 |
| `route` | `list[Waypoint]` | 可为空 | `[]` | 航路点序列（见 1.3）。长度 ≥2 走 `route` 块，长度 1 走单点 `position` |
| `equipment` | `list[枚举]` | 自动去重、保持声明顺序 | `[]` | 装备清单（见 1.4）。决定挂哪些组件块 |
| `commander` | `bool` | — | `false` | 是否作指挥节点。为真时**等价于带 `comm`**：加数据链、加入本方网络、航迹对外上报 |

### 1.3 `Waypoint`（`route[]` 元素）

| 字段 | 类型 | 约束 | 默认值 | 含义 |
| --- | --- | --- | --- | --- |
| `lat` | `float` | `-90 ≤ lat ≤ 90` | 必填 | 十进制度，南纬为负。渲染时转 DMS（`30:00:00.00n`） |
| `lon` | `float` | `-180 ≤ lon ≤ 180` | 必填 | 十进制度，西经为负。渲染时转 DMS（`120:00:00.00e`） |
| `alt_m` | `float` | `-100 ≤ alt_m ≤ 40000` | `0.0` | 高度（米），渲染成 `altitude <值> m msl` |
| `speed_kts` | `float \| None` | `0 < speed_kts ≤ 3000` | `None` | 速度（节）。`None` 表示沿用上一段，渲染时整段省略 |

> 关于首点速度：schema **不做**必填校验，只在 `LAYDOWN_SYSTEM` prompt 里要求"首点必须带 `speed_kts`"。缺了会渲染出无速度的航路点，飞机从静止起步——属于模型侧约定，不是结构约束。

### 1.4 枚举取值（当前全部可选项）

| 枚举 | 取值 | 渲染成什么 |
| --- | --- | --- |
| `side` | `red` `blue` `green` `white` | `side <值>`；中文名见 `SIDE_LABEL`（红/蓝/绿/白方），当前仅用于展示语境 |
| `domain` | `air` `ground` `surface` `subsurface` | `WSF_AIR_MOVER` / `WSF_GROUND_MOVER` / `WSF_SURFACE_MOVER` / `WSF_SUBSURFACE_MOVER` |
| `equipment` | `radar`（搜索雷达） `eoir`（光电红外） `esm`（电子侦察） `jammer`（噪声干扰） `comm`（数据链） | 见第 3 节 |

火力武器（导弹、火炮等）**尚未纳入**本层枚举，留到交战阶段。

### 1.5 校验与归一化规则

- `equipment` 有 `field_validator`：`list(dict.fromkeys(...))` 去重并保持声明顺序，避免重复组件。
- 数值越界（`lat`/`lon`/`alt_m`/`speed_kts`/`count`/`duration_sec`/`radar_frequency_mhz`）由 pydantic 拒绝，`ValidationError` 属于 `ValueError`。
- 解析失败重试一次，第二次把上一次的错误文本回传给模型（`laydown.build.parse_laydown`）。
- 两次都失败：降级为 `Laydown(scenario=需求前 100 字)`，此时 `platforms` 为空；错误写入 `laydown_error.txt`，并进报告的 `parse_error`。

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

### 1.7 不落 JSON 的派生属性

`Laydown` 上还有三个只读属性，供内部使用，不会出现在 `laydown.json`：

| 属性 | 返回 | 用途 |
| --- | --- | --- |
| `sides` | `list[str]` | 出现过的阵营，按首次声明顺序去重（决定建几个通信组） |
| `of_side(side)` | `list[PlatformSpec]` | 取某一方全部平台 |
| `has_equipment(side, item)` | `bool` | 某方是否装备某类装备（决定要不要加对应功能检查） |

---

## 2. 第二层：验收契约 `ScenarioContract`（报告里的 `contract`）

由 `_contract_of(laydown)` **确定性推导**，不再调用模型——部署声明即验收标准。推导规则：

| 契约字段 | 来源 | 说明 |
| --- | --- | --- |
| `summary` | `laydown.scenario` | 原样透传 |
| `duration_sec` | `laydown.duration_sec` | 用于"仿真时长"检查项 |
| `platforms[]` | 每个 `PlatformSpec` 一项 | 见下表 |
| `expectations` | **恒为空数组** | 部署态不对交战结果提要求，理由见下 |
| `notes` | `""` | 部署态不走模型契约，无降级信息 |

`platforms[]` 每项字段：

| 字段 | 来源 | 示例 |
| --- | --- | --- |
| `side` | `PlatformSpec.side` | `"red"` |
| `domain` | `PlatformSpec.domain` | `"air"` |
| `count` | `PlatformSpec.count` | `3` |
| `main_entity` | `PlatformSpec.name` | `"red_fighter_1"` |
| `sensors` | `radar`→`雷达`、`eoir`→`光电`、`esm`→`电子侦察` | `["雷达"]` |
| `weapons` | 有 `jammer` → `["干扰机"]` | `["干扰机"]` |

**为什么 `expectations` 恒为空**：部署态里"蓝方雷达被红方干扰压制"是合理结果，按方断言 `jam` 会把自己的成功判成失败。因此功能是否工作改由第 4.3 节的整体检查（只看有没有事件、不分阵营）负责。

契约派生属性（同样不落 JSON）：`expected_sides`（阵营集合）、`expected_platform_count`（`count` 之和，即"至少多少个 platform 实例"）、`needs_event_evidence`（是否有事件要求，部署态恒 `false`）。

---

## 3. 第三层：结构 → AFSIM 构件的映射（`render` 产物）

`render(laydown)` 返回 `{"main.txt": 文本}`，当前只产出一个文件。映射关系如下。

### 3.1 类型名与实例名

| 规则 | 结果 |
| --- | --- |
| `platform_type` 名 | `<SIDE大写>_<DOMAIN大写>_<装备码>` |
| 装备码 | `radar`→`R`，`eoir`→`O`，`esm`→`E`，`jammer`→`J`，按字母排序后拼接 |
| 通信标记 | 有 `comm` 或 `commander` 时末尾加 `C` |
| 无任何装备 | 后缀为 `B`（base） |
| 实例名 | `count == 1` → `name`；否则 `name_1 … name_N` |
| 复用 | 同 `side + domain + 装备组合` 共用一个 `platform_type`，只定义一次 |

例：红方空中带雷达+通信 → `RED_AIR_RC`；红方空中只带干扰+通信 → `RED_AIR_JC`。

### 3.2 装备 → 组件块

| `equipment` | 生成的 AFSIM 构件 | 关键参数 |
| --- | --- | --- |
| `radar` | `sensor radar WSF_RADAR_SENSOR` | `frame_time 4 sec`、`one_m2_detect_range 80 nm`、`maximum_range 150 nm`、`reports_location/velocity/bearing`、`internal_link track_proc`、transmitter `power 200 kw` + `frequency <radar_frequency_mhz> mhz`、receiver `bandwidth 1.0 mhz` |
| `eoir` | `sensor eoir WSF_EOIR_SENSOR` | `frame_time 2 sec`、`maximum_range 40 nm`、**`angular_resolution 0.1 degrees`（必填，缺了引擎初始化即报错）** |
| `esm` | `sensor esm WSF_ESM_SENSOR` | `frame_time 2 sec`、`maximum_range 200 nm`、`reports_bearing/frequency`、`frequency_band <f-1000> mhz <f+1000> mhz`（被动侦察必须声明频段） |
| `jammer` | `weapon jammer WSF_RF_JAMMER` + `processor ecm WSF_SCRIPT_PROCESSOR` | 发射机 `power 2000 w`、`frequency_band <f-500> mhz <f+500> mhz`、`JAMMER_ANTENNA`、`electronic_attack → noise_jamming → power_effect WSF_JAMMER_POWER_EFFECT`；脚本处理器在首个 `on_update` 调 `jam.StartJamming(<f*1e6>, 10000000.0, "noise_jamming")` 后置 `started = true` |
| `comm` | `comm datalink BASIC_COMM` | `group_join <SIDE>_NET`、`internal_link track_proc` |
| （派生） | `processor track_proc WSF_TRACK_PROCESSOR` | 有 `radar` 或 `comm` 才挂；`report_interval/update_interval 4 sec`、`purge_interval 60 sec`；有 `comm` 或 `commander` 再写 `report_to_group <SIDE>_NET via datalink` |

### 3.3 空间域 → mover

| `domain` | mover | 额外声明 |
| --- | --- | --- |
| `air` | `WSF_AIR_MOVER` | `spatial_domain air` |
| `ground` | `WSF_GROUND_MOVER` | 无（land 是引擎默认值） |
| `surface` | `WSF_SURFACE_MOVER` | 无 |
| `subsurface` | `WSF_SUBSURFACE_MOVER` | 无 |

### 3.4 航路 / 定位

| `route` 长度 | 渲染结果 |
| --- | --- |
| ≥ 2 | `route` 块，每点一行：`position <DMS lat> <DMS lon> altitude <alt> m msl` + 可选的 `speed <kts> kts`；首行速度按需，其余点给了才写 |
| 1 | 单行 `position <DMS> <DMS> altitude <alt> m msl`（不写速度） |
| 0 | **不写任何位置行**（见第 6 节边界） |

坐标转换 `to_dms`：十进制度整数百分秒分解，`0.95°` → `00:57:00.00`，绝不会出现 `56:60`。

### 3.5 全局构件与文件尾

| 位置 | 内容 |
| --- | --- |
| 全局 | `radar_signature TARGET_SIG`（`constant 10 m^2`）、`antenna_pattern SEARCH_ANTENNA`（0 db）、`antenna_pattern JAMMER_ANTENNA`（peak_gain 10 dB / beamwidth 10 deg）、`comm BASIC_COMM WSF_COMM_TRANSCEIVER` |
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
| `run_id` | `str` | `laydown-YYYYMMDD-HHMMSS`，或 `--run-id` 指定 |
| `requirement` | `str` | 用户原始自然语言需求 |
| `status` | `str` | `passed` / `failed`；判定 = `mission.ok and 所有 check.ok` |
| `parse_error` | `str` | 模型 JSON 两次都解析失败时的错误文本（截断 500 字）；成功为 `""` |
| `laydown` | `object` | 第 1 节的完整结构 |
| `contract` | `object` | 第 2 节的契约 |
| `mission` | `object` | 见 4.2 |
| `checks` | `list[object]` | 见 4.3 |
| `evidence` | `object` | 见 4.4 |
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

静态类型检查未通过时**不会启动进程**，`mission` 只有两个键：`{"ok": false, "errors": [静态检查错误…]}`。

### 4.3 `checks[]` 与可能出现的检查项

每项固定三键：`{"name": str, "ok": bool, "detail": str}`。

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

由 `_function_checks()` 追加，只看"有没有事件"、不分阵营、不看压制是否成功：

| `name` | 触发条件 | 判定 | `detail` 示例 |
| --- | --- | --- | --- |
| `雷达探测` | 任一方有 `radar` | `evidence.detect_attempts > 0` | `探测尝试 2000 次，最远 74.138 km` |
| `干扰发射` | 任一方有 `jammer` | `evidence.jammings > 0` | `干扰尝试 2000 次，最大 J/S 88.51 dB` |
| `通信链路` | 任一平台有 `comm` 或 `commander` | `evidence.messages > 0` | `消息 2000 条，送达率 1` |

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
| `kills` | `int` | 摧毁条数（`PLATFORM_BROKEN`） |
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

---

## 5. 第五层：CLI stdout 摘要（`afsim_lg cli laydown`）

`print(json.dumps(summary, indent=2, ensure_ascii=False))`，退出码 `0`（passed）/ `1`（failed）。

| 字段 | 说明 |
| --- | --- |
| `run_id` | 运行标识 |
| `status` | `passed` / `failed` |
| `run_dir` | 运行目录 |
| `parse_error` | 解析错误（同报告） |
| `platforms` | **整数**：平台声明条数（注意不是实例数） |
| `sides` | **排序后的数组**：出现过的阵营 |
| `mission` | 同 4.2 |
| `checks` | 同 4.3 |
| `evidence` | 同 4.4 |
| `manifest` | 报告文件绝对路径 |

与 `manifest.json` 的差异只有三处：`platforms` 由数组压成计数、`sides` 由内部派生改为显式输出、`laydown`/`contract`/`requirement` 不打印（完整内容看报告）。

---

## 6. 磁盘产物清单

`<runs_dir>/<run_id>/`（默认 `workspace/runs/`）：

| 文件 | 何时产生 | 内容 |
| --- | --- | --- |
| `laydown.json` | 总是 | 第 1 节结构，`indent=1`，中文原样 |
| `laydown_error.txt` | 仅解析失败 | 模型最后一次的校验错误 |
| `main.txt` | 总是 | 第 3 节渲染出的 AFSIM 工程 |
| `mission_stdout.log` | 仅静态检查通过 | `mission.exe` 完整输出 |
| `output/events.evt` | 引擎生成 | 事件流，验收的唯一事实来源 |
| `manifest.json` | 总是 | 第 4 节完整报告 |

---

## 7. 已知边界

1. **不含火力**：`Equipment` 只有 `radar/eoir/esm/jammer/comm`，导弹、火炮、命中判定都不在本层；`expectations` 因此恒空，部署态只保证"初始态势搭对、装备真的在跑"。
2. **`route` 为空不写位置**：`_platform_instance` 在 `route` 为空时既没有 `route` 块也没有 `position` 行，平台会落在引擎默认位置。当前不作为错误拦截。
3. **首点速度不校验**：`speed_kts` 只受 `> 0` 与 `≤ 3000` 约束，是否有速度靠 prompt 约束，schema 不强制。
4. **同类型合并不看 `route`/`count`/`name`**：只要 `side + domain + 装备组合` 相同就共用一个 `platform_type`，因此同名不同类型不会冲突，但航路完全靠实例行区分。
5. **功能检查不分阵营、不判压制效果**：`雷达探测`/`干扰发射`/`通信链路` 只验证"产生了事件"，压制是否成功要看 `evidence.detect_attempt_rate` 与 `max_jammer_js_db`，不作为通过条件。
6. **报告不含行级事件明细**：明细限 2000 条且只在内存，报告里只有计数与三个标量指标。
