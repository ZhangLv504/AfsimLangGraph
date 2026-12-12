"""CLI 与 Web 共用的应用服务。"""

from afsim_lg.application.generation import GenerationDeps, GenerationService, generate
from afsim_lg.application.manifest import ManifestPublishError, publish_manifest
from afsim_lg.application.requests import (
    GenerationRequest,
    ResolvedRequest,
    resolve_customer_path,
    resolve_request,
)
from afsim_lg.application.results import (
    GenerationResult,
    ReportContext,
    ReportOutcome,
    build_manifest,
)
from afsim_lg.application.runs import (
    MAX_RUN_CANDIDATES,
    RunContext,
    new_run_id,
    prepare_run,
    reserve_run_dir,
)

__all__ = [
    "GenerationDeps",
    "GenerationRequest",
    "GenerationResult",
    "GenerationService",
    "MAX_RUN_CANDIDATES",
    "ManifestPublishError",
    "ReportContext",
    "ReportOutcome",
    "ResolvedRequest",
    "RunContext",
    "build_manifest",
    "generate",
    "new_run_id",
    "prepare_run",
    "publish_manifest",
    "reserve_run_dir",
    "resolve_customer_path",
    "resolve_request",
]
