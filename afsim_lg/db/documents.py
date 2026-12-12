"""基于 SQLAlchemy 的本地文档仓储。每次追加拥有独立事务。"""

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timezone
from threading import Lock
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from afsim_lg.db.models import Document, DocumentRevision, Project
from afsim_lg.ports.documents import DocumentConflict, DocumentNotFound, Revision

LOCAL_PROJECT = "local"
_MEMORY_CONNECTION_LOCK = Lock()


def _view(row: DocumentRevision | None) -> Revision:
    if row is None:
        raise DocumentNotFound
    return Revision(
        document_id=row.document_id,
        revision_id=row.id,
        revision_no=row.revision_no,
        parent_revision_id=row.parent_revision_id,
        restored_from_id=row.restored_from_id,
        schema_version=row.schema_version,
        snapshot=row.snapshot,
        content_hash=row.content_hash,
        author=row.author,
        created_at=row.created_at.replace(tzinfo=timezone.utc),
    )


def _replay(previous: DocumentRevision, request_hash: str) -> Revision:
    if previous.request_hash != request_hash:
        raise DocumentConflict("操作 ID 已用于不同请求")
    return _view(previous)


def _revisions():
    return (
        select(DocumentRevision)
        .join(Document, DocumentRevision.document_id == Document.id)
        .where(Document.project_id == LOCAL_PROJECT)
    )


def _heads():
    return _revisions().where(DocumentRevision.id == Document.head_revision_id)


class SqlDocumentStore:
    def __init__(self, sessions: sessionmaker[Session]):
        self.sessions = sessions

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        # 内存 SQLite 的 StaticPool 在多个请求间共享一条连接。即使只读会话
        # 也可能回滚另一线程的事务。文件库和 MySQL 由数据库处理并发。
        with self.sessions() as session:
            bind = session.get_bind()
            shared = bind.dialect.name == "sqlite" and isinstance(bind.engine.pool, StaticPool)
            with _MEMORY_CONNECTION_LOCK if shared else nullcontext():
                with session.begin():
                    yield session

    def head(self, document_id: UUID) -> Revision:
        with self._transaction() as session:
            return _view(session.scalar(_heads().where(Document.id == document_id)))

    def revision(self, document_id: UUID, revision_id: UUID) -> Revision:
        with self._transaction() as session:
            return _view(
                session.scalar(
                    _revisions().where(
                        Document.id == document_id, DocumentRevision.id == revision_id
                    )
                )
            )

    def list_heads(self, offset: int, limit: int) -> list[Revision]:
        query = _heads().order_by(DocumentRevision.created_at.desc(), Document.id)
        with self._transaction() as session:
            return [_view(row) for row in session.scalars(query.offset(offset).limit(limit))]

    def history(self, document_id: UUID, offset: int, limit: int) -> list[Revision]:
        query = (
            _revisions()
            .where(Document.id == document_id)
            .order_by(DocumentRevision.revision_no.desc())
        )
        with self._transaction() as session:
            if not session.scalar(
                select(Document.id).where(
                    Document.id == document_id, Document.project_id == LOCAL_PROJECT
                )
            ):
                raise DocumentNotFound
            return [_view(row) for row in session.scalars(query.offset(offset).limit(limit))]

    def append(self, revision: Revision, operation_id: UUID, request_hash: str) -> Revision:
        # 两个并发创建可能争用首次项目初始化或同一操作号。回滚后只重试一次，
        # 让新事务读取胜者的结果。其他约束错误仍然向上传递。
        try:
            with self._transaction() as session:
                return self._append(session, revision, operation_id, request_hash)
        except IntegrityError:
            with self._transaction() as session:
                previous = session.scalar(
                    _revisions().where(DocumentRevision.operation_id == operation_id)
                )
                if previous is not None:
                    return _replay(previous, request_hash)
                if (
                    revision.parent_revision_id is not None
                    or session.get(Project, LOCAL_PROJECT) is None
                ):
                    raise
                return self._append(session, revision, operation_id, request_hash)

    @staticmethod
    def _append(
        session: Session, revision: Revision, operation_id: UUID, request_hash: str
    ) -> Revision:
        if session.get_bind().dialect.name == "sqlite":
            # SQLite 忽略 FOR UPDATE，在读取头指针前取得写锁。
            session.execute(text("BEGIN IMMEDIATE"))
        doc = None
        if revision.parent_revision_id is not None:
            doc = session.scalar(
                select(Document)
                .where(Document.id == revision.document_id, Document.project_id == LOCAL_PROJECT)
                .with_for_update()
            )
            if doc is None:
                raise DocumentNotFound

        previous = session.scalar(_revisions().where(DocumentRevision.operation_id == operation_id))
        if previous is not None:
            return _replay(previous, request_hash)

        if doc is None:
            if session.get(Project, LOCAL_PROJECT) is None:
                session.add(Project(id=LOCAL_PROJECT, name="本地项目"))
                session.flush()
            doc = Document(id=revision.document_id, project_id=LOCAL_PROJECT)
            session.add(doc)
            session.flush()
        if (
            doc.head_revision_id != revision.parent_revision_id
            or doc.lock_version + 1 != revision.revision_no
        ):
            raise DocumentConflict(
                "基版已过期", _view(session.get(DocumentRevision, doc.head_revision_id))
            )

        timestamp = revision.created_at.astimezone(timezone.utc)
        row = DocumentRevision(
            id=revision.revision_id,
            document_id=revision.document_id,
            revision_no=revision.revision_no,
            parent_revision_id=revision.parent_revision_id,
            restored_from_id=revision.restored_from_id,
            operation_id=operation_id,
            request_hash=request_hash,
            snapshot=revision.snapshot.model_dump(mode="json"),
            schema_version=revision.schema_version,
            content_hash=revision.content_hash,
            author=revision.author,
            created_at=timestamp.replace(
                tzinfo=None, microsecond=timestamp.microsecond // 1000 * 1000
            ),
        )
        session.add(row)
        session.flush()
        result = session.execute(
            update(Document)
            .where(
                Document.id == doc.id,
                Document.head_revision_id == revision.parent_revision_id,
                Document.lock_version == doc.lock_version,
            )
            .values(head_revision_id=row.id, lock_version=doc.lock_version + 1)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise DocumentConflict(
                "更新版本冲突", _view(session.scalar(_heads().where(Document.id == doc.id)))
            )
        return _view(row)
