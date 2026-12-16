"""FastAPI 应用装配：CORS、路由挂载、静态托管与生命周期。

`create_app()` 是唯一的组装入口，参数全部可注入（数据库 DSN、运行目录、
线程池大小、前端产物目录），因此单测可以用 SQLite 内存库与临时目录起一套
完整服务，不需要真实 MySQL 或 `mission.exe`。

数据库是**可选能力**：未配置或初始化失败时只记录 `db_error`，`/api/health`
如实上报，方案检索类接口返回 503，但元数据、Cesium 配置与任务流仍可用。
"""

from __future__ import annotations

import mimetypes
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from afsim_lg import __version__
from afsim_lg.application.templates import TemplateStore
from afsim_lg.config import get_settings
from afsim_lg.db.engine import configured_url, dispose_all, init_schema
from afsim_lg.web.routers import config as config_router
from afsim_lg.web.routers import documents as documents_router
from afsim_lg.web.routers import metrics as metrics_router
from afsim_lg.web.routers import scenarios as scenarios_router
from afsim_lg.web.routers import tasks as tasks_router
from afsim_lg.web.routers import templates as templates_router
from afsim_lg.web.task_runner import TaskRegistry

# 开发期 Vite 默认端口；生产期同源访问，不需要 CORS
DEFAULT_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
)


def _register_mimetypes() -> None:
    """显式登记前端产物的 MIME 类型。

    Windows 注册表常把 `.js` 记成 `text/plain`，Starlette 静态托管会照搬，
    浏览器随即以「模块脚本 MIME 不对」为由拒绝执行。这里覆盖掉注册表口径。
    """
    for extension, content_type in (
        (".js", "text/javascript"),
        (".mjs", "text/javascript"),
        (".css", "text/css"),
        (".json", "application/json"),
        (".svg", "image/svg+xml"),
        (".wasm", "application/wasm"),
        (".glb", "model/gltf-binary"),
        (".gltf", "model/gltf+json"),
        (".woff2", "font/woff2"),
    ):
        mimetypes.add_type(content_type, extension)


def _origins() -> list[str]:
    value = os.getenv("AFSIM_WEB_CORS", "").strip()
    if not value:
        return list(DEFAULT_ORIGINS)
    return [item.strip() for item in value.split(",") if item.strip()]


def create_app(
    *,
    db_url: str | None = None,
    runs_dir: str | Path | None = None,
    static_dir: str | Path | None = None,
    max_workers: int | None = None,
    templates_path: str | Path | None = None,
) -> FastAPI:
    """组装 FastAPI 应用。

    Args:
        db_url: 覆盖数据库 DSN；None 走环境变量与 `code/db-config.json`。
        runs_dir: 覆盖 `workspace/runs`，测试用临时目录。
        static_dir: 前端产物目录；默认 `web/dist`，不存在时不挂载。
        max_workers: 任务线程池大小；默认取 `AFSIM_WEB_MAX_WORKERS`。
        templates_path: 覆盖常用模板 JSON 路径；默认 `workspace/templates.json`。

    Returns:
        可直接交给 uvicorn 的应用实例。
    """
    _register_mimetypes()
    settings = get_settings()
    resolved_db = configured_url(db_url)
    resolved_runs = Path(runs_dir) if runs_dir is not None else settings.runs_dir
    workers = max_workers if max_workers is not None else settings.web_max_workers
    resolved_templates = (
        Path(templates_path)
        if templates_path is not None
        else settings.workspace_root / "templates.json"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        app.state.registry.shutdown()
        dispose_all()

    app = FastAPI(
        title="AfsimLangGraph B/S 工作台",
        version=__version__,
        description="自然语言想定生成 + Cesium 三维态势 + MySQL 方案检索",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    app.state.db_url = resolved_db
    app.state.db_error = ""
    if resolved_db:
        try:
            init_schema(resolved_db)
        except Exception as exc:  # noqa: BLE001 - 数据库不可用不阻塞服务启动
            app.state.db_error = f"数据库初始化失败：{type(exc).__name__}: {exc}"
    app.state.runs_dir = resolved_runs
    app.state.templates = TemplateStore(resolved_templates)
    app.state.registry = TaskRegistry(
        max_workers=workers, db_url=resolved_db, runs_dir=resolved_runs
    )

    app.include_router(config_router.router)
    app.include_router(documents_router.router)
    app.include_router(metrics_router.router)
    app.include_router(scenarios_router.router)
    app.include_router(tasks_router.router)
    app.include_router(templates_router.router)

    dist = Path(static_dir) if static_dir is not None else settings.web_dist
    if (dist / "index.html").is_file():
        # 必须最后挂载：Starlette 按注册顺序匹配，API 路由优先于静态兜底
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="web")
    return app
