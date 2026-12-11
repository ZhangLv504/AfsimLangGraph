# 阶段 42：主线接进 LangGraph（设计稿）

> 状态：**历史设计稿，全部 LangGraph 迁移路线取消（2026-11-27）**。阶段 44 v2 明确当前主线保留普通 Python 编排；
> 本文仅保留当时的诊断与备选参考，不再作为施工依据。§3.7 失败分类已由 `阶段44` §5.3 的错误码取代。
> 现行方案见 `Doc/历史/阶段44-轻量化最终方案.md`。
>
> 原文说明（保留）：承接 `架构.md` §1 的自述：
> 「部署态链路是顺序函数（`laydown/build.py: deploy`），不使用图」。
> 本文回答三个问题：现状为什么这样、该不该改、怎么改而不破坏现有验收。

---

## 一、结论先行

1. **LangGraph 没有失效，只是只覆盖了对照链路。** 主线并不"拒绝"图——`laydown/build.py:24`
   就在 `from afsim_lg.graph.checks import evaluate`。图的**验收层**早已被主线吞下，
   缺的只是**编排层**。所以 `graph/` 今天的真实身份是「验收库 + 遗留编排」。
2. **融不进去的技术根因是状态契约不一致。** 图的状态是 `MainState`（`graph/state.py:6`，
   TypedDict 里放工程全文 `files`），主线的真实状态是 `Laydown`（pydantic，30+ 字段，
   嵌套 route/relative/org_*）。前者存"代码"，后者存"部署语义"，互相塞不进去。
3. **融合方式是"图包管线"，不是"图重写管线"。** 7 个薄壳节点，节点内部调现有函数；
   `Laydown` 与工程正文落盘，state 只放指针与判定。checkpoint 保持 KB 级。
4. **硬约束：LLM 调用点数量一个不增。** 主线做到 gold 96/99 靠的是把 LLM 压到
   `parse_laydown`（1 处）与 `_repair_laydown`（1 处）；老链路切成 generate/assess/fix
   三个 LLM 节点，波动被放大到 1–2/5。图只决定"何时调、失败往哪走"。
5. **三期推进**：等价迁移（可开关回退）→ 分类路由 + resume + stream → 并行与子图。
   期 1 不改任何输出，风险为零。

---

## 二、现状测绘

### 2.1 三条链路的编排形态

| 链路 | 入口 | 编排 | 规模 | 效果 |
|---|---|---|---|---|
| `run`（对照） | `graph/build.py:14 build_graph` | **LangGraph**，8 节点 / 3 条件边 / SqliteSaver | `nodes.py` 1424 行 | 1–2/5 |
| `laydown` / `build`（主线） | `laydown/build.py:5299 deploy` | 顺序函数 + for 回环 | `build.py` 6312 行 | gold 96/99 |
| `blueprint`（并行） | `blueprint/__init__.py:86 deploy_blueprint` | 复用 `deploy`，只换 `render_fn` | `compose.py` 383 行 | 与单文件逐项一致 |

### 2.2 图的真实使用面

| 能力 | 是否使用 | 证据 |
|---|---|---|
| `StateGraph` + 编译 | 是 | `graph/build.py:23-57` |
| 条件边 | 是（3 组） | `:37`、`:45`、`:51` |
| SqliteSaver 持久化 | 是 | `:86` |
| `thread_id = run_id` | 是 | `:90` |
| 子图 / 并行分支 | 否 | 全项目无 `add_node` 之外的注册 |
| `interrupt`（人工介入） | 否 | grep 无 |
| `stream`（逐节点进度） | 否 | 只有 `invoke` |
| `store` / 长期记忆 | 否 | RAG 走 Chroma，与图无关 |

已装版本：`langgraph 1.2.22` / `langgraph-checkpoint 4.3.2` /
`langgraph-checkpoint-sqlite 3.1.3`；`Runtime`、`context=`、`interrupt`、`Command`
均已实测可导入。

### 2.3 为什么没融进来（四层，从浅到深）

| 层 | 原因 | 证据 |
|---|---|---|
| 形态 | 主线是"确定性 DAG + 固定预算回环"，`deploy` 里的 for 就是全部控制流；图三件套里只有最便宜的条件跳转有兑现对象 | `deploy:5423` 的 `for round_no in range(1, REPAIR_BUDGET+1)` |
| 状态契约 | `MainState` 存工程全文，`Laydown` 是领域对象；checkpoint 要么装不下，要么序列化后与领域脱节 | `graph/state.py:31 files: dict[str,str]` |
| 模型能力 | 7B + 8k ctx 下 LLM 节点越少越稳；主线只留 2 个 LLM 调用点 | 老链路 3 个 LLM 节点 → 1–2/5 |
| 历史 | 阶段 1 用图起家，阶段 8 切部署态后验收层被复用、编排层没跟 | `架构.md` §1 自述 |

### 2.4 手写循环里已经出现的"半个图"

这不是类比，是逐项对应——说明迁移是"显式化"，不是"另起一套"：

| 现在的写法 | 位置 | 图里的对应物 |
|---|---|---|
| `for round_no in range(1, REPAIR_BUDGET+1)` | `deploy:5423` | 条件边回环 |
| `if parse_error or attempt["passed"] or not _repair_worthy(attempt): break` | `:5426` | `route_after_accept` |
| `laydown.attemptN.json` / `main.attemptN.txt` 留痕 | `:5441-5447` | checkpoint |
| `repairs: list[dict]` 逐轮记账 | `:5429-5461` | state 字段 |
| `if hard_unsupported:` 不调模型直接失败 | `:5342` | 条件边 → `finalize` |
| `if not static_errors: run_mission` | `:5225` | 节点内短路（不是独立节点，见 §3.3） |

---

## 三、目标架构

### 3.1 依赖方向

```text
今天：  laydown/build.py ──import──► graph/checks.py     （领域层依赖编排层，反向）
目标：  pipeline/ ──import──► laydown/{build,render,schema} + graph/checks.py
        laydown/build.py 的 deploy 只在函数内延迟 import pipeline（避免模块级环）
```

`pipeline/` 只做编排：选节点、判路由、存指针。它不实现任何几何、渲染、检查规则。

### 3.2 主图（7 节点）

```text
START → capability_gate ─(hard)──────────────────────────────► finalize(failed)
             │pass / soft / approximated
             ▼
           parse ─(parse_error 且无平台且非 soft)────────────► finalize(failed)
             │
             ▼
           render ──► mission ──► accept ─(passed)──────────► finalize(passed)
             ▲                        │(failed)
             │                        ▼
             └──── repair ◄──── classify(failure_class)
                                      │
                                      └(render/预算尽/不值得修)──► finalize(failed)
```

| 节点 | 输入 | 行为 | 输出到 state | 复用 | LLM |
|---|---|---|---|---|---|
| `capability_gate` | `requirement` | 能力边界扫描；硬拦即终止 | `capability`、`status` | `capability.scan` | 否 |
| `parse` | `requirement` | 解析 + 结构修正 + 语义门 + 归一化，作为一个原子步骤 | `laydown_path`、`parse_error` | `parse_laydown`（`build.py:4837`） | **是**（内部 3 次） |
| `render` | `laydown_path` | 渲染 / 蓝图装配 → 可选行为层 → 写盘 → 4 项静态检查 | `file_names`、`static_errors`、`behavior` | `render` / `compose` / `generate_behavior` | 是（仅 `with_behavior`） |
| `mission` | `static_errors`、`run_dir` | 无静态错误才跑引擎；定位 evt 并压出时间线 | `mission`、`evt_path`、`timeline` | `run_mission`、`find_evt`、`_event_timeline` | 否 |
| `accept` | `file_names`、`mission`、`evt_path`、`laydown_path` | 契约 + 十余组检查 → `verdict` + `failure_class`；`evt` 在此重解析 | `verdict`、`failure_class`、`checks_path`、`evidence_path` | `evaluate` + 全部 `_*_checks` + `parse_evt` | 否 |
| `repair` | `failure_class`、`laydown_path` | 按类别选补丁 / 整份 / 摆位策略；留痕 attemptN | `laydown_path`、`repair_round`、`repairs` | `_repair_laydown`（`:5110`） | **是**（1 次） |
| `finalize` | 全部摘要 | 组装 report（字段与现在一一对应）→ 写 `manifest.json` | `manifest_path`、`status` | 现有 report 组装段（`:5464-5492`） | 否 |

### 3.3 为什么是 7 个节点，而不是直觉上的 9 个（代码复核记录）

初版设计画了 `normalize` 与 `static_gate` 两个独立节点，复核后**都合并回去**：

1. **`normalize` 并入 `parse`**：`parse_laydown:4885` 在返回前已经调用
   `_normalize(laydown, requirement)`（35 个步骤调用）。单独设节点会重复执行一遍，
   而重复执行不是幂等的——`_nudge_route_off_land`、`_avoid_formation_overlap` 会
   在已修正的几何上再推一次，产物与现在不等价。
2. **`static_gate` 并入 `render`**：静态检查失败时，`_attempt` **并不跳过**验收——
   `mission` 只是被记成 `{"ok": False, "errors": static_errors}`（`:5223`），
   后面 `evaluate` 与十余组检查照算（`:5241` 起）。若把静态检查做成真短路，
   `manifest.checks` 会少掉一整段，与现在的报告不等价。

**判据**：节点边界必须落在"产物边界"上，而不是"函数边界"上。

### 3.4 状态契约

```python
"""pipeline/state.py —— 图的唯一状态定义。

只放指针、摘要与判定；Laydown 与工程正文落盘。所有值必须是 JSON 基础类型，
不放 Path / pydantic 对象 / 函数：checkpoint 用 JsonPlus 序列化，pydantic 版本
变化会让旧 checkpoint 反序列化失败。
"""

from typing import TypedDict


class ScenarioState(TypedDict, total=False):
    """单次生成在节点间传递的状态。"""

    # 契约版本：反序列化旧 checkpoint 时先看它，不匹配就拒绝恢复而不是硬读
    schema_version: int
    run_id: str
    requirement: str
    # laydown | blueprint；替代 deploy(render_fn=...) 的参数式分叉
    chain: str
    # laydown | laydown+behavior
    mode: str
    run_dir: str
    laydown_path: str
    # 文件名有序列表：正文落在 run_dir，accept 按此顺序读回拼文本。
    # 顺序影响 _files_text 的拼接结果，dict 顺序不能依赖磁盘枚举
    file_names: list[str]
    static_errors: list[str]
    capability: dict
    # 已完成的修复轮数；渲染次数 = repair_round + 1
    repair_round: int
    repair_budget: int
    parse_error: str
    # none | parse | semantic | physical | syntax | render | behavior | budget
    failure_class: str
    verdict: dict
    checks_path: str
    evidence_path: str
    timeline: str
    mission: dict
    behavior: dict
    repairs: list[dict]
    manifest_path: str
    status: str
```

约束三条：

- `verdict` 是 dict 不是 pydantic：`{"passed", "total", "ok_count", "failed": [{"name", "detail", "class"}]}`。
  `failed` 只放前 20 条，完整清单在 `checks_path`。
- `repairs` 用节点返回**完整列表**覆盖，不用 `Annotated[list, operator.add]`——
  恢复后重放同一节点不会重复追加。
- `mission.errors` 截断到 5 条，完整 stdout 在 `mission_stdout.log`。

预计单条 checkpoint < 8 KB（`Laydown` 本体 2–8 KB 不进 state）。

### 3.5 非序列化依赖的注入

`render_fn`、`check_patch`、`meta` 是函数与可变容器，**不能进 state**。用 1.x 的
`context` 注入，节点通过 `Runtime` 取：

```python
from dataclasses import dataclass, field
from typing import Callable

@dataclass
class PipelineDeps:
    render_fn: Callable[[Laydown], dict[str, str]] | None = None
    check_patch: Callable[[list[dict]], list[dict]] | None = None
    with_behavior: bool = False
    # 渲染器会把组件清单写进这个字典，报告需要拿到同一份引用，不能拷贝
    meta: dict = field(default_factory=dict)

result = graph.invoke(
    initial,
    config={"configurable": {"thread_id": f"{run_id}:main"}},
    context=deps,
)
```

节点签名统一为 `def parse_node(state: ScenarioState, runtime: Runtime[PipelineDeps]) -> dict`。
回退方案：`config["configurable"]["deps"]`（1.2 前的写法），两者都不进 checkpoint。

已实测（`langgraph 1.2.22`，最小示例）：`StateGraph(S, context_schema=Deps)` +
`Runtime[Deps]` + `invoke(context=Deps(...))` + 条件边回环 + `InMemorySaver`
组合通过，`runtime.context` 取值正确、回环计数正确。这条示例就是 `repair → render`
回环的原型。

### 3.6 落盘与 state 的分工

| 产物 | 位置 | 进 state 的只有 |
|---|---|---|
| 部署结构 | `laydown.json`、`laydown.attemptN.json` | 路径 |
| 工程正文 | `main.txt` / `components/*` / `behavior.txt` | `file_names` |
| 检查项全量 | `checks.json`（accept 写） | `verdict` 摘要 |
| 运行证据 | `evidence.json`（accept 写）、`mission_stdout.log` | `mission` 摘要 + 路径 |
| 报告 | `manifest.json` | `manifest_path` |
| 行为层描述 | `behavior.json` | `behavior` 摘要 |

`runner.run()` 的返回值即"读回 `manifest.json`"，与今天 `deploy()` 的返回字典同构——
这是期 1 等价性的基础。

### 3.7 失败分类

`classify_failure(attempt: dict, laydown: Laydown) -> str`，纯确定性、不读环境、不调模型，
必须能单测。

| class | 判定信号 | 路由 | LLM |
|---|---|---|---|
| `parse` | `parse_error` 非空且无平台（`:5381` 那条早退） | `repair(full)` | 是 |
| `semantic` | 检查名含「需求」/「编制」/「数量」/「装备」/「阵营」 | `repair(patch)` | 是 |
| `physical` | 检查名含「海陆」/「间距」/「几何」/「编队」/「速度」/「航向」/「轨道」 | `repair(patch, layout_hint)` | 是 |
| `syntax` | `mission.errors` 命中 `Undefined platform type` / `unknown command` / 静态引用错 | `repair(patch)` | 是 |
| `render` | 静态错误里出现"类型未定义"，但 `_semantic_problem(laydown)` 为空；或渲染抛异常 | **abort**（记 `repairs.skipped`，reason=渲染器缺陷） | 否 |
| `behavior` | 失败项名字全部以「行为」开头且 `mission.ok` | 期 2 先 finalize；期 3 走 behavior 子图 | 子图内 |
| `budget` | `repair_round >= repair_budget` | `finalize(failed)` | 否 |

按关键词而不是精确名匹配，是因为检查名多是 f-string 拼的（`f"{side} 编制"`、
`f"需求数量（{side}）"`），精确名会随文案改动失效。**「结构归一化」不参与分类**：
那条检查恒为 `ok=True`，只是留痕，不构成失败信号。

`render` 与 `syntax` 的区分是这一次新增的核心判断：**前者是代码缺陷，回灌模型只会
白烧两轮**；后者是模型给了错值，值得修。今天 `_repair_worthy`（`:5042`）是布尔，
分不出来。

### 3.8 路由表：与现有早退逐条对齐

期 1 的等价性靠这张表，不能漏一条：

| 现有代码 | 位置 | 图里的边 |
|---|---|---|
| 硬拦直接返回 failed report | `:5342-5378` | `capability_gate --hard--> finalize` |
| `parse_error` 且无平台且非软拦 → failed | `:5381` | `parse --parse_error&empty--> finalize` |
| `parse_error` 但有平台 → 继续渲染 | 同上（条件取反） | `parse --> render` |
| `approximated` → 追加检查、`passed=False`、不进修复 | `:5409-5413` + `:5424` | `accept` 内追加；`route_after_accept --approx--> finalize` |
| `soft` → 同上，`status=unsupported` | `:5415-5420` + `:5465-5468` | 同上，finalize 里判 `unsupported` |
| 修复轮 0–2，`_repair_worthy` 为假则停 | `:5423-5431` | `route_after_accept` + `route_after_repair` |

`status` 判定保持现有优先级（`:5464-5470`）：先判 `soft → unsupported`，
再判 `passed`。只有这一处允许 `status` 与 `mission.ok` 不一致。

---

## 四、期 1：等价迁移（改动清单）

### 4.1 新增 `afsim_lg/pipeline/`（4 文件，约 450 行）

```text
afsim_lg/pipeline/
├─ state.py    ScenarioState + PipelineDeps          ~80 行
├─ nodes.py    7 个节点 + classify_failure + 3 路由   ~260 行
├─ graph.py    build_graph() / build_subgraph()       ~60 行
└─ runner.py   run() / resume() / stream()            ~50 行
```

`graph.py` 骨架（节选，条件边名与 §3.8 一一对应）：

```python
def build_graph(checkpointer=None):
    graph = StateGraph(ScenarioState, context_schema=PipelineDeps)
    graph.add_node("capability_gate", nodes.capability_gate)
    graph.add_node("parse", nodes.parse)
    graph.add_node("render", nodes.render)
    graph.add_node("mission", nodes.mission)
    graph.add_node("accept", nodes.accept)
    graph.add_node("repair", nodes.repair)
    graph.add_node("finalize", nodes.finalize)

    graph.add_edge(START, "capability_gate")
    graph.add_conditional_edges("capability_gate", nodes.route_after_capability,
                                {"parse": "parse", "finalize": "finalize"})
    graph.add_conditional_edges("parse", nodes.route_after_parse,
                                {"render": "render", "finalize": "finalize"})
    graph.add_edge("render", "mission")
    graph.add_edge("mission", "accept")
    graph.add_conditional_edges("accept", nodes.route_after_accept,
                                {"finalize": "finalize", "repair": "repair"})
    graph.add_conditional_edges("repair", nodes.route_after_repair,
                                {"render": "render", "finalize": "finalize"})
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)
```

`runner.run()` 骨架：

```python
def run(requirement, run_id=None, *, chain="laydown", with_behavior=False,
        render_fn=None, check_patch=None, meta=None, repair_budget=2) -> dict:
    settings = get_settings()
    run_id = run_id or new_run_id(chain)
    run_dir = settings.runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    initial: ScenarioState = {
        "schema_version": 1, "run_id": run_id, "requirement": requirement,
        "chain": chain, "mode": "laydown+behavior" if with_behavior else "laydown",
        "run_dir": str(run_dir), "repair_round": 0, "repair_budget": repair_budget,
        "status": "running",
    }
    deps = PipelineDeps(render_fn=render_fn, check_patch=check_patch,
                        with_behavior=with_behavior, meta=meta or {})
    with SqliteSaver.from_conn_string(str(settings.pipeline_db)) as saver:
        graph = build_graph(saver)
        state = graph.invoke(initial,
                             config={"configurable": {"thread_id": f"{run_id}:main"}},
                             context=deps)
    # 与 deploy() 同构：报告以磁盘为准，state 只用来断言
    return json.loads(Path(state["manifest_path"]).read_text("utf-8"))
```

### 4.2 修改 `laydown/build.py`（3 处，共约 +19 行）

**改动 1**：顶部补 `import os`（现有 import 段没有它，`:8-11` 只有 json/math/re）。

**改动 2**：`5299` 原 `def deploy(` 改名 `def _deploy_legacy(`，函数体一行不动。

**改动 3**：在文件末尾新增薄壳：

```python
def deploy(requirement, run_id=None, with_behavior=False, render_fn=None,
           chain="laydown", meta=None, check_patch=None) -> dict:
    """执行一次部署态生成与验收（编排层由 pipeline 决定，见 Doc/历史/阶段42）。

    引擎开关 AFSIM_ENGINE=legacy 时回退到改名前的手写管线，用于双跑对照；
    默认 graph 与 legacy 产物逐字段相同（差 run_id 与耗时）。
    """
    if os.getenv("AFSIM_ENGINE", "graph") == "legacy":
        return _deploy_legacy(requirement, run_id, with_behavior, render_fn,
                              chain, meta, check_patch)
    # 延迟导入：pipeline.nodes 顶层 import 本模块的 parse_laydown 等函数，
    # 模块级 import 会形成环；此处调用时本模块已加载完成，环被打断
    from afsim_lg.pipeline.runner import run as run_pipeline
    return run_pipeline(requirement, run_id, chain=chain,
                        with_behavior=with_behavior, render_fn=render_fn,
                        check_patch=check_patch, meta=meta)
```

### 4.3 修改 `cli.py`（2 处，共约 +6 行）

- `build_parser`（`:113-118`）加 `--engine {graph,legacy}`，默认 graph。
- `build` 分发（`:222-233`）在调用 `deploy` 前写 `os.environ["AFSIM_ENGINE"] = args.engine`。
  **不改 `deploy` 签名**：`deploy` 是 `blueprint`（`blueprint/__init__.py:24`）与
  `regression`（`regression.py:16`）的共同入口，加参数要同步改调用点；
  环境变量只影响编排层选择，不影响任何领域逻辑。

### 4.4 修改 `config.py`（1 处，+4 行）

新增独立库 `data/pipeline.sqlite`，不与老图的 `checkpoints.sqlite` 混：

```python
pipeline_db: Path  # AFSIM_PIPELINE_DB，默认 <项目根>/data/pipeline.sqlite
```

理由：两套图的状态 schema 不同，共库会让 `thread_id` 语义重叠（老图就是 `run_id`），
回放时容易读到对方 lineage。

### 4.5 新增测试

| 文件 | 内容 | 是否依赖引擎 |
|---|---|---|
| `tests/test_pipeline_state.py` | `classify_failure` 的分类表逐行；路由函数在各 state 下返回的节点名 | 否 |
| `tests/test_pipeline_equiv.py` | monkeypatch `run_mission` 返回固定 `MissionResult`，同一需求分别跑 legacy 与 graph，`manifest` 逐字段相等 | 否 |
| `scripts/compare_engines.py` | 真引擎 A/B：3 条需求 × 2 引擎，输出字段级 diff | 是 |

`test_pipeline_equiv.py` 是期 1 的主门禁：它把"等价"变成可回归的断言，而不是靠人眼。

---

## 五、期 2：把图的价值用出来（+约 200 行）

| 项 | 做法 | 收益 |
|---|---|---|
| `verdict` 结构化 | `accept` 产出 `{passed, total, ok_count, failed[{name,detail,class}]}`，`checks.json` 存全量 | 失败原因可被程序消费，不再靠字符串前缀 |
| 分类路由 | §3.7 的 7 类，`render` 类直接 abort | 省掉"渲染器 bug 回灌模型两轮" |
| `--resume <run_id>` | `graph.invoke(None, config=...)` 从最后 checkpoint 继续 | 中断/超时不必整条重跑 |
| `--inspect <run_id>` | 打印各节点 checkpoint 的摘要与耗时 | 定位"哪一步慢/哪一步改了结构" |
| `--patch-file x.json` | 应用人工补丁到 `laydown.json` 后从 `render` 续跑 | 人工改一刀再继续，这是现在完全没有的能力 |
| `--stream` | `graph.stream(stream_mode="updates")` 逐节点打印 `[3/7] mission 42.1s ok` | 未来直接映射 SSE 事件，为 FastAPI 铺路 |
| `--interactive` | 预算耗尽或 `render` 类失败时 `interrupt()` 暂停，等人工决定 | 只在显式开关下启用，非交互环境不会挂住 |

`interrupt` 只在 `--interactive` 下注册；默认编译不带，避免 CI 卡死。

## 六、期 3：结构收益（+约 150 行）

1. **`render` fan-out 双渲染**：同一份 `Laydown` 并行跑 `render` 与 `compose`，
   fan-in 到 `compare` 节点比对 `detections/fires/hits/kills/messages`。
   现在这条 A/B 是离线脚本，接进图后变成每次都能跑的门禁。
2. **`behavior` 子图**：`generate_behavior → check_fragment → merge → retry` 单独成子图，
   `render` 后按 `mode` 条件进入。替代 `with_behavior` 布尔参数。
3. **`router.detect_mode` 进图**：`deploy` 自己判定 mode，CLI 不再关心。
4. **老 `run` 链路标 deprecated**：`build_graph` 改名 `build_legacy_graph`，
   `run` 子命令保留但输出弃用提示；`graph/checks.py` 视情况迁到 `acceptance/`
   （期 3 再议，不在本期动 import）。

---

## 七、验收

### 7.1 期 1 门禁

| 项 | 判据 | 现状基线 |
|---|---|---|
| 单测 | `pytest` 全过，新增 6–8 条 | 289 passed |
| 双引擎等价 | `tests/test_pipeline_equiv.py` 的 manifest diff 为空（忽略字段见 7.4） | 新增 |
| 真引擎 A/B | `scripts/compare_engines.py` 3 条需求全部 0 diff | 新增 |
| gold | 124 条结论逐项一致（supported/approximated/unsupported 不串） | 124（100/8/16） |
| 基础想定 | 六类 6/6 | 6/6 |
| 部署态回归 | 22/22 不降 | 22/22 |

### 7.2 期 2 门禁

| 项 | 判据 |
|---|---|
| 分类准确率 | 20 条已知失败用例，人工标注 vs `classify_failure` ≥ 90% |
| 修复轮次 | 全量 gold 的平均 `attempts` 下降（先测基线再定目标，不预设数字） |
| 渲染类零回灌 | `render` 类失败进入 `repairs` 的 `retried` 次数为 0 |
| resume 一致 | 在 `mission` 后强杀，`--resume` 续跑产物与一次跑完的 `manifest` 逐字段相同 |
| stream 可用 | `--stream` 输出的节点序列与 checkpoint lineage 一致 |

### 7.3 期 3 门禁

双渲染一致性 100%（8 条真实场景的 5 项事件计数逐项相等）；blueprint 回归数不降。

### 7.4 等价性忽略字段

`run_id`、`run_dir`、`manifest` 内的绝对路径、`mission.elapsed_sec`、
`repairs[].mission_errors` 的顺序。
其余全部逐字段比较，含 `checks` 的**顺序**——顺序变了说明检查项拼接逻辑被动过。

---

## 八、风险与对策

| 风险 | 触发条件 | 对策 |
|---|---|---|
| 循环 import | `pipeline.nodes` 顶层 import `laydown.build`，`deploy` 又 import pipeline | `deploy` 内延迟 import（§4.2），模块级不留环 |
| 函数进 checkpoint | 误把 `render_fn` 写进 state | 依赖走 `context`（§3.5）；`test_pipeline_state.py` 断言 state 只含 JSON 基础类型 |
| 节点不幂等 | resume 后重放同节点，mission 跑两遍 | 所有写盘都是覆盖式；`events.evt` 由引擎覆盖；`repairs` 用整表替换 |
| 双轨漂移 | legacy 修了 bug，graph 没同步 | 期 1 后 `_deploy_legacy` 冻结，只允许两处同改；期 3 删除 |
| checkpoint schema 变化 | pydantic / LangGraph 升级 | `schema_version` 不匹配直接拒绝恢复，不硬读 |
| CI 被 interrupt 挂住 | 默认编译带 interrupt | 只有 `--interactive` 注册 |
| 7B 波动放大 | 把某个确定性步骤拆成 LLM 节点 | 硬约束：LLM 调用点数量不变（parse 1 / repair 1 / behavior 1） |

---

## 九、明确不做

1. **不把 `render` 拆成"算几何 / 写类型 / 写实例"多节点**：失败定位更碎，
   `manifest.checks` 也无法与现在对齐，负收益。
2. **不让 LLM 参与验收**：老链路 `assess` 里的 judge 是 1–2/5 的主因之一。
3. **不用 checkpoint 存工程正文或 Laydown 本体**：单条 checkpoint 会从 KB 涨到 MB。
4. **不用 LangGraph 的 store/memory 替 RAG**：Chroma 已在用，图只做编排。
5. **不做跨版本 checkpoint 迁移**：破坏性变更就换库文件，旧运行以 `manifest.json` 为准。
6. **本期不动 `graph/`、`render.py`、`checks.py`、`blueprint/`**：期 3 再议目录归属。

## 十、已知边界（本期不解决）

- `--patch-file` 只校验 pydantic 结构与 `_semantic_problem`，不校验"改完是否仍满足需求原文"，
  后者由下一轮 `accept` 判定。
- `resume` 不支持跨机器：checkpoint 里存的是绝对路径（`run_dir`），换机器需重跑。
- `stream` 只到节点粒度，节点内部的 LLM 调用进度（token 流）不暴露。
- 并行只做"同一 Laydown 双渲染"，不做"多需求并发"——`mission.exe` 并发会争 CPU，
  时序验收会漂。
- `normalize` 仍是 35 步单体函数，本期不拆：拆分需要一次全量 A/B，与编排无关。
