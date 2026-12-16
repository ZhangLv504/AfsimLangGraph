"""B/S 后端的请求/响应模型（Pydantic v2）。

字段与前端 `web/src/types/` 一一对应；响应模型只描述**对外契约**，不复制
数据库列：`manifest` / `laydown` 这类快照原样透传，保持与 GUI 同一口径。
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from afsim_lg.application.formats import (
    OUTPUT_FORMAT_KEYS,
    supports_customer_override,
)

Mode = Literal["laydown", "tactic"]
# 有效格式键来自 application.formats；Literal 需要字面量，导入期即锁定两者一致
OutputFormat = Literal["single", "blueprint"]
SaveStatus = Literal["saved", "disabled", "failed"]

if set(get_args(OutputFormat)) != set(OUTPUT_FORMAT_KEYS):
    raise RuntimeError(
        "web.schemas.OutputFormat 与 application.formats 注册表不一致："
        f"{sorted(get_args(OutputFormat))} != {sorted(OUTPUT_FORMAT_KEYS)}"
    )


class GenerateRequest(BaseModel):
    """提交一条自然语言想定。"""

    model_config = ConfigDict(extra="forbid")

    requirement: str = Field(min_length=1, max_length=4000, description="自然语言需求")
    mode: Mode = Field(default="laydown", description="laydown/tactic")
    format: OutputFormat = Field(default="single", description="single/blueprint")
    fallback_to_laydown: bool = Field(
        default=True, description="tactic 行为失败时是否保底交付纯态势"
    )
    customer_override: str | None = Field(
        default=None, description="客户组件覆盖表（仅 blueprint 格式，相对工程根或绝对路径）"
    )

    @model_validator(mode="after")
    def _validate_customer_override(self) -> "GenerateRequest":
        if self.customer_override is not None:
            cleaned = self.customer_override.strip()
            self.customer_override = cleaned or None
        if self.customer_override and not supports_customer_override(self.format):
            raise ValueError("customer_override 仅在 format='blueprint' 时有效")
        return self


class TaskCreated(BaseModel):
    """任务入队回执。"""

    task_id: str
    run_id: str
    stage: str = "queued"


class RequirementPreviewRequest(BaseModel):
    """生成前只读预览请求。"""

    model_config = ConfigDict(extra="forbid")

    requirement: str = Field(min_length=1, max_length=4000, description="自然语言需求")

    @model_validator(mode="after")
    def _validate_requirement(self) -> "RequirementPreviewRequest":
        cleaned = self.requirement.strip()
        if not cleaned:
            raise ValueError("需求不能为空")
        self.requirement = cleaned
        return self


class PreviewUnitOut(BaseModel):
    side: str | None = None
    side_label: str = ""
    role_key: str
    role_label: str = ""
    count: int | None = None
    model_word: str | None = None
    quote: str = ""


class PreviewMarkerOut(BaseModel):
    severity: str
    kind: str
    code: str
    title: str
    detail: str = ""
    quote: str = ""


class PreviewCapabilityOut(BaseModel):
    status: str
    category: str
    blocking: str
    text: str = ""
    reason: str = ""


class PreviewSummaryOut(BaseModel):
    unit_count: int = 0
    declared_count: int = 0
    side_count: int = 0
    duration_sec: float | None = None
    duration_is_default: bool = False
    blocking: str = "none"
    unsupported: int = 0
    approximated: int = 0
    has_conflicts: bool = False


class RequirementPreviewOut(BaseModel):
    """生成前只读预览：确定性识别结果、需确认事项、能力边界与摘要。"""

    requirement: str
    units: list[PreviewUnitOut] = Field(default_factory=list)
    markers: list[PreviewMarkerOut] = Field(default_factory=list)
    capabilities: list[PreviewCapabilityOut] = Field(default_factory=list)
    summary: PreviewSummaryOut


class ScenarioTemplateCreate(BaseModel):
    """保存常用模板：名称 + 需求原文 + 模式 + 格式。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80, description="模板名称")
    requirement: str = Field(min_length=1, max_length=4000, description="需求原文")
    mode: Mode = Field(default="laydown", description="laydown/tactic")
    format: OutputFormat = Field(default="single", description="single/blueprint")

    @model_validator(mode="after")
    def _validate_fields(self) -> "ScenarioTemplateCreate":
        self.name = " ".join(self.name.split())
        if not self.name:
            raise ValueError("模板名称不能为空")
        self.requirement = self.requirement.strip()
        if not self.requirement:
            raise ValueError("需求原文不能为空")
        return self


class ScenarioTemplateOut(BaseModel):
    """常用模板条目。"""

    id: str
    name: str
    requirement: str
    mode: Mode
    format: OutputFormat
    created_at: str
    updated_at: str


class TemplateDeleteOut(BaseModel):
    """删除常用模板结果。"""

    deleted: bool
    id: str


class ScenarioTagOut(BaseModel):
    """标签及其方案数（历史标签筛选）。"""

    tag: str
    count: int


class ScenarioTagListOut(BaseModel):
    """常用标签列表：按方案数倒序、同数按名称排序。"""

    items: list[ScenarioTagOut] = Field(default_factory=list)


class TaskResultFields(BaseModel):
    """执行阶段、报告结论、数据库保存状态各自独立。"""

    result_status: str | None = None
    deliverable: bool | None = None
    save_status: SaveStatus | None = None
    db_saved: bool = False
    scenario_id: int | None = None


class TaskEvent(TaskResultFields):
    """SSE / 轮询共用的事件载荷。"""

    task_id: str
    stage: str
    progress: int
    message: str = ""
    run_id: str | None = None
    error: str | None = None
    timestamp: str = ""


class TaskSnapshot(TaskResultFields):
    """任务当前状态的完整快照。"""

    task_id: str
    requirement: str
    chain: str
    mode: str
    run_id: str
    format: str = "single"
    fallback_to_laydown: bool = True
    stage: str
    progress: int
    message: str = ""
    error: str | None = None
    finished: bool = False
    created_at: str = ""


class TaskRecoveryOut(BaseModel):
    """单条任务重启恢复诊断与人工补偿清单。"""

    task_id: str
    run_id: str | None = None
    parent_task_id: str | None = None
    stage: str
    progress: int
    message: str = ""
    error_message: str | None = None
    worker_id: str | None = None
    worker_liveness: str
    last_heartbeat_at: str | None = None
    state_version: int
    scenario_id: int | None = None
    result_status: str | None = None
    deliverable: bool | None = None
    save_status: SaveStatus | None = None
    recovery_status: str | None = None
    classification: str
    manifest_state: str
    manifest_version: int | None = None
    has_temp_files: bool = False
    temp_files: list[str] = Field(default_factory=list)
    diagnostic: str = ""
    available_actions: list[str] = Field(default_factory=list)
    can_rerun: bool = False
    created_at: str = ""
    finished_at: str | None = None
    rerun_task_id: str | None = None


class TaskRecoveryListOut(BaseModel):
    """历史任务恢复列表；断库时明确标识 `db_available=False`，不伪造记录。"""

    db_available: bool
    db_message: str = ""
    total: int = 0
    items: list[TaskRecoveryOut] = Field(default_factory=list)


class TaskRecoveryActionRequest(BaseModel):
    """人工补偿请求。"""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "backfill_db",
        "reconcile_projection",
        "mark_interrupted",
        "mark_import_failed",
        "rerun",
    ]


class TaskRecoveryActionOut(BaseModel):
    """人工补偿执行结果。"""

    action: str
    changed: bool
    message: str
    diagnosis: TaskRecoveryOut
    scenario_id: int | None = None
    rerun_task_id: str | None = None
    rerun_run_id: str | None = None


class DevicePropertyOut(BaseModel):
    """单个设备参数：名与渲染文本中的值（无值参数 value 为空串）。"""

    name: str
    value: str = ""


class DeviceOut(BaseModel):
    """平台挂载设备：槽位、种类、类型与参数表（兵力树展开用）。"""

    slot: str
    kind: str
    type: str = ""
    base_type: str = ""
    properties: list[DevicePropertyOut] = Field(default_factory=list)


class PlatformOut(BaseModel):
    """平台明细行。"""

    name: str
    side: str
    domain: str
    role: str = ""
    model: str = ""
    model_label: str | None = None
    asset_key: str = ""
    icon_key: str = ""
    count: int = 1
    lat: float | None = None
    lon: float | None = None
    alt_m: float | None = None
    heading_deg: float | None = None
    equipment: list[Any] = Field(default_factory=list)
    route: dict[str, Any] = Field(default_factory=dict)
    orbit: dict[str, Any] | None = None
    # 挂载设备（由运行产物解析）：devices 为代表实例口径，devices_by_instance
    # 覆盖实例级 edit 块的差异（如行为处理器只挂在某个实例上）。
    devices: list[DeviceOut] = Field(default_factory=list)
    devices_by_instance: dict[str, list[DeviceOut]] = Field(default_factory=dict)


class CheckOut(BaseModel):
    """验收检查项。"""

    name: str
    ok: bool
    severity: str = "error"
    detail: str = ""


class ScenarioSummaryOut(BaseModel):
    """历史方案列表行。"""

    id: int
    run_id: str
    title: str
    chain: str
    format: str = "single"
    mode: str
    status: str
    deliverable: bool = False
    behavior_layer: str = "none"
    duration_sec: float
    platform_count: int
    mission_ok: bool
    is_favorite: bool
    tags: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class ScenarioDetailOut(ScenarioSummaryOut):
    """方案详情：摘要 + 平台 + 检查项 + 快照。"""

    requirement_text: str = ""
    run_dir: str = ""
    attempts: int = 0
    laydown: dict[str, Any] | None = None
    manifest: dict[str, Any] | None = None
    platforms: list[PlatformOut] = Field(default_factory=list)
    checks: list[CheckOut] = Field(default_factory=list)
    event_counts: dict[str, int] = Field(default_factory=dict)


class ScenarioListOut(BaseModel):
    """分页结果。"""

    items: list[ScenarioSummaryOut]
    total: int
    limit: int
    offset: int


class ScenarioPatch(BaseModel):
    """可编辑字段；未提供的字段不变。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    is_favorite: bool | None = None
    tags: str | None = Field(default=None, max_length=255)


class EventOut(BaseModel):
    """关键事件行。"""

    id: int
    sim_time_sec: float
    event_type: str
    actor: str = ""
    target: str = ""
    side: str = ""
    lat: float | None = None
    lon: float | None = None
    alt_m: float | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class EventListOut(BaseModel):
    items: list[EventOut]
    total: int
    limit: int
    offset: int


class SyncRequest(BaseModel):
    """存量目录同步参数。"""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=200, ge=0, le=2000)
    force: bool = False


class SyncResultOut(BaseModel):
    scanned: int
    imported: int
    skipped: int
    failed: int
    errors: list[str] = Field(default_factory=list)


class DeleteResultOut(BaseModel):
    deleted: bool
    files_deleted: bool = False


class ArtifactOut(BaseModel):
    name: str
    size: int
    mtime: str | None = None


class EnvCheckItemOut(BaseModel):
    """环境诊断单项：状态（ok/warn/fail）、摘要、细节与排查建议。"""

    key: str
    label: str
    status: Literal["ok", "warn", "fail"]
    summary: str = ""
    detail: str = ""
    advice: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class EnvConfigSummaryOut(BaseModel):
    """脱敏配置摘要：字段白名单，不含数据库密码、DSN 凭据段与 Cesium Token。"""

    project_root: str = ""
    python_executable: str = ""
    python_version: str = ""
    afsim_home: str = ""
    afsim_bin: str = ""
    mission_exe: str = ""
    ollama_host: str = ""
    model_backend: str = ""
    llm_model: str = ""
    behavior_llm_model: str = ""
    embed_model: str = ""
    rag_backend: str = ""
    corpus_root: str = ""
    references_root: str | None = None
    rag_dir: str = ""
    chroma_dir: str = ""
    corpus_collection: str = ""
    workspace_root: str = ""
    runs_dir: str = ""
    web_dist: str = ""
    web_max_workers: int = 1
    db_host: str = ""
    db_port: int = 3306
    db_name: str = ""
    db_user: str = ""
    db_configured: bool = False
    cesium_token_configured: bool = False


class EnvDiagnosticsOut(BaseModel):
    """S2-1 环境诊断完整报告（`GET /api/config/diagnostics` 与 CLI `doctor --json`）。"""

    generated_at: str
    status: Literal["ok", "warn", "fail"]
    summary: str
    version: str = ""
    checks: list[EnvCheckItemOut] = Field(default_factory=list)
    config: EnvConfigSummaryOut


class HealthCheckOut(BaseModel):
    ok: bool
    detail: str = ""


class HealthOut(BaseModel):
    status: str
    checks: dict[str, HealthCheckOut]
    version: str = ""


class CesiumConfigOut(BaseModel):
    """Cesium 初始化配置：Token 由后端下发，前端构建产物不含凭据。"""

    ion_token: str = ""
    ion_enabled: bool = False
    epoch: str
    fallback: str = "offline"
    camera: dict[str, float]
    layers: list[dict[str, Any]] = Field(default_factory=list)


class CatalogMetaOut(BaseModel):
    """前端静态字典：枚举、标签、门禁与资产统计。"""

    chains: list[dict[str, str]]
    formats: list[dict[str, str]] = Field(default_factory=list)
    statuses: list[dict[str, str]]
    sides: list[dict[str, str]]
    modes: dict[str, str]
    counts: dict[str, int]
    asset_summary: str = ""
    tier3: list[dict[str, Any]] = Field(default_factory=list)
    icon_categories: list[str] = Field(default_factory=list)
    side_colors: dict[str, str] = Field(default_factory=dict)


class LatencyStatsOut(BaseModel):
    samples: int
    missing: int
    min_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    max_ms: float | None = None
    display: str


class LatencySliceOut(BaseModel):
    startup_kind: str
    concurrency: int | None = None
    queue_ms: LatencyStatsOut
    exec_ms: LatencyStatsOut
    save_ms: LatencyStatsOut


class RatioMetricOut(BaseModel):
    numerator: int
    denominator: int
    failed: int
    missing: int
    rate: float | None = None
    display: str


class DeliverableBreakdownOut(BaseModel):
    complete_reports: int
    deliverable_true: int
    deliverable_false: int
    deliverable_unknown: int
    passed: int
    degraded: int
    approximated: int
    failed: int
    unsupported: int
    unknown: int
    rate: float | None = None
    display: str


class DbSaveMetricsOut(BaseModel):
    attempted: int
    saved: int
    failed: int
    disabled: int
    unknown: int
    retried: int
    failure_rate: float | None = None
    display: str


class DuplicateRunConflictItemOut(BaseModel):
    run_id: str
    task_ids: list[str] = Field(default_factory=list)
    count: int


class DuplicateRunMetricsOut(BaseModel):
    conflict_count: int
    checked_runs: int
    samples: list[DuplicateRunConflictItemOut] = Field(default_factory=list)


class LegacyFixtureFailureOut(BaseModel):
    fixture_name: str
    reason: str


class LegacyCompatMetricsOut(BaseModel):
    supported_total: int
    readable_count: int
    failed_count: int
    missing_count: int
    rate: float | None = None
    display: str
    failures: list[LegacyFixtureFailureOut] = Field(default_factory=list)


class BaselineGroupKeyOut(BaseModel):
    code_commit: str
    config_digest: str
    model_id: str
    dataset_version: str


class MetricsGroupSnapshotOut(BaseModel):
    group: BaselineGroupKeyOut
    total_runs: int
    finished_expected_runs: int
    missing_timing_runs: int
    queue_ms: LatencyStatsOut
    exec_ms: LatencyStatsOut
    save_ms: LatencyStatsOut
    latency_slices: list[LatencySliceOut] = Field(default_factory=list)
    complete_report_rate: RatioMetricOut
    deliverable: DeliverableBreakdownOut
    db_save: DbSaveMetricsOut
    duplicate_conflicts: DuplicateRunMetricsOut


class MetricsBaselineOut(BaseModel):
    schema_version: int
    generated_at: str
    measurement_notice: str
    db_available: bool
    db_message: str
    overall: MetricsGroupSnapshotOut
    groups: list[MetricsGroupSnapshotOut] = Field(default_factory=list)
    legacy_compat: LegacyCompatMetricsOut


class ModelCallItemOut(BaseModel):
    stage: str
    model: str
    ok: bool
    elapsed_sec: float | None = None
    error_category: str = ""
    truncated: bool = False


class ModelCallStageSummaryOut(BaseModel):
    stage: str
    calls: int
    failed: int
    elapsed_sec: float


class ModelCallsDiagnosticsOut(BaseModel):
    available: bool
    total_calls: int = 0
    failed_calls: int = 0
    total_elapsed_sec: float = 0.0
    models: list[str] = Field(default_factory=list)
    by_stage: list[ModelCallStageSummaryOut] = Field(default_factory=list)
    calls: list[ModelCallItemOut] = Field(default_factory=list)


class RunTimingDiagnosticsOut(BaseModel):
    queue_ms: float | None = None
    exec_ms: float | None = None
    save_ms: float | None = None
    startup_kind: str = "unknown"
    concurrency: int | None = None


class RunDiagnosticsOut(BaseModel):
    run_id: str
    task_id: str | None = None
    scenario_id: int | None = None
    execution_stage: str
    result_status: str | None = None
    deliverable: bool | None = None
    save_status: str | None = None
    summary_text: str
    manifest_state: str
    manifest_version: int | None = None
    error_code: str | None = None
    fail_reason: str = ""
    parse_error: str = ""
    mode: str | None = None
    format: str | None = None
    behavior_layer: str | None = None
    degradations: list[str] = Field(default_factory=list)
    default_fallbacks: list[str] = Field(default_factory=list)
    checks_total: int = 0
    checks_passed: int = 0
    checks_failed: int = 0
    checks_warnings: int = 0
    issues: list[dict[str, Any]] = Field(default_factory=list)
    model_calls: ModelCallsDiagnosticsOut
    timing: RunTimingDiagnosticsOut
    has_temp_files: bool = False
    temp_files: list[str] = Field(default_factory=list)
    recovery_classification: str | None = None
    recovery_diagnostic: str = ""
    available_actions: list[str] = Field(default_factory=list)
    group: BaselineGroupKeyOut | None = None
    event_colors: dict[str, str] = Field(default_factory=dict)
