# 阶段 48：统一资产库（方案 B）与 `equip_data` 接入规划

- 编写日期：2026-12-02
- 基线提交：`22f0d0a3`（阶段 47 行为编译器收敛修复）
- 当前进度：**Slice B0（`256704c8`）、Slice B1（`999be925`）、Slice B2（`decd845b`）、Slice B3 已完成**；统一资产库方案 B 阶段性收官。
- 本文是现行阶段 48 的路线、架构边界与实测依据文档。

---

## 1. 背景与上一版融合暴露的问题

此前在分支 `backup/equip-data-20261202`（`73a6d513`）尝试直接将 CMO `equip_data`（3,248 条装备快照）与 B 级雷达补丁合入自然语言主线，复核与门禁实测暴露出 **5 类结构性冲突**：

| 问题 | 实测证据（来自 `73a6d513`） | 方案 B 的硬防线 |
|---|---|---|
| **绕过 Pass 管线导致幂等与域禁令失效** | `audit_idempotent.py` 936 项失败 1（`laydown-sea`，当时 38 Pass / 936 项口径；当前为 39 Pass / 960 项）：`blue_submarine` 经平台名子串命中 `training_target_submarine`，在 Pass 结束后硬塞进 `radar`，次轮被 `prune_equipment` 删回并破坏幂等 | 禁止管线外旁路增删装备；资产链接放进 `apply_models` Pass，规格绑定只在 IR 构建层消费，不越权改动 `platform.equipment` 拓扑 |
| **宽松拆词污染提示词导致严重假通过** | `p0base4-028`：经度 `120.2`→康定级护卫舰、时长 `600`→Altius-600、`ESM`→电子对抗车，2 个陆地设施造出 5 个平台并触发整体平移入海，竟判 `status=passed` | 绝不往 LLM 提示词灌 3,248 条词表；绝不用词表扫原文；`PlatformCatalog.resolve()` 硬性拒绝纯数字、小数、通用装备缩写与泛称 |
| **语料参数覆盖用户显式需求** | `build_component_from_ref` 用 `values.update(ref.params)`，使语料 `range_km` 覆盖用户显式 `laydown.radar_range_km` / `radar_frequency_mhz` | 确立严格优先级：**用户显式需求 > 资产库 Profile 参数 > 内置机型指标 > 模板默认** |
| **未校核 CMO 物理参数直通主链** | `equip_data` 全部 Profile 为 `needs_review`（如 F-35A `power_w=160 W`、J-20 `200 W`），比模板 `200 kw` 低 31 dB，且 2.5° 窄波束未配扫描模型 | **证据先行**：先用 `mission.exe` 对照探针量化物理效应，未经校核或缺扫描机制的参数禁止默认进主线 |
| **单文件与蓝图链路分裂 + 默认机型冲突** | 单文件链路支持多槽位，蓝图 `compose.py` 仍为单槽位；泛称强套默认机型违背既有忠实度口径 | IR 构建层统一展开规格，单文件与蓝图共用；泛称默认机型不默认开启 |

---

## 2. 方案 B 总体架构：一等资产库（Unified Asset Catalog）

```mermaid
flowchart LR
    subgraph BUILDTIME["离线编译期（scripts/compile_catalog.py）"]
        RAW["equip_data (3,248 条 CMO 快照)"] --> COMP["compiler.py"]
        CUR["curated_overlay.json\n(61 型常用主力型号:\n校核 RCS/包线/别名/绑定)"] --> COMP
        COMP --> CAT["统一资产库 PlatformCatalog\n(curated 覆写 corpus，武器域隔离)"]
    end

    subgraph RUNTIME["运行时双层解耦"]
        CLI["层 1：独立 CLI\nasset / asset-batch\n(Slice B0 已落地)"]
        REQ["层 2：自然语言 build 主线\nLLM 抽 model_mention → 原文锚定 → 精确查表\n(Slice B1 已落地)"] --> PASS["既有 39 Pass\n只管『拓扑：挂哪些装备族』"]
        PASS --> IR["IR 构建层 (单文件 + 蓝图共用)\n『规格绑定』：需求显式 > Profile > 模板\n(Slice B2)"]
    end

    CAT -.-> CLI
    CAT -.-> REQ
    CAT -.-> IR
```

### 2.1 四条架构硬边界
1. **编译期治脏，运行时只读干净档案**：
   - [compiler.py](file:///d:/AiProjs/TwoProjs/CustomProjs/AfsimLangGraph/afsim_lg/assets/compiler.py) 校验 `equip_data` 完整性、强制核对 `curated_overlay.json` 所绑定 `corpus_id` 的 `domain` 与 `role_key` 一致（例如拦截把陆航 `z10` 错绑到阿曼 `z_10` 导弹艇）、隔离 `domain == "weapon"`（1,093 条）、隔离未核验的 `prf_hz` / `pulse_width_raw` 到 `unverified`、清洗卫星 `boundary_default`（150 km / 0° → 550 km / 90°）与 `ecc_mismatch`（改用 `ecc_derived`）。
   - 缺失 `equip_data/` 时，`PlatformCatalog.load()` 自动降级仅加载内置 `curated_overlay.json`（当前 61 型），不阻断核心链路。
2. **型号识别反转（LLM 抽原词 + 确定性查表）**：
   - 模型在 `PlatformSpec.model_mention` 输出原文里的型号原词；[parse.py](file:///d:/AiProjs/TwoProjs/CustomProjs/AfsimLangGraph/afsim_lg/laydown/parse.py) 做原文子串锚定防幻觉（表外 `model` 自动迁移）。
   - [catalog.py](file:///d:/AiProjs/TwoProjs/CustomProjs/AfsimLangGraph/afsim_lg/assets/catalog.py) 硬性拒绝纯数字/小数（`120.2` / `600`）与通用泛称（`ESM` / `SAR` / `blue_submarine` / `战斗机`），多义返回 `ambiguous` 绝不猜测。
   - `_apply_models_spec` 严格遵守阶段 47 不变式 I1（不读 `spec.raw`），带域冲突护栏（如 `E-2D 指挥型` 地面设施不改写成空中预警机）。
3. **拓扑与规格正交分离**：
   - 既有 39 个归一化 Pass 只负责决定平台挂哪些装备族；`PlatformCatalog` 只在 IR 构建层为**已合法挂载的装备族**绑定传感器规格，不越权增删装备，不破坏幂等性。
4. **单文件与蓝图共用同一规格展开逻辑**。

### 2.2 模块清单
| 模块 | 职责 |
|---|---|
| `afsim_lg/assets/curated_overlay.json` | 人工审校主力型号覆盖表（现 61 型，B3 晋升后 `curated_bound_to_corpus: 56`；首批 19 型、显式绑定 14 个 `corpus_id`、5 型直升机为 `null` 属历史口径） |
| `afsim_lg/assets/models.py` | 冻结数据结构：`PlatformProfile`、`SensorSpec`、`OrbitSpec`、`Resolution`（纯标准库） |
| `afsim_lg/assets/compiler.py` | 离线校验与编译合并逻辑；产出 `data/catalog/platforms.compiled.json`（平台档案条数口径待统一：本文曾记 2,160、`架构及其文档/03-需求与能力边界/测试想定.md` 记 2,099、`equip_data/manifest.json` 推导为 2,155；以 `scripts/compile_catalog.py --check` 实测为准） |
| `afsim_lg/assets/catalog.py` | `PlatformCatalog` 索引、严格抗误报 `resolve()` 与 `default_catalog()` 单例 |
| `afsim_lg/assets/render_bridge.py` | 独立 CLI（`asset` / `asset-batch`）与离线指纹基线桥接，透明输出 `AdapterReport` |
| `scripts/compile_catalog.py` | 离线编译与 `--check` 校验入口 |

---

## 3. 分期切片与进度登记（B0–B3）

| Slice | 状态 | 提交 | 实测验收基线（当时口径；当前基线见 `架构及其文档/05-历史与归档/阶段47-架构演进路线（交接版）.md` §0.3） |
|---|---|---|---|
| **B0：统一资产库 + 离线编译器 + 独立 CLI** | **已完成** | `256704c8` | `compile_catalog --check` 通过（2,160 条平台、排除 1,093 条武器）；`test_asset_catalog` **7 passed**；`asset-batch --per-role 3` **99/99** 0 IR 错误；L2 24/24；幂等 936/936；`import-linter` 4 kept；全量离线 pytest **928 passed** |
| **B1：主线 `model_mention` 抽取 + 确定性资产链接** | **已完成** | `999be925` | `test_asset_linking`（8 项）+ `test_rules_no_raw_text` + `test_laydown_v2` + `test_model_gateway` + `test_laydown` **339 passed**；L2 24/24；幂等 936/936；`import-linter` 4 kept；全量离线 pytest **936 passed**（1 deselected） |
| **B2：IR 统一规格绑定 + 优先级 + 蓝图对齐** | **已完成** | `decd845b` | `test_ir_asset_binding` + `test_asset_catalog` + `test_asset_linking` + `test_blueprint` + `test_laydown_v2` **52 passed**（含实机 `mission.exe`）；`asset-batch --per-role 3` **99/99** 0 IR 错误（`landed_params: 719`, `slots_skipped: 0`）；L2 24/24；幂等 936/936；`import-linter` 4 kept；全量离线 pytest **941 passed**（1 deselected） |
| **B3：经典装备晋升 & P0 基础缺口** | **已完成** | 本轮 B3 提交 | `curated` 晋升至 **61** 型（`curated_bound_to_corpus: 56`，单文件/蓝图/轨道回填共用）、`MODELS` 统一单一事实源；补齐 `truck`/`侦察车`、卫星 `comm`、防空阵地高炮、`我方/敌方`；定向 **127 passed**（含实机 `mission.exe`）；`asset-batch` **99/99** 0 IR 错误；L2 24/24；幂等 936/936；`import-linter` 4 kept；全量离线 pytest **951 passed**（1 deselected） |

---

## 4. B2 前置 `mission.exe` 雷达参数物理探针实测（2026-12-02）

为确认 `equip_data` 中 `power_w` 与窄波束方向图（`azimuth_beamwidth_deg` / `elevation_beamwidth_deg`）接入主线是否会改变既有物理行为，在 `workspace/probes/b2_radar_probe/` 对 `one_m2_detect_range 200.0 nm`、`frequency 9000 mhz` 的 `WSF_RADAR_SENSOR` 运行 5 组 240 秒对照场景（迎头目标 `tgt_headon` 405→295 km；20° 偏轴目标 `tgt_offaxis` 300→200 km；均 `1 m^2`）：

| 用例 | 雷达配置 | `mission_ok` | `tgt_headon` 探测 / 首次建迹 | `tgt_headon` SNR / S/(N+J) | `tgt_offaxis` (20°) 探测 / 首次建迹 | `tgt_offaxis` SNR | 干扰 `Noise_J/N` |
|---|---|---|---|---|---|---|---|
| `case_a_baseline_200kw` | `power 200 kw`，全向 `SEARCH_ANTENNA` (0 dB) | `true` | 41/61 次，**368.60 km** @ 80 s | `1.42 ~ 6.98 dB` | 60/60 次，**299.87 km** @ 2 s | `6.67 ~ 13.68 dB` | — |
| `case_b_power_160w` | `power 160 w`（CMO F-35A 值），全向 `SEARCH_ANTENNA` | `true` | 41/61 次，**368.60 km** @ 80 s | `1.42 ~ 6.98 dB` | 60/60 次，**299.87 km** @ 2 s | `6.67 ~ 13.68 dB` | — |
| `case_c_beam_2p5` | `power 200 kw`，`rectangular_pattern` 2.5°×2.5°（-20 dB 旁瓣） | `true` | **0/61 次，未建迹** | **`-8.63 ~ -0.04 dB`** | **0/60 次，未建迹** | **`-33.33 ~ -26.32 dB`** | — |
| `case_d_jam_200kw` | `power 200 kw` + 迎头目标 2000 W 噪声干扰 | `true` | 0/60 次，未建迹 | `S/(N+J) -102.93 ~ -100.29 dB` | 1/61 次（开干扰前 0 s） | `6.62 ~ 13.75 dB` | **`104.39 ~ 107.25 dB`** |
| `case_e_jam_160w` | `power 160 w` + 迎头目标 2000 W 噪声干扰 | `true` | 0/60 次，未建迹 | **`S/(N+J) -133.90 ~ -131.26 dB`** | 1/61 次（开干扰前 0 s） | `6.62 ~ 13.75 dB` | **`135.35 ~ 138.22 dB`** |

### 关键物理结论（AFSIM 2.9.0 实证）
1. **无干扰探测不吃 `power_w`**：当模板同时声明 `one_m2_detect_range` 时，Case A（`200 kw`）与 Case B（`160 w`）的热噪声 SNR 与建迹距离逐小数位完全一致（`368.60 km` @ `80 s`）。
2. **干扰压制强依赖 `power_w`**：Case E（`160 w`）比 Case D（`200 kw`）的 `Noise_J/N` 高出 **`30.97 dB`**（精确等于 $10\log_{10}(200000/160)$）。由于 CMO 语料全部处于 `needs_review`，F-35A（`160 W`）、J-20（`200 W`）、C-130J（`138 W`）等低瓦特数值若直接透传进主线，会在电子战想定中平白丧失约 31 dB 抗干扰能力。
3. **无扫描模型的 `rectangular_pattern` 窄波束会致盲雷达**：Case C 中 `2.5°×2.5°` 固定方向图不仅使 20° 偏轴目标收发合计衰减 **40 dB**（建迹归 0），甚至正迎头目标也因地球曲率视距俯角掉 `7–10 dB` 而全程 0 探测。在未同步引入 `scan_mode` / `slew_mode` 建模之前，窄波束方向图绝不能在主线默认开启。

---

## 5. Slice B2 推荐方案（基于探针结论）

### 5.1 规格绑定与参数白名单策略
- **自然语言 `build` 主线默认透传（已验证安全项）**：
  - `radar`：`range_km`（`range_km_afsim`）、`frequency_mhz`；
  - `esm`：`frequency_mhz`；
  - `jammer`：`frequency_mhz`；
  - `space` 轨道：对有 `asset_key` 且需求未显式写轨道参数的卫星，可回填清洗后的 `OrbitSpec`（`alt_km / incl_deg / ecc / apo_alt_km`）。
- **主线默认不透传（需先审校或建扫描模型）**：
  - `power_w`（未审校，会改变 `J/N` 31 dB）；
  - `azimuth_beamwidth_deg` / `elevation_beamwidth_deg`（缺扫描/跟踪指向模型会致盲雷达）；
  - `prf_hz` / `pulse_width_us`（CMO 单位未核验）。
- **高级参数通道保留给独立 `asset` CLI / 显式调试开关**：`catalog/components/radar.py` 与 `build_ir` 可接入上述 B 级参数并附多槽位支持，但主线默认规格解析器只消费安全子集。

### 5.2 优先级与双链一致
1. **探测距离优先级**：`laydown.radar_range_km`（需求显式） > `ComponentRef.params["range_km"]`（用户/显式覆写） > `asset.sensors[radar].range_km`（资产库，且对 `curated` 61 型需决定与 `MODELS.radar_range_km` 口径一致或保留已有基线 0 diff） > `MODELS.radar_range_km` > 模板默认 `80 nm`。
2. **频率优先级**：需求显式频率（未来或非默认 `laydown.radar_frequency_mhz`） > `asset.sensors[...].frequency_mhz` > 默认 `9000 MHz`。
3. **双链对齐**：单文件 `build_ir/platforms.py` 与三层蓝图 `blueprint/compose.py` 共享同一套规格解析与多槽位展开函数，保证 L2 黄金快照 24 份 **0 diff**，所有既有 `in_prompt` 19 型老想定行为保持不变（只对 `tier == "corpus"` 且通过 B1 链接进来的 `asset_key` 注入语料传感器距离/频率，或仅按明确规则生效）。
