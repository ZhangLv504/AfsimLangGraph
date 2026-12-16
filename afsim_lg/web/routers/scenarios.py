"""方案路由：生成、检索、详情、CZML、事件、产物预览与存量同步。"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.orm import Session

from afsim_lg.application.preview import build_requirement_preview
from afsim_lg.db.engine import configured_url, recovering_schema_error, session_scope
from afsim_lg.db.repository import (
    MAX_EVENTS,
    delete_scenario,
    event_row,
    event_type_counts,
    get_scenario,
    list_checks,
    list_events,
    list_platforms,
    list_scenarios,
    list_tags,
    patch_scenario,
    scenario_detail,
    scenario_summary,
)
from afsim_lg.db.sync import sync_runs
from afsim_lg.viz.czml import build_czml
from afsim_lg.web.devices import parse_run_devices
from afsim_lg.web.packages import (
    ARTIFACT_WHITELIST,
    PackageError,
    build_package_zip,
    content_disposition,
    package_filename,
    package_members,
    resolve_artifact,
)
from afsim_lg.web.task_runner import TaskSubmissionError
from afsim_lg.web.schemas import (
    ArtifactOut,
    DeleteResultOut,
    EventListOut,
    EventOut,
    GenerateRequest,
    RequirementPreviewOut,
    RequirementPreviewRequest,
    ScenarioDetailOut,
    ScenarioListOut,
    ScenarioPatch,
    ScenarioSummaryOut,
    ScenarioTagListOut,
    ScenarioTagOut,
    SyncRequest,
    SyncResultOut,
    TaskCreated,
)

router = APIRouter(tags=["scenarios"])


def get_session(request: Request) -> Iterator[Session]:
    """请求级数据库会话；未配置数据库时统一 503，不让连接错误冒到前端。"""
    url = configured_url(getattr(request.app.state, "db_url", None))
    if not url:
        raise HTTPException(
            status_code=503,
            detail="未配置数据库：请设置 AFSIM_DB_URL 或创建 code/db-config.json",
        )
    error = getattr(request.app.state, "db_error", "")
    if error:
        # 启动期失败不能锁死后续请求：限流重试初始化，恢复后立即放行（见 engine）。
        error = recovering_schema_error(url, error)
        request.app.state.db_error = error
    if error:
        raise HTTPException(status_code=503, detail=error)
    with session_scope(url) as session:
        yield session


def _load(session: Session, scenario_id: int):
    scenario = get_scenario(session, scenario_id)
    if scenario is None:
        raise HTTPException(status_code=404, detail="方案不存在")
    return scenario


def _safe_run_dir(request: Request, run_dir: str) -> Path:
    """只允许访问 `runs_dir` 之内的目录，防止路径穿越读任意文件。"""
    root = Path(getattr(request.app.state, "runs_dir", "") or ".").resolve()
    target = Path(run_dir).resolve()
    if not run_dir or (root not in target.parents and target != root):
        raise HTTPException(status_code=400, detail="运行目录不在受管范围内")
    return target


@router.post("/api/scenarios/preview", response_model=RequirementPreviewOut)
def preview_requirement_route(payload: RequirementPreviewRequest) -> RequirementPreviewOut:
    """生成前只读预览：确定性需求事实与能力边界扫描，不调模型、不写运行目录。"""
    return RequirementPreviewOut.model_validate(build_requirement_preview(payload.requirement))


@router.post("/api/scenarios/generate", response_model=TaskCreated)
def generate(request: Request, payload: GenerateRequest) -> TaskCreated:
    """提交生成请求，返回任务号；进度通过 SSE 或轮询获取。"""
    registry = request.app.state.registry
    try:
        state = registry.submit(payload)
    except TaskSubmissionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    # 回执固定报「已入队」：工作线程可能已经开始推进，回调执阶段会造成误读
    return TaskCreated(task_id=state.task_id, run_id=state.run_id, stage="queued")


@router.get("/api/scenarios", response_model=ScenarioListOut)
def list_scenarios_route(
    session: Session = Depends(get_session),
    status: str | None = Query(
        default=None, description="passed/degraded/unsupported/failed/approximated"
    ),
    chain: str | None = Query(default=None, description="single/blueprint/auto/laydown"),
    mode: str | None = Query(default=None, description="laydown/tactic/standard/pure/legacy"),
    output_format: str | None = Query(
        default=None, alias="format", description="single/blueprint"
    ),
    side: str | None = Query(default=None, description="red/blue/green/white"),
    keyword: str | None = Query(default=None, description="标题/需求/运行号/标签模糊匹配"),
    tag: str | None = Query(default=None, description="单个标签精确匹配（逗号分隔的完整标签项）"),
    favorite_only: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ScenarioListOut:
    """分页检索历史方案。"""
    rows, total = list_scenarios(
        session,
        status=status,
        chain=chain,
        mode=mode,
        output_format=output_format,
        side=side,
        keyword=keyword,
        favorite_only=favorite_only,
        tag=tag,
        limit=limit,
        offset=offset,
    )
    return ScenarioListOut(
        items=[ScenarioSummaryOut(**scenario_summary(item)) for item in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/api/scenarios/tags", response_model=ScenarioTagListOut)
def list_scenario_tags_route(
    session: Session = Depends(get_session),
) -> ScenarioTagListOut:
    """常用标签统计（按方案数倒序），供历史面板独立标签筛选。"""
    return ScenarioTagListOut(items=[ScenarioTagOut(**row) for row in list_tags(session)])


@router.post("/api/scenarios/sync-workspace", response_model=SyncResultOut)
def sync_workspace(
    request: Request,
    payload: SyncRequest | None = None,
    session: Session = Depends(get_session),
) -> SyncResultOut:
    """扫描本地 `workspace/runs/` 并幂等导入数据库。"""
    options = payload or SyncRequest()
    runs_dir = Path(getattr(request.app.state, "runs_dir"))
    stats = sync_runs(session, runs_dir, limit=options.limit, force=options.force)
    return SyncResultOut(**stats)


# 装备类别 → 设备种类（产物解析缺失时的兜底口径：只有类别没有参数）
_EQUIPMENT_KIND = {
    "radar": "sensor",
    "eoir": "sensor",
    "esm": "sensor",
    "comm": "comm",
    "jammer": "weapon",
    "aam": "weapon",
    "sam": "weapon",
    "arm": "weapon",
    "tbm": "weapon",
    "gun": "weapon",
    "artillery": "weapon",
    "rocket": "weapon",
    "mortar": "weapon",
    "spaa": "weapon",
    "atgm": "weapon",
    "shooter": "processor",
    "track_proc": "processor",
}


def _fallback_devices(equipment: object) -> list[dict]:
    devices: list[dict] = []
    if not isinstance(equipment, list):
        return devices
    for item in equipment:
        if isinstance(item, dict):
            family = str(item.get("family") or "")
            slot = str(item.get("slot") or family)
            params = item.get("params") if isinstance(item.get("params"), dict) else {}
            properties = [
                {"name": str(k), "value": "" if v is None else str(v)}
                for k, v in params.items()
            ]
            devices.append(
                {
                    "slot": slot,
                    "kind": _EQUIPMENT_KIND.get(family, "equipment"),
                    "type": str(item.get("variant") or ""),
                    "base_type": "",
                    "properties": properties,
                }
            )
        elif isinstance(item, str) and item:
            devices.append(
                {
                    "slot": item,
                    "kind": _EQUIPMENT_KIND.get(item, "equipment"),
                    "type": "",
                    "base_type": "",
                    "properties": [],
                }
            )
    return devices


def _attach_devices(request: Request, data: dict, run_dir: str) -> None:
    """给详情的每个平台补挂载设备：优先运行产物解析，缺失时按装备类别兜底。"""
    parsed: dict[str, list[dict]] = {}
    if run_dir:
        try:
            parsed = parse_run_devices(_safe_run_dir(request, run_dir))
        except Exception:  # noqa: BLE001 - 设备解析失败不阻断详情本身
            parsed = {}
    for platform in data.get("platforms") or []:
        name = str(platform.get("name") or "")
        count = int(platform.get("count") or 1)
        names = [name] if count <= 1 else [f"{name}_{i}" for i in range(1, count + 1)]
        by_instance = {n: parsed[n] for n in names if n in parsed}
        platform["devices_by_instance"] = by_instance
        if by_instance:
            platform["devices"] = next(iter(by_instance.values()))
        else:
            platform["devices"] = _fallback_devices(platform.get("equipment"))


@router.get("/api/scenarios/{scenario_id}", response_model=ScenarioDetailOut)
def scenario_detail_route(
    scenario_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ScenarioDetailOut:
    """方案完整元数据：摘要、平台、检查项、事件分布与两份快照。"""
    scenario = _load(session, scenario_id)
    data = scenario_detail(
        scenario,
        list_platforms(session, scenario.id),
        list_checks(session, scenario.id),
        event_type_counts(session, scenario.id),
    )
    _attach_devices(request, data, str(getattr(scenario, "run_dir", "") or ""))
    return ScenarioDetailOut(**data)


@router.patch("/api/scenarios/{scenario_id}", response_model=ScenarioSummaryOut)
def patch_scenario_route(
    scenario_id: int,
    payload: ScenarioPatch,
    session: Session = Depends(get_session),
) -> ScenarioSummaryOut:
    """更新标题、收藏与标签。"""
    _load(session, scenario_id)
    scenario = patch_scenario(
        session,
        scenario_id,
        title=payload.title,
        is_favorite=payload.is_favorite,
        tags=payload.tags,
    )
    if scenario is None:
        raise HTTPException(status_code=404, detail="方案不存在")
    return ScenarioSummaryOut(**scenario_summary(scenario))


@router.delete("/api/scenarios/{scenario_id}", response_model=DeleteResultOut)
def delete_scenario_route(
    request: Request,
    scenario_id: int,
    delete_files: bool = Query(default=False, description="是否同时删除运行目录"),
    session: Session = Depends(get_session),
) -> DeleteResultOut:
    """删除方案记录；默认保留磁盘产物，避免误删仿真证据。"""
    scenario = _load(session, scenario_id)
    run_dir = scenario.run_dir
    delete_scenario(session, scenario_id)
    removed = False
    if delete_files and run_dir:
        try:
            target = _safe_run_dir(request, run_dir)
        except HTTPException:
            target = None
        if target is not None and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed = True
    return DeleteResultOut(deleted=True, files_deleted=removed)


@router.get("/api/scenarios/{scenario_id}/czml")
def czml_route(
    scenario_id: int,
    include_events: bool = Query(default=True),
    include_envelopes: bool = Query(default=True),
    include_topology: bool = Query(default=True),
    include_orbits: bool = Query(default=True),
    session: Session = Depends(get_session),
) -> list[dict]:
    """返回该方案的三维场景（CZML 包数组）。"""
    scenario = _load(session, scenario_id)
    events: list[dict] = []
    if include_events:
        rows, _total = list_events(session, scenario.id, limit=MAX_EVENTS)
        events = [event_row(item) for item in rows]
    return build_czml(
        scenario.laydown_json,
        events=events,
        scenario=scenario.title or scenario.run_id,
        duration_sec=scenario.duration_sec or None,
        include_events=include_events,
        include_envelopes=include_envelopes,
        include_topology=include_topology,
        include_orbits=include_orbits,
    )


@router.get("/api/scenarios/{scenario_id}/events", response_model=EventListOut)
def events_route(
    scenario_id: int,
    event_type: str | None = Query(default=None),
    min_time: float | None = Query(default=None, ge=0),
    max_time: float | None = Query(default=None, ge=0),
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> EventListOut:
    """按类型与时间窗分页取关键事件（时间轴列表与跳转用）。"""
    _load(session, scenario_id)
    rows, total = list_events(
        session,
        scenario_id,
        event_type=event_type,
        min_time=min_time,
        max_time=max_time,
        limit=limit,
        offset=offset,
    )
    return EventListOut(
        items=[EventOut(**event_row(item)) for item in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/api/scenarios/{scenario_id}/artifacts",
    response_model=list[ArtifactOut],
)
def artifacts_route(
    request: Request,
    scenario_id: int,
    session: Session = Depends(get_session),
) -> list[ArtifactOut]:
    """列出可预览的产物文件。"""
    scenario = _load(session, scenario_id)
    root = _safe_run_dir(request, scenario.run_dir)
    rows: list[ArtifactOut] = []
    for name, path in package_members(root):
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append(
            ArtifactOut(
                name=name,
                size=stat.st_size,
                mtime=datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            )
        )
    return rows


@router.get(
    "/api/scenarios/{scenario_id}/artifacts/{filename}",
    response_class=PlainTextResponse,
)
def artifact_content_route(
    request: Request,
    scenario_id: int,
    filename: str,
    session: Session = Depends(get_session),
) -> PlainTextResponse:
    """只读预览产物原文；文件名必须在白名单内。"""
    if filename not in ARTIFACT_WHITELIST:
        raise HTTPException(status_code=403, detail="该文件不在只读白名单内")
    scenario = _load(session, scenario_id)
    root = _safe_run_dir(request, scenario.run_dir)
    path = resolve_artifact(root, filename)
    if path is None:
        raise HTTPException(status_code=404, detail="产物不存在")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取失败：{exc}") from exc
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")


@router.get("/api/scenarios/{scenario_id}/package")
def scenario_package_route(
    request: Request,
    scenario_id: int,
    session: Session = Depends(get_session),
) -> Response:
    """只读下载工程包：白名单产物打 zip，不暴露客户组件与二进制大文件。"""
    scenario = _load(session, scenario_id)
    run_dir = str(scenario.run_dir or "").strip()
    if not run_dir:
        raise HTTPException(status_code=404, detail="该方案没有关联运行目录")
    root = _safe_run_dir(request, run_dir)
    try:
        payload = build_package_zip(root)
    except PackageError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"工程包打包失败：{exc}") from exc
    filename = package_filename(scenario.run_id or root.name)
    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(filename),
            "X-Content-Type-Options": "nosniff",
        },
    )
