# AfsimLangGraph

自然语言想定 → 可运行、可验证的 AFSIM 2.9 工程。

- 主线入口：`afsim_lg.cli build`（部署态模板渲染；行为需求优先受控编译，未映射行为显式近似兜底）
- 唯一业务包：`afsim_lg/`
- 当前基线：gold 143 条（supported 105 / unsupported 20 / approximated 13 / passed 5，2026-12-04 核对）；pytest 项数需实跑，本机缺 `.venv` 时为待实测，以 `Doc/阶段47-架构演进路线（交接版）.md` §0.3 与 `tests/nlu/gold.json` 为准
- 运行时：`afsim2.9en/bin/mission.exe`（AFSIM 2.9.0，Windows）

本文只做导航，不承载事实。事实以「权威」一档的文件和代码为准。

## 0. 当前进度

| 项 | 值 |
|---|---|
| 阶段 | **47（架构演进）**；阶段 48 统一资产库 B0–B3 已完成 |
| 当前 slice | **ENG-01 零发射射程豁免已完成**（全程未进射程 → passed + warning；进圈未打仍失败） |
| 已完成 | D0 / R0 / R1 / R2 / R3 / R4 / R5 / R6 / R7 / R8；R9 首个 IADS 族 P0/P1/P2；P0 纯净门禁；DMS 坐标；AAM-01；RNG-01；ENG-01；阶段 48 统一资产库 B0–B3；SEEK-01 主动雷达导引头 |
| 后续顺序 | 由用户选定：Stage-2 行为抽取收敛、EMCON/目标已毁等豁免口径、定向攻击接近几何、R9 多营/新想定族 |
| 详细状态 | `Doc/阶段47-架构演进路线（交接版）.md` **§6 进度登记**（唯一权威） |

> 本表只写一行摘要，用于 5 秒判断「现在到哪了」。完整任务清单、验收口径、风险一律以 §6 和 §3 为准。

## 1. 三条命令

```bash
.venv/Scripts/python.exe -m afsim_lg.cli check-afsim
.venv/Scripts/python.exe -m afsim_lg.cli build "红方 1 个坦克营，每连 3 辆，部署在……"
.venv/Scripts/python.exe -m pytest -q
```

产物在 `workspace/runs/<run_id>/`：`main.txt`、`laydown.json`、`manifest.json`、`decisions.json`。

其它子命令（共 11 个）：`laydown` / `blueprint` / `regress` / `validate` / `index` / `search` / `probe-missile` / `asset` / `asset-batch`。`index` / `search` 支持 `--backend fts|chroma`（默认 FTS5 + NumPy，Chroma 为显式回退）。

B/S 工作台（可选扩展层，需 `pip install -e .[web]`；前端需 Node 18+）：

```bash
cd web && npm install && npm run build && cd ..          # 构建前端到 web/dist
.venv/Scripts/python.exe -m afsim_lg.web.server --port 8000   # 已装包时为 afsim-lg-web
# 前后端分离开发：一个终端起上面的服务，另一个 cd web && npm run dev（:5173 代理 /api）
```

数据库未配置时服务仍可启动：方案检索类接口返回 503，`/api/health` 如实标注；
DSN 走 `AFSIM_DB_URL` 或本地 `code/db-config.json`（不入库），前端产物由
`web/dist/` 静态托管（`dist/`、`node_modules/` 均不入库）。无 Cesium Ion Token
或断网时自动降级为内置经纬网格底图，兵力/航路/包线不依赖外网。
规划与接口清单见 `Doc/BS架构与Cesium三维可视化规划.md`。Phase 3 的
P3-1 事件动画增强与 P3-3 多方案对比/标签编辑/实体聚簇已落地；
P3-2 `.glb` 3D 模型已接入 CZML（近景模型/远景军标距离切换）但因通用
模型质量未达标已移除资产、默认关闭只显示军标，后续有正常模型时再
添加导入脚本接入，进度登记见规划 §9。

## 2. 文档三档

### 2.1 权威（动手前必须看，冲突时以它为准）

| 文件 | 回答什么 |
|---|---|
| `基础需求.md` | 目标定义与硬约束。**用户维护**，AI 只读 |
| `架构.md` | 当前实现长什么样。**用户维护**，AI 只给 diff |
| `Doc/当前能力边界.md` | 支持 / 近似 / 不支持什么（边界唯一权威） |
| `tests/nlu/gold.json` | 143 条验收语料（supported 105 / unsupported 20 / approximated 13 / passed 5，2026-12-04 核对）；**所有数字以它和代码为准** |
| `遗留问题.md` | 已接受但未根治的工程近似（LEG 台账，只改状态不删） |

### 2.2 现行（查资料用，随代码更新）

| 文件 | 用途 |
|---|---|
| `使用流程.md` | 环境、安装、CLI、GUI 全流程 |
| `Doc/运行程序方法步骤.md` | GUI 与 B/S 工作台的启动步骤、配置（数据库/Cesium Token）与排障 |
| `Doc/GUI想定工作台说明.md` | GUI 逐块说明：链路选项、摘要字段口径、七个结果页签、常见误读 |
| `Doc/BS架构与Cesium三维可视化规划.md` | B/S 工作台、Cesium 三维可视化、MySQL（`afsim_bs_db`）与凭据隔离设计规划 |
| `注释风格.md` | 写代码前看：注释解释为什么，docstring 写契约 |
| `Doc/部署态JSON字段手册.md` | `Laydown` 每个字段的语义 |
| `Doc/当前框架图.md` | 一页看懂链路 |
| `Doc/新增组件操作规程.md` | 如何新增组件族、证据与验收门槛 |
| `Doc/新增想定族操作规程.md` | 如何新增 IADS 类想定族：探针→Spec→Laydown→IR→验收→gold |
| `未来需要维护的信息.md` | 哪些表 / 阈值 / 提示词会过期，改完怎么验 |
| `平台组件.md` | 10 骨架 + 4 弹药覆盖清单 |
| `经典装备.md` | 装备型号资料（战役级清单） |
| `技术方案选型.md` | 选型依据（含早期 LangGraph / FastAPI 设想，部分未落地） |
| `未来解决方案.md` | 目标路线（历史目标，现行分期看阶段 47） |
| `测试想定.md` | 两批各 100 条端到端回归输入集（含资产库、几何、编制、火力、行为、IADS 覆盖） |
| `Doc/架构轻量化与模型适配方案.md` | 轻量化改造方案 |
| `Doc/10骨架与4弹药完善清单.md` | 覆盖矩阵待办 |
| `Doc/阶段48-统一资产库与equip_data接入规划.md` | 阶段 48 方案 B 统一资产库路线、进度登记与探针结论 |
| `Doc/g122修复规划.md` | g122 稳定性修复的任务规划与验收口径 |
| `Doc/测试想定100条实测报告-20261202.md` | 第一批 100 条实测报告（当时口径） |
| `Doc/测试想定100条实测报告-20261204.md` | 第一批 100 条复测报告（当时口径） |
| `Doc/测试想定第二批100条实测报告-20261204.md` | 第二批 100 条实测报告（当时口径） |

### 2.3 历史（只读，不要引用其中数字）

- `Doc/历史/阶段1..51-*.md` —— 66 篇逐阶段实现记录与证据链（含阶段 47 已完成的 D0/R0/R1/R2、阶段 51 SEEK-01）
- `Doc/归档/` —— 旧链路样例

> 阶段文档里的能力数字、角色数、机型数**一定是过期的**。`基础需求.md` 已明文规定：与 `gold.json` / 当前代码冲突时以 `gold.json` / 代码为准。

## 3. 常见任务 → 从哪开始

| 任务 | 起点 |
|---|---|
| 新增平台角色 | `afsim_lg/laydown/roles.py`，同步 `tests/nlu/gold.json` |
| 新增装备类型 | `schema.py` 的 `Equipment` → `afsim_lg/catalog/components/`（组件族）+ `afsim_lg/laydown/build_ir/` → gold（`render.py` 已降为兼容壳） |
| 改归一化规则 | `afsim_lg/domain/rules/`，Pass 顺序在 `laydown/pipeline.py` 的 `PASSES` |
| 改验收口径 | `afsim_lg/acceptance/` 与 `laydown/build.py` 的检查函数 |
| 改行为编译 | `afsim_lg/laydown/behavior_compiler.py` |
| 新增机型 | `afsim_lg/assets/curated_overlay.json` 的 `models[]`，再跑 `scripts/compile_catalog.py --check` |
| 改 B/S 接口 / CZML | `afsim_lg/web/`（路由与任务）、`afsim_lg/db/`（持久层）、`afsim_lg/viz/`（CZML 与军标） |
| 起新 slice | `Doc/阶段47-架构演进路线（交接版）.md` §3 路线 + §6 进度登记 |
| 查「某能力为什么这样实现」 | 先查 `遗留问题.md`，再按阶段号查 `Doc/历史/阶段N-*.md` |

## 4. 文档增改规则

1. 新文档必须归入上面三档之一，并在本文对应表格登记；不能只丢进 `Doc/` 根目录。
2. 同一事实只允许一个权威来源。其它位置只写指针（`见 Doc/当前能力边界.md`）。
3. 改数字时先改 `gold.json` 与代码，再同步 `Doc/当前能力边界.md`，最后才动阶段文档（且阶段文档只补「当时口径」）。
4. 阶段文档写完即冻结，后续修正写在新阶段文档里，不回改旧文档。
5. **进行中阶段的路线与进度文档留在 `Doc/` 根**（如 `Doc/阶段47-架构演进路线（交接版）.md`），阶段收尾后才移入 `Doc/历史/`；已完成的 slice 记录（如 `阶段47-R2-*.md`）完成即入历史。
6. 需实跑才能得到的数字（pytest 项数、回归通过率、gold 全量通过率、资产库编译条数）不写成静态事实，统一写「待实测 + 权威来源指针」。
