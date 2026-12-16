"""服务配置与能力元数据路由：健康检查、Cesium 初始化、前端字典。"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import httpx
from fastapi import APIRouter, Request

from afsim_lg import __version__, ui_data
from afsim_lg.application.env_check import collect_env_report
from afsim_lg.config import cesium_token, get_settings
from afsim_lg.db.engine import (
    configured_url,
    diagnose_database,
    probe,
    recovering_schema_error,
)
from afsim_lg.viz.czml import DEFAULT_EPOCH
from afsim_lg.viz.icons import (
    EVENT_COLORS,
    ICON_CATEGORIES,
    SIDE_COLORS,
)
from afsim_lg.web.schemas import (
    CatalogMetaOut,
    CesiumConfigOut,
    EnvDiagnosticsOut,
    HealthOut,
)

router = APIRouter(tags=["config"])

# 默认相机：覆盖西太平洋与东亚沿海，本项目的测试想定都落在这个范围
DEFAULT_CAMERA = {"lon": 120.0, "lat": 30.0, "height": 1_600_000.0}

# 图层开关：与 `viz.czml` 的实体前缀一一对应，前端按此渲染工具栏
LAYERS = [
    {"key": "platforms", "label": "平台与航路", "default": True},
    {"key": "orbits", "label": "卫星轨道", "default": True},
    {"key": "envelopes", "label": "探测/火力包线", "default": True},
    {"key": "topology", "label": "编组与指挥链", "default": True},
    {"key": "areas", "label": "任务区/禁飞区", "default": True},
    {"key": "events", "label": "仿真事件", "default": True},
]

_OLLAMA_CACHE: dict[str, tuple[float, bool, str]] = {}
_OLLAMA_TTL_SEC = 10.0


def _check_ollama() -> tuple[bool, str]:
    """探测 Ollama；结果缓存 10 秒，避免健康检查把本机推理打满。"""
    settings = get_settings()
    key = settings.ollama_host
    cached = _OLLAMA_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _OLLAMA_TTL_SEC:
        return cached[1], cached[2]
    try:
        response = httpx.get(f"{key}/api/tags", timeout=0.8)
        ok = response.status_code == 200
        detail = f"{settings.llm_model}@{key}" if ok else f"HTTP {response.status_code}"
    except Exception as exc:  # noqa: BLE001 - 离线是本机常态，不当作错误抛出
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    _OLLAMA_CACHE[key] = (now, ok, detail)
    return ok, detail


@router.get("/api/health", response_model=HealthOut)
def health(request: Request) -> HealthOut:
    """服务健康检查：数据库、mission.exe 与 Ollama 三项独立上报。"""
    settings = get_settings()
    url = configured_url(getattr(request.app.state, "db_url", None))
    # 启动期失败的缓存错误先限流自愈：数据库恢复后健康状态应随之转绿，
    # 不能永远拿开机那一刻的失败覆盖实时探针结果。
    schema_error = getattr(request.app.state, "db_error", "")
    if schema_error:
        schema_error = recovering_schema_error(url, schema_error)
        request.app.state.db_error = schema_error
    if schema_error:
        db_ok, db_detail = False, schema_error
    else:
        db_ok, db_detail = probe(url) if url else (False, "未配置数据库")
    mission_ok = settings.mission_exe.is_file()
    ollama_ok, ollama_detail = _check_ollama()
    checks = {
        "database": {"ok": db_ok, "detail": db_detail},
        "mission": {
            "ok": mission_ok,
            "detail": str(settings.mission_exe),
        },
        "ollama": {"ok": ollama_ok, "detail": ollama_detail},
    }
    # 数据库是可选能力：没有它仍然可以浏览目录产物与本地历史
    status = "ok" if mission_ok and ollama_ok else "degraded"
    return HealthOut(status=status, checks=checks, version=__version__)


@router.get("/api/config/diagnostics", response_model=EnvDiagnosticsOut)
def env_diagnostics(request: Request) -> EnvDiagnosticsOut:
    """S2-1 完整环境诊断与脱敏配置摘要（只读；无数据库也返回 200）。

    与 `/api/health` 保持同一数据库自愈口径：启动期缓存错误先限流重试，
    连接/初始化失败只作为数据库单项 fail 上报，不影响本接口返回 200。
    """
    settings = get_settings()
    url = configured_url(getattr(request.app.state, "db_url", None))
    runs_dir = getattr(request.app.state, "runs_dir", None) or settings.runs_dir
    schema_error = getattr(request.app.state, "db_error", "")
    if schema_error:
        schema_error = recovering_schema_error(url, schema_error)
        request.app.state.db_error = schema_error
    database = diagnose_database(url, schema_error)
    runtime_settings = replace(settings, runs_dir=Path(runs_dir), db_url=url)
    report = collect_env_report(runtime_settings, database=database)
    return EnvDiagnosticsOut(**report.model_dump())


@router.get("/api/config/cesium", response_model=CesiumConfigOut)
def cesium_config() -> CesiumConfigOut:
    """Cesium 初始化配置；Token 只在本机/内网下发，缺失即离线降级。"""
    token = cesium_token()
    return CesiumConfigOut(
        ion_token=token,
        ion_enabled=bool(token),
        epoch=DEFAULT_EPOCH,
        fallback="offline" if not token else "ion",
        camera=DEFAULT_CAMERA,
        layers=LAYERS,
    )


@router.get("/api/catalog/meta", response_model=CatalogMetaOut)
def catalog_meta() -> CatalogMetaOut:
    """前端字典：链路/状态/阵营标签、角色与资产统计、第 3 梯队门禁。"""
    return CatalogMetaOut(
        chains=[
            {"key": key, "label": label}
            for key, label in ui_data.FORMAT_LABELS.items()
        ],
        formats=[
            {"key": key, "label": label}
            for key, label in ui_data.FORMAT_LABELS.items()
        ],
        statuses=[
            {
                "key": key,
                "label": label,
                "color": ui_data.status_color(key),
            }
            for key, label in ui_data.STATUS_LABELS.items()
        ],
        sides=[
            {
                "key": key,
                "label": ui_data.side_label(key),
                "color": SIDE_COLORS.get(key, "#94a3b8"),
            }
            for key in ui_data.SIDE_ORDER
        ],
        modes=dict(ui_data.MODE_LABELS),
        counts={
            "roles": ui_data.role_count(),
            "weapons": ui_data.weapon_count(),
            "assets": len(ui_data.asset_catalog()),
        },
        asset_summary=ui_data.asset_summary_text(),
        tier3=list(ui_data.tier3_rows()),
        icon_categories=list(ICON_CATEGORIES),
        side_colors=SIDE_COLORS,
        event_colors=EVENT_COLORS,
    )
