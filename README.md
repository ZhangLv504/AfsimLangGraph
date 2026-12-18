# AfsimLangGraph

自然语言想定 → 可运行、可验证的 AFSIM 2.9 工程。

- 主线入口：`afsim_lg.cli laydown` / `tactic`（`build` 为 tactic 别名）：正交双模式（纯态势必达 / 战术行为）× 双格式（单文件 / 三层蓝图）；行为优先受控编译，未映射行为显式近似兜底或懒回退纯态势
- 唯一业务包：`afsim_lg/`
- 当前基线：gold 156 条（supported 120 / unsupported 20 / approximated 11 / passed 5，2026-12-17 核对；阶段 47-A1 后 `compare_spec` residual 14→1、`g131` 修复后单例复测 1/1 通过；P3-1 新增 `g153`–`g154` 真模型+真引擎 6/6 通过，复核修复 `417b1e0b` 指定套件 100 passed；阶段 47 R9-IADS-P3-2 新增 `g155` supported / `g156` 三营软拦，真模型+真引擎 2/2 案例达预期、6/6 次运行通过，compare_spec residual 仍 1）；阶段 47-Q1（2026-12-18）对齐 `expected_status="passed"` 口径：5 条历史 passed gold 真模型+真引擎 **5/5 passed**（`failed_at_k=[]`，`workspace/nlu/stage47-q1-passed/report.json`）；L3 单实例 `_1` 定向归一化后全量回归 **27/27 passed**（`workspace/regressions/20261218-004534/report.json`，双火控复跑 2/2 `workspace/regressions/20261218-004426/report.json`），受影响离线 263 passed / 7 deselected、真引擎 24 passed / 1893 deselected（收集 1917）；pytest 收集 1917 项（2026-12-18 Q1 实测：真引擎全量 24 passed / 1893 deselected；P3-2 当时真引擎 24 passed / 1889 deselected、IADS 定向离线 103 passed / 7 deselected、laydown/checks/golden 326 passed；P3-1 当时真引擎 22 passed / 1879 deselected、定向离线 419 passed；阶段 47-A1 当时非引擎 1858 passed、阶段 47 收尾引擎 20 passed；首轮 P1 几何回归已修复并复测通过，归因与证据见 `架构及其文档/05-历史与归档/历史/阶段47-收尾基线实测与关账.md`、`阶段47-A1-写法覆盖与残差收敛.md`、`阶段47-R9-IADS-P3-2-双防空营生产接入.md`），基线口径以 `架构及其文档/05-历史与归档/阶段47-架构演进路线（交接版）.md` §0.3 与 `tests/nlu/gold.json` 为准；2026-12-18 阶段47-R9与Q1后全量基线实测（提交 `7bdb74c8`，纯实测）：doctor 7 通过、import-linter 9 kept / 0 broken、L2 34 份 0 diff、幂等 1394/1394、资产库 2160、`compare_spec` 156/156（138/140=98.57%，R1 门禁 True，residual 1）、非引擎 pytest **1893 passed / 24 deselected**（收集 1917）、真引擎 **24 passed**、L3 核对引用 **27/27**；156 条 Gold 首轮 4 批合并 **case_run_pass_rate 0.981（153/156）**，supported 117/120、项覆盖率 1.0、passed 5/5、approximated 未报告 0、unsupported 静默通过 0，`failed_at_k` 3 条 g56/g98/g155 均归因 7B 模型波动（单例复跑 g98/g155 passed、g56 仍 degraded），无确定性 P1 回归，详见 `架构及其文档/05-历史与归档/历史/阶段47-R9与Q1后全量基线实测.md`
- 运行时：`afsim2.9en/bin/mission.exe`（AFSIM 2.9.0，Windows）

本文只做导航，不承载事实。事实以「权威」一档的文件和代码为准。项目文档总索引见 [架构及其文档/DOC_INDEX.md](架构及其文档/DOC_INDEX.md)，当前阶段与交接快照见 [架构及其文档/PROJECT_PROGRESS.md](架构及其文档/PROJECT_PROGRESS.md)。

## 0. 当前进度

| 项 | 值 |
|---|---|
| 阶段 | **双模式架构重塑已完成**（Phase 1A/1B/2/3）；阶段 47/48 能力建设与统一资产库已落地；阶段 47-A1 写法覆盖与残差收敛已完成（`compare_spec` residual 14→1）；**阶段 47 R9-IADS-P3-1/P3-2 已完成**（目标航路参数化、低空 BM 适配、单营多目标逐目标验收、P0 Case3b 双防空营委派模板、`single`/`blueprint` 双格式，gold 152→156）；**阶段 47-Q1 已完成**（Gold `passed` 评测口径修复 + L3 自由脚本单实例 `_1` 纠偏 + IADS 聚合文案修正，5 条 passed gold 5/5、L3 全量 27/27）；**阶段 47 R9与Q1后全量基线实测已完成**（2026-12-18 提交 `7bdb74c8`：确定性门禁全绿，无确定性 P1 回归；156 条 Gold 首轮合并 153/156 = 0.981，supported 117/120、passed 5/5、覆盖率 1.0，3 条失败均归因 7B 模型波动）；**阶段 47-Q2 已完成**（清零 156 基线 3 条失败根因：g56 角色同义 `rocket→mlrs` 清洗层归一、g98 三方隐式相对关系逐条锚回主锚点、g155 IADS 链清理未声明 `command_post`/`sam_site` 杂散平台；3 条目标 ×3 真模型+真引擎 **9/9 通过**、相邻 8 条 ×3 **24/24 通过**、离线 489 passed、真引擎 24 passed、门禁全绿） |
| 当前 slice | **S1 真实使用基线已收口**；工程演进 M1–M4.3 已完成（最近工程 slice 为 M4.3 指标基线与诊断，见[实施手册 §13.22](架构及其文档/01-架构与设计/长期架构设计与分阶段实施手册.md)）。S1 工作线：F1（§9～§14）、F2（§15～§16）、F3（§17～§18）、F4（§19～§20）、F6（§21、§21.7）、F5（§22～§24）六项候选问题已全部修复并复核收口；s1-batch02 全量对照复跑（§25：passed 26 / degraded 5 / unsupported 6 / failed 3，可交付 31/40）与 15 项真引擎套件均已通过；S1-LNG-04 维持 `passed + warning` 软告警并已点名“疑似原文未声明”平台。S3 交互体验已启动：S3-1 结果解释面板（右侧「结果解释」页签，疑似未声明平台高亮定位与三类处理建议）、S3-2 生成前需求确认（只读预览卡片，「预览需求」→「确认并生成」）、S3-3-1 运行结果对比（顶栏「结果对比」弹窗）、S3-3-2 工程打包与运行目录（右侧「工程源码」页签与历史列表行入口，白名单产物 zip 下载与运行目录路径复制）与 S3-3-3 常用模板与标签检索（`workspace/templates.json` 本地模板保存/列表/套用/删除，历史面板标签云与 `tag` 精确筛选）均已落地，见 [S3交互体验记录](架构及其文档/02-使用与运维/S3交互体验记录.md)。S2 单机使用便利性：S2-1 统一环境诊断（CLI `doctor [--json]`、`GET /api/config/diagnostics`、顶栏「环境诊断」弹窗与状态点，只读 7 项检查与脱敏配置摘要）与 S2-2 一键启动/冷启动自检（`server --check/--skip-check/--open`、端口占用中文提示与替代端口建议、根目录 `start-web.ps1`）均已落地，见 [S2单机使用便利性记录](架构及其文档/02-使用与运维/S2单机使用便利性记录.md)。S4 长时间运行与稳定性：S4-1 终态任务内存保留上限（`AFSIM_WEB_MAX_RETAINED_TASKS` 默认 200，仅淘汰最旧 `done/error`，单任务事件上限 200）与运行目录空间统计/安全归档（CLI `runs-cleanup --dry-run` / `--archive --yes`，保护收藏方案/活跃任务/文档关联运行）已落地，见 [S4性能与稳定性记录](架构及其文档/02-使用与运维/S4性能与稳定性记录.md)。S5 长期维护：S5-1 渐进拆分 `application/generation.py`（1811 → 893 行，拆出单轮执行内核 `generation_attempt.py`、修复循环 `generation_repair.py`、报告检查与落盘 `generation_report.py`，纯内部重构保持既有导入与行为兼容并已复核收口）已落地；S5-2 渐进拆分 `application/metrics.py`（1650 → 313 行兼容入口，拆出数据采集 `metrics_collect.py` 1186 行、统计计算 `metrics_stats.py` 355 行、单运行诊断 `metrics_diagnostics.py` 379 行，单向无环依赖并保留全部既有导出与 monkeypatch 缝隙）已落地；S5-3 渐进拆分 `web/task_runner.py`（1207 → 754 行执行管理与兼容入口，拆出任务状态 `task_state.py` 307 行、进度适配 `task_progress.py` 152 行、持久化协调 `task_persistence.py` 201 行，单向无环依赖并保留全部既有导出与 monkeypatch 缝隙）已落地；S5-4 渐进拆分 `application/recovery.py`（1072 → 629 行兼容入口与人工补偿协调，拆出产物与执行者探测 `recovery_inspect.py` 340 行、恢复分类 `recovery_classify.py` 300 行，单向无环依赖并保留全部既有导出与 monkeypatch 缝隙）已落地；S5-5 渐进拆分 `db/recovery.py`（973 → 390 行兼容入口与查询方法，拆出兼容查询与行投影 `recovery_queries.py` 256 行、审计记录 `recovery_audit.py` 163 行、事务处理 `recovery_tx.py` 662 行，单向无环依赖并保留全部既有导出与 monkeypatch 缝隙）已落地，§1.5 五个规划模块已全部完成首轮拆分，见 [S5代码维护与重构记录](架构及其文档/02-使用与运维/S5代码维护与重构记录.md)。阶段 47「定向攻击接近几何」已落地：Stage A 目标感知需求几何/航向（点名目标锚点、声明顺序无关、显式坐标/航向/巡逻/撤离/ground/space 守卫、定向航段延伸）与 Stage B `engage_target` 周期接近导引；真引擎对照片段：相对距离无航向 0→2 发、移动目标 0→2 发、150 km/120 s 仍 ENG-01 warning，见 [阶段47-定向攻击接近几何](架构及其文档/05-历史与归档/历史/阶段47-定向攻击接近几何.md)。阶段 47 收尾全量基线实测与关账已完成（2026-12-17：import-linter 9/9、L2 34 份一致、幂等 1394/1394、Spec residual 14 条、L3 首轮 25/27、Gold 148 条 140/148；首轮发现的两处 P1 需求几何回归已在 `437abe68` 修复，复测非引擎 1841 passed、引擎 20 passed、`g131` 单例 1/1 通过，阶段 47 关账完成），详见 [阶段47-收尾基线实测与关账](架构及其文档/05-历史与归档/历史/阶段47-收尾基线实测与关账.md)。见 [S1基线样本与运行记录](架构及其文档/02-使用与运维/S1基线样本与运行记录.md) |
| 已完成 | 双模式正交（`laydown`×`tactic`、L1/L2/L3 行为体系、移除 `pure` 门禁与桌面 GUI）、B/S Phase 1–3 已落地；D0/R0–R9（IADS 首族 P0/P1/P2）；DMS 坐标；AAM-01；RNG-01；ENG-01；ENG-02；阶段 47 定向攻击接近几何；阶段 48 统一资产库 B0–B3；SEEK-01 主动雷达导引头；#186 协同修复；L2/L3 真模型补测（2 处确定性缺陷修复）；阶段 47-A1 写法覆盖与残差收敛（编队间距/多波次逐批间隔与绝对入场/混编每连 span 认领）；阶段 47 R9-IADS-P3-1（目标参数化航路/低空 BM Any 自动适配/单营 ≤8 目标串行逐目标验收/双格式蓝图兼容）；阶段 47 R9-IADS-P3-2（P0 Case3b 双防空营/上级 pk0 DELEGATE+营级 BM COMMANDED Shoot-1 any/count=2 拆分/±0.4° 南北布势/逐营逐目标拓扑验收/双格式真引擎）；阶段 47-Q1（`expected_status="passed"` 判定/`merge_nlu_reports` 同口径/单实例 `X_1→X` 定向归一化/`check_fragment` 仍 fail-closed/IADS 分配聚合文案/L3 27/27）；阶段 47 R9与Q1后全量基线实测（提交 `7bdb74c8`：doctor 7 通过、lint 9/9、L2 34 份、幂等 1394/1394、资产库 2160、Spec 156/156 residual 1、非引擎 1893 passed、真引擎 24 passed、Gold 156 条首轮 153/156=0.981、3 条失败归因 7B 模型波动）；阶段 47-Q2（g56 `rocket→mlrs` 角色同义归一与留痕/未知角色回退不变；g98 三方隐式相对逐条锚回主锚点+防重叠最小间距兜底+legacy/Spec parity；g155 IADS 单链/双营清理未声明 `command_post`/`sam_site` 杂散平台与关联 notes、二次管线幂等；3 条目标 9/9、相邻 24/24、离线 489 passed） |
| 后续顺序 | 由用户选定：R9 3 营及以上/分布式多指挥所/新想定族（P3-1/P3-2 已完成；S5 长期维护首轮拆分已收口） |
| 详细状态 | `架构及其文档/05-历史与归档/阶段47-架构演进路线（交接版）.md` **§6 进度登记**（唯一权威）；交接快照见 `架构及其文档/PROJECT_PROGRESS.md` |

> 本表只写一行摘要，用于 5 秒判断「现在到哪了」。完整任务清单、验收口径、风险一律以 §6 和 §3 为准。

## 1. 三条命令

```bash
.venv/Scripts/python.exe -m afsim_lg.cli check-afsim
.venv/Scripts/python.exe -m afsim_lg.cli build "红方 1 个坦克营，每连 3 辆，部署在……"
.venv/Scripts/python.exe -m pytest -q
```

产物在 `workspace/runs/<run_id>/`：`main.txt`、`laydown.json`、`manifest.json`、`decisions.json`。

其它子命令（共 11 个）：`laydown` / `tactic` / `blueprint` / `regress` / `validate` / `index` / `search` / `probe-missile` / `asset` / `asset-batch` / `export-summary`。`index` / `search` 支持 `--backend fts|chroma`（默认 FTS5 + NumPy，Chroma 为显式回退）。`export-summary <run_dir> [--out FILE]` 是只读导出器：不触发模型与仿真、不修改源运行目录，只把已有 `manifest.json` 与产物导出成运行摘要 JSON。运维子命令：`doctor`（环境诊断）与 `runs-cleanup`（运行目录空间统计与安全归档；`--dry-run` 只读预览，`--archive --yes` 打包 zip 到独立归档目录并移除源目录，自动跳过数据库中的收藏方案、未结束任务与文档关联运行目录）。

B/S 工作台（可选扩展层，需 `pip install -e .[web]`；前端需 Node 18+）：

```powershell
.\start-web.ps1 -Port 8000              # 一键启动（PowerShell 5.1 兼容）：自检 + 启动 + 打开浏览器；-CheckOnly 仅自检；-Build 自动构建前端
cd web && npm.cmd install && npm.cmd run build && cd ..    # 手动构建前端到 web/dist（PowerShell 拦截 npm.ps1 时用 npm.cmd）
.venv\Scripts\python.exe -m afsim_lg.web.server --port 8000   # 已装包时为 afsim-lg-web；支持 --check / --skip-check / --open
# 前后端分离开发：一个终端起上面的服务，另一个 cd web && npm run dev（:5173 代理 /api）
```

数据库未配置时服务仍可启动：方案检索类接口返回 503，`/api/health` 如实标注；启动期初始化失败不再永久锁死，健康检查与方案接口会限流重试初始化（5 秒一次），数据库恢复后自动放行。冷启动前可运行 `.venv/Scripts/python.exe -m afsim_lg.web.server --check`（或 `.\start-web.ps1 -CheckOnly`、`.venv/Scripts/python.exe -m afsim_lg.cli doctor`）一键排查 Python/前端产物/AFSIM/模型服务/运行目录/资产语料/数据库与目标端口占用，阻塞 `fail` 返回非 0、纯 `warn` 返回 0；Web 工作台提供只读 `GET /api/config/diagnostics` 与顶栏「环境诊断」弹窗（含重新检测与 warn/fail 状态点）。
DSN 走 `AFSIM_DB_URL` 或本地 `code/db-config.json`（不入库），前端产物由
`web/dist/` 静态托管（`dist/`、`node_modules/` 均不入库）。无 Cesium Ion Token
或断网时自动降级为内置经纬网格底图，兵力/航路/包线不依赖外网。
规划与接口清单见 `架构及其文档/01-架构与设计/BS架构与Cesium三维可视化规划.md`。Phase 3 的
P3-1 事件动画增强与 P3-3 多方案对比/标签编辑/实体聚簇已落地；
P3-2 `.glb` 3D 模型已接入 CZML（近景模型/远景军标距离切换）但因通用
模型质量未达标已移除资产、默认关闭只显示军标，后续有正常模型时再
添加导入脚本接入，进度登记见规划 §9。

## 2. 文档三档

### 2.1 权威（动手前必须看，冲突时以它为准）

| 文件 | 回答什么 |
|---|---|
| `架构及其文档/03-需求与能力边界/基础需求.md` | 目标定义与硬约束。**用户维护**，AI 只读 |
| `架构及其文档/01-架构与设计/架构.md` | 当前实现长什么样。**用户维护**，AI 只给 diff |
| `架构及其文档/03-需求与能力边界/当前能力边界.md` | 支持 / 近似 / 不支持什么（边界唯一权威） |
| `tests/nlu/gold.json` | 156 条验收语料（supported 120 / unsupported 20 / approximated 11 / passed 5，2026-12-17 核对）；**所有数字以它和代码为准** |
| `架构及其文档/03-需求与能力边界/遗留问题.md` | 已接受但未根治的工程近似（LEG 台账，只改状态不删） |

### 2.2 现行（查资料用，随代码更新）

| 文件 | 用途 |
|---|---|
| `架构及其文档/02-使用与运维/使用流程.md` | 环境、安装、CLI + B/S 三维工作台全流程 |
| `架构及其文档/02-使用与运维/运行程序方法步骤.md` | CLI 与 B/S 工作台的启动步骤、配置（数据库/Cesium Token）与排障 |
| `架构及其文档/02-使用与运维/S2单机使用便利性记录.md` | S2 单机使用便利性：S2-1 统一环境诊断（`doctor`、诊断接口与弹窗）与 S2-2 一键启动/冷启动自检（`server --check`、`start-web.ps1`） |
| `架构及其文档/02-使用与运维/S4性能与稳定性记录.md` | S4 长时间运行与稳定性：S4-1 终态任务内存保留上限/事件上限、运行目录空间统计与安全归档（`runs-cleanup --dry-run` / `--archive --yes`） |
| `架构及其文档/02-使用与运维/S5代码维护与重构记录.md` | S5 长期维护：S5-1 渐进拆分 `application/generation.py`（单轮执行内核、修复循环、报告/检查/落盘辅助）、S5-2 渐进拆分 `application/metrics.py`（数据采集、统计计算、单运行诊断）、S5-3 渐进拆分 `web/task_runner.py`（任务状态、进度适配、持久化协调）、S5-4 渐进拆分 `application/recovery.py`（产物与执行者探测、恢复分类）与 S5-5 渐进拆分 `db/recovery.py`（兼容查询/行投影、审计记录、事务处理）及兼容性验证 |
| `架构及其文档/01-架构与设计/BS架构与Cesium三维可视化规划.md` | B/S 工作台、Cesium 三维可视化、MySQL（`afsim_bs_db`）与凭据隔离设计规划 |
| `架构及其文档/02-使用与运维/注释风格.md` | 写代码前看：注释解释为什么，docstring 写契约 |
| `架构及其文档/02-使用与运维/部署态JSON字段手册.md` | `Laydown` 每个字段的语义 |
| `架构及其文档/01-架构与设计/当前框架图.md` | 一页看懂链路 |
| [长期架构设计与分阶段实施手册](架构及其文档/01-架构与设计/长期架构设计与分阶段实施手册.md) | M1–M5 工程演进、验收、回退与模型接手说明。当前实施进度见 §13 |
| `架构及其文档/02-使用与运维/新增组件操作规程.md` | 如何新增组件族、证据与验收门槛 |
| `架构及其文档/02-使用与运维/新增想定族操作规程.md` | 如何新增 IADS 类想定族：探针→Spec→Laydown→IR→验收→gold |
| `架构及其文档/03-需求与能力边界/未来需要维护的信息.md` | 哪些表 / 阈值 / 提示词会过期，改完怎么验 |
| `架构及其文档/03-需求与能力边界/平台组件.md` | 10 骨架 + 4 弹药覆盖清单 |
| `架构及其文档/03-需求与能力边界/经典装备.md` | 战役级典型装备清单（选型参考；可生成机型以 curated 61 型与 `equip_data` 为准） |
| `架构及其文档/01-架构与设计/技术方案选型.md` | 选型依据（编排采用普通 Python 单进程、未使用 LangGraph；FastAPI/B-S 已落地） |
| `架构及其文档/05-历史与归档/未来解决方案.md` | 目标路线（历史目标，现行分期看阶段 47） |
| `架构及其文档/03-需求与能力边界/测试想定.md` | 三批共 300 条端到端回归输入集（含资产库、几何、编制、火力、行为、IADS 覆盖） |
| `架构及其文档/01-架构与设计/架构轻量化与模型适配方案.md` | 历史提案（正文已删减，仅保留结论与现状对照） |
| `架构及其文档/01-架构与设计/10骨架与4弹药完善清单.md` | 覆盖矩阵待办（10 骨架 + 4 弹药均已接入） |
| `架构及其文档/05-历史与归档/历史/阶段47-定向攻击接近几何.md` | 阶段 47 定向攻击接近几何：Stage A 目标感知几何/航向、Stage B `engage_target` 周期接近导引、边界守卫、真引擎前后对照与回归结果 |
| `架构及其文档/05-历史与归档/历史/阶段47-A1-写法覆盖与残差收敛.md` | 阶段 47 A1 写法覆盖与残差收敛：抽取层修复编队间距/多波次逐批间隔与绝对入场/混编每连 span 认领并扩展中文写法，compare_spec residual 14→1、gold 148→152 |
| `架构及其文档/05-历史与归档/历史/阶段47-R9-IADS-P3-1-参数化航路与多目标验收.md` | 阶段 47 R9-IADS-P3-1：目标方位/距离/高度/速度参数化、低空/速度带外 BM Any 自动适配、单营 ≤8 目标串行逐目标验收与双格式蓝图兼容；gold g153–g154 真模型+真引擎 6/6 通过 |
| `架构及其文档/05-历史与归档/历史/阶段47-R9-IADS-P3-2-双防空营生产接入.md` | 阶段 47 R9-IADS-P3-2：P0 Case3b 双防空营生产接入（上级 pk0 DELEGATE + 营级 BM COMMANDED Shoot-1/any、count=2 拆分、±0.4° 南北布势、逐营/逐目标/拓扑验收、single/blueprint 双格式）；gold g155–g156 真模型+真引擎 6/6 通过 |
| `架构及其文档/05-历史与归档/历史/阶段47-Q1-Gold评测口径修复与L3单实例纠偏.md` | 阶段 47-Q1：Gold `expected_status="passed"` 评测口径与合批汇总修复、L3 单实例 `_1` 定向归一化（5 条 gold 5/5、L3 全量 27/27）、P3-2 聚合分配文案修正 |
| `架构及其文档/05-历史与归档/历史/阶段47-R9与Q1后全量基线实测.md` | 阶段 47 R9与Q1后全量基线实测（提交 `7bdb74c8`）：环境自检、确定性门禁、非引擎 1893 passed / 真引擎 24 passed、Spec 156/156 residual 1、L3 引用 27/27、Gold 156 条首轮合并 153/156（supported 117/120、passed 5/5、覆盖率 1.0）与 g56/g98/g155 归因及单例复跑 |
| `架构及其文档/05-历史与归档/历史/阶段47-Q2-角色同义与三方几何与IADS杂散清理.md` | 阶段 47-Q2：清零 156 基线 3 条失败根因（g56 角色同义清洗、g98 三方相对几何逐条锚回主锚点、g155 IADS 未声明同义杂散平台清理）；目标 3 条 ×3 真模型+真引擎 9/9、相邻 8 条 ×3 24/24、离线 489 passed、真引擎 24 passed、门禁全绿 |
| `架构及其文档/05-历史与归档/阶段48-统一资产库与equip_data接入规划.md` | 阶段 48 方案 B 统一资产库路线、进度登记与探针结论 |
| `架构及其文档/05-历史与归档/实测报告/测试想定100条实测报告-20261202.md` | 第一批 100 条实测报告（当时口径，已归档并补现行口径对照注记） |
| `架构及其文档/05-历史与归档/实测报告/测试想定100条实测报告-20261204.md` | 第一批 100 条复测报告（当时口径，已归档并补现行口径对照注记） |
| `架构及其文档/05-历史与归档/实测报告/测试想定第二批100条实测报告-20261204.md` | 第二批 100 条实测报告（当时口径，已归档并补现行口径对照注记） |

### 2.3 历史（只读，不要引用其中数字）

- `架构及其文档/05-历史与归档/历史/阶段1..59-*.md` —— 76 篇逐阶段实现记录与证据链（含阶段 47 的 D0/R0–R9、定向攻击接近几何、ENG-02 零发射豁免补齐、阶段 51 SEEK-01、阶段 52–54 编队 Slice 1–3、阶段 59 方向 B 收口）
- `架构及其文档/05-历史与归档/归档/` —— 旧链路样例

> 阶段文档里的能力数字、角色数、机型数**一定是过期的**。`架构及其文档/03-需求与能力边界/基础需求.md` 已明文规定：与 `gold.json` / 当前代码冲突时以 `gold.json` / 代码为准。

## 3. 常见任务 → 从哪开始

| 任务 | 起点 |
|---|---|
| 新增平台角色 | `afsim_lg/laydown/roles.py`，同步 `tests/nlu/gold.json` |
| 新增装备类型 | `afsim_lg/laydown/schema.py` 的 `Equipment` → `afsim_lg/catalog/components/`（组件族）+ `afsim_lg/laydown/build_ir/` → gold（`render.py` 已降为兼容壳） |
| 改归一化规则 | `afsim_lg/domain/rules/`，Pass 顺序在 `laydown/pipeline.py` 的 `PASSES` |
| 改验收口径 | `afsim_lg/acceptance/` 与 `laydown/build.py` 的检查函数 |
| 改行为编译 | `afsim_lg/laydown/behavior_compiler.py` |
| 新增机型 | `afsim_lg/assets/curated_overlay.json` 的 `models[]`，再跑 `scripts/compile_catalog.py --check` |
| 改 B/S 接口 / CZML | `afsim_lg/web/`（路由与任务）、`afsim_lg/db/`（持久层）、`afsim_lg/viz/`（CZML 与军标） |
| 起新 slice | `架构及其文档/05-历史与归档/阶段47-架构演进路线（交接版）.md` §3 路线 + §6 进度登记 |
| 查「某能力为什么这样实现」 | 先查 `架构及其文档/03-需求与能力边界/遗留问题.md`，再按阶段号查 `架构及其文档/05-历史与归档/历史/阶段N-*.md` |

## 4. 文档增改规则

1. 新文档必须归入上面三档之一，并在本文对应表格登记；不能只丢进 `架构及其文档/` 根目录。
2. 同一事实只允许一个权威来源。其它位置只写指针（`见 架构及其文档/03-需求与能力边界/当前能力边界.md`）。
3. 改数字时先改 `gold.json` 与代码，再同步 `架构及其文档/03-需求与能力边界/当前能力边界.md`，最后才动阶段文档（且阶段文档只补「当时口径」）。
4. 阶段文档写完即冻结，后续修正写在新阶段文档里，不回改旧文档。
5. **进行中阶段的路线与进度文档留在 `架构及其文档/05-历史与归档/` 根**（如 `架构及其文档/05-历史与归档/阶段47-架构演进路线（交接版）.md`），阶段收尾后才移入 `架构及其文档/05-历史与归档/历史/`；已完成的 slice 记录（如 `阶段47-R2-*.md`）完成即入历史。
6. 需实跑才能得到的数字（pytest 项数、回归通过率、gold 全量通过率、资产库编译条数）不写成静态事实，统一写「待实测 + 权威来源指针」。
