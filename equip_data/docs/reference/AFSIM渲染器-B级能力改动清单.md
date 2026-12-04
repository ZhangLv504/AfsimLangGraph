# AFSIM 渲染器 B 级能力改动清单

- 编写日期：2026-12-02
- 目标仓库：`D:/AiProjs/TwoProjs/CustomProjs/AfsimLangGraph`
- 基线提交：`e1792b9e`（阶段 48 回滚后的状态）
- 补丁文件：`docs/AFSIM渲染器-B级改动.patch`（526 行，6 个文件）
- 应用检查：`git apply --check` 已通过；本文档只做说明，未修改 AfsimLangGraph 仓库

## 1. 目的

让 cmo-db-inspector 生成的 `ComponentRef` 参数真正落到 `main.txt`，即从 C 级（只用距离/频率）
提升到 B 级（功率、波束、脉宽、PRF、同类多槽位）。F-35A 的验收口径：

| 参数 | 改前（C 级） | 改后（B 级） |
|---|---|---|
| 探测距离 | 81.0 nm（150 km 机型值） | 200.0 nm（370.4 km，CMO RangeMax） |
| 雷达功率 | `power 200 kw`（模板） | `power 160 w`（AN/APG-81） |
| 天线方向图 | `SEARCH_ANTENNA`（全向 0 dB） | `SEARCH_ANTENNA_B2P5X2P5`（2.5°×2.5°） |
| 光电实例 | 1 个 `eoir` | `eoir / eoir_2 / eoir_3 / eoir_4` |
| ESM 频段 | 8–10 GHz | 19.125–21.125 GHz（已有能力） |

## 2. 分文件改动

### 2.1 `afsim_lg/laydown/schema.py`

- `ComponentRef.__new__` 增加可选 `slot`（非空字符串校验）；实例增加 `.slot` 属性。
- Pydantic 校验与 JSON Schema 接受 `slot` 字段；序列化仅在 slot 存在时输出。
- `PlatformSpec.normalize_equipment` 去重键从“装备族字符串”改为
  `(family, slot, variant, params)`，同类多槽位不再被字符串相等折叠。

**为什么**：`ComponentRef` 是 `str` 子类，原先同族的多个引用天然相等；不换去重键就无法表达
“两个雷达/四个光电”。`slot` 保持可选，旧 Laydown JSON 不需要迁移。

**兼容性**：这是唯一一处既有语义变化——同族、不同参数、都没有 slot 的旧引用，
以前会被合并成一个，现在会保留两个。现有生成器和测试都不会构造这种输入。

### 2.2 `afsim_lg/laydown/build_ir/common.py`

- 新增 `radar_antenna_pattern_name(azimuth, elevation)`：按波束宽度生成方向图名，
  供全局定义与组件引用对齐。
- `component_ref` 拆为 `component_refs`（返回同族全部引用）与
  `build_component_from_ref`（按指定引用构建组件）；`component_ref` /
  `build_platform_component` 保留旧行为，仍取第一个引用。
- 新增 `rename_sensor_build`：把传感器块首行的实例名改成槽位名。
  注意 `ComponentBuild.lines` 里的实例名还是模板通用名（`radar`/`eoir`/`esm`），
  与 `component.name`（带参数的 key）不同，所以按行首第二个词改名，不能直接字符串替换 key。
- `_explicit_component_suffix`：仅当引用带 slot 时才把 slot 加入哈希 payload，
  保证旧引用生成的 `platform_type` 名保持不变。

### 2.3 `afsim_lg/catalog/components/radar.py`

- 新增参数：`power_w`、`azimuth_beamwidth_deg`、`elevation_beamwidth_deg`、
  `pulse_width_us`、`prf_hz`，默认全为 `None`，含义是“保留模板值”。
- 部件 key 按显式参数追加 `_P{功率}W`、`_B{方位}X{俯仰}`、`_PW{脉宽}US`、`_PRF{PRF}HZ`
  后缀，避免不同参数的雷达共用一个部件定义。

### 2.4 `afsim_lg/laydown/build_ir/sensors.py`

- `_radar_block` 增加 `power_w`、`pulse_width_us`、`prf_hz`、`antenna_pattern` 四个可选参数。
- 功率：`power {power_w:g} w`；脉宽：`pulse_width {us} usec`；
  PRF：`pulse_repetition_interval {1e6 / prf_hz:g} usec`。
- 为 `None` 时仍输出原模板：`power 200 kw`、`pulse_width 1.0 usec`、`PRI 350 usec`、
  `antenna_pattern SEARCH_ANTENNA`。

### 2.5 `afsim_lg/laydown/build_ir/globals.py`

- 新增 `_radar_antenna_globals`：扫描平台装备引用，凡带显式方位/俯仰波束的雷达，
  输出一份按波束宽度命名的全局方向图：

  ```text
  antenna_pattern SEARCH_ANTENNA_B2P5X2P5
     rectangular_pattern
        peak_gain 0 dB
        minimum_gain -20 dB
        azimuth_beamwidth 2.5 deg
        elevation_beamwidth 2.5 deg
     end_rectangular_pattern
  end_antenna_pattern
  ```

- 方向图名去重，同名只输出一份；没有显式波束时不会新增任何块。

**为什么**：`antenna_pattern` 是全局定义，不能写进 sensor 块内部；默认的
`SEARCH_ANTENNA` 是 `constant 0 db`，没有波束概念。

### 2.6 `afsim_lg/laydown/build_ir/platforms.py`

- 新增 `_sensor_lines(platform, family, params, protected)`：遍历同族全部引用；
  引用带 slot 或同类多引用时用 `rename_sensor_build` 改实例名，
  没有 slot 的多引用用 `{key}_{index}` 兜底。
- `radar`、`eoir`、`esm` 三处改用 `_sensor_lines`；其他组件（干扰机、武器、通信等）不动。

**兼容性**：单引用且无 slot 时与旧路径逐行一致。

## 3. 验证

在改动生效的工作区实测：

```text
pytest tests/test_component_registry.py tests/test_laydown.py tests/test_laydown_v2.py
       tests/test_afsim_ir.py tests/test_contract.py tests/test_regression.py
       tests/test_blueprint.py -q
→ 323 passed
```

生成器试点（当时渲染器支持新参数）：

- F-35A：`one_m2_detect_range 200.0 nm`、`power 160 w`、`B2P5X2P5`、4 个 eoir 实例；
  静态检查与 mission 运行均通过。
- E-3D：`radar` 250 nm + `radar_2` 350 nm 双雷达共存，mission 通过。
- 舰艇 10/10、设施 3/3、移动雷达 1/1 通过。

## 4. 应用方式

```bash
cd D:/AiProjs/TwoProjs/CustomProjs/AfsimLangGraph
git apply --check D:/AiProjs/Data/cmo-db-inspector/docs/AFSIM渲染器-B级改动.patch
git apply D:/AiProjs/Data/cmo-db-inspector/docs/AFSIM渲染器-B级改动.patch
# 跑第 3 节测试与生成器试点
```

补丁基于 `e1792b9e` 生成；若目标仓库已有其他改动，先 `--check` 确认可应用。

## 5. 已知边界与风险

- `slot` 不参与 `ComponentRef` 的字符串相等/哈希；依赖 `in`/`set` 判装备族的代码不受影响，
  但若下游用 set 对 equipment 去重，同族不同 slot 仍会被折叠。平台校验层已处理，
  当前没有其他调用方这样用。
- 多干扰机未打通：干扰机是多部件（weapon + processor），实例改名需要单独设计；
  生成器暂取首个并在决策里记录。
- `eoir` 仍然没有参数入口，多槽位只靠 slot 区分实例。
- 声呐没有 Laydown 装备族；武器型号未接入渲染。
- `prf_hz`、`pulse_width_us` 的单位与量级尚未核验，生成器当前不透传这两项；
  渲染器支持不代表数据可信。

## 6. 补丁覆盖文件

```text
afsim_lg/catalog/components/radar.py
afsim_lg/laydown/build_ir/common.py
afsim_lg/laydown/build_ir/globals.py
afsim_lg/laydown/build_ir/platforms.py
afsim_lg/laydown/build_ir/sensors.py
afsim_lg/laydown/schema.py
```

未改动：解析器、行为编译器、验收逻辑、CLI、IADS、导弹模板。
