# 项目进度总览

## 交接快照

- **当前阶段**　双模式架构重塑已落地（`laydown` 纯态势必达 × `tactic` 战术行为，与 `single`/`blueprint` 输出格式正交），阶段 48 统一资产库 B0–B3 已完成；本文件建立时最新本地提交为 `9676a4cc`（#186 协同行为修复轮修复）。
- **正在进行**　文档统一归档已完成（`cf43f6be`）；L2/L3 非固定宏战术真模型补测已完成（6 条，见最近变更），发现并修复原子 jam_on 与同触发矛盾开关两处确定性缺陷。下一步为 B/S 工作台人工走查（等用户确认）与 `git push`。
- **阻塞与注意点**　无代码阻塞。注意：文档内多处数字（gold 条数、角色/机型数、pytest 项数）为各阶段当时口径且相互不一致，冲突时以 `tests/nlu/gold.json` 与代码为准，需实跑的数字不得写成静态事实；仓库根 `Doc/` 下尚有未跟踪实测报告（`Doc/测试想定100条实测报告-*.md`、`Doc/架构重塑/架构流程图.svg` 已随目录迁入本目录但仍未跟踪）与根目录 `经典装备.md`，归位与否待用户确认，默认不提交（见 `AGENTS.md`）。
- **下一步**　① 完成 L2 原子积木 / L3 自由脚本真模型补测并记录汇总表现；② 人工走查 B/S 三维工作台（任务三，需用户确认后启动）；③ 确认后 `git push`（当前分支 ahead 于 `origin/main`，默认只做本地提交）。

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
- [ ] B/S 工作台人工走查（`python -m afsim_lg.web.server --port 8000`），确认后由用户决定 `git push`
- [ ] 未跟踪文档归位决策：`Doc/测试想定100条实测报告-*.md`（3 份，仍在仓库根 `Doc/`）、`架构及其文档/01-架构与设计/架构重塑/架构流程图.svg`、`经典装备.md`、`models/` 等，确认后再迁入或清理
- [ ] 后续能力（按阶段 47 交接版顺序，由用户选定）：Stage-2 行为抽取收敛、EMCON/目标已毁等豁免口径、定向攻击接近几何、R9 多营/新想定族

## 最近变更

- 2026-12-12　L2/L3 真模型补测（6 条非固定宏需求，真 Ollama `qwen2.5-coder-7b` + 真 `mission.exe`）：`maneuver_evade`/`maneuver_orbit` 两条 L2 首轮通过（`deliverable=true`，`status=degraded` 仅因能力近似披露）；`on_track_lost` 停火、`on_message_received` 联动、L3 自由脚本三条行为验收未过、修复无效后正确懒回退交付纯态势（验收如实拦截 LLM 抽取错误：停火规则 actor 阵营颠倒、联动规则误用僚机掩护宏、修复片段含非法命令）；严格模式（`fallback_to_laydown=False`）正确返回 `failed`/`BEHAVIOR_STRICT_FAILED` 不交付。修复两处确定性缺陷：原子 `jam_on` 不再误套 SEAD 的 ESM 因果验收（改由行为原子按干扰事件验收）、同触发 `jam_on+jam_off` / `sensor_on+sensor_off` 编译期拒绝（复跑 E2 转入 L3 且真实干扰 348 次）。验证：相关套件 220 passed，新增回归测试 2 项。
- 2026-12-12　文档统一归档：已跟踪文档（106 文件）用 `git mv` 迁入 `架构及其文档/` 五类目录，新建 `DOC_INDEX.md` 与本文件，修正现行文档相对链接并跑 `lint-imports` 确认无影响（`cf43f6be`）。
- 2026-12-11　`9676a4cc` fix(tactic)：修复 #186 协同行为修复轮丢失 COOP 全局定义；验证 525 项相关测试通过、真引擎协同闭环 1 项通过、#186 真模型复跑首轮 passed（79 次上行更新，73.1s 命中）。
- 2026-12-11　`1fee7a37` / `76add543` 两轮代码瘦身：移除桌面 GUI、`acceptance_legacy` 双栈、旧渲染/网关兼容代码，统一阵营常量。
- 2026-12-11　`04d224be` 切片 3：L1/L2/L3 三层行为体系、故障分诊、懒回退、实体原文依据门禁与架构文档更新。
- 2026-12-10　`88398233` / `2cfe6262` Phase 1B/1A：蓝图格式统一、移除 `pure` 门禁、三端双模式切换；纯态势必达内核与零模型兜底合成。
