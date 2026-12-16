# B/S 架构与 Cesium 三维可视化规划

- 文档定位：现行规划文档（阶段 48 后的 B/S 工作台与三维态势可视化扩展；Phase 1/2 已落地、Phase 3 已完成 P3-1 与 P3-3）
- 更新时间：2026-12-12
- 相关基线：`afsim_lg/ui_data.py`、`afsim_lg/wizard_view.py`、`afsim_lg/laydown/schema.py`、`afsim_lg/afsim/evt.py`（原 PySide6 桌面端 `afsim_lg/ui.py` 已于 2026-12-11 移除归档至 `beifen/desktop-gui-20261211/`）
- 核心目标：在保留现有 CLI 与正交双模式（`laydown`/`tactic` × `single`/`blueprint`）生成主线的基础上，建设基于 **Vue 3 + CesiumJS + FastAPI + MySQL (`afsim_bs_db`)** 的 B/S 三维想定工作台，使生成方案、航路轨道、传感器/火力包线、编组拓扑与仿真事件在浏览器三维地球中直观呈现并持久化管理。

---

## 1. 背景与目标

### 1.1 现状基础
- 数据适配层（桌面端时期的遗产，现由 B/S 复用）：
  - `afsim_lg/ui_data.py` 抽离了只读数据适配层，枚举、标签、门禁状态、资产统计与决策留痕均从代码权威表推导；
  - `afsim_lg/wizard_view.py` 建立了 `ICON_SYNONYMS` 与 `ROLE_ICONS` 的两级 icon 映射规则（机型精确匹配 → 角色默认近似）；
  - 核心链路已全面打通双模式（`laydown` 纯态势必达 / `tactic` 战术行为）× 双格式（`single`/`blueprint`）、`asset` 统一资产库直出以及 `mission.exe` 仿真与 `events.evt` 证据解析；生成任务完成后自动入库并打开三维态势。
- 桌面端已于 2026-12-11 移除（快照归档至 `beifen/desktop-gui-20261211/`），界面收敛为 CLI + 本 B/S 工作台；背景局限（桌面端无三维呈现、运行记录分散不便检索）已由本工作台解决。

### 1.2 建设目标
1. **B/S 化工作台**：浏览器访问即可提交自然语言想定、追踪执行进度、查阅多层验收与工程源码。
2. **Cesium 三维态势展示**：将 `Laydown` 结构与 `events.evt` 仿真事件转换为标准 CZML 时序场景，在 Cesium 地球中展示兵力部署、动态航路/波次、卫星轨道、探测/射程包线、指挥通信网与交战事件。
3. **MySQL 结构化持久化（`afsim_bs_db`）**：落地关系型数据库索引历史方案、平台实体、检查项与关键事件，支持筛选检索与 `workspace/runs/` 存量目录同步。
4. **架构零侵入**：不破坏 `afsim_lg` 现有核心链路及 `pyproject.toml` 中的 `import-linter` 分层契约。

---

## 2. 总体 B/S 技术架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ 浏览器前端：web/ (Vue 3 + TypeScript + Vite + Pinia + CesiumJS)          │
│  ├─ 全屏 Cesium 3D 地球（CZML 时序渲染、图层开关、时间轴、实体拾取）     │
│  ├─ 左侧工作台（新建想定 / 历史方案检索 / 兵力编制树 flyTo）            │
│  └─ 右侧详情面板（平台属性 / 验收检查项 / 战术与留痕 / main.txt 预览）   │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ HTTP REST + SSE（进度流）
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ 后端服务：afsim_lg/web/ (FastAPI + Uvicorn)                              │
│  ├─ 调度层：ThreadPoolExecutor 后台执行 deploy / deploy_blueprint / asset│
│  ├─ 适配层：复用 afsim_lg/ui_data.py（零重复硬编码）                     │
│  ├─ 可视化层：afsim_lg/viz/czml.py（Laydown + events.evt → CZML）        │
│  └─ 持久层：afsim_lg/db/（SQLAlchemy 2.0 + PyMySQL）                     │
└────────────────┬───────────────────────────────────┬────────────────────┘
                 │                                   │
                 ▼                                   ▼
   MySQL: afsim_bs_db (localhost:3306)     workspace/runs/<run_id>/
   • scenarios（方案主表）                  • main.txt / globals.txt / components/
   • scenario_platforms（平台明细）         • laydown.json / manifest.json
   • scenario_checks（验收检查项）          • mission_stdout.log
   • scenario_events（关键仿真事件）        • output/events.evt / events.aer
   • scenario_tasks（异步任务状态）
```

### 2.1 技术选型说明

| 层级 | 选型 | 理由 |
|---|---|---|
| 前端框架 | Vue 3 + TypeScript + Vite + Pinia | 强类型对接 Pydantic 模型；组件与图层状态解耦，可支撑百级平台与多面板联动 |
| 三维引擎 | CesiumJS + `vite-plugin-cesium` | 原生支持 CZML 时序推演、3D/2.5D/2D 切换及高精度地理坐标 |
| Web 后端 | FastAPI + Uvicorn | 与 Python 3.12 / Pydantic v2 同栈直连，直接调用 `afsim_lg` 核心函数，自动生成 OpenAPI 文档 |
| 实时通信 | SSE（Server-Sent Events） | 单向状态推送轻量可靠，适合实时汇报解析、归一化、渲染、仿真、验收进度 |
| 数据持久 | SQLAlchemy 2.0 + PyMySQL → MySQL 8.x | 结构化存储与条件查询；双存储策略避免大体积日志与仿真工程文件膨胀数据库 |
| 部署形态 | 开发期前后端分离（Vite 代理 `/api`）；交付期 `web/dist/` 由 FastAPI 静态托管 | 兼顾热更新开发效率与单进程便捷部署 |

### 2.2 双存储职责边界
- **MySQL（`afsim_bs_db`）**：存储可检索的结构化数据（方案摘要、平台坐标与装备、检查项、关键事件摘要、任务状态、收藏与标签）及轻量 JSON 快照。
- **文件系统（`workspace/runs/<run_id>/`）**：保留原始 AFSIM 工程目录（`main.txt`、`components/`、`customer/`）、完整仿真日志（`mission_stdout.log`）与全量原始事件文件（`output/events.evt`、`output/events.aer`）。
- **本地 JSON（`workspace/templates.json`）**：常用想定模板（`id/name/requirement/mode/format/created_at/updated_at`，`schema_version=1`），由 `afsim_lg/application/templates.py` 的 `TemplateStore` 原子写入；不新增数据库表、不依赖数据库连接，数据库未配置时模板接口仍可用，不进入 `manifest.json` 与导出契约。

---

## 3. 目录结构规划

新增代码全部作为**可选扩展层**挂载，不影响原有 CLI（`afsim_lg.cli`）与桌面端（`afsim_lg.ui`）：

```text
AfsimLangGraph/
├─ afsim_lg/
│  ├─ config.py                  # 统一读取数据库与 Cesium 配置（环境变量 / code/ 本地文件）
│  ├─ db/                        # [新增] MySQL 持久层（仅依赖 config 与标准库/SQLAlchemy）
│  │  ├─ __init__.py
│  │  ├─ engine.py               # Engine / SessionLocal / 建表初始化
│  │  ├─ models.py               # ORM 模型：Scenario, ScenarioPlatform, ScenarioCheck, ScenarioEvent, ScenarioTask
│  │  ├─ repository.py           # CRUD、条件分页、同步 workspace/runs/
│  │  └─ sync.py                 # 扫描本地历史 run_dir 幂等导入 afsim_bs_db
│  ├─ viz/                       # [新增] 三维可视化数据编译器
│  │  ├─ __init__.py
│  │  ├─ icons.py                # 复用 wizard_view.py 映射，输出前端军标/模型 icon_key
│  │  └─ czml.py                 # Laydown + EvtSummary → 标准 CZML 文档
│  ├─ application/               # 应用服务层（含 templates.py：TemplateStore，workspace/templates.json 原子读写）
│  └─ web/                       # [新增] FastAPI B/S 后端
│     ├─ __init__.py
│     ├─ app.py                  # FastAPI 实例、CORS、静态托管 web/dist、生命周期管理
│     ├─ schemas.py              # 请求/响应 Pydantic 模型
│     ├─ task_runner.py          # 线程池任务调度与 SSE 事件队列
│     └─ routers/
│        ├─ config.py            # GET /api/config/cesium, GET /api/catalog/meta, GET /api/config/diagnostics
│        ├─ scenarios.py         # 方案生成、列表、标签统计、详情、CZML、产物预览、工程包、同步
│        ├─ templates.py         # 常用模板 GET/POST /api/templates, DELETE /api/templates/{id}
│        └─ tasks.py             # SSE 任务进度流
├─ web/                          # [新增] 前端工程（与 afsim_lg 平级）
│  ├─ package.json
│  ├─ vite.config.ts
│  ├─ public/
│  │  ├─ icons/                  # 2D 分角色军标 SVG/PNG 图标
│  │  └─ models/                 # （Phase 3 可选）3D .glb 模型资源
│  └─ src/
│     ├─ api/                    # REST 请求封装与 SSE 客户端
│     ├─ types/                  # TypeScript 接口定义（与 FastAPI schemas 对齐）
│     ├─ stores/                 # Pinia 状态（scenarioStore, layerStore, taskStore）
│     ├─ cesium/                 # 纯 Cesium 引擎封装（不耦合 Vue UI 组件）
│     │  ├─ viewer.ts            # Viewer 初始化、Token 注入与离线降级
│     │  └─ layers/              # 分层管理：platforms, routes, envelopes, topology, events
│     └─ components/             # 业务面板（地球画布、新建想定、历史列表、兵力树、检查项、源码预览）
├─ code/                         # [本地私密目录，已在 .gitignore 忽略，严禁提交]
│  ├─ cesium-token.txt           # Cesium Ion Access Token
│  └─ db-config.json             # （可选）本地数据库密码等私密配置
└─ pyproject.toml                # 新增可选依赖组 web = ["fastapi>=0.115", "uvicorn>=0.32", "sqlalchemy>=2.0", "pymysql>=1.1"]
```

---

## 4. 配置与凭据管理（安全规范）

### 4.1 敏感文件隔离
- `.gitignore` 已明确忽略 `/code/`、`/web/node_modules/` 与 `/web/dist/`。
- **严禁在任何源码、SQL 脚本、配置模板、测试或文档中写入明文数据库密码或 Cesium Token**。
- 凭据加载优先级（高 → 低）：**环境变量** → **`code/` 本地私密文件** → **安全默认值/降级模式**。

### 4.2 Cesium Token 接入
- Token 存放在本地 `AfsimLangGraph/code/cesium-token.txt`（单行文本，前后空白自动 `strip()`）。
- **后端读取、前端按需获取**：前端构建产物不打包 Token，由后端通过 `afsim_lg/config.py` 读取 `AFSIM_CESIUM_TOKEN` 或 `code/cesium-token.txt`，并通过 `GET /api/config/cesium` 下发给前端初始化 `Cesium.Ion.defaultAccessToken`。
- **离线/缺失降级**：当 Token 为空、网络不可达或 Ion 请求失败时，前端自动回退至本地无 Token 模式（关闭 Ion 地形/在线影像依赖，改用内置网格/本地离线底图或纯色椭球），保证 Cesium 地球始终可正常初始化而不白屏。

### 4.3 MySQL 连接配置
- 固定基础参数：
  - 主机：`localhost`（默认 `127.0.0.1`）
  - 端口：`3306`
  - 数据库名：`afsim_bs_db`
  - 用户名：`root`
- 密码与完整 DSN 来源：
  - 优先读取环境变量 `AFSIM_DB_URL`（如 `mysql+pymysql://root:<从环境变量或 code/ 读取>@localhost:3306/afsim_bs_db?charset=utf8mb4`）；
  - 或拆分环境变量 `AFSIM_DB_HOST`、`AFSIM_DB_PORT`、`AFSIM_DB_NAME`、`AFSIM_DB_USER`、`AFSIM_DB_PASSWORD`；
  - 若环境变量未设置，可从 `code/db-config.json`（本地手动创建、不入库）读取，避免每次启动手动输入。
- `pyproject.toml` 声明的 `web` 可选依赖不引入对无数据库测试的影响：未配置数据库时仅提示未连接，不阻塞原有 CLI、GUI 与离线单测。

---

## 5. MySQL 数据库设计（`afsim_bs_db`）

数据库使用字符集 `utf8mb4`、排序规则 `utf8mb4_0900_ai_ci`，共设计 **5 张核心表**：

### 5.1 表结构清单

| 表名 | 用途 | 关键索引 / 约束 |
|---|---|---|
| `scenarios` | 想定方案主表 | `uk_run_id (run_id)`、`idx_status_created (status, created_at)`、`idx_favorite (is_favorite)` |
| `scenario_platforms` | 平台实体明细表 | `fk_platforms_scenario`（级联删除）、`idx_side_domain (scenario_id, side, domain)`、`idx_role (role)` |
| `scenario_checks` | 验收检查项表 | `fk_checks_scenario`（级联删除）、`idx_check_ok (scenario_id, ok)` |
| `scenario_events` | 仿真关键事件表 | `fk_events_scenario`（级联删除）、`idx_sim_time (scenario_id, sim_time_sec)`、`idx_event_type (event_type)` |
| `scenario_tasks` | 异步执行任务表 | `uk_task_id (task_id)`、`idx_task_stage (stage, created_at)` |

### 5.2 建表 DDL 草案

```sql
CREATE DATABASE IF NOT EXISTS `afsim_bs_db`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE `afsim_bs_db`;

-- 1. 想定方案主表
CREATE TABLE IF NOT EXISTS `scenarios` (
  `id`               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `run_id`           VARCHAR(64)     NOT NULL COMMENT '运行目录唯一标识，如 laydown-20261206-160000',
  `title`            VARCHAR(200)    NOT NULL DEFAULT '' COMMENT '方案标题（默认取需求摘要）',
  `requirement_text` TEXT            NOT NULL COMMENT '自然语言需求原文',
  `chain`            VARCHAR(32)     NOT NULL DEFAULT 'auto' COMMENT 'auto/laydown/blueprint/asset',
  `mode`             VARCHAR(32)     NOT NULL DEFAULT 'standard' COMMENT 'standard/pure/legacy',
  `status`           VARCHAR(32)     NOT NULL DEFAULT 'running' COMMENT 'running/passed/approximated/failed/unsupported',
  `duration_sec`     DOUBLE          NOT NULL DEFAULT 0 COMMENT '仿真时长（秒）',
  `attempts`         INT             NOT NULL DEFAULT 0 COMMENT '解析/修复总尝试轮数',
  `mission_ok`       TINYINT(1)      NOT NULL DEFAULT 0 COMMENT 'mission.exe 是否正常退出',
  `platform_count`   INT             NOT NULL DEFAULT 0 COMMENT '展开后或声明的平台条数',
  `run_dir`          VARCHAR(512)    NOT NULL DEFAULT '' COMMENT '本地产物目录相对/绝对路径',
  `laydown_json`     JSON            NULL COMMENT '归一化后的 Laydown JSON',
  `manifest_json`    JSON            NULL COMMENT '完整 manifest.json 摘要报告',
  `is_favorite`      TINYINT(1)      NOT NULL DEFAULT 0 COMMENT '是否收藏',
  `tags`             VARCHAR(255)    NOT NULL DEFAULT '' COMMENT '逗号分隔标签',
  `created_at`       DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at`       DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_run_id` (`run_id`),
  KEY `idx_status_created` (`status`, `created_at`),
  KEY `idx_favorite` (`is_favorite`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 2. 平台实体明细表
CREATE TABLE IF NOT EXISTS `scenario_platforms` (
  `id`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `scenario_id`    BIGINT UNSIGNED NOT NULL,
  `name`           VARCHAR(128)    NOT NULL COMMENT '平台组/实例名称',
  `side`           VARCHAR(16)     NOT NULL COMMENT 'red/blue/green/white',
  `domain`         VARCHAR(24)     NOT NULL COMMENT 'air/ground/surface/subsurface/space',
  `role`           VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '平台角色',
  `model`          VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '机型或装备型号',
  `asset_key`      VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '统一资产库 asset_key',
  `icon_key`       VARCHAR(64)     NOT NULL DEFAULT '' COMMENT '前端可视化图标标识（复用 wizard_view 映射）',
  `count`          INT             NOT NULL DEFAULT 1 COMMENT '实例数量',
  `lat`            DOUBLE          NULL COMMENT '初始纬度（度）',
  `lon`            DOUBLE          NULL COMMENT '初始经度（度）',
  `alt_m`          DOUBLE          NULL COMMENT '初始高度（米）',
  `heading_deg`    DOUBLE          NULL COMMENT '初始航向（度）',
  `equipment_json` JSON            NULL COMMENT '挂载装备与武器参数',
  `route_json`     JSON            NULL COMMENT '航路点列表与速度/波次字段',
  `orbit_json`     JSON            NULL COMMENT '空间轨道参数（如 space 域）',
  PRIMARY KEY (`id`),
  KEY `idx_side_domain` (`scenario_id`, `side`, `domain`),
  KEY `idx_role` (`role`),
  CONSTRAINT `fk_platforms_scenario`
    FOREIGN KEY (`scenario_id`) REFERENCES `scenarios` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 3. 验收检查项表
CREATE TABLE IF NOT EXISTS `scenario_checks` (
  `id`          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `scenario_id` BIGINT UNSIGNED NOT NULL,
  `name`        VARCHAR(128)    NOT NULL COMMENT '检查项名称',
  `ok`          TINYINT(1)      NOT NULL DEFAULT 0,
  `severity`    VARCHAR(16)     NOT NULL DEFAULT 'error' COMMENT 'error/warning/info',
  `detail`      TEXT            NULL COMMENT '检查说明详情',
  PRIMARY KEY (`id`),
  KEY `idx_check_ok` (`scenario_id`, `ok`),
  CONSTRAINT `fk_checks_scenario`
    FOREIGN KEY (`scenario_id`) REFERENCES `scenarios` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 4. 仿真关键事件表（供 Cesium 时间轴与态势回放）
CREATE TABLE IF NOT EXISTS `scenario_events` (
  `id`           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `scenario_id`  BIGINT UNSIGNED NOT NULL,
  `sim_time_sec` DOUBLE          NOT NULL COMMENT '仿真时间（秒）',
  `event_type`   VARCHAR(32)     NOT NULL COMMENT 'DETECTION/FIRE/HIT/KILL/JAMMING/MESSAGE/BM_ASSIGNMENT',
  `actor`        VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '发起平台',
  `target`       VARCHAR(128)    NOT NULL DEFAULT '' COMMENT '目标平台',
  `side`         VARCHAR(16)     NOT NULL DEFAULT '' COMMENT '发起方阵营',
  `lat`          DOUBLE          NULL,
  `lon`          DOUBLE          NULL,
  `alt_m`        DOUBLE          NULL,
  `payload_json` JSON            NULL COMMENT '事件附加指标（如距离、J/S、脱靶量、弹药）',
  PRIMARY KEY (`id`),
  KEY `idx_sim_time` (`scenario_id`, `sim_time_sec`),
  KEY `idx_event_type` (`scenario_id`, `event_type`),
  CONSTRAINT `fk_events_scenario`
    FOREIGN KEY (`scenario_id`) REFERENCES `scenarios` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 5. 异步生成/仿真任务表
CREATE TABLE IF NOT EXISTS `scenario_tasks` (
  `id`            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `task_id`       VARCHAR(64)     NOT NULL,
  `scenario_id`   BIGINT UNSIGNED NULL,
  `stage`         VARCHAR(32)     NOT NULL DEFAULT 'queued'
                  COMMENT 'queued/parsing/normalizing/rendering/simulating/evaluating/done/error',
  `progress`      TINYINT         NOT NULL DEFAULT 0 COMMENT '0-100',
  `message`       VARCHAR(512)    NOT NULL DEFAULT '',
  `error_message` TEXT            NULL,
  `started_at`    DATETIME(3)     NULL,
  `finished_at`   DATETIME(3)     NULL,
  `created_at`    DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_task_id` (`task_id`),
  KEY `idx_task_stage` (`stage`, `created_at`),
  CONSTRAINT `fk_tasks_scenario`
    FOREIGN KEY (`scenario_id`) REFERENCES `scenarios` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
```

### 5.3 存量运行目录同步策略（`afsim_lg/db/sync.py`）
- 启动时或触发 `POST /api/scenarios/sync-workspace` 时扫描 `Settings.runs_dir` 下包含 `manifest.json` 的运行目录；
- 以 `run_id`（目录名）作为幂等键：数据库已存在且 `updated_at` 无变化则跳过；缺失则解析 `manifest.json`、`laydown.json` 与 `output/events.evt` 写入上述表，保证已有历史方案无需重新仿真即可直接在 Cesium 中浏览。

---

## 6. Cesium 三维可视化与 CZML 引擎设计（`afsim_lg/viz/`）

后端负责将结构化想定和事件流编译为 **CZML（Cesium Language）数据包数组**，前端 `Cesium.CzmlDataSource.load()` 一次加载即可驱动空间实体与时间轴动画。

### 6.1 视觉规范与图标映射
- **阵营配色**：
  - `red`：`#ef4444`（红方）
  - `blue`：`#3b82f6`（蓝方）
  - `green`：`#22c55e`（绿方）
  - `white`：`#e2e8f0`（白方）
- **图标映射（`afsim_lg/viz/icons.py`）**：
  - 复用 `afsim_lg/wizard_view.py` 的 `ICON_SYNONYMS` 与 `ROLE_ICONS` 映射逻辑，先确定规范化 `icon_key`（如 `f16`、`e3_awacs`、`sa10_tel`、`bigbird_radar`、`cubesat`），再归类到前端军标图标集（战斗机/预警机/轰炸机/无人机/舰艇/潜艇/坦克/防空导弹/雷达站/卫星等）；
  - Phase 2 使用清晰分阵营着色的 **2D 军标 Billboard + 名称 Label**（高亮抗遮挡）；Phase 3 可按 `icon_key` 渐进替换为 **3D `.glb` 模型**。

### 6.2 多层态势要素映射

| 图层（Layer） | 数据来源 | Cesium / CZML 映射方式 |
|---|---|---|
| **1. 平台实体与动态航路** | `Laydown.platforms`（含 `count` 展开的实例、波次 `wave_start_sec` / `wave_interval_sec`、航路点 `waypoints`、`speed_kts`） | 按航路点距离与速度推算各航路点到达时刻（兼顾波次入场延迟），写入 CZML `position.cartographicDegrees` 时序采样；同时绘制静态三维航路 `polyline` 与高空平台对地高度垂线 |
| **2. 空间轨道与星下点** | `space` 域平台 `orbit` 字段（轨道高度、倾角、TLE / 圆轨道 / 椭圆 / 变轨） | 生成周期轨道闭合弧线（或采样点）及星下点地面投影轨迹 |
| **3. 探测与火力包线** | `equipment` 中 `radar` / `sam` / `aam` / `artillery` 等参数与 `weapon_range_km` | 在地面/海面/空中平台位置挂载半透明圆盘（`ellipse`）或半球/球体（`ellipsoid`），颜色随阵营半透明填充（alpha `0.10–0.18`）并带边界描边 |
| **4. 作战区域与禁飞/巡逻区** | `Laydown.areas` | 绘制贴地或带高度拉伸的多边形 `polygon`，附带区域名称标签 |
| **5. 编组、通信与 IADS 拓扑** | `command_chain`、`groups`、`networks`、IADS 六节点关系（指挥所→防空营→预警/TAR/TTR→SAM） | 根据平台实例坐标生成实体间虚线/实线动态连线（`polyline.positions.references`），按层级着色区分指挥链与数据链 |
| **6. 仿真事件动画** | `afsim_lg/afsim/evt.py` 解析出的 `EvtSummary` | 在事件发生窗口（如 `[t, t+3s]`）渲染探测脉冲线、导弹发射弹道弧线、电子干扰波束；在 `KILL` 时刻将目标平台图标切换为灰色/损毁标记；并同步在前端时间轴渲染事件刻度 |

### 6.3 前端图层治理与性能约束
- `web/src/cesium/layers/` 将上述 6 类实体拆分为独立图层控制器，顶部工具栏支持一键开关每一层的 `show` 属性。
- **内存释放**：切换方案或重新生成时，调用 `viewer.dataSources.removeAll(true)` 并清理自定义 `PrimitiveCollection`，防止 `WebGL` 上下文资源泄漏。
- **坐标展开规则**：前端不自行猜测多实例偏移，由后端 `viz/czml.py` 复用 `laydown/build_ir/common.py` 的 `instance_names` 与规则展开后精确落位坐标，确保三维展示与 `mission.exe` 实际仿真位置一致。

---

## 7. 后端 REST API 与 SSE 接口规范（`afsim_lg/web/`）

### 7.1 接口清单

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/health` | 服务健康检查（校验 FastAPI、`afsim_bs_db` 连接、AFSIM `mission.exe` 与 Ollama 可用性；字段保持向后兼容） |
| `GET` | `/api/config/diagnostics` | S2-1 只读完整环境诊断：7 项检查（Python/前端产物/AFSIM/模型服务/运行目录/资产语料/数据库）状态、摘要与建议 + 脱敏配置摘要；无数据库也返回 200 |
| `GET` | `/api/config/cesium` | 返回 Cesium 初始化配置（是否启用在线 Ion Token、默认相机视角、降级标识；**仅内网/本地下发 Token**） |
| `GET` | `/api/catalog/meta` | 复用 `ui_data.py`，返回链路枚举、模式说明、角色目录、机型/资产统计、第 3 梯队门禁状态 |
| `POST` | `/api/scenarios/generate` | 提交生成请求（`requirement`, `chain`, `mode`, `customer_override`），创建 `scenario_tasks` 记录并入队，返回 `{task_id}` |
| `GET` | `/api/tasks/{task_id}/stream` | **SSE 流**：实时推送阶段变化（`queued → parsing → normalizing → rendering → simulating → evaluating → done/error`）与最终 `scenario_id` |
| `GET` | `/api/scenarios` | 分页查询历史方案（支持 `status`、`side`、`chain`、`mode`、`format`、`keyword`、`favorite_only` 与独立 `tag` 筛选；`tag` 为单个标签精确匹配，按逗号边界比对，避免子串误命中） |
| `GET` | `/api/scenarios/tags` | 常用标签统计 `{items: [{tag, count}]}`（按方案数倒序、同数按名称升序），供历史面板标签云与点击过滤 |
| `GET` | `/api/scenarios/{id}` | 获取单个方案完整元数据（摘要、平台列表、检查项列表、能力边界、行为审计、决策留痕） |
| `PATCH` | `/api/scenarios/{id}` | 更新标题、收藏状态（`is_favorite`）或标签（`tags`，写库前统一去空白/去空项/去重并以英文逗号连接） |
| `DELETE` | `/api/scenarios/{id}` | 删除数据库方案记录（可选参数 `delete_files=false` 默认保留磁盘产物） |
| `GET` | `/api/scenarios/{id}/czml` | 返回或实时构建该方案的 CZML 数组（支持查询参数 `?include_events=true`） |
| `GET` | `/api/scenarios/{id}/events` | 分页/按类型获取 `scenario_events`（供时间轴列表与事件跳转） |
| `GET` | `/api/scenarios/{id}/artifacts/{filename}` | 只读预览运行目录产物（白名单见 `web/packages.py` 的 `ARTIFACT_WHITELIST`，由 `web/routers/scenarios.py` 导入复用，含 `main.txt`/`globals.txt`/`behavior.txt`/各 JSON/日志等 14 类） |
| `GET` | `/api/scenarios/{id}/package` | 只读下载工程包（同一 `ARTIFACT_WHITELIST` 白名单文本产物打 zip，不含客户组件与二进制大文件；`Content-Disposition` 带 ASCII 回退与 UTF-8 文件名） |
| `POST` | `/api/scenarios/sync-workspace` | 扫描本地 `workspace/runs/` 并同步导入 `afsim_bs_db`，返回新增/跳过数量 |
| `GET` | `/api/templates` | 列出常用模板（`id/name/requirement/mode/format/created_at/updated_at`，最近更新在前）；落盘 `workspace/templates.json`，不依赖数据库 |
| `POST` | `/api/templates` | 保存常用模板（`name`、`requirement`、`mode`、`format`；同名覆盖保留原 `id` 与 `created_at` 并置顶；上限 100 个，文件损坏返回 500） |
| `DELETE` | `/api/templates/{template_id}` | 删除常用模板，返回 `{deleted, id}`，不存在 404 |

### 7.2 并发与任务调度规范
- 由于本地 Ollama 模型与 `mission.exe` 均占较高 CPU/显存，后端 `task_runner.py` 使用有界线程池（默认 `max_workers=1` 串行排队，可通过 `AFSIM_WEB_MAX_WORKERS` 调整），防止并发压垮本机推理或仿真超时。
- 任务完成后在同一工作线程内完成：`EvtSummary` 提取 → `scenarios / scenario_platforms / scenario_checks / scenario_events` 事务入库 → 推送 SSE `done` 事件。

---

## 8. 前端界面与交互设计（`web/`）

采用「**全屏三维态势画布 + 两侧可折叠悬浮抽屉 + 底部时序控制条**」的专业态势工作台布局：

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ [Logo] AfsimLangGraph 3D   [视图: 3D/2.5D/2D] [图层开关▼] [同步库] [状态]│
├───────────────┬─────────────────────────────────────────┬───────────────┤
│ 左侧抽屉      │                                         │ 右侧抽屉      │
│ [新建|历史|树] │                                         │ [详情|验收|源码]│
│               │                                         │               │
│ • 自然语言输入 │          Cesium 3D 地球画布             │ • 平台属性卡  │
│ • 链路/模式   │     (兵力图标/航路/雷达圈/连线/事件)     │ • 检查项列表  │
│ • 进度条(SSE) │                                         │ • 战术与留痕  │
│ • 兵力树flyTo │                                         │ • main.txt    │
├───────────────┴─────────────────────────────────────────┴───────────────┤
│ ◀ ▶ ■  [00:00 ━━●━━━━━━━━━━━━ 05:00]  ×1  [事件标记: 探测|发射|命中|毁伤] │
└─────────────────────────────────────────────────────────────────────────┘
```

### 核心交互联动
1. **新建与实时反馈**：左侧提交需求后，直接显示 SSE 阶段进度条；完成后自动写入 `afsim_bs_db`、加载 CZML 并将相机 `flyTo` 到兵力包围球中心。
2. **兵力树 ↔ 地球双向选中**：点击左侧兵力树节点或地球上的实体，右侧自动切换至「平台详情」并高亮该实体及其探测/火力圈与航路。
3. **事件时间轴联动**：底部时间轴展示仿真期间的关键事件锚点（颜色区分探测/发射/命中/毁伤/干扰），点击任意事件立即将 Cesium 时钟跳转至对应 `sim_time_sec` 并聚焦事件双方。
4. **工程源码与只读审计**：右侧「检查项 / 战术行为 / 源码」面板与 `ui_data.py` 保持一致口径，支持查看 `main.txt` 与 `laydown.json` 原文。

---

## 9. 分阶段实施路线与验收标准

### Phase 1：数据库层 + CZML 引擎 + FastAPI 后端（已落地）
- `web` 可选依赖组、`afsim_lg/db/`（建库建表/CRUD/`sync-workspace` 同步）、`afsim_lg/viz/` CZML 引擎与 `afsim_lg/web/` FastAPI+SSE 任务流均已交付；`test_db.py`/`test_czml.py`/`test_web_api.py` tests 覆盖，import-linter 五契约 KEPT。数据库启动失败现由 `recovering_schema_error` 限流自愈（见 Phase 3 进展登记）。

### Phase 2：Vue 3 + Cesium 前端与联调（已落地）
- `web/`（Vue3+TS+Vite+Pinia+Cesium）已交付：三维地球、在线/离线底图、图层控制、新建想定（SSE 进度）、历史检索、兵力树（含设备子树展开）、详情/验收/源码面板与并排对比；构建产物 `web/dist/` 由后端静态托管。浏览器实测走通「提交 → SSE → mission.exe → 入库 → 三维展示」。

### Phase 3：事件动画增强、3D 模型与大场景优化
- **交付清单**：
  1. 叠加 `events.evt` 精细时间轴动画（探测波束、发射轨迹、毁伤状态切换、BM 分配连线）。
  2. 按 `wizard_view.py` 的 `icon_key` 渐进接入 `.glb` 3D 模型与距离自适应缩放（近景 3D 模型 / 远景 2D 军标）。
  3. 支持多方案并排对比视图、方案标签管理及百级以上平台场景的实体聚簇/按需加载优化。
- **验收标准**：
  - 含交战事件的想定可沿时间轴完整回放「探测 → 发射 → 命中 → 毁伤」全过程；
  - 连续切换 10 个以上方案无 WebGL 报错与明显内存泄漏。
- **进度登记（2026-12-06）**：
  - **P3-1 事件动画增强已落地**（交付清单第 1 项）：`viz/czml.py` 事件端点改为按事件时刻沿航路插值取位；FIRE 与同发射方/同目标/同交战编号的终端事件配对生成弹道弧线（球面插值，高度线性，不叠加人为抬升）+ 移动弹体点，配不到终端时退回瞬时连线；DETECTION/JAMMING 生成波束线 + 目标锁定标记（JAMMING 标记带 `js_db`）；BM_ASSIGNMENT 生成「指配节点→射手（虚线）→目标（实线）」两段链；KILL 生成持续到场景结束的残骸标记，平台包写 `destroyed_at_sec`，前端（`cesium/scenario.ts` 的 `collectDestroyed/applyDestroyed` + `stores/scene.ts`）在时钟越过该时刻时隐藏平台实体、拖动/切层时同步重算。验收：`tests/test_czml.py` 新增轨迹配对、残骸与毁伤属性、BM 两段链、时刻位置、干扰标记 5 组用例（连同更新旧口径断言），相关测试与前端 typecheck/构建全过。限制：卫星事件端点仍用初始落位（轨道逐时刻位置未接入事件端点）。
  - **P3-2 `.glb` 3D 模型已接入但默认关闭、资产已移除（2026-12-06）**（交付清单第 2 项）：曾用 `res/glb/simple/` 通用模型（av8→战斗机、a50→预警机、chinook→直升机、tank→装甲、fuel_truck→车辆、ground_radar→雷达、submarine→潜艇、carrier→航母/舰船、pentagon→指挥所）经 `scripts/import_res_models.py` 导入（包围盒归一化缩放 + 烘焙坐标系 + 补法线/材质），CZML 平台/卫星包支持 `model` 图形 + `billboard` 距离条件分段显示（`MODEL_NEAR_M=200km`）。源 glb 实测无 NORMAL 属性、无材质、极低面数（carrier 仅 10 个三角面），补法线后仍是粗糙白模，质量未达标；用户决定先不用，`res/` 与 `web/public/models/` 的 glb 及清单已全部移除，`build_czml(include_models=False)` 默认关闭只显示军标。导入脚本已移除：后续有达标模型时再添加导入脚本（模型放回 `res/glb/simple/`、按分类映射导入）并打开开关即可。此前的 .osgb 自转管线（`scripts/convert_osgb_models.py`，49 个可转、10 个 simple 模型索引越界待修）保留为备选来源。
  - **P3-3 对比/标签/聚簇已落地**（交付清单第 3 项）：标签编辑接通后端 `PATCH`（详情面板输入保存、列表搜索本就匹配标签）；多方案并排对比为第二个独立 Viewer（`components/CompareGlobe.vue`），时钟镜像主画布（同一仿真时刻对比）、相机独立、图层用默认可见性；实体聚簇在平台实体数 ≥80 时启用 Cesium 原生 clustering（通用军标 + 数量标签，拉近自动展开）。验收：浏览器实测标签写入/还原、双画布对比无错误、新生成 90 平台方案（红蓝各 45）触发聚簇且两组各显示为 45 数量簇（实测后该测试方案已删除）；连续切换多方案无 console 错误（未做正式的 10 连切内存测量）。限制：对比画布图层不跟随主画布开关（独立默认层）；聚簇只作用于平台军标，事件波束线不聚簇、关事件层后看簇更清楚。代码审查后的边界修复（同日）：对比加载加序号守卫（`isCurrentLoad` + `loadCzml` 的 `isCurrent` 回调，快速切方案/关闭面板时过期请求不覆盖新方案、不碰已销毁 Viewer）、`createWorldImageryAsync` 回调加 `viewer.isDestroyed()` 守卫、主画布切到对比中方案时对比侧自动换到第一个候选（下拉选项始终有效）、顶栏健康灯把 `checks.database.ok` 一起算（后端顶层 status 不含数据库）；浏览器实测快速连切三次停在最后选择、主画布切同方案时对比自动切换，均无 console 错误。
  - **2026-12-12 进展登记**：① 数据库可用性自愈：服务启动时初始化失败不再永久锁死——健康检查与方案接口经 `recovering_schema_error` 限流重试 `init_schema`（5 秒一次），恢复后自动转绿/放行（此前任务已入库但方案详情/CZML 永久 503、兵力树为空，`0ecc8b9`）；② 兵力树设备展开：点击平台实例展开挂载设备子树（mover/传感器/武器/处理器/通信）、点击设备展开参数名值表，设备数据由后端 `afsim_lg/web/devices.py` 从运行产物解析（蓝图组件引用回溯 `components` 定义、实例级 `edit platform` 块按实例追加），浏览器实测雷达参数（探测距离/功率/频率等）正确呈现（`2a73002e`）；③ 原 PySide6 桌面 GUI 已移除归档（`beifen/desktop-gui-20261211/`），日常界面为 CLI + 本工作台。

---

## 10. 架构约束与风险应对

| 风险 / 约束 | 应对措施 |
|---|---|
| **`import-linter` 依赖边界破坏** | `afsim_lg/db/`、`afsim_lg/viz/`、`afsim_lg/web/` 只做外层协调与转换，严禁被 `domain/requirement`、`domain/rules`、`acceptance`、`rag` 反向导入 |
| **敏感凭据误提交风险** | `/code/` 已加入 `.gitignore`；提交前检查 `git status` 与密钥关键词，不在任何入库文件中保存真实密码或 Token |
| **Cesium Token 失效或离线环境黑屏** | 前端必须捕获 Ion 影像/地形加载错误并自动降级为内置网格/本地底图；核心兵力、航路、包线均不依赖外网即可渲染 |
| **长时长 `events.evt` 数据量过大** | 复用 `evt.py` 的 `MAX_DETAILS = 2000` 上限策略，仅向 `scenario_events` 与 CZML 注入关键态势事件，避免前端卡顿或数据库单次写入膨胀 |
| **本地推理与仿真并发争抢资源** | Web 任务队列默认单线程串行执行 `deploy()`，并在页面展示排队状态，保障 `mission.exe`（300s 超时）与 Ollama 稳定性 |
