# 阶段 58：IADS 非无人机目标扩容（B-4）

- 日期：2026-12-08

## 1. 探针证据

`workspace/probes/iads-target/summary.json`（真 `mission.exe`，变体矩阵）：

- 基准 UCAV 目标：完整链（CUE 3 / ASSIGNMENT 6 / FIRED 4 / HIT 1）。
- 目标类型改名 BOMBER 且 BM 行仍为 `"UCAV"`：全零——`target_pref` 首串按目标平台类型名门控。
- BOMBER/FIGHTER/AWACS 类型 + `"Any"` 通配行：完整链，计数与基准一致。
- Any 行 + 低空 8000 m（med 高度带）：全零——速度/高度属性带同样门控。
- Any + 宽属性带（0–2000 kts / 0–100000 ft）+ 低空：全链恢复。
- IFF 变体（敌方 BOMBER+Any、中立绿方 UCAV）：敌方分配 3、中立分配 0。

## 2. 实现

| 层 | 做法 |
|---|---|
| 抽取 | `_TARGET_WORDS` 五角色词表 + 最长匹配认领（“无人侦察机”归 `uav` 而非 `recon_aircraft`）；非 IFF 分支优先异侧目标（防己方预警机误选）；`IadsFact.target_role/neutral_role` 填真实角色 |
| 能力 | 完整性/多目标计数按 `fact.target_role` 统计，文案“敌方无人机目标”泛化为“敌方空中目标”；缺节点/多营/多发射器守门不变 |
| 归一化 | `_ensure_ucav` 泛化 `role_key/model_key`（`uav` 命名与留痕文案不变；非 UCAV 用 `{side}_{role}`）；靶标（含中立）一律 `equipment=[]` 仅留型号签名；型号从同侧同角色单位事实补齐；同名提及双单位去重计靶标数 |
| IR | BM 组件增 `target_kind` 参数（默认 `ucav` 逐字节不变；`any` 走 `"Any" "Any"` + 单条宽带 all/all_alt，无占位属性）；`iads_platform_names/types/instances` 三处一致分流：非 UCAV 目标走常规渲染，仅 UCAV 目标产出 UCAV 类型块 |
| 管线 | `apply_iads_chain` 的 reads 补 `spec.units`、writes 补 `model` |
| 顺带修复 | 关系抽取主语回溯在“从正东 170 公里外飞来的蓝方轰炸机”类语序下误取链上阵营（#188 需求方位检查失败根因），改为介词前无角色时向前取主语；`_normalize` 计数提示留痕幂等（审计暴露） |

## 3. 验收证据

| 门禁 | 结果 |
|---|---|
| 定向单测 `tests/test_iads_nonucav.py` | 18 passed（含五类词映射+歼击机、异侧优先、多目标守门、装备清空、BM 宽带文本、UCAV 基线不变、主语回溯边界、三组真引擎正式验收器全项通过） |
| 真引擎（生产渲染） | 轰炸机 B-1B 与通用战斗机：`evaluate_iads_chain` 八项因果链全过（传感→提示→分配→Wilco/Firing→开火请求→发射→终端→时序）；IFF 变体含「中立目标可见」+「中立目标不交战」双子项通过 |
| 真模型 | `g148-iads-bomber`（#188 逐字原文“枪骑兵轰炸机”，已对齐）`supported` 实跑 `passed`、mission ok、全部 20 项检查通过，报告 `workspace/nlu/b4-188-final/report.md` |
| L2 快照 | 34 份一致：既有 33 份 0 diff，新增轰炸机快照 1 份 |
| import-linter / 幂等 / 全量 | 5 kept 0 broken / 1394 0 失败 / 全量 pytest **1185 passed** |

## 4. 收口修复（复核三项）

- 关系抽取主语判定收紧：仅当介词前片段既无阵营也无角色、且距离短语后片段显式出现主语时才向前覆盖（“蓝方在红方正西处”不再被锚点阵营污染），#188 语序保持正确。
- 真引擎断言由事件文本计数升级为正式验收器全项裁决（含 IFF 中立可见性，杜绝“未探测到目标”的假绿 0 分配）。
- #188 原文对齐“枪骑兵轰炸机”、fighter 词表补“歼击机”；真模型 7B 对目标捕获雷达/地空导弹发射器额外多生平台属既有 NLU/清理议题，本次不扩大范围。

## 5. 边界

- 裸“飞机”、运输机、电子战机、预警雷达等白名单外表述仍不完整软拦，不猜测角色。
- 中立目标沿用其自身角色模板（`neutral_role` 抽取）；IFF 权限仍为 hostiles-only 官方映射。
- 不做多链/分布式 C2、目标类型自动推断、导弹模板改造。
