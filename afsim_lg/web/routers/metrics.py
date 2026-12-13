"""M4.3 指标基线与用户可见诊断只读路由。"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from afsim_lg.db.engine import configured_url, recovering_schema_error
from afsim_lg.db.recovery import to_linked_summary
from afsim_lg.ports.recovery import RecoveryNotFound, RecoveryValidationError
from afsim_lg.web.routers.scenarios import _load, get_session
from afsim_lg.web.schemas import MetricsBaselineOut, RunDiagnosticsOut

router = APIRouter(tags=["metrics"])


def _registry(request: Request):
    registry = getattr(request.app.state, "registry", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="任务执行器未初始化")
    return registry


@router.get("/api/metrics/baseline", response_model=MetricsBaselineOut)
def metrics_baseline(
    request: Request,
    limit: int = Query(default=200, ge=1, le=1000),
    include_legacy_probe: bool = Query(default=True),
) -> MetricsBaselineOut:
    """返回基于本地运行目录与持久化任务记录的 M4.3 指标基线。"""
    registry = _registry(request)
    url = configured_url(getattr(request.app.state, "db_url", registry.db_url))
    db_error = getattr(request.app.state, "db_error", "")
    if db_error and url:
        db_error = recovering_schema_error(url, db_error)
        request.app.state.db_error = db_error
    err_msg = (
        db_error
        if db_error
        else ("" if url else "未配置数据库：仅统计本地运行目录")
    )
    report = registry.build_metrics_baseline(
        limit=limit,
        include_builtin_legacy_probe=include_legacy_probe,
        db_error_message=err_msg,
    )
    return MetricsBaselineOut.model_validate(asdict(report))


@router.get("/api/runs/{run_id}/diagnostics", response_model=RunDiagnosticsOut)
def run_diagnostics(run_id: str, request: Request) -> RunDiagnosticsOut:
    """只读查看单次运行的用户可见诊断（含模型调用脱敏留痕与耗时统计）。"""
    registry = _registry(request)
    try:
        diag = registry.diagnose_run(run_id)
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RecoveryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RunDiagnosticsOut.model_validate(asdict(diag))


@router.get(
    "/api/scenarios/{scenario_id}/diagnostics", response_model=RunDiagnosticsOut
)
def scenario_diagnostics(
    scenario_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> RunDiagnosticsOut:
    """按方案 ID 查看关联运行的用户可见诊断。"""
    scenario = _load(session, scenario_id)
    registry = _registry(request)
    try:
        diag = registry.diagnose_run(
            scenario.run_id,
            scenario_id=int(scenario.id),
            scenario=to_linked_summary(scenario),
        )
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RecoveryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RunDiagnosticsOut.model_validate(asdict(diag))
