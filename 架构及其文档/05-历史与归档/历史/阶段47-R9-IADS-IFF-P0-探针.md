# 阶段 47 R9-IADS-IFF-P0：IFF 行为探针

## 目标

只验证 AFSIM IADS Battle Manager 的 IFF 权限语义，不改生产 schema、gold 或能力边界。回答三个问题：

1. BM 的 `engage_iff_permissions` 是否真的按 friend/neutral/unknown/hostile 过滤目标？
2. 非 hostile 目标被允许时，是否会产生实际发射？
3. 当前官方 EW 航迹能否可靠产生 unknown 目标？

## 方法

- 基线：当前 P1 六节点单链，源码由 `scripts/probe_iads_iff.py` 从生产归一化管线生成，不手写散装工程。
- 加入官方 `iff_mapping`：
  - 红方同阵营 → `friend`
  - 蓝方 → `foe`
  - 绿方 → `neutral`
  - 白方不显式映射，按 AFSIM 默认规则处理。
- 加入 1 个非敌对 UCAV 作为目标对照：绿方 neutral、红方 friend、白方 unknown 对照。
- 四个策略各跑一次真实 `mission.exe`：
  - `hostiles-only`：hostiles=true，其余 false。
  - `neutrals-only`：neutrals=true，hostiles=false。
  - `friendlies-only`：friendlies=true，hostiles=false，使用不 `ignore_same_side` 的 EW 雷达观察红方友机。
  - `unknowns-only`：unknowns=true，hostiles=false。

最终报告：`workspace/experiments/r9_iads_iff_probe/run3/summary.json`。

## 实测结果

| 策略 | 预期目标 | 分配目标 | 发射目标 | 结论 |
|---|---|---|---|---|
| hostiles-only | blue_ucav | blue_ucav ×3 | blue_ucav ×2 | 通过；绿方 neutral 未被分配 |
| neutrals-only | green_ucav | green_ucav ×3 | green_ucav ×2 | 通过；蓝方 hostile 未被分配 |
| friendlies-only | red_ucav | red_ucav ×12 | 无 | 通过分配；默认武器管理器不对 non-hostile 开火 |
| unknowns-only | white_ucav | 无 | 无 | 未证实 |

所有变体均 `mission_ok=true`、无 ERROR、无链接告警、仿真 1800 秒。

## 已证实

1. AFSIM 默认 IFF 规则是“同阵营 friend，其他阵营 foe”；绿方不会自动成为 neutral，必须用 `iff_mapping` 显式声明。
2. `iff_mapping` 生效后，BM 的 `engage_iff_permissions` 确实按 IFF 类别过滤分配：
   - hostiles-only 不分配 neutral；
   - neutrals-only 分配 neutral；
   - friendlies-only 分配 friend。
3. BM 权限控制的是“是否创建分配”；默认 `WSF_WEAPONS_MANAGER_SAM` 仍只对 hostile 航迹执行自防御开火，所以 neutral/friendly 的正向验证只能以分配为证据，不能以发射为证据。
4. 生产 P1 的默认 hostiles-only 是安全策略；IFF 需求不能只写“具备敌我识别能力”而不提供非敌对目标来验证。

## 未证实

- unknown IFF：白方目标在官方 EW 航迹上未产生 BM 分配；换用 `WSF_TRACK_PROCESSOR` 也未改变。当前不把 unknown 过滤声明为已验证。
- 非 hostile 的实弹发射：默认武器管理器拒绝；若未来要求“允许打友方/中立”，需要单独探针和武器管理器改造，不属于本切片。
- 多目标/多营下的 IFF 分配、通信中断下的 IFF 一致性。

## 边界

- 本切片只新增 `scripts/probe_iads_iff.py` 和本探针文档，不改 `afsim_lg/`、gold、schema、能力边界或 L2 快照。
- P1 的 IFF 写法继续保持 `approximated`；不能因为本探针把“敌我识别”整体升级为 supported。
- 生产 IFF 若要做，建议只支持“hostiles-only + 显式 neutral 目标负向验收”，不开放 friendlies/neutrals 实弹权限。

## 回滚

- 回滚点：`f2436b23`（R9-IADS-P1 文档回填提交）。
- 探针脚本提交：`21176801`。
- 本切片只新增探针脚本与文档，删除或 revert 即可；不影响生产链路。
