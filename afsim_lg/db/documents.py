"""基于 SQLAlchemy 的本地文档仓储。每次追加拥有独立事务。"""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timezone
from threading import Lock
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from afsim_lg.contract import manifest_schema_version
from afsim_lg.db.models import Document, DocumentRevision, Project, RevisionRun, Scenario
from afsim_lg.db.repository import scenario_summary
from afsim_lg.ports.documents import (
    DocumentConflict,
    DocumentNotFound,
    LinkedRun,
    Revision,
    RunOrigin,
    RunPreview,
    RunRef,
)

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


def _preview(row: Scenario | None) -> RunPreview:
    """只读数据库索引，不按客户端提供的路径读取磁盘，也不从结果反推需求。"""
    if row is None:
        raise DocumentNotFound
    report = row.manifest_json
    reason = None
    if not row.run_id.strip() or len(row.run_id) > 64:
        reason = "索引运行号无效"
    elif not isinstance(report, dict):
        reason = "缺少可读取的原始报告"
    else:
        try:
            manifest_schema_version(report)
        except ValueError:
            reason = "报告版本不受支持"
        if report.get("run_id", row.run_id) != row.run_id:
            reason = "报告运行号与索引不一致"
        elif not isinstance(report.get("requirement"), str) or not report["requirement"].strip():
            reason = "报告缺少原始需求"
        elif report["requirement"] != row.requirement_text:
            reason = "原始需求与索引不一致"
    ref = {"scenario_id": row.id, "run_id": row.run_id}
    origin = (
        None
        if reason
        else RunOrigin(
            **ref,
            input_hash=hashlib.sha256(row.requirement_text.encode("utf-8")).hexdigest(),
        )
    )
    return RunPreview(
        **ref,
        title=row.title.strip() or row.run_id,
        tags=tuple(dict.fromkeys(t.strip() for t in row.tags.split(",") if t.strip())),
        requirement_text=None if reason else row.requirement_text,
        origin=origin,
        blocked_reason=reason,
    )


def _linked(row: RevisionRun, number: int) -> LinkedRun:
    return LinkedRun(
        revision_id=row.revision_id,
        revision_no=number,
        scenario_id=row.scenario_id,
        run_id=row.run_id,
        status=row.status,
        deliverable=row.deliverable,
        linked_at=row.created_at.replace(tzinfo=timezone.utc),
    )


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

    def preview(self, scenario_id: int) -> RunPreview:
        with self._transaction() as session:
            return _preview(session.get(Scenario, scenario_id))

    def replay(self, operation_id: UUID, request_hash: str) -> Revision | None:
        with self._transaction() as session:
            row = session.scalar(_revisions().where(DocumentRevision.operation_id == operation_id))
            return _replay(row, request_hash) if row else None

    def link_run(self, document_id: UUID, revision_id: UUID, run: RunRef) -> LinkedRun:
        with self._transaction() as session:
            if session.get_bind().dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            # 锁定运行后再读取归属，两个页面同时关联也只能有一个归属。
            scenario = session.get(Scenario, run.scenario_id, with_for_update=True)
            if scenario is None or scenario.run_id != run.run_id:
                raise DocumentNotFound
            rev = _view(
                session.scalar(
                    _revisions().where(
                        Document.id == document_id, DocumentRevision.id == revision_id
                    )
                )
            )
            existing = session.get(RevisionRun, run.run_id)
            if existing is not None:
                if existing.revision_id != revision_id or existing.scenario_id != scenario.id:
                    raise DocumentConflict("该运行已有归属，不能转移到其他修订")
                return _linked(existing, rev.revision_no)
            source = _preview(scenario)
            if source.blocked_reason or not rev.snapshot.requirement_text:
                raise DocumentConflict(source.blocked_reason or "该修订没有可核对的原始需求")
            if source.requirement_text != rev.snapshot.requirement_text:
                raise DocumentConflict("运行与修订的原始需求不同，无法关联")
            if "deliverable" in scenario.manifest_json and not isinstance(
                scenario.manifest_json["deliverable"], bool
            ):
                raise DocumentConflict("报告交付结论无效，无法关联")
            row = RevisionRun(
                run_id=run.run_id,
                scenario_id=scenario.id,
                revision_id=revision_id,
                status=scenario.status,
                deliverable=scenario_summary(scenario)["deliverable"],
            )
            session.add(row)
            session.flush()
            session.refresh(row)
            return _linked(row, rev.revision_no)

    def runs(self, document_id: UUID, offset: int, limit: int) -> list[LinkedRun]:
        with self._transaction() as session:
            if not session.scalar(
                select(Document.id).where(
                    Document.id == document_id, Document.project_id == LOCAL_PROJECT
                )
            ):
                raise DocumentNotFound
            query = (
                select(RevisionRun, DocumentRevision.revision_no)
                .join(DocumentRevision, RevisionRun.revision_id == DocumentRevision.id)
                .where(DocumentRevision.document_id == document_id)
                .order_by(RevisionRun.created_at.desc(), RevisionRun.run_id)
                .offset(offset)
                .limit(limit)
            )
            return [_linked(row, number) for row, number in session.execute(query)]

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
            snapshot=revision.snapshot.payload(),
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
