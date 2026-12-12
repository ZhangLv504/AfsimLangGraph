# 项目进度总览

## 交接快照

- **当前阶段**　双模式架构重塑已落地（`laydown` 纯态势必达 × `tactic` 战术行为，与 `single`/`blueprint` 输出格式正交），阶段 48 统一资产库 B0–B3 已完成；本文件建立时最新本地提交为 `9676a4cc`（#186 协同行为修复轮修复）。
- **正在进行**　Stage-2 行为抽取三类短板定向修复已完成并复测（actor 主语阵营校核、wingman/share_track 槽位收敛、L3 裸命令预检，见最近变更）；ENG-02 零发射豁免补齐（目标已毁 / EMCON 静默，已登记阶段 47 交接版 §6）已完成并全量复测（1205 passed）；B/S 走查与文档统一修订/冗余清理均已完成。下一步为后续能力切片（按阶段 47 交接版由用户选定）；`git push` 已获用户确认，随本次文档同步一并执行。
- **阻塞与注意点**　无代码阻塞。注意：文档内多处数字（gold 条数、角色/机型数、pytest 项数）为各阶段当时口径且相互不一致，冲突时以 `tests/nlu/gold.json` 与代码为准，需实跑的数字不得写成静态事实；历史阶段文档中的数字为当时口径，不回改。本地 `models/`（3D 模型，分发受限）与 `.archify/` 工具产物不入库，已加入 `.gitignore`。
- **下一步**　① `git push`（已获用户确认，当前分支 ahead 于 `origin/main`）；② 后续能力按阶段 47 交接版顺序由用户选定。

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
