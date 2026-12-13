"""文档存储契约。调用方只接触不可变值，事务与并发控制由存储实现负责。"""

from datetime import datetime
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class DocumentFields(BaseModel):
    """每次提交完整元数据，避免漏传字段造成静默清空。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: str = Field(max_length=4000)
    tags: tuple[Tag, ...] = Field(max_length=32)
    notes: str = Field(max_length=20000)

    @field_validator("tags")
    @classmethod
    def unique_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value))


class RunRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    scenario_id: int = Field(gt=0, strict=True)
    run_id: str = Field(min_length=1, max_length=64)


class RunOrigin(RunRef):
    """复制时的输入摘要，防止预览后来源被替换。"""

    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class RunPreview(BaseModel):
    # 不完整的旧索引也要能返回只读原因。
    scenario_id: int
    run_id: str
    title: str
    tags: tuple[str, ...]
    requirement_text: str | None
    origin: RunOrigin | None
    blocked_reason: str | None


class LinkedRun(BaseModel):
    revision_id: UUID
    revision_no: int
    scenario_id: int | None
    run_id: str
    status: str
    deliverable: bool
    linked_at: datetime


class DocumentSnapshot(DocumentFields):
    # 来源和原始需求只能通过服务端核对的历史记录或既有修订继承。
    requirement_text: str | None = None
    origin: RunOrigin | None = None

    def payload(self) -> dict:
        # 旧版空白文档没有 origin 键，保留其原有内容哈希。
        return self.model_dump(mode="json", exclude={"origin"} if self.origin is None else set())


class Revision(BaseModel):
    model_config = ConfigDict(frozen=True)
    document_id: UUID
    revision_id: UUID
    revision_no: int
    parent_revision_id: UUID | None
    restored_from_id: UUID | None
    schema_version: Literal[1] = 1
    snapshot: DocumentSnapshot
    content_hash: str
    author: str
    created_at: datetime


class DocumentNotFound(Exception):
    """文档或指定文档内的修订不存在。"""


class DocumentConflict(Exception):
    def __init__(self, reason: str, current: Revision | None = None):
        super().__init__(reason)
        self.current = current


class DocumentStore(Protocol):
    def preview(self, scenario_id: int) -> RunPreview: ...

    def replay(self, operation_id: UUID, request_hash: str) -> Revision | None: ...

    def link_run(self, document_id: UUID, revision_id: UUID, run: RunRef) -> LinkedRun: ...

    def runs(self, document_id: UUID, offset: int, limit: int) -> list[LinkedRun]: ...

    def head(self, document_id: UUID) -> Revision: ...

    def revision(self, document_id: UUID, revision_id: UUID) -> Revision: ...

    def list_heads(self, offset: int, limit: int) -> list[Revision]: ...

    def history(self, document_id: UUID, offset: int, limit: int) -> list[Revision]: ...

    def append(self, revision: Revision, operation_id: UUID, request_hash: str) -> Revision:
        """原子地去重、校验父版本并追加。相同操作重试返回第一次提交的修订。"""
        ...
