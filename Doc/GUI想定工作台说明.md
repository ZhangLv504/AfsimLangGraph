# AfsimLangGraph 想定工作台（GUI）界面说明

- 适用代码：`afsim_lg/ui.py`、`afsim_lg/ui_data.py`
- 启动：`.venv/Scripts/python.exe -m afsim_lg.ui`
- 定位：只调度既有生成链路并只读展示报告；生成、验收、门禁口径仍以 `afsim_lg` 现有模块为准
- 界面标题：`AfsimLangGraph 想定工作台`

## 1. 界面总览

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 模型 / RAG / AFSIM / 角色数                                           │ 环境信息
├──────────────────────────────────────────────────────────────────────┤
│ 生成配置                                                              │
│   模式：[○ 纯态势必达 (laydown)  ● 战术行为 (tactic)]                  │
│   格式：[● 单文件 (single)       ○ 三层蓝图 (blueprint)]               │
│   [x] 行为失败时保底交付纯态势    客户覆盖[__________________] [选择…] │ 生成配置
├──────────────────────────────────────────────────────────────────────┤
│ 最近运行 [run_id · 类型 · 时间 ▼] [刷新] [载入]                        │ 历史回看
├──────────────────────────────────────────────────────────────────────┤
│ 需求输入（多行）                                                      │ 输入
├──────────────────────────────────────────────────────────────────────┤
│ [生成] [清空]                  [打开产物目录][main.txt][manifest][evt] │ 操作
│ 完成：passed（22.1s）                                                 │ 状态
├──────────────────────────────────────────────────────────────────────┤
│ 摘要 | 检查项 | 能力边界 | 战术行为 | 决策留痕 | 资产与装备 | 原始报告  │ 结果页签
└──────────────────────────────────────────────────────────────────────┘
```

## 2. 顶部环境信息栏

一行只读文本，用于确认本次运行环境：

| 项 | 来源 | 说明 |
|---|---|---|
| 模型 | `Settings.llm_model` | 生成链路使用的本地模型名，默认 `qwen2.5-coder-7b` |
| RAG | `Settings.rag_backend` | `fts` 为默认检索后端，`chroma` 为显式回退 |
| AFSIM | `Settings.afsim_home` | `mission.exe` 所在安装目录 |
| 角色 | `laydown.roles.ROLES` 长度 | 当前代码里的平台角色目录规模，当前为 40 |

这一行不参与生成决策；模型或路径不对时，先查环境变量与 `config.py`。

## 3. 生成模式与输出格式

### 3.1 正交模式与格式

| 控件 | 选项 | 等价 CLI | 行为 |
|---|---|---|---|
| 生成模式 | 纯态势必达（`laydown`） | `afsim-lg laydown "<需求>"` | 跳过行为生成，仅保留并验收必需态势事实；多余行为词写入 `degradations` |
| 生成模式 | 战术行为（`tactic`） | `afsim-lg tactic "<需求>"`（或 `build`） | 按 L1 受控宏 → L2 9×16 原子积木 → L3 自由脚本生成行为增量，支持专属修复与保底回退 |
| 输出格式 | 单文件（`single`） | `--format single` | 输出自包含单文件 `main.txt`（`tactic` 下附带 `behavior.txt`） |
| 输出格式 | 三层蓝图（`blueprint`） | `--format blueprint` | 三层装配（`globals.txt + components/*.txt + main.txt`），支持客户覆盖表 |

### 3.2 行为失败保底纯态势（`fallback_to_laydown`）

- 仅在「战术行为（`tactic`）」模式下启用；默认勾选。
- 当仅归因于行为层的编译、运行或因果验收在 2 轮专属修复后仍失败时，勾选状态会从原始纯态势底座重新装配同格式工程并独立验证交付（`behavior_layer="degraded"`，`status="degraded"`）；取消勾选等价于 CLI `--strict`，严格返回失败。
- 原「纯净基础（P0）」复选框已随双模式重构下线；历史运行中保留的 `pure` / `purity` 字段仍可只读回看。

### 3.3 客户覆盖

- 仅「三层蓝图（`blueprint`）」格式启用；留空表示全部使用预设组件。
- 选择按钮打开 JSON 文件选择器；相对路径按项目根解析。
- 配置错误（槽位未知、客户文件缺失、派生基类型不存在）会直接报错，不浪费 `mission.exe` 往返。
- 单文件格式下输入框与按钮均为禁用状态。

### 3.4 提示行

固定说明文字「蓝图模式支持客户组件 6 槽位覆盖；战术行为支持行为失败时保底纯态势」，用于提示能力边界，不承载状态。

## 4. 最近运行

- 下拉项格式：`<run_id> · <想定|资产基线> · <MM-DD HH:MM>`。
- 数据来源：`workspace/runs/` 下含 `manifest.json` 或 `asset_report.json` 的目录，按文件修改时间倒序取前 15 条。
- 打开窗口时只做目录与文件时间排序，**不解析 manifest**；点「载入」才读取完整报告。
- 「刷新」重新扫描目录；「载入」把历史报告按当前页签重新渲染，不重跑模型与引擎。
- 资产基线目录（`asset-*`）也能载入，会以「资产基线」形式展示平台与装备。

## 5. 需求输入区

- 多行文本框，占位示例为一句完整中文想定。
- 生成期间只读，避免中途改需求导致报告与输入不一致。
- 空输入点「生成」只提示「请先输入需求」，不会启动后台线程。

## 6. 操作按钮行

| 按钮 | 行为 | 启用条件 |
|---|---|---|
| 生成 | 启动后台 `DeployWorker`，按当前链路执行 | 没有任务在运行 |
| 清空 | 清空需求输入并回到「就绪」 | 没有任务在运行 |
| 打开产物目录 | 用系统文件管理器打开 `run_dir` | 报告存在且目录真实存在 |
| main.txt | 打开本次渲染的单文件工程 | `run_dir/main.txt` 存在 |
| manifest.json | 打开完整报告 | `run_dir/manifest.json` 存在 |
| events.evt | 打开引擎事件流 | `run_dir/output/events.evt` 存在 |
| Wizard 打开 | 以 run 目录为工作目录启动 `afsim_bin/wizard.exe main.txt`，交给 AFSIM Wizard 查看/编辑/运行 | `run_dir/main.txt` 存在；找不到 `wizard.exe` 时弹窗提示 |

产物固定写在 `workspace/runs/<run_id>/`，包含 `main.txt`、`laydown.json`、`manifest.json`、`decisions.json`、`capabilities.json` 与 `output/`。

「Wizard 打开」只启动外部编辑器，不改 `main.txt`、不自动重跑、不影响本次报告；Wizard 里的修改属于人工操作，需要重新生成或重新验收才能进入留痕。

### 6.1 Wizard 3D 模型视图

为了让 Wizard 显示 3D 模型而不是默认类型名，点击「Wizard 打开」时会先尝试生成只读副本：

- `main.wizard.txt`：在 `main.txt` 基础上，给每个平台块注入 `icon <模型名>`；
- `wizard_view.json`：记录每个平台的 icon 来源（`model` / `role`）、是否近似与原始机型 key。

解析规则：

1. 平台点名了机型（`platform.model`）时，用机型 key/别名去 `afsim2.9en/resources/models/models.txt` 的 `model` 与 `alias` 中精确匹配；
2. 匹配不到或未点名机型时，退回角色默认模型（例如 `fighter → f16`、`awacs → e3_awacs`），并在状态栏标为「角色近似」；
3. 仍无法确认的平台不注入 `icon`，Wizard 保持默认类型名显示。

两种文件都只写进 run 目录，不参与验收；`main.txt`、`manifest.json` 与报告保持不变。若要禁用近似，可在需求里点名具体机型，或后续给 `ROLE_ICONS` 做更严格的裁剪。

## 7. 状态与进度

- 运行时显示不确定进度条与蓝色提示，例如「部署态（laydown）：正在解析、渲染并仿真…」。
- 完成后显示 `完成：<status>（<耗时>）`，颜色语义：

| 状态 | 颜色 | 含义 |
|---|---|---|
| passed | 绿 | 引擎运行成功且全部验收通过（`deliverable=true`） |
| degraded | 琥珀 | 有效工程交付，但存在明示降级或省略（`deliverable=true`，见 `degradations`） |
| approximated | 黄 | 历史报告中存在能力近似的兼容展示 |
| unsupported | 橙 | 命中能力边界软拦或硬拦（`deliverable=false`） |
| failed | 红 | 环境、底座或严格行为模式失败（`deliverable=false`） |

## 8. 结果页签

### 8.1 摘要

| 行 | 含义 | 数据来源 | 读法 |
|---|---|---|---|
| 结论 | 最终状态 | `report.status` | 见上表颜色 |
| 链路 | 实际执行链路 | `report.chain` | 自动模式可能落到 `laydown` |
| 平台数量 | `Laydown` 平台条目数 | `len(laydown.platforms)` | **不是实例总数**；`count` 与波次未展开 |
| Schema / 实体 | v2 + 编组/网络/区域/任务 | `report.laydown_summary`（`Laydown.entity_summary()`） | 只统计实体，不含平台 |
| 阵营 | 出现过的阵营 | `laydown.platforms[*].side` | 按红、蓝、绿、白固定顺序 |
| mission | `mission.exe` 是否成功 | `report.mission.ok` | 「通过」只说明引擎跑通，不等于验收通过 |
| 事件证据 | 探测/发射/命中/毁伤/干扰/通信 | `report.evidence` | 来自 `events.evt`；通信是消息事件条数 |
| 行为层 | 实际生效行为层级 | `report.behavior_layer` | `none` / `L1_macro` / `L2_atomic` / `L3_free` / `degraded` |
| 降级说明 | 省略、回退与近似原因 | `report.degradations` | 纯态势略过行为、零模型合成、行为懒回退均在此透明披露 |
| 语义残差 | 未映射行为子句数 | `report.behavior_residual.unmapped` | 大于 0 表示有未消费的战术子句 |
| 尝试轮数 | 1 + 修复重试次数 | `report.attempts` | 大于 1 说明触发过修复环 |
| 能力边界 | 不支持 / 近似 / 总项数 | `report.capabilities` | 0 项表示本次需求未触发能力扫描项，不等于「全覆盖」 |
| 显式告警 | 不阻断通过的告警 | `report.warnings`，旧报告回退到检查项 | 例如超程零发射 `engagement_out_of_range` |
| 默认兜底 | 角色/型号默认兜底原因 | `report.default_fallbacks` + 检查项 `fallback` | 兜底可以通过，但与「点名型号」不是一回事 |
| 问题码 | 稳定错误码清单 | `report.issues` | 形如 `{code, path, name, detail}`，用于修复分流 |
| 运行目录 | 产物目录 | `report.run_dir` | 可直接打开 |
| manifest | 完整报告路径 | `run_dir/manifest.json` | 与界面同一份事实 |

口径说明：界面只展示 `manifest.json` 里的 `laydown_summary`，不重新统计；排查数字时以 `workspace/runs/<run_id>/laydown.json` 与 `manifest.json` 为准。

### 8.2 检查项

- 三列：检查项 / 结果 / 详情。
- 结果三态：通过（绿）、警告（琥珀）、失败（红）。
- 带 `code` 的检查项会在详情前显示 `[CODE]`，与 `manifest.issues` 对应。
- 警告不阻断通过，但必须在界面上可见（例如超程豁免）。

### 8.3 能力边界

- 四列：状态 / 类别 / 说明 / 阻断。
- 按 `unsupported → approximated → supported` 排序，便于先看风险。
- 「阻断」列区分硬拦（直接失败）与软拦（工程产出但结论 unsupported）。
- 说明列悬停可看到 `reason`；有 `afsim_side` 时一并提示。
- 原始结构见 `capabilities.json`。

### 8.4 战术行为

树形结构，顶层分两块：

1. **行为通道**：`mode`（controlled/legacy/未启用）、编辑过的平台、近似说明；其下是规则、初始状态、触发条件、动作、高度剖面、宏展开、未映射残差、因果验收、能力边界。
2. **第 3 梯队准入门禁**：状态直接取战术宏的 `grounding_level`，不再由界面硬编码；`exact` 显示「已准入」，`approximated` 显示「近似开放」，其余显示「未开放」。

动作与触发标签全部来自 `domain.tactics` 的枚举（含 `on_interval`、`on_under_attack`、`jam_on/off`、`maneuver_evade` 等），后端扩词库时界面自动跟上。

### 8.5 决策留痕

- 顶部一行：`共 N 个 Pass，M 个有变更或说明`。
- 只列真正发生变更或有说明的 Pass，避免 39 个 Pass 全量噪音。
- 子项分「路径」（`changed_paths`）与「说明」（`notes`）。
- 与 `decisions.json`、`manifest.decisions` 同源，用于回答「这条需求为什么被这样解释」。

### 8.6 资产与装备

自上而下四块：

1. **资产库摘要**：平台总数（curated / corpus 分层）、武器型号数、按域分布。数据来自 `equip_data/` 离线编译产物。
2. **过滤框**：按主键、名称、角色、域、装备、`corpus_id` 子串过滤。
3. **资产表**：主键 / 名称 / 等级 / 域 / 角色 / 装备 / 传感器路数；支持多选。
4. **本次运行链接**：每个平台的阵营/角色、`asset_key` 或机型、装备与航点数；下方一行显示默认兜底原因。

底部操作：选择阵营与时长后，点「用选中资产生成基线」会走 `assets/render_bridge` 直出 `main.txt` 与 `asset_report.json`，**不调模型、不跑 mission**；生成后自动切换到该基线报告，「打开基线目录」可用。

### 8.7 原始报告

- 完整 `manifest` 的 JSON 文本，只读。
- 「复制报告 JSON」写入系统剪贴板，便于贴给其它工具或人工比对。

## 9. 截图示例解读

截图对应 run：`workspace/runs/laydown-20261206-143909`。

| 界面 | 实际值 | 说明 |
|---|---|---|
| 链路选择器 | 自动（build） | 请求链路 |
| 需求 | 红方 2 架战斗机…蓝方 1 架战斗机接近，仿真 120 秒 | — |
| 结论 / 链路 | passed / 部署态（laydown） | 自动路由命中纯部署，报告如实记录 |
| 平台数量 | 2 | `red_fighter`（count=2）与 `blue_fighter`（count=1）两条平台条目，不是 3 个实例 |
| 事件证据 | 探测 4、发射 0、命中 0、毁伤 0、干扰 0、通信 120 | 需求只要求接近与巡逻，没有开火 |
| 战术行为 | 未启用 / 0 条规则 | 未选择自由片段，也没有受控战术词 |
| 纯净度 | 未启用 | 未勾选 P0 |
| 能力边界 | 不支持 0 / 近似 0 / 共 0 项 | 本次需求没有触发能力扫描项 |
| 显式告警 / 兜底 / 问题码 | 无 | 干净通过 |
| 尝试轮数 | 1 | 未触发修复环 |
| 检查项 | 19 项全通过 | 仿真时长、阵营、数量、域、装备、探测、通信、海陆、间距、构件链接、运行健康等 |

状态栏 `完成：passed（22.1s）` 中的耗时是本次端到端墙钟时间（解析 + 渲染 + mission + 验收）。

## 10. 常见误读

| 误读 | 正确读法 |
|---|---|
| 「平台数量 2」= 场上有 2 个平台实体 | 是 `Laydown` 平台**条目**数；实例数要把 `count`、波次、编组展开后计算，去看 `main.txt` 的 `platform` 段 |
| 顶部选「自动」，摘要却写「部署态」 | 自动只是路由入口，报告写实际落到的链路 |
| 「mission 通过」= 想定合格 | mission 只说明语法与运行成功；合格与否看「结论」与「检查项」 |
| 「能力边界 0 项」= 没有边界 | 0 项表示本次需求没有命中能力扫描词；边界清单仍在 `Doc/当前能力边界.md` |
| 「通信 120」= 120 条平台 | 是 `events.evt` 里通信类事件的条数 |
| 「默认兜底」= 失败 | 兜底可以通过，但说明需求没有点名型号，结果按角色类别生成 |
| 「降级说明 无」与「行为层 无行为」 | 新版双模式下不再做 P0 纯净度拦截；历史报告如含 `purity` 字段则按「历史纯净度记录」只读展示 |
| 「未映射 0 条」= 行为全支持 | 只表示没有残留的战术子句；具体规则是否近似看「战术行为」页的 resolution |

## 11. 与 CLI 的对应关系

| GUI | CLI | 是否跑 mission |
|---|---|---|
| 纯态势必达（`laydown`）× 单文件/蓝图 | `afsim_lg.cli laydown "<需求>" [--format single\|blueprint]` | 是 |
| 战术行为（`tactic`）× 单文件/蓝图 | `afsim_lg.cli tactic "<需求>" [--format single\|blueprint] [--strict]`（`build` 为别名） | 是 |
| 三层蓝图快捷入口 | `afsim_lg.cli blueprint "<需求>" [--customer X.json]` | 是 |
| 用选中资产生成基线 | `afsim_lg.cli asset --ids … --names …` | 否（只渲染） |
| 最近运行载入 | 直接读 `manifest.json` / `asset_report.json` | 否 |

GUI 不新增业务判断；报告字段与 CLI 输出、`manifest.json` 完全同源。
