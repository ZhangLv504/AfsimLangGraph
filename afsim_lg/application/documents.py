"""本地方案文档。编辑和恢复都追加快照，不调用生成服务或改写历史运行。"""

import hashlib
import json
from datetime import datetime, timezone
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


def _digest(payload: dict) -> str:
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class DocumentService:
    def __init__(self, store: DocumentStore):
        self.store = store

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
