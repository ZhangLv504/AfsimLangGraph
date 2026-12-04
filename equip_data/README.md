# 便携装备语料包（CMO → AFSIM）

- 数据版本：CMO `DB3K_499`，2026-12-04 快照
- 规模：3,248 个装备、1,766 个组件型号、17,568 条装配关系
- 特点：不含本机绝对路径，不依赖 AfsimLangGraph 版本；拿到任何地方都能重建场景
- 生成入口：`python scripts/build_portable_equipment_specs.py`（在 cmo-db-inspector 根目录执行）

## 1. 目录结构

```text
output/
├── equipment_specs.jsonl        3,248 条，每装备一条（推荐入口）
├── manifest.json                数量统计、单位口径、来源文件
├── README.md                    本文件
├── data/
│   ├── corpus/                  源语料快照：platforms / loadouts / weapons / sensors / mounts
│   ├── profiles/                平台与武器 Profile（2,155 + 1,093 条）
│   └── composition/             组合库四表：角色 / 大类 / 型号 / 装备
├── docs/
│   ├── 01-数据说明.md           字段、单位、结构、完整性规则
│   ├── 02-AfsimLangGraph消费说明.md   渲染器怎么读这份语料
│   ├── 03-示例-F35A.md          一条完整装备的 B/C 两级对照
│   ├── 04-消费端适配层契约.md   分层、适配器伪代码、白名单、降级与覆盖率口径
│   └── reference/               B 级渲染器改动清单与补丁
└── examples/
    ├── f_35a_lightning_ii_B_main.txt   渲染器支持功率/波束/多槽位时的目标输出
    └── f_35a_lightning_ii_C_main.txt   当前基础渲染器输出
```

## 2. 三种用法

1. **只要参数**：读 `equipment_specs.jsonl`。每行一个装备，槽位、型号、原始参数、归一化参数都在里面。
2. **自己装配/渲染**：读 `data/composition/`，按 `docs/02` 的映射构造 `Laydown` 的 `ComponentRef`。
3. **对照目标**：看 `examples/` 里 F-35A 的 B（全参数）与 C（当前能力）两版 `main.txt`。

## 3. 数据流

```text
CMO 源语料 corpus/
    └─> 平台/武器 Profile（每装备 CMO 参数）
            └─> 组合库 composition/（角色 + 槽位 + 型号参数）
                    └─> equipment_specs.jsonl（扁平化，本包主入口）
                            └─> Laydown / ComponentRef（消费端构造）
                                    └─> main.txt（AFSIM 2.9 可直接加载）
```

## 4. 单位口径

| 字段 | 单位 | 说明 |
|---|---|---|
| `frequency_mhz` | MHz | 由 CMO Hz 取频段中值换算 |
| `frequency_band_mhz` | MHz | `[下限, 上限]` |
| `range_km` | km | 由 CMO nmi × 1.852 |
| `range_km_afsim` | km | 按 AFSIM 1000 km 上限截断后的可用值 |
| `power_w` | W | CMO `RadarPeakPower` 原值，不再换算 |
| `azimuth/elevation_beamwidth_deg` | 度 | CMO 水平/垂直波束 |
| `prf_hz` | Hz | 原值 |
| `pulse_width_raw` | 未定 | 原值保留，单位待核验 |
| `scan_interval_sec` | 秒 | CMO `ScanInterval` 原值 |
| `resolution_angle_deg` | 度 | CMO `ResolutionAngle` 原值 |
| `resolution_range_raw` | 未定 | 原值保留，单位待核验 |
| `system_noise_db` | dB | CMO `RadarSystemNoiseLevel` 原值 |

## 5. 重建命令

```bash
cd cmo-db-inspector
python scripts/build_portable_equipment_specs.py
```

`data/composition/`、`data/corpus/`、`data/profiles/` 是 `catalog/afsim/` 与 `corpus/` 的直接复制；
重建 `equipment_specs.jsonl` 与 `manifest.json` 不会改动原目录，快照需手动同步：

```bash
cp catalog/afsim/composition/* output/data/composition/
cp corpus/modern_equipment/* output/data/corpus/
cp catalog/afsim/*_profiles.jsonl catalog/afsim/weapons_*_platforms.jsonl output/data/profiles/
```

## 6. 边界与注意

- 不包含 2,155 个全量 `main.txt`，只给 F-35A 的 B/C 示例；全量场景在 `catalog/afsim/*_files/`。
- 不包含 CMO 原始数据库 `DB3K_499.db3`。
- PRF、脉宽、`resolution_range_raw` 单位未核验，消费端不要直接启用。
- 武器导引头参数已进入 `equipment_specs.jsonl`：1093 个武器装备共 923 个导引头槽位全部带参数；
  雷达型 208 个有 I/J 等频段，红外/激光型只有距离/扫描/分辨率，没有射频频段。
- 332 个装备使用通用 `sensor_radar`（无参数），属 CMO 数据源缺失，不是本包遗漏。
- `data/corpus/` 中 `facilities.md` 与 `facilitys.md` 内容相同，来自源语料重复，保留两份以保持与源一致。
- space 平台固定输出几何传感器、忽略 equipment；轨道在 `spec.orbit`（91/91），
  含近地点/远地点/偏心率；4 条边界默认值、4 条 ecc 不自洽已显式标记，星下点缺失。
- 所有 Profile 状态仍为 `needs_review`；本包是数据快照，不代表人工审校完成。
