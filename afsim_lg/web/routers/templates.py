"""常用模板 API：保存 / 列表 / 删除。本地 JSON 落盘，不依赖数据库。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from afsim_lg.application.templates import TemplateError, TemplateStore, TemplateStoreError
from afsim_lg.web.schemas import (
    ScenarioTemplateCreate,
    ScenarioTemplateOut,
    TemplateDeleteOut,
)

router = APIRouter(prefix="/api/templates", tags=["templates"])


def _store(request: Request) -> TemplateStore:
    store = getattr(request.app.state, "templates", None)
    if store is None:
        raise HTTPException(status_code=503, detail="模板存储不可用")
    return store


@router.get("", response_model=list[ScenarioTemplateOut])
def list_templates(request: Request) -> list[ScenarioTemplateOut]:
    """列出全部常用模板（最近更新的在前）。"""
    try:
        rows = _store(request).list()
    except TemplateStoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return [ScenarioTemplateOut(**row) for row in rows]


@router.post("", response_model=ScenarioTemplateOut, status_code=201)
def save_template(payload: ScenarioTemplateCreate, request: Request) -> ScenarioTemplateOut:
    """保存常用模板；同名模板覆盖需求/模式/格式并保留原 id。"""
    try:
        saved = _store(request).save(
            name=payload.name,
            requirement=payload.requirement,
            mode=payload.mode,
            format=payload.format,
        )
    except TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TemplateStoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return ScenarioTemplateOut(**saved)


@router.delete("/{template_id}", response_model=TemplateDeleteOut)
def delete_template(template_id: str, request: Request) -> TemplateDeleteOut:
    """删除常用模板。"""
    try:
        deleted = _store(request).delete(template_id)
    except TemplateStoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="模板不存在")
    return TemplateDeleteOut(deleted=True, id=template_id)