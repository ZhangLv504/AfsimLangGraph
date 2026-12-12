"""本地方案文档。编辑和恢复都追加快照，不调用生成服务或改写历史运行。"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from afsim_lg.ports.documents import DocumentFields, DocumentSnapshot, DocumentStore, Revision


class CreateDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation_id: UUID
    fields: DocumentFields


class SaveRevision(CreateDocument):
    base_revision_id: UUID


class RestoreRevision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation_id: UUID
    base_revision_id: UUID
    source_revision_id: UUID


class RevisionSource(BaseModel):
    revision_id: UUID
    revision_no: int
    author: str
    created_at: datetime
    restored_from_id: UUID | None


class FieldChange(BaseModel):
    field: Literal["title", "description", "tags", "notes", "requirement_text"]
    before: str | list[str] | None
    after: str | list[str] | None


class RevisionDiff(BaseModel):
    document_id: UUID
    from_revision: RevisionSource
    to_revision: RevisionSource
    changes: list[FieldChange]


def _digest(payload: dict) -> str:
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class DocumentService:
    def __init__(self, store: DocumentStore):
        self.store = store

    def diff(self, document_id: UUID, start: UUID, end: UUID) -> RevisionDiff:
        """按请求方向比较两个不可变快照。两次查询均校验文档归属。"""
        left = self.store.revision(document_id, start)
        right = self.store.revision(document_id, end)
        before = left.snapshot.model_dump(mode="json")
        after = right.snapshot.model_dump(mode="json")
        return RevisionDiff(
            document_id=document_id,
            from_revision=RevisionSource.model_validate(left, from_attributes=True),
            to_revision=RevisionSource.model_validate(right, from_attributes=True),
            changes=[
                FieldChange(field=key, before=value, after=after[key])
                for key, value in before.items()
                if value != after[key]
            ],
        )

    def create(self, request: CreateDocument) -> Revision:
        snapshot = DocumentSnapshot.model_validate(request.fields.model_dump())
        return self._append(request, snapshot)

    def save(self, document_id: UUID, request: SaveRevision) -> Revision:
        base = self.store.revision(document_id, request.base_revision_id)
        snapshot = DocumentSnapshot(
            **request.fields.model_dump(), requirement_text=base.snapshot.requirement_text
        )
        return self._append(request, snapshot, base)

    def restore(self, document_id: UUID, request: RestoreRevision) -> Revision:
        base = self.store.revision(document_id, request.base_revision_id)
        source = self.store.revision(document_id, request.source_revision_id)
        return self._append(request, source.snapshot, base, source.revision_id)

    def _append(
        self,
        request: CreateDocument | RestoreRevision,
        snapshot: DocumentSnapshot,
        base: Revision | None = None,
        source_id: UUID | None = None,
    ) -> Revision:
        # 创建重试会分配不同的候选 ID。指纹只由客户端意图决定。
        fingerprint = _digest(
            {
                "document_id": str(base.document_id) if base else None,
                "request": request.model_dump(mode="json"),
            }
        )
        revision = Revision(
            document_id=base.document_id if base else uuid4(),
            revision_id=uuid4(),
            revision_no=base.revision_no + 1 if base else 1,
            parent_revision_id=base.revision_id if base else None,
            restored_from_id=source_id,
            snapshot=snapshot,
            content_hash=_digest(snapshot.model_dump(mode="json")),
            author="local",
            created_at=datetime.now(timezone.utc),
        )
        return self.store.append(revision, request.operation_id, fingerprint)
