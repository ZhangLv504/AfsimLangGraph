# 阶段 47 R3：归一化 Pass 改读 RequirementSpec

## 目标

把归一化管线的语义输入从需求原文切换为结构化 `RequirementSpec`，消除“每个 Pass 各自重新解析中文”的隐式契约，同时保持 36 个 Pass 的顺序、部署产物和能力边界不变。

## 改动

### R3.0 抽取层独立与 Spec 补洞（`2e679d96`）

- 新增 `domain/requirement/raw.py`、`vocab.py`，抽取层不再反向依赖 `domain.rules`。
- 补齐指挥节点、战术侧别/槽位/高度抑制、相对运动、区域坐标、转向延时、绕飞净空等事实。
- 新增 import-linter 契约：需求抽取层不得依赖领域规则。

### R3.1 Pipeline 与 quantities（`c45f455d`）

- `Pass.run` 统一为 `(Laydown, RequirementSpec)`，`run_pass`、`run_pipeline`、`_normalize` 同步改读 Spec。
- `deploy` 每次进入解析的部署只抽取一次 Spec，解析、归一化、修复和验收复用同一实例；非硬拦需求抽取失败显式终止，不回退原文。
- 数量、侧别、指挥节点和总数提示改读 `spec.units/sides/organization`。
- `scripts/audit_idempotent.py` 与模型端口对比脚本同步迁移。

### R3.2 equipment（`f32f9769`）

- 机型、装备裁剪、火力、否定、武器参数和间接射程改读 `spec.units/equipment/weapon_params`。
- 火力事实补齐逐小句归因和结构化上下文，规则不再读取事实原文。

### R3.3 organization（`81d64254`）

- 编制展开改读 `spec.organization`，保留平台合并、补建、数量和 `org_*` 字段逻辑。
- 混编事实继续只用于能力边界拦截，不展开成平台。

### R3.4 orbit（`9bdcfaf1`）

- 星下点、圆/椭圆轨道、GEO、TLE 和变轨改读 `spec.orbit`。
- 补齐 GEO、纯 TLE 和偏心率抽取门槛。

### R3.5 timing（`ca5d87ad`）

- 波次、基础速度和定时变速改读 `spec.timing/motion`。
- 波次裁补、入场时刻、速度换算和显示文案随结构化事实固化。

### R3.6 geometry（`9c9601f8`）

- 位置、相对关系、航向、转向、巡逻、绕飞和交战几何改读 `spec.positions/relations/motion/equipment`。
- `parse.py` 的相对关系清理、锚点环修复和漏平台补全同步改读 Spec。
- 区域坐标只用于补位；`compare_spec.py` 的位置指标只统计 `kind=point`。

### R3.7 tactics 与门禁（`63f200c5`）

- 新增 `domain/rules/tactics.py`，长僚槽位和低空剖面改读 `spec.tactics`。
- 删除 Pipeline 最后一个原文适配器；`SEED_FIELDS` 不再包含 `spec.raw`。
- 能力硬拦调整为先于 Spec 抽取，避免空间站等边界外需求因单位抽取失败丢失 unsupported 理由。
- gold 复跑中修复两条装备回归：否定装备不再被二次抽成正例；自行高炮不再被误当成开火命令。
- 新增 `tests/test_rules_no_raw_text.py`：
  - 全局禁止规则层访问 `spec.raw` 与事实原文字段；
  - 从 Pipeline 实际绑定函数出发扫描调用图，禁止生产函数接收需求原文或执行原文正则；
  - 仅白名单 `platform.name` 剥序号的一次 `re.sub`。
- legacy 原文 helper 保留用于 `AFSIM_CHECKS=legacy` 和对照测试，但与 Pipeline 调用图交集为 0。

## 验证

- `pytest -q`：**772 passed**（L1 742 / L2 24 / engine 6）。
- L2 黄金快照：**22 份一致，0 diff**；pytest golden **24 passed**。
- 归一化幂等审计：**814/814**。
- import-linter：**4 kept / 0 broken**。
- AST 门禁：36 个 Pass、30 个绑定根、86 个生产可达函数，问题 **0**。
- Spec 135 条对比：entities 100.00%/99.15%，positions 67.86%/64.41%，duration 98.52%/98.52%，sides 100%/100%；`r1_metrics_passed=True`。
- L3 真引擎回归：装备修复前 **25/25**，报告 `workspace/regressions/r3-final-2/report.md`；装备修复后未重跑 L3。首次为 24/25，失败用例 `laydown-radar-jam` 单例复跑通过，完整复跑全绿；失败原因是模型把 `ew_aircraft` 写成未目录角色 `electronic_warfare`，不是 R3 规则回归。
- gold 全量：**未跑完**。全量运行在 128/135 时达到 30 分钟上限被停止，分批第 1 批随后由用户中断；按用户要求改为受影响子集验收。
- gold 受影响子集：44 条，3 批合并报告 `workspace/nlu/r3-affected-summary/report.json`。supported **35/39**；4 个失败为 g06/g122 既有模型航向/变速问题，以及 g132/g133 在预 R3 基线上同模型也失败的行为问题；approximated 4 条全部报告，unsupported 1 条无静默通过，supported 项覆盖率 **0.996**。

## 边界

- 不增加、删除、合并或重排 Pass；当前锁定 **36 个**。
- 不改 `Laydown` schema、渲染器、能力扫描或任何 `support_level`。
- 不改提示词、模型后端、行为编译器和黄金语料。
- `AFSIM_CHECKS=legacy` 仍可回退原文验收；R3 不新增 `AFSIM_NORMALIZE` 双管线开关。
- `经典装备.md` 未跟踪文件未纳入本切片。

## 回退

R3.0–R3.7 按批提交，可逐批 `git revert`。Spec 模型变更为纯加法，不涉及持久数据迁移。

## 提交

- R3.0：`2e679d96`
- R3.1：`c45f455d`
- R3.2：`f32f9769`
- R3.3：`81d64254`
- R3.4：`9bdcfaf1`
- R3.5：`ca5d87ad`
- R3.6：`9c9601f8`
- R3.7：`63f200c5`

## 附录：`架构.md` R3 增量 diff

以下 diff 由用户合入；本切片未直接修改 `架构.md`。

```diff
--- a/架构.md
+++ b/架构.md
@@ -55,7 +55,7 @@
 │  │  ├─ schema.py              Laydown / PlatformSpec / Waypoint 结构定义
 │  │  ├─ render.py              单文件确定性渲染：mover、传感器、干扰、数据链、火力
 │  │  ├─ build.py               解析→归一化→渲染→静态检查→mission→验收→修复
-│  │  ├─ pipeline.py            35 个显式 Pass、顺序校验、DecisionLog 与幂等审计
+│  │  ├─ pipeline.py            36 个显式 Pass、(Laydown, RequirementSpec) 签名、DecisionLog 与幂等审计
 │  │  ├─ behavior.py            行为片段生成、平台名与 API 白名单校验
 │  │  ├─ capability.py          需求能力边界扫描：硬拦/软拦/近似
 │  │  ├─ organization.py        营—连—车、旅—团编制展开与指挥链
@@ -116,8 +116,8 @@
 |---|---|---|
 | `afsim_lg/` | 唯一业务代码包 | `pyproject.toml` 声明 core/rag/dev 依赖与 `afsim-lg` 入口；也可直接用 `.venv` 解释器运行 `python -m afsim_lg.cli` |
 | `afsim_lg/acceptance/` | 公共验收层 | 契约检查、事件证据与功能/需求/几何/时序检查；由部署态和蓝图链路共用 |
-| `afsim_lg/domain/requirement.py` | 影子需求事实层 | 只保存原文单位、数量与代码定位的 `SourceRef`；不参与部署决策。`AFSIM_REQUIREMENT_SPEC=shadow` 时额外写 `requirement_spec.json`，默认 `off` |
-| `afsim_lg/domain/rules/` | 确定性部署规则 | `quantities`、`geometry`、`organization`、`equipment`、`orbit`、`timing` 六层；由 `build._normalize` 按固定顺序调用，不依赖 AFSIM、RAG 或蓝图基础设施 |
+| `afsim_lg/domain/requirement/` | 需求事实层 | 14 类带 `SourceRef` 的结构化事实；部署、归一化与验收共用。`AFSIM_REQUIREMENT_SPEC=shadow` 只控制额外落盘 |
+| `afsim_lg/domain/rules/` | 确定性部署规则 | `quantities`、`equipment`、`organization`、`orbit`、`timing`、`geometry`、`tactics`；Pipeline 只读 `RequirementSpec`，AST 门禁禁止生产调用链读取原文 |
 | `afsim_lg/ports/`、`afsim_lg/adapters/models/` | 模型端口与适配器 | `parse_laydown` 与 `generate_behavior` 只依赖 `ModelGateway`；Ollama 按能力传 JSON Schema 或 `json`；`AFSIM_MODEL=legacy` 可直调旧 `chat()`，FakeGateway 供离线回放 |
 | `afsim_lg/laydown/` | 部署态主线 | `schema` 定义结构、`render` 确定性拼单文件工程、`build` 跑解析/归一化/验收/修复、`behavior` 只写片段、`roles` 与 `platforms` 是两级目录 |
 | `afsim_lg/blueprint/` | 三层装配（并行） | `catalog` 生成具名组件、`compose` 装配 globals/components/main、`customer` 处理客户覆盖；验收完全复用 `laydown.deploy` |
@@ -176,7 +176,7 @@
 | 能力边界 | `capability.scan` 识别编制、火力、空间轨道、声呐、区域尺寸、队形、否定与指代等边界；结果写 `capabilities.json` 与 `manifest.capabilities`（含 `blocking{hard,soft}`） | 硬拦在解析前直接失败；软拦继续生成但整体记 `unsupported`；`approximated` 生成后追加能力边界检查并判失败；三者都不进入修复轮。具体范围以 `Doc/当前能力边界.md` 为准 |
 | 解析 | `LAYDOWN_SYSTEM` 只让模型输出部署结构 JSON；`_sanitize_payload` 清掉 `weapon_quantity/range: 0` 与非字符串 `model`；`_merge_duplicate_names` 处理同名声明；`Laydown.model_validate` 做结构校验；`_semantic_problem` 检查阵营、平台名重复、锚点顺序、`0,0` 占位、数量少给、角色与机型是否被认领 | 带错误重试，最多 3 次；仍失败则降级为空部署并写 `parse_error`，随即判 `failed` |
 | 数量核对 | 「需求数量」比总量、只查少给；「需求数量（分方）」从需求抽取「N 架/艘/辆/台/部/门 + 角色」，逐（阵营, 角色）比对，多给与少给都判失败 | 分方失败会触发一次结构修复；抽取不到明确写法时不产生检查项 |
-| 归一化 | `_normalize` 按手写固定顺序执行身份合并、编制展开、数量/装备/火力、轨道、波次、几何、航向、转向、巡逻、绕飞、避陆与速度等规则；所有改动写入 `auto_notes` | 不做失败处理，只留痕；对应「结构归一化」检查项。阶段 44 S5/S6 才进行规则分层与 pass 契约化 |
+| 归一化 | `_normalize(laydown, spec)` 通过 36 个显式 Pass 按固定顺序执行身份合并、编制、数量、装备、轨道、波次、几何与战术规则；所有改动写入 `auto_notes` 和 `decisions.json` | 只读 `RequirementSpec`；抽取失败显式终止，不回退原文 |
 | 契约 | `_contract_of()` 由部署结构推导，不调模型；当前不生成按方 expectations | — |
 | 渲染 | 单文件链路 `render()` 按 `side × domain × 机型 × 装备组合 × 火力参数` 复用 `platform_type`；mover 由 `mover_of()` 决定，角色可覆盖域默认（直升机 `WSF_ROTORCRAFT_MOVER`、固定站点 `WSF_GROUND_MOVER`）；蓝图链路 `compose()` 装配 globals/components/main，组件名带参数指纹 | 渲染器 bug，须改代码而不是回灌模型 |
 | 行为层 | 模型只写 `edit platform` 片段；校验平台名（含多平台实例名）、`PLATFORM.Xxx()` 与变量方法白名单、禁止重写工程；通过后插到 `event_output` 之前 | 片段不合规重试 3 次，仍失败则「行为片段」检查项记失败 |
@@ -364,13 +364,13 @@
 
 - `pytest.ini` 指定 `testpaths=tests`、`pythonpath=.`，从收集范围排除 `afsim2.9en`、`afsim-tools`、`data`、`workspace`、`.venv`，并登记 `golden` / `engine` 标记。
 - 20 个测试文件覆盖：契约归一化/降级、evt 解析、静态检查、报错提取与检索、确定性检查、部署态渲染与需求检查、行为片段校验、模型端口与 JSON Schema 能力分支、影子 RequirementSpec 来源定位与数量对比、机型目录、蓝图组件与客户覆盖、导弹探针、能力边界扫描、可选依赖门禁、分层契约、回归报告、固定输入快照与真实 `mission.exe` 用例；找不到引擎时相关用例跳过。
-- 当前基线：`pytest --collect-only -q` 收集 **364 项**；L1 **336 passed**、L2 **24 passed**、全量 **364 passed**。L2 用 22 份回归 `laydown.json` 固定比较渲染正文、静态检查、契约与确定性检查项，不调用模型或引擎。
+- 当前基线：`pytest --collect-only -q` 收集 **772 项**；L1 **742 passed**、L2 **24 passed**、engine **6 passed**。L2 用 22 份回归 `laydown.json` 固定比较渲染正文、静态检查、契约与确定性检查项，不调用模型或引擎。
 - S3 模型端口：`structured` 返回 JSON 对象，字段清洗、Pydantic 校验与三次重试仍在 `parse_laydown`；`text` 服务行为片段。当前结构化默认使用普通 JSON，原生 Schema 仅由 `AFSIM_NATIVE_JSON_SCHEMA=1` 显式启用。`compare_model_port.py` 用同一批旧原始输出回放做逐字段等价核对，`--live` 只作原生 Schema 冒烟。
 - S4 影子需求事实：`compare_spec.py` 处理 124 条 gold，110 条有人工实体数量的用例按“阵营+角色+型号”约束评估，14 条无实体标注只作现有规则对照；spec 不补默认 1、不推导编制总数，`ref` 与 `side_ref` 显式绑定原文，比较器才把“每连 N 辆”换算成现有规则总数。2026-11-27 为 106/110（96.36%），待人工归因 0。
 - L2 更新入口：`python scripts/update_golden.py` 只核对；确认是有意变更后才加 `--write`。初次采集命令为 `python scripts/update_golden.py --from-report workspace/regressions/20261127-005722/report.json --write`。
 - 部署态回归历史基线：`workspace/regressions/20261127-005722` → **22/22**（laydown 20 + behavior 1 + blueprint 1），253 s。
 - S5 当前回归：默认普通 JSON `20261127-160735` **22/22**（268.9 s）。A/B `20261127-154521-gateway-ab` 定位原生 Schema 对 UAV/ARM 稳定省略 `route`（各 3/3），普通 JSON 与 legacy 为 0/9，因此默认已切到普通 JSON，原生 Schema 保留为显式可选。
-- S6 管线契约：35 个显式 Pass 冻结归一化顺序，`decisions.json` 记录逐 pass 变更路径与 note；幂等审计 `20261127-164842-idempotent` 为 **792/792**。默认路径 L3 `20261127-164909` **22/22**（274.8 s）。
+- S6/R3 管线契约：36 个显式 Pass 冻结归一化顺序并只读 `RequirementSpec`，`decisions.json` 记录逐 pass 变更路径与 note；幂等审计为 **814/814**。
 - S7 错误模型：失败检查双写 `code + path`，`RetryPolicy` 区分 repair/skip/abort；20 条已知失败分类 **20/20**，渲染类零回灌。默认路径 L3 `20261127-175813` **22/22**（282.7 s），修复轮数 0，平均 attempts 1.0。
 - gold 共 **124 条**（100 supported / 8 approximated / 16 unsupported）；2026-11-27 已完成全量复跑 **124/124**：supported 首次全项通过 **100/100**、pass@1 **100/100**、supported 项覆盖率 **1.0**；approximated 未报告 **0**，unsupported 静默通过 **0**，无 flaky / failed-at-k。报告：`workspace/nlu/20261127-101554/report.md`。
 
@@ -383,8 +383,8 @@
 
 **需求与规则**
 
-- 模型直接产出 `Laydown`；影子 `RequirementSpec` 只保存原文事实，默认关闭且不参与部署决策。需求原文仍由能力扫描、归一化规则和验收检查分别读取。
-- 归一化规则已按数量、几何、编制、装备、轨道、时间迁入 `domain/rules/`；`laydown/pipeline.py` 用 35 个显式 `Pass` 冻结顺序，IDENTITY 前导，`validate_pipeline` 在导入期校验依赖。每次归一化写 `decisions.json`，CLI `--explain` 可查看逐 pass 变更路径与 note。
+- 模型直接产出 `Laydown`；能力硬拦先于 `RequirementSpec` 抽取，进入解析后只抽取一次并供解析预处理、归一化与验收共用。能力扫描仍读原文，留待 R4。
+- 归一化规则已按数量、装备、编制、轨道、时间、几何、战术迁入 `domain/rules/`；`laydown/pipeline.py` 用 36 个显式 `Pass` 冻结顺序，IDENTITY 前导，`validate_pipeline` 在导入期校验依赖。AST 门禁保证 Pipeline 调用图不读取需求原文。
 - `Laydown` 仍是唯一场景事实源；阶段 44 明确不拆 `relationships` / `behaviors`、不重命名 `Laydown`。
 
 **验收与修复**
@@ -398,4 +398,4 @@
 - 主链是轻量单进程 CLI，不依赖 LangGraph、外部编排服务或 checkpoint。
 - Chroma 是可选依赖，只服务行为片段的语法参考；检索失败退化为空参考，不阻断生成。
 - AFSIM 校验依赖 Windows 的 `mission.exe`；核心代码通过 `pyproject.toml` 声明 core/rag/dev 依赖。
-- 阶段 44 已完成 S0′/S1′/S2/S3/S4/S5/S6/S7；默认结构化路径为普通 JSON，35 个显式 Pass、`decisions.json` 与稳定错误码修复分流已落地，L3 22/22，下一片是 S8 契约收敛与 schema 版本。
+- 阶段 44–47 已完成 S0′–S10、GUI 第一切片、受控战术行为闭环和 R3 归一化改读 Spec；默认结构化路径为普通 JSON，36 个显式 Pass 只读 `RequirementSpec`，下一片是 R4 能力扫描改读 Spec。
```
