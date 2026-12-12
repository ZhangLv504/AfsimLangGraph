"""运行报告的公开 v2 字段。构造阶段不读写磁盘，也不重新判定交付。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from afsim_lg import SCHEMA_VERSION
from afsim_lg.issues import annotate_checks, issues_from_attempt
from afsim_lg.laydown.normalize import _decisions
from afsim_lg.ports.model import ModelCallRecord

if TYPE_CHECKING:
    from afsim_lg.laydown.schema import Laydown


@dataclass(frozen=True)
class ReportContext:
    """同一次运行共享的字段。meta 按引用保留渲染器稍后补充的扩展信息。"""

    run_id: str
    run_dir: Path
    requirement: str
    chain: str
    mode: str
    output_format: str
    fallback_to_laydown: bool
    meta: dict


@dataclass(frozen=True)
class ReportOutcome:
    """编排层已作出的结论。默认值对应尚未执行的失败分支。"""

    status: str
    fail_reason: str
    error_code: str | None = None
    fail: int = 1
    deliverable: bool = False
    parse_error: str = ""
    behavior_layer: str = "none"
    degradations: list[dict] = field(default_factory=list)
    default_fallbacks: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GenerationResult:
    """应用层生成结果，保留与既有字典契约等价的报告投影。"""

    run_id: str
    run_dir: Path
    status: str
    deliverable: bool
    mode: str
    output_format: str
    report: dict
    model_calls: tuple[ModelCallRecord, ...] = ()

    @classmethod
    def from_report(
        cls,
        report: dict,
        *,
        context: ReportContext | None = None,
        outcome: ReportOutcome | None = None,
        model_calls: tuple[ModelCallRecord, ...] = (),
    ) -> GenerationResult:
        """从已构造或已发布的报告字典封装结果对象，优先采用真实上下文与结论。"""
        if context is not None:
            run_id = context.run_id
            run_dir = context.run_dir
            mode = context.mode
            output_format = context.output_format
        else:
            run_id = str(report.get("run_id", ""))
            raw_run_dir = report.get("run_dir")
            run_dir = (
                Path(raw_run_dir)
                if isinstance(raw_run_dir, (str, Path))
                else Path()
            )
            mode = str(report.get("mode", "laydown"))
            output_format = str(
                report.get(
                    "format",
                    "blueprint" if report.get("chain") == "blueprint" else "single",
                )
            )
        if outcome is not None:
            status = outcome.status
            deliverable = bool(outcome.deliverable)
        else:
            status = str(report.get("status", ""))
            deliverable = bool(
                report.get(
                    "deliverable",
                    status in {"passed", "degraded", "approximated"},
                )
            )
        return cls(
            run_id=run_id,
            run_dir=run_dir,
            status=status,
            deliverable=deliverable,
            mode=mode,
            output_format=output_format,
            report=report,
            model_calls=model_calls,
        )

    def to_report_dict(self) -> dict:
        """返回兼容旧调用方的报告字典。"""
        return self.report


def _laydown_summary(laydown: Laydown) -> dict:
    return {"schema_version": laydown.schema_version, **laydown.entity_summary()}


def _warnings_of(checks: list[dict]) -> list[dict]:
    """把检查项里的 `severity=warning` 抽成 manifest 级告警。

    Args:
        checks: 已汇总的检查项。

    Returns:
        形如 `{name, code, detail}` 的告警列表；没有告警时为空列表。
    """
    return [
        {
            "name": item.get("name", ""),
            "code": item.get("code", ""),
            "detail": item.get("detail", ""),
        }
        for item in checks
        if item.get("severity") == "warning"
    ]


def build_manifest(
    context: ReportContext,
    laydown: Laydown,
    capabilities: dict,
    outcome: ReportOutcome,
    *,
    check: dict | None = None,
    mission_error: str | None = None,
    attempt: dict | None = None,
    repairs: list[dict] | None = None,
    behavior_residual: dict | None = None,
    spec_fields: dict | None = None,
) -> dict:
    """按执行阶段组装报告，保留提前返回时的缺省字段与历史扩展覆盖顺序。"""
    repairs = repairs if repairs is not None else []
    if attempt is None:
        # 解析失败没有检查项。不能把未执行误报成一次引擎错误。
        raw_checks = [check] if check is not None else []
        checks = annotate_checks(raw_checks)
        issues = issues_from_attempt({"checks": raw_checks}) if raw_checks else []
        mission = {
            "ok": False,
            "errors": [mission_error if mission_error is not None else outcome.fail_reason],
        }
    else:
        # 检查项在执行结束后仍可能增加告警，必须基于最终列表重新汇总。
        checks = attempt["checks"]
        issues = issues_from_attempt(attempt)
        mission = attempt["mission"]

    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": context.run_id,
        "requirement": context.requirement,
        "chain": context.chain,
        "mode": context.mode,
        "format": context.output_format,
        "fallback_to_laydown": bool(context.fallback_to_laydown),
        "deliverable": outcome.deliverable,
        "behavior_layer": outcome.behavior_layer,
        "degradations": outcome.degradations,
        **({"error_code": outcome.error_code} if outcome.error_code is not None else {}),
        "status": outcome.status,
        "fail": outcome.fail,
        "fail_reason": outcome.fail_reason,
        "default_fallbacks": outcome.default_fallbacks,
        "parse_error": outcome.parse_error,
        "laydown": laydown.model_dump(),
        "laydown_summary": _laydown_summary(laydown),
        "decisions": _decisions(laydown),
        "behavior": attempt["behavior"] if attempt is not None else {},
        **({"behavior_residual": behavior_residual} if attempt is not None else {}),
        "contract": attempt["contract"].model_dump() if attempt is not None else {},
        "mission": mission,
        "checks": checks,
        **({"warnings": _warnings_of(checks)} if attempt is not None else {}),
        "issues": [issue.as_dict() for issue in issues],
        "evidence": attempt["evidence"] if attempt is not None else {},
        "repairs": repairs,
        "attempts": 0 if attempt is None else 1 + sum(r["status"] == "retried" for r in repairs),
        "capabilities": capabilities,
        "run_dir": str(context.run_dir),
        **(spec_fields or {}),
        **context.meta,
    }
