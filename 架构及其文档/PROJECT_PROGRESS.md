# 项目进度总览

## 交接快照

- **当前阶段**　双模式架构重塑已落地（`laydown` 纯态势必达 × `tactic` 战术行为，与 `single`/`blueprint` 输出格式正交），阶段 48 统一资产库 B0–B3 已完成；本文件建立时最新本地提交为 `9676a4cc`（#186 协同行为修复轮修复）。
- **工程进度**　Stage-2、ENG-02 与 B/S 走查已完成。工程演进 M1–M4 已完成，M4.3 已通过独立复核。详见[长期架构设计与分阶段实施手册](01-架构与设计/长期架构设计与分阶段实施手册.md) §13.16–§13.22。
- **使用决策（2026-12-13）**　用户确认当前使用单机版，M5（多用户与独立执行进程）暂不实施，保留未来升级选项。
- **阻塞与注意点**　无代码阻塞。注意：文档内多处数字（gold 条数、角色/机型数、pytest 项数）为各阶段当时口径且相互不一致，冲突时以 `tests/nlu/gold.json` 与代码为准，需实跑的数字不得写成静态事实；历史阶段文档中的数字为当时口径，不回改。7 项曾缺失 `@pytest.mark.engine` 的真引擎用例已补齐标记，其中 `test_formation_holding.py::test_deploy_pure_laydown_runs_holding_check` 在离线无 Ollama 时仍为既有基线问题；此外 `afsim_lg/application/generation.py`（约 1,576 行）内部阶段待后续渐进拆分。本地 `models/`（3D 模型，分发受限）与 `.archify/` 工具产物不入库，已加入 `.gitignore`。
- **下一步**　继续使用单机版。S1 真实使用基线首轮 40 条复跑已完成（见 [S1基线样本与运行记录](02-使用与运维/S1基线样本与运行记录.md) §8），下一步选定 F1～F6 中的第一个改进问题、用同一批样本复测，满意度列待人工填写；其后按实际使用反馈安排改进。未来有升级需求时，再按实施手册 §9 与 §12 评估 M5。

## 里程碑

- [x] 部署态模板主线（`laydown` 纯态势）与三层蓝图链路（`blueprint`）可运行、可验收
- [x] 双模式架构重塑：移除 `pure` 门禁，`mode`（`laydown`/`tactic`）× `format`（`single`/`blueprint`）正交；`laydown` 零 LLM `fallback_synth` 必达
- [x] 行为三级漏斗：L1 受控宏 → L2 9×16 原子积木 → L3 RAG 自由脚本，含 `repair_behavior()` 专属修复、失败分源与原始底座懒回退
- [x] #186 A射B导协同修复：修复轮保留 behaviors IR 渲染协同全局定义，`add` 挂载静态检查补盲；真模型复跑首轮 passed（commit `9676a4cc`）
- [x] 统一资产库接入（`equip_data` 离线编译 + 61 型人工审校表，型号确定性链接）
- [x] 桌面 PySide6 GUI 移除并备份至 `beifen/desktop-gui-20261211/`，仅保留 CLI 与 B/S 工作台
- [x] 文档统一归档至 `架构及其文档/` 并建立 `DOC_INDEX.md` / 本进度入口

## 待办

- [x] L2/L3 真模型 + 真引擎补测：6 条非 12 固定宏战术需求（`on_track_lost`+停火、`on_message_received` 联动、`maneuver_evade`、`maneuver_orbit`、L3 自由脚本、严格模式各 1 条）已实测并记录汇总表现；原子 jam_on 误套 SEAD 因果验收、同触发矛盾开关动作两处确定性缺陷已修复并补单测
- [x] B/S 工作台走查（`python -m afsim_lg.web.server --port 8000`）：发现启动期数据库初始化失败被永久锁死为 503（任务已入库但方案详情/CZML 永远不可用、兵力树为空），已修复为限流自愈并浏览器实测通过（历史方案加载、新建生成自动打开、兵力树与三维态势正常）；`git push` 由用户确认后执行
- [x] 未跟踪文档归位入库（`979a79da`）：3 份测试想定实测报告已归入 `05-历史与归档/实测报告/` 并补现行口径对照注记；`经典装备.md` 已归入 `03-需求与能力边界/` 并补与机型目录的口径说明；`架构流程图.svg` 订正旧措辞后入库 `01-架构与设计/架构重塑/`；`models/`（分发受限）与 `.archify/` 工具产物不入库、已 gitignore，`code-workspace` 已入库
- [ ] 后续能力（按阶段 47 交接版顺序，由用户选定）：定向攻击接近几何、R9 多营/新想定族（EMCON/目标已毁豁免口径已由 ENG-02 完成，见最近变更）

## 最近变更

- 2026-12-13　S1 真实使用基线首轮复跑完成（进行中，待选第一个改进问题）：40 条样本经用户确认后逐条 CLI 复跑（`s1-batch01-*`，含 1 次中断后同标识重跑），结果 `passed` 25、`degraded` 6、`unsupported` 5、`failed` 4，可交付 31/40，墙钟 p50 16.2 秒、最大 70.6 秒且主要由模型调用构成；初核为简单 9/9 与多约束 9/9 状态符合、不支持 4/4 如实披露、非场景 3/3 正确拒绝，历史失败的 3 条样本已有改善。基线发现 F1 时间矛盾样本被静默 `passed`（唯一预期不符）、F2 矛盾样本因误解析触发动态编队门禁而失败、F3 模糊位置默认值无披露、F4 平台数量警告频繁误报、F5 长文本角色回退已披露、F6 两条长尾（S1-LNG-04 的 `mission` 14.8 秒异常高）；本批未改生成代码，满意度与细核待人工填写，详见 [S1基线样本与运行记录](02-使用与运维/S1基线样本与运行记录.md) §8。此前只读盘点与样本圈定见同文 §1～§3；未跑全仓测试、真实 MySQL 事务与浏览器验证（本批为 CLI 出口，保存维度不适用）。
- 2026-12-13　M4.3 已完成。新增纯标准库指标端口 `ports/metrics.py` 与只读基线/诊断服务 `application/metrics.py`（不依赖 `db`/`web`/`viz`，`manifest.json` 键集合零改动），实现排队/执行/入库耗时（p50/p95/p99 与冷热启动/并发切片）、完整报告率、可交付比例、入库失败率（含禁用除母与补录重试单列）、重复运行冲突数、历史兼容率及按 `(code_commit, config_digest, model_id, dataset_version)` 低基数分组，无样本显式显示「无数据」并附本机基线免责声明；`TaskRegistry` 容错落盘旁路 `task_metrics.json`；新增 Web 路由 `GET /api/metrics/baseline`、`GET /api/runs/{run_id}/diagnostics`、`GET /api/scenarios/{scenario_id}/diagnostics`，CLI 新增 `metrics-baseline` 与 `diagnose`，前端在 `ChecksPanel.vue` 内嵌脱敏运行诊断卡片并在 `TopBar.vue` 增加 `MetricsModal.vue` 基线弹窗。验证：M4.3 后端 5 passed + 9 文件后端回归 120 passed、`lint-imports` 9/9 kept、前端 16 passed（`test:tasks` 6 + `test:documents` 8 + `test:diagnostics` 2）+ `typecheck` + `build` 通过。详见实施手册 §13.22。

- 2026-12-13　M4.2 已完成。扩展 `scenario_tasks` 持久字段（`run_id`、`parent_task_id`、`worker_id`、`last_heartbeat_at`、`request_json`、`result_summary_json`、`recovery_status`、`state_version` 等）及旧库幂等 `init_schema()` 增量补列；新增恢复契约 `ports/recovery.py`、诊断与人工补偿服务 `application/recovery.py`、乐观锁仓储 `db/recovery.py` 及 `/api/tasks/recovery`、`/api/tasks/{id}/recovery`、`/api/tasks/{id}/recover` 接口，覆盖完整报告缺库幂等补录、任务投影修复、中断标记与新标识重跑、存疑/存活执行者拒绝接管（409）、损坏/越界报告标记导入失败及断库显式降级。验证：恢复专项 9 passed、后端 13 文件（`-m "not engine"`）169 passed、导入约束 9/9 kept、前端 14 项测试 + 类型检查 + 生产构建通过，MySQL DDL 离线编译通过。详见实施手册 §13.21。

- 2026-12-13　M4.1 补充复核与异常边界修复已完成。针对复核发现的 P1-01（`done` 事件集中在 `GenerationService._generate()` 成功封装结果并隔离 `_write_model_calls()` 旁路异常后统一发布）、P1-02（`TaskRegistry._execute()` 将 `_use_application_events()`、路径解析、watcher 启停清理及收尾入库均纳入异常边界，防止卡死在 `queued`）和 P2-01（无明确标识的早期失败请求改用 `req-<uuid>` 唯一临时 ID 替代共享 `"pending"` 占位符）完成修复并补充 4 项复现回归。验证：事件专项 18 passed、后端 12 文件（`-m "not engine"`）160 passed、导入约束 9/9 kept、前端 14 项测试 + 类型检查 + 生产构建通过。详见实施手册 §13.20。

- 2026-12-13　M4.1 已完成。新增纯标准库应用事件契约 `afsim_lg/ports/events.py`（10 字段 `GenerationEvent`、`EventSink`、`NullEventSink`、`TaskEventGate`、`InMemoryEventSink`、`TaskEventEmitter`），应用层 `GenerationService`/`generate` 支持可选 `event_sink` 注入并覆盖正常阶段、重试 `attempt` 递增与发布失败终态，Web 层通过 `TaskEventAdapter` 切换默认任务进度来源为应用事件并保留 `_RunWatcher` 兼容与单源防重推，`TaskEvent`/`TaskSnapshot`/SSE `since` 语义与 CLI JSON 输出不变。验证：后端 12 文件（含新增 `tests/test_application_events.py` 14 项）`-m "not engine"` 156 passed、导入约束 9/9 kept、前端 14 项测试 + 类型检查 + 生产构建通过。未连接真实 Ollama/`mission.exe`/MySQL/浏览器。

- 2026-12-13　M3.3 已完成。可从历史索引按需复制文档，原始需求只读，运行归属由用户单独登记。修复历史同步时间舍入导致的重复导入。后端定向 142 项、前端 14 项、导入约束 9 条、类型检查、生产构建和临时库浏览器走查通过。未批量迁移，未连接实际 MySQL。

- 2026-12-13　M3.2 已完成。顶栏「方案文档」支持编辑、复制、版本比较、恢复与冲突合并。断库或网络失败时保留本页草稿，重试去重。后端定向 130 项、前端 11 项、导入约束 9 条及生产构建通过，在临时 SQLite 和无头 Chrome 完成双页面与窄屏验证。

- 2026-12-13　M3.1 文档修订后端。新增本地项目、文档和不可变修订三张表及 7 个文档接口，支持重试去重、过期基版冲突及追加式恢复。19 项专项测试通过。SQLite 文件库与内存库已验证，MySQL 仅做离线建表语句编译。未启用历史导入或改写旧运行。

- 2026-12-13　M2.3 第二轮复核（P2-4、P3-3、P3-4）。审计按对象身份和唯一名称匹配列表变化，未覆盖的历史问题单列为未验证，依赖表通过 `static_audit` 保留完整静态结果。34 份样例复现 79 条历史提示，没有新增提示。空样例下 6 组历史问题全部未验证。详见[实施手册](01-架构与设计/长期架构设计与分阶段实施手册.md) §13.15。

- 2026-12-13　M2.3 复核问题收口（`fix(pipeline)`）：[pipeline_audit.py](../afsim_lg/laydown/pipeline_audit.py) 收紧 5 项审计问题——P2-1 用 `KnownMultiWrite` 锁定 13 个多写字段预期写入者序列并检出新增/删减/乱序漂移；P2-2 区分 `platforms` 列表增删与存活平台就地属性改写，暴露并登记 `apply_iads_chain -> formation`（6 处）；P2-3 对 `RequirementSpec` 全面独立深拷贝；P3-1 改用 `downstream_readers` 严格统计后续读取，将 `speed` 纳入只写字段（共 16 项）；P3-2 分级 `known_undeclared_writes` / `new_undeclared_writes` / `resolved_known_undeclared`，允许历史漏标减少。[test_pipeline_audit.py](../tests/test_pipeline_audit.py) 补齐 5 项针对性回归；`pipeline.py` 与领域规则零改动。验证：`lint-imports` 9/9、`test_pipeline_audit.py` 12 passed、`test_pipeline_audit.py + test_laydown.py + test_laydown_v2.py + test_requirement_spec.py + tests/golden` 395 passed、全仓收集 1385 项。详见手册 §13.14。

- 2026-12-13　M2.3 完成（`feat(pipeline)`，M2 全部收口）：新增只读管线审计模块 [pipeline_audit.py](../afsim_lg/laydown/pipeline_audit.py) 与测试 [test_pipeline_audit.py](../tests/test_pipeline_audit.py)，保持 `PIPELINE` 40 个 Pass 顺序与领域规则逻辑零改动；导出可 JSON 序列化只读依赖表（含约束说明与测试引用）；`audit_pipeline_static()` 通过真实管线（0 错误、13 项已登记多写、15 项只写字段）并在合成夹具上覆盖各类违约；`audit_pipeline_dynamic()` 在 34 份 golden 样例上实跑捕获 4 个 Pass 存在 `writes` 漏标（`normalize_headings -> route/speed`、`avoid_formation_overlap -> relative`、`project_v2_entities -> missions`、`apply_formation_shape -> formation`），按 §6.3 锁定为只读提示基线；34 份 golden 样例确定性与含 `auto_notes` 幂等全通，7 组代表性未归一化样例确定性与功能字段幂等全通，空输入与纯空战不适用 Pass 无操作验证通过。验证：`lint-imports` 9/9、`tests/test_pipeline_audit.py` 7 passed、`tests/test_pipeline_audit.py + test_laydown.py + test_laydown_v2.py + test_requirement_spec.py + tests/golden` 390 passed、M1 定向集 110 passed、全仓收集 1380 项；未跑全仓、`@pytest.mark.engine` 套件、真实 Ollama/MySQL 与浏览器。详见手册 §13.13。

- 2026-12-12　M2.2 复核问题收口（`fix(output)`）：导出器 `schema_version` 与 `contract.manifest_schema_version` 同口径（缺省按 1、显式 1/2 保留、非法或不支持取值归 `None` 且不崩溃）；`_KNOWN_MANIFEST_KEYS` 补入 `requirement_spec_summary`（shadow 字段不再误判为未知）；`formats.py` 新增 `BLUEPRINT_FORMAT` / `run_prefix` / `is_blueprint_format()` / `run_prefix_for()`，`generation.py`、`web/task_runner.py`、`ui_data.py` 的格式分派、目录前缀与 `FORMAT_LABELS` 统一走注册表；`artifacts.py` 路径边界改为严格 `resolved_root not in target.parents`，并补一条经 `run_attempt` 接线的越界产物集成测试；导出器 `degradations` / `default_fallbacks` 仅接受列表，`model_calls` 汇总新增 `failed` 与 `elapsed_sec`；`架构.md` §8 补充 `export-summary`。验证：`lint-imports` 9/9、M2.2 定向 + IR/蓝图/golden 122 passed、M1 定向集 110 passed、全仓收集 1373 项；未跑全仓、engine 套件、真实 Ollama/MySQL 与浏览器。详见手册 §13.12。

- 2026-12-12　M2.2 完成（`feat(output)`）：改造前先建立两种输出格式的基线对照（`tests/test_output_formats.py` 锁定文件树、逐文件 sha256/行数/字节数与跨格式同内容）；新增 `application/formats.py` 集中有效格式键，`requests.py`/`results.py`/`cli.py`/`web/schemas.py` 改用注册表，数据库读取侧历史投影保持独立，契约测试 `tests/test_format_registry.py` 10 项锁定 CLI choices、Web 字面量、`deploy()` 未知格式不建目录与 `web/src/api/types.ts` 联合类型；`afsim_ir/serialize_common.py` 统一两种序列化器的文件映射构造，未动 `_compose_legacy` 与渲染文本；新增 `application/artifacts.py` 为运行产物发布补路径安全校验（越出 run_dir、规范化重名、Windows 大小写冲突、文件与目录同名），先校验后写入；新增只读导出器 `application/export.py` 与 CLI `export-summary`，只读已有 manifest 与运行目录，覆盖空值、中文、v1 旧报告、未知字段与非有限数，拒绝写入源运行目录。验证：`lint-imports` 9/9、M2 离线集（含 4 个新测试文件）192 passed / 2 deselected、M1 定向集 110 passed、行为与核心集 458 passed、全仓收集 1354 项（engine 15 项）；未改 `web/src`，未跑全仓、engine 套件、真实 Ollama/MySQL 与浏览器。详见手册 §13.11。

- 2026-12-12　M2.1 复核问题收口：结构校验失败统一为 `ModelSchemaError` 并回写调用留痕；新增 `AFSIM_MODEL_BUDGET_SEC` 使总时间预算在 CLI/Web 生效（默认不设上限）；调用留痕落盘 `model_calls.json`（manifest 不变）；第 9 条导入约束覆盖全部顶层模块；同步 `AFSIM_MODEL=fake` 与导入约束条数文档口径。验证：网关契约 60 passed、M1 定向集 110 passed、M2 离线集 85 passed / 2 deselected、行为与核心集 458 passed、`lint-imports` 9/9、全仓收集 1307 项。详见手册 §13.10。
- 2026-12-12　M2.1 完成：统一模型诊断异常分类（`ports/model.py`）、`llm.py` 零重试与凭据/请求脱敏、`OllamaGateway`/`get_gateway` 支持按请求独立 `Settings` 与 `AFSIM_MODEL=fake` 离线后端、迁移 `_repair_laydown`/`parse_contract`/`GenerationService` 全部阶段至 `ModelGateway` 注入并记录 `ModelCallRecord`；[pyproject.toml](../pyproject.toml) 新增第 9 条禁直连 `afsim_lg.llm` 契约（`lint-imports` 9/9 通过）。验证：`test_model_gateway_contract.py + test_model_gateway.py` 51 passed、M1 定向集 110 passed、§10.3 M1/M2 离线集（`-m "not engine"`）136 passed / 2 deselected、行为与核心单测集（`-m "not engine"`）382 passed、全仓收集 1298 项（未跑全仓、`@pytest.mark.engine` 套件、真实 Ollama/外部服务/MySQL/浏览器）。详见手册 §13.9。
- 2026-12-12　M1.4 完成与收尾修正：提取 CLI/Web 共用应用服务，解除 `parse.py`/`repair.py`/`blueprint` 对 `build.py` 的反向依赖，`deploy()` 保留原签名与返回契约；先后修正 `GenerationResult.from_report` 对历史 `meta={"run_dir": None}` 及保留键覆写的兼容性，以及 `payload_from_run` 中 `manifest.run_id` 与运行目录名一致性校验（防止异名目录报告覆盖已入库记录）；补齐 7 项真引擎测试 `@pytest.mark.engine` 标记并同步手册 §10.3 命令。新增 3 条导入契约（`lint-imports` 8/8 通过）与 `tests/test_application_generation.py`（11 项）。验证：`tests/test_db.py` 15 passed、M1 定向集 110 passed、M1/M2 离线集（`-m "not engine"`）113 passed / 2 deselected、`test_formation_holding.py + test_iads_nonucav.py`（`-m "not engine"`）23 passed / 5 deselected、`engine` 标记共 15/1275、全仓收集 1275 项（未跑全仓、`@pytest.mark.engine` 15 项套件、真实 MySQL/Ollama/前端浏览器；核心 8 文件回归集 391 passed 于 `ae3a64b9` 执行）。详见手册 §13.8。
- 2026-12-12　M1.3 已统一五条报告构造路径及原子发布，保留旧报告读取和重导入时的用户编辑。11 组文本产物与基线一致，102 项定向测试及 5 条依赖检查通过。全仓收集 1263 项，未全量运行。详见手册 §13.7。
- 2026-12-12　M1.2 已区分执行、交付与保存状态，修复未入库却提示已入库的问题。后端定向测试 63 项、前端测试 6 项和依赖约束 5 条通过。类型检查、生产构建和模拟失败报告的浏览器走查通过，详见手册 §13.6。
- 2026-12-12　M1.1 完成。Web 排队前独占创建运行目录，CLI 和蓝图自动标识使用同一分配器。指定运行根目录对生成、监听和入库一致生效。53 项定向测试和 5 条依赖约束通过，6 个进程争用时分配了 48 个独立目录。显式 CLI 标识仍可复用目录。
- 2026-12-12　长期架构设计提案已成文。5 项定向测试和 5 条导入约束通过。另用隔离测试复现 Web 同秒排队标识冲突、未入库却发送已入库消息两项问题，未修改代码。验证范围见手册 §1.2 与 §10.2。
- 2026-12-12　ENG-02 零发射豁免补齐（`feat(acceptance)`）：行为验收新增两类确定性零发射豁免，与 ENG-01 同风格（`passed` + warning + 稳定 code，绝不静默跳过）——①目标已被友方他机提前击毁（`WEAPON_HIT` KILLED/DESTROYED 或 `kills` 证据、击毁者同边可确认、存活期内无进射程采样，`engagement_target_destroyed`）；②EMCON 静默期从未开机且有挂载/关机证据、0 次主动探测（`engagement_emcon_silent`）。四条交战/行为检查共用统一入口，存活期进圈未打、开机后进圈未打、无证据情形仍判 `failed`，不改变任何能力 `support_level`。新增 12 条单测（正反向）；lint-imports 5/5 KEPT；全量 pytest 1205 passed。详见 `05-历史与归档/历史/阶段47-ENG-02零发射豁免补齐.md`。未执行 `git push`。
- 2026-12-12　Stage-2 收敛审查修复（`fix(tactic)`）：① `_clause_subject_side` 改传完整 span——引文子句至引用末尾已含阵营词时禁止跨句借主语，上一子句分段主语不唯一（红蓝并列）时跳过校核，避免误改误拒合法他方规则；② `_bare_command_problems` 改深度感知：组件 kind 白名单只查顶层，子块内 `edit transmitter/receiver/mode` 等合法嵌套正确递增/配对回落，顶层 `route`/`aux_data`/`track_manager` 块与 `commander`/`command_chain` 单行属性放行，裸设备名与 `set` 等伪命令仍拦截。新增 4 条单测；未跟踪文档待办已勾选完成（`979a79da` 归位结果），快照过时描述已移除。
- 2026-12-12　Stage-2 行为抽取收敛（`fix(tactic)`）：① actor 阵营与子句主语确定性校核——side 选择器按上一子句主语纠偏、group/slot 指向他方直接报错回灌，`on_track_lost` 停火不再把红方动作记到蓝方（复测转 L3 首轮交付，attempts 2→1）；② `wingman_cover`/`share_track` actor 必须在长僚槽位内（宏强制唯一 wingman、原子 share_track 拒无槽位站台），跨平台消息联动不再被误吞进僚机链（复测 attempts 3→1、不再以 wingman 检查失败收场，L3 层仍受 LLM 槽位幻觉波动）；③ L3/`repair_behavior` 片段裸命令预检（edit 顶层裸设备名、`add` 后非组件 kind 在落盘前拦截，脚本区豁免），非法修复片段不再白跑引擎（E1 复测 attempts 1、修复轮预检跳过后回退交付）。新增 7 条确定性单测；lint-imports 5/5 KEPT，行为相关套件 542 passed。未改动支持等级声明。
- 2026-12-12　冗余清理：删除与现行主文档重复的《项目生成模式详解》（StudyDoc）与仅含外链图片的《各种核心流程图》两篇；《架构轻量化与模型适配方案》删减为结论+现状对照+指针（原提案正文可从 git 历史取回）；《当前能力边界》删除 §6–§10 历史测量日志改为归档指针；B/S 规划 Phase 1/2 交付清单压缩为状态行；技术方案选型删除 LangGraph 历史论证小节。`05-历史与归档/` 未动。
- 2026-12-12　非历史文档统一修订：`架构及其文档/` 下 01–04 类与索引/进度共 26 篇按现行代码事实更新（双模式正交、Stage A/B/C 与 L1/L2/L3、40 Pass、gold 148、回归 27、pytest 收集 1184、FTS 默认检索、数据库自愈、兵力树设备展开；删除 `pure`/`router`/GUI/`AFSIM_RENDER`/`AFSIM_CHECKS` 等已下线口径）。学习类《想定分析模式与多链路生成案例解析》整体重写为现行双模式（含五个真实现行案例）；`05-历史与归档/` 内容未动。
- 2026-12-12　兵力树设备展开（`feat(web)`）：点击平台实例展开其挂载设备子树（mover/传感器/武器/处理器/通信，含 edit platform 行为块追加的实例级设备），点击设备再展开参数名值表（子块以点路径拍平如 `transmitter.power`）；数据由后端从运行产物解析（蓝图组件引用回溯 components 定义），产物缺失时按装备类别兜底。浏览器实测：红方战斗机雷达的探测距离/功率/频率等参数正确呈现。
- 2026-12-12　B/S 工作台走查修复（`fix(web)`）：服务启动时数据库初始化失败被写入 `app.state.db_error` 后，健康检查与方案接口永久信任该缓存返回 503——即使数据库随后恢复、且任务入库已成功（scenario 205），前端仍选不中方案、兵力树为空。现 `recovering_schema_error` 限流重试初始化，健康与方案接口在恢复后自动放行；浏览器实测历史方案加载、新建生成自动打开、兵力树/地图/验收面板均正常，新增自愈回归测试 1 项。
- 2026-12-12　L2/L3 真模型补测（6 条非固定宏需求，真 Ollama `qwen2.5-coder-7b` + 真 `mission.exe`）：`maneuver_evade`/`maneuver_orbit` 两条 L2 首轮通过（`deliverable=true`，`status=degraded` 仅因能力近似披露）；`on_track_lost` 停火、`on_message_received` 联动、L3 自由脚本三条行为验收未过、修复无效后正确懒回退交付纯态势（验收如实拦截 LLM 抽取错误：停火规则 actor 阵营颠倒、联动规则误用僚机掩护宏、修复片段含非法命令）；严格模式（`fallback_to_laydown=False`）正确返回 `failed`/`BEHAVIOR_STRICT_FAILED` 不交付。修复两处确定性缺陷：原子 `jam_on` 不再误套 SEAD 的 ESM 因果验收（改由行为原子按干扰事件验收）、同触发 `jam_on+jam_off` / `sensor_on+sensor_off` 编译期拒绝（复跑 E2 转入 L3 且真实干扰 348 次）。验证：相关套件 220 passed，新增回归测试 2 项。
- 2026-12-12　文档统一归档：已跟踪文档（106 文件）用 `git mv` 迁入 `架构及其文档/` 五类目录，新建 `DOC_INDEX.md` 与本文件，修正现行文档相对链接并跑 `lint-imports` 确认无影响（`cf43f6be`）。
- 2026-12-11　`9676a4cc` fix(tactic)：修复 #186 协同行为修复轮丢失 COOP 全局定义；验证 525 项相关测试通过、真引擎协同闭环 1 项通过、#186 真模型复跑首轮 passed（79 次上行更新，73.1s 命中）。
- 2026-12-11　`1fee7a37` / `76add543` 两轮代码瘦身：移除桌面 GUI、`acceptance_legacy` 双栈、旧渲染/网关兼容代码，统一阵营常量。
- 2026-12-11　`04d224be` 切片 3：L1/L2/L3 三层行为体系、故障分诊、懒回退、实体原文依据门禁与架构文档更新。
- 2026-12-10　`88398233` / `2cfe6262` Phase 1B/1A：蓝图格式统一、移除 `pure` 门禁、三端双模式切换；纯态势必达内核与零模型兜底合成。
