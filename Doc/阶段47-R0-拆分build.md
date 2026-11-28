# 阶段 47 R0：纯搬移拆分 `laydown/build.py`

## 目标

把部署态主编排文件按职责拆开，为 R2 替换验收输入和 R5 替换渲染建立清晰边界；保持函数签名、运行行为、旧 import 与 monkeypatch 替换点不变。

## 改动

- 新增 `afsim_lg/laydown/parse.py`：`LAYDOWN_SYSTEM`、模型输出清洗、同名/同坐标声明合并、`parse_laydown`、`_semantic_problem`、受控行为抽取。
- 新增 `afsim_lg/laydown/normalize.py`：`_normalize`、`_decisions`、`_write_decisions`。
- 新增 `afsim_lg/laydown/repair.py`：修复提示词、`REPAIR_BUDGET`、失败摘要、块级补丁与整份重写。
- 新增 `afsim_lg/acceptance/requirement_checks.py`：需求数量、编制、装备与变速检查。
- 新增 `afsim_lg/acceptance/geometry_checks.py`：几何与海陆位置检查。
- 新增 `afsim_lg/acceptance/function_checks.py`：装备功能、效果、卫星、通信链路与干扰阈值。
- 新增 `afsim_lg/acceptance/sequence_checks.py`：行为片段与事件顺序检查。
- `afsim_lg/laydown/build.py`：保留 `deploy`、`_attempt`、运行目录与落盘编排，以及全部旧模块导出的兼容 re-export；行数 **3144 → 820**。
- 兼容处理：`_check` 复用 `acceptance.checks._check`；`parse_laydown` 调用时通过 `build.get_gateway` / `build._normalize`、`_repair_laydown` 通过 `build.chat` 保持既有测试/脚本的 monkeypatch 替换点。

## 验证

- AST 搬移核对：**54 个定义/常量一致，0 mismatch**；`parse_laydown` 与 `_repair_laydown` 仅增加局部 `build` 导入，并分别把 `get_gateway` / `_normalize` / `chat` 调用改为 `build` 属性查找，其余 AST 一致。
- 旧 `build.py` 顶层绑定核对：**missing_build_bindings=[]**。
- `build.py` 行数：**820 ≤ 900**。
- `pytest -q`：**605 passed in 5.45s**。
- L2 黄金快照：**22 份快照全部一致，0 diff**；pytest 中 L2 **24 passed**。
- 归一化幂等审计：**814/814**（`workspace/nlu/20261129-012445-idempotent/report.md`）。
- import-linter：**2 kept / 0 broken**。
- L3 部署态回归：**25/25**（laydown 20 / laydown+behavior 4 / blueprint 1），293.9 s；报告 `workspace/regressions/20261129-012502/report.md`。

## 边界

- 本 slice 只做模块搬移与兼容绑定，不改变归一化顺序、验收口径、提示词内容、能力边界或 `Laydown` schema。
- `build.py` 仍保留规则函数的兼容导出；这些导出供现有测试与脚本使用，不代表新代码应继续从 `build` 取内部实现。
- `架构.md` 仍由用户维护，本 slice 只提供增量 diff，未直接修改。
- 未重跑全量 NLU；L3 与现有 605 项测试覆盖本次搬移范围。

## 回退

本次代码改动可通过 `git revert <R0 提交号>` 回退；未修改 `架构.md`，无需额外恢复。

## 提交

- R0 拆分：`d9814684`。
- 提交号回填提交：见 `git log`。

## 附录：`架构.md` R0 增量 diff

先保存下方 diff 为 `.patch` 文件，再执行 `git apply --check <文件>` 与 `git apply <文件>`。本次已用 `workspace/tmp/r0-architecture.diff` 校验通过。

```diff
--- a/架构.md
+++ b/架构.md
@@ -39,7 +39,11 @@
 │  ├─ router.py                 需求路由：纯态势 or 态势 + 行为片段
 │  ├─ missile_probe.py          受控场景测导弹末端精度（PCA / 命中 / 毁伤）
 │  ├─ acceptance/
-│  │  └─ checks.py              契约检查、事件证据与多层验收
+│  │  ├─ checks.py              契约检查、事件证据与多层验收
+│  │  ├─ requirement_checks.py  需求数量、编制、装备与变速检查
+│  │  ├─ geometry_checks.py     部署几何与海陆位置检查
+│  │  ├─ function_checks.py     装备功能、效果与通信链路检查
+│  │  └─ sequence_checks.py     行为片段与需求事件顺序检查
 │  ├─ issues.py                 稳定错误码、路径与 RetryPolicy 修复分流
 │  ├─ domain/
 │  │  ├─ requirement.py          影子需求事实：原文单位、数量与代码定位来源
@@ -54,7 +58,10 @@
 │  ├─ laydown/                  部署态模板链路（主线）
 │  │  ├─ schema.py              Laydown / PlatformSpec / Waypoint 结构定义
 │  │  ├─ render.py              单文件确定性渲染：mover、传感器、干扰、数据链、火力
-│  │  ├─ build.py               解析→归一化→渲染→静态检查→mission→验收→修复
+│  │  ├─ build.py               部署编排、单次尝试、落盘与兼容导出
+│  │  ├─ parse.py               模型输出清洗、语义校验与受控行为抽取
+│  │  ├─ normalize.py           归一化入口与决策留痕
+│  │  ├─ repair.py              失败摘要、块级补丁与整份重写
 │  │  ├─ pipeline.py            35 个显式 Pass、顺序校验、DecisionLog 与幂等审计
 │  │  ├─ behavior.py            行为片段生成、平台名与 API 白名单校验
 │  │  ├─ capability.py          需求能力边界扫描：硬拦/软拦/近似
@@ -117,7 +124,7 @@
 | `afsim_lg/domain/requirement.py` | 影子需求事实层 | 只保存原文单位、数量与代码定位的 `SourceRef`；不参与部署决策。`AFSIM_REQUIREMENT_SPEC=shadow` 时额外写 `requirement_spec.json`，默认 `off` |
 | `afsim_lg/domain/rules/` | 确定性部署规则 | `quantities`、`geometry`、`organization`、`equipment`、`orbit`、`timing` 六层；由 `build._normalize` 按固定顺序调用，不依赖 AFSIM、RAG 或蓝图基础设施 |
 | `afsim_lg/ports/`、`afsim_lg/adapters/models/` | 模型端口与适配器 | `parse_laydown` 与 `generate_behavior` 只依赖 `ModelGateway`；Ollama 按能力传 JSON Schema 或 `json`，`AFSIM_MODEL=legacy` 可直调旧 `chat()`，FakeGateway 供离线回放 |
-| `afsim_lg/laydown/` | 部署态主线 | `schema` 定义结构、`render` 确定性拼单文件工程、`build` 跑解析/归一化/验收/修复、`behavior` 只写片段、`roles` 与 `platforms` 是两级目录 |
+| `afsim_lg/laydown/` | 部署态主线 | `schema` 定义结构、`render` 确定性拼单文件工程、`build` 负责编排与单次尝试，`parse`/`normalize`/`repair` 分担解析、归一化与修复，`behavior_compiler` 优先编译受控行为，`roles` 与 `platforms` 是两级目录 |
 | `afsim_lg/blueprint/` | 三层装配（并行） | `catalog` 生成具名组件、`compose` 装配 globals/components/main、`customer` 处理客户覆盖；验收完全复用 `laydown.deploy` |
 | `afsim_lg/router.py` | 需求路由 | 5 组正则匹配时序/条件语义，返回 `laydown` 或 `laydown+behavior` 与可读理由；结果进 `build` 摘要的 `route` |
 | `afsim_lg/missile_probe.py` | 导弹探针 | 固定几何的受控场景，量末段 PCA、命中与毁伤；模板参数改动后用它判断是退化还是几何变化 |

```
