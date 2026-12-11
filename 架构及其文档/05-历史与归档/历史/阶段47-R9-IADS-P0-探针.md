# 阶段 47 R9-IADS-P0：IADS C2 证据探针

## 目标

验证本机 AFSIM 2.9 的 `wsf_iads_c2` 插件可随官方 demo 加载，并证明一条最小防空指挥链能够产生“传感 → C2 分配 → 发射 → 终端”事件。本切片只建立证据，不接入 AfsimLangGraph 生产链路，也不提升 IADS 的能力级别。

## 证据来源

- 官方 demo：`afsim2.9en/demos/iads_c2_demos/basic_iads.txt`。
- 单 SAM 链：`afsim2.9en/demos/iads_c2_demos/scenarios/single_sam_chain.txt`。
- 目标平台：`afsim2.9en/demos/iads_c2_demos/scenarios/single_ucav.txt`。
- 插件：`afsim2.9en/bin/mission_plugins/wsf_iads_c2.dll`。
- 插件 SHA-256：`15df4ebe1e93fac8d645e9f107c9a33dcbe1231613aeced99ee459baac608c3f`。
- 事件语法：`afsim2.9en/swdev/src/wsf_plugins/wsf_iads_c2_lib/grammar/wsf_iads_c2_unclass.ag` 第 390–433 行。

## 改动

- 新增 `scripts/probe_iads.py`：
  - `_prepare_case()` 复制官方 demo 到新的实验目录，只启用探针所需事件，不修改官方原文件；
  - `_plugin_info()` 记录插件路径、存在性和 SHA-256；
  - `_event_rows()` 解析事件并拼接 AFSIM 缩进续行；
  - `_analyze_events()` 校验传感、C2 分配、状态、发射与终端事件的时间顺序；
  - `main()` 调用现有 `run_mission()`，保存日志、事件和 `summary.json`。
- 生成实验产物：`workspace/experiments/r9_iads_probe/run3/`。`workspace/` 已被 `.gitignore` 忽略，产物作为本机证据保留，不进入提交。

## 验证

最终通过命令：

```bash
.venv/Scripts/python.exe scripts/probe_iads.py --output-dir workspace/experiments/r9_iads_probe/run3
```

- `mission.exe`：退出码 0，仿真完成 1800.000 秒，墙钟约 1.44 秒。
- 错误：0；环境错误：0；构件链接告警：0。
- 报告：`workspace/experiments/r9_iads_probe/run3/summary.json`。
- 事件文件：`workspace/experiments/r9_iads_probe/run3/output/basic_iads.evt`。

### 事件时间线

| 时间（秒） | 事件 | 说明 |
|---:|---|---|
| 2.2 | `SENSOR_TRACK_INITIATED` | 红方传感器建立真实航迹 |
| 1157.0 | `BM_SENSOR_CUE` | TAR 向营级节点发出目标提示 |
| 1157.0 | `BM_ASSIGNMENT_CREATION` | 指挥节点创建 SAM 分配，`TrackId` 指向 `2930_sam_launcher:1` |
| 1157.0 | `BM_ASSIGNMENT_STATUS Wilco` | 发射器确认接受分配 |
| 1184.0 | `WEAPON_FIRE_REQUESTED` | 发射器请求开火 |
| 1184.0 | `BM_ASSIGNMENT_STATUS Firing` | 分配进入发射状态 |
| 1184.5 | `WEAPON_FIRED` | 第一发 SAM 发射 |
| 1207.8 | `WEAPON_HIT` | 第一发终端到达，`Result: KILLED` |

事件计数：`BM_ASSIGNMENT_CREATION=3`、`BM_ASSIGNMENT_STATUS=2`、`BM_SENSOR_CUE=2`、`WEAPON_FIRE_REQUESTED=2`、`WEAPON_FIRED=2`、`WEAPON_HIT=1`、`WEAPON_MISSED=0`。

本次命中记录的 `Intercept_Pk=0.7`、`Pk_Drawn=0.179604`。探针门槛只要求观察到 `WEAPON_HIT` 或 `WEAPON_MISSED`，不把概率杀伤写成每次必杀。

### 通用门禁

- `pytest -q`：**852 passed**。
- L2 黄金快照：**22 份输入全部一致，0 diff**。
- 归一化幂等审计：**836/836，0 failed**；报告 `workspace/nlu/20261201-095021-idempotent/report.md`。
- import-linter：**4 kept / 0 broken**。

## 已证实

1. 本机 `wsf_iads_c2.dll` 存在，官方 demo 能加载并使用 `WSF_UNCLASS_BM` 等插件处理器。
2. 官方单 SAM 链可产生真实传感器航迹、TAR cue、SAM 分配、发射器状态、开火请求和终端事件。
3. 分配可先落到指挥/营级节点，并通过 `TrackId` 关联到具体发射器；发射器状态事件单独记录 `Wilco` 与 `Firing`。
4. C2 分配、开火与终端事件具有可审计的时间顺序。
5. 概率杀伤结果可以与确定性指挥链分开记录和验收。

## 未证实

- 友方、中性、未知目标的 IFF 过滤行为。
- 多目标、多发射器、分布式 C2、分类 HELIOS。
- 多源传感器融合、通信中断、资产超时、复杂地形和规模化性能。
- `BM_CANTCO_ASSIGNMENT` 的完整语义；本次在目标被命中后观察到一条 `No Master Track` 记录，但未将其作为探针失败或能力结论。
- 自然语言需求到 IADS Laydown/IR 的生产映射。

## 边界

- 不修改 `afsim_lg/` 生产代码、capability、gold、schema、归一化、IR、渲染或验收阈值。
- 不修改官方 demo 原文件。
- 不声明 IADS 已 `supported`，也不把本探针结果写成生产闭环。
- P0 只证明“最小官方构型可运行且事件链可观察”；进入 P1 前仍需用户确认证据结论和首版生产范围。

## 回滚

- 回滚点：`065afba6`。
- 实现提交：`5069eb5b`。
- 回滚实现提交即可移除探针脚本；实验目录可保留作证据，也可手动删除。
