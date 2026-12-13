"""本地文档修订 API，独立于运行索引与任务生成。"""

from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError

from afsim_lg.application.documents import (
    CreateDocument,
    DocumentService,
    RestoreRevision,
    RevisionDiff,
    SaveRevision,
)
from afsim_lg.db.documents import SqlDocumentStore
from afsim_lg.db.engine import get_session_factory, recovering_schema_error
from afsim_lg.ports.documents import (
    DocumentConflict,
    DocumentNotFound,
    LinkedRun,
    Revision,
    RunPreview,
    RunRef,
)

router = APIRouter(prefix="/api/documents", tags=["documents"])


def _service(request: Request) -> Iterator[DocumentService]:
    state = request.app.state
    if state.db_error:
        state.db_error = recovering_schema_error(state.db_url, state.db_error)
    if not state.db_url or state.db_error:
        raise HTTPException(503, "文档存储不可用，请保留草稿后重试")
    try:
        sessions = get_session_factory(state.db_url)
        if sessions is None:
            raise HTTPException(503, "文档存储未配置")
        yield DocumentService(SqlDocumentStore(sessions))
    except DocumentNotFound as exc:
        raise HTTPException(404, "文档、修订或历史运行不存在") from exc
    except DocumentConflict as exc:
        current = exc.current.model_dump(mode="json") if exc.current else None
        raise HTTPException(409, {"message": str(exc), "current": current}) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, "文档存储不可用，请保留草稿后重试") from exc


Service = Annotated[DocumentService, Depends(_service)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


@router.post("", status_code=201)
def create_document(payload: CreateDocument, service: Service) -> Revision:
    return service.create(payload)


@router.get("")
def list_documents(service: Service, offset: Offset = 0, limit: Limit = 20) -> list[Revision]:
    return service.store.list_heads(offset, limit)


@router.get("/{document_id}")
def document_head(document_id: UUID, service: Service) -> Revision:
    return service.store.head(document_id)


@router.get("/sources/{scenario_id}")
def preview_run(scenario_id: int, service: Service) -> RunPreview:
    return service.store.preview(scenario_id)


@router.post("/{document_id}/revisions/{revision_id}/runs")
def link_run(document_id: UUID, revision_id: UUID, payload: RunRef, service: Service) -> LinkedRun:
    return service.store.link_run(document_id, revision_id, payload)


@router.get("/{document_id}/runs")
def list_runs(
    document_id: UUID, service: Service, offset: Offset = 0, limit: Limit = 20
) -> list[LinkedRun]:
    return service.store.runs(document_id, offset, limit)


@router.post("/{document_id}/revisions", status_code=201)
def save_revision(document_id: UUID, payload: SaveRevision, service: Service) -> Revision:
    return service.save(document_id, payload)


@router.get("/{document_id}/revisions")
def list_revisions(
    document_id: UUID, service: Service, offset: Offset = 0, limit: Limit = 20
) -> list[Revision]:
    return service.store.history(document_id, offset, limit)


@router.get("/{document_id}/revisions/{revision_id}")
def get_revision(document_id: UUID, revision_id: UUID, service: Service) -> Revision:
    return service.store.revision(document_id, revision_id)


@router.get("/{document_id}/diff")
def compare_revisions(
    document_id: UUID,
    service: Service,
    start: Annotated[UUID, Query(alias="from")],
    end: Annotated[UUID, Query(alias="to")],
) -> RevisionDiff:
    return service.diff(document_id, start, end)


@router.post("/{document_id}/restore", status_code=201)
def restore_revision(document_id: UUID, payload: RestoreRevision, service: Service) -> Revision:
    return service.restore(document_id, payload)
