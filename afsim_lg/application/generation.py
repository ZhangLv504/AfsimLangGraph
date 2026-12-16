"""CLI、Web 与兼容入口共用的想定生成应用服务。"""

from __future__ import annotations

import inspect
import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from afsim_lg.acceptance.checks import _check, evaluate
from afsim_lg.adapters.models import get_gateway
from afsim_lg.afsim.evt import find_evt, parse_air_states, parse_evt, parse_orbit_states
from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.afsim_ir import validate_ir
from afsim_lg.application.formats import is_blueprint_format, run_prefix_for
from afsim_lg.application.manifest import ManifestPublishError, publish_manifest
from afsim_lg.application.requests import (
    GenerationRequest,
    ResolvedRequest,
    resolve_request,
)
from afsim_lg.application.results import (
    GenerationResult,
    ReportContext,
    ReportOutcome,
    build_manifest,
)
from afsim_lg.application.runs import new_run_id, prepare_run
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.domain.requirement import (
    RequirementSpec,
    extract_requirement_spec,
    write_requirement_spec,
)
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.laydown.capability import CapabilityReport, scan
from afsim_lg.laydown.fallback_synth import degradations_from_laydown
from afsim_lg.laydown.normalize import _normalize, _write_decisions
from afsim_lg.laydown.parse import _semantic_problem, parse_laydown
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown
from afsim_lg.ports.events import (
    DEFAULT_STAGE_MESSAGES,
    STAGE_EVALUATING,
    STAGE_NORMALIZING,
    STAGE_PARSING,
    STAGE_RENDERING,
    EventSink,
    NullEventSink,
    TaskEventEmitter,
)
from afsim_lg.ports.model import (
    InstrumentedGateway,
    ModelCallRecorder,
    ModelGateway,
)


# S5-1 拆分后的子模块重导出：保持 `afsim_lg.application.generation` 既有公开/私有
# 符号与 monkeypatch 缝隙兼容（build.py、测试与外部入口可继续从本模块导入）。
from afsim_lg.application import generation_attempt as _generation_attempt
from afsim_lg.application import generation_repair as _generation_repair
from afsim_lg.application import generation_report as _generation_report
from afsim_lg.application.generation_report import (
    MODEL_CALLS_FILE,
    TRUNCATION_TOLERANCE,
    _CONFLICT_CATEGORIES,
    _apply_capability_checks,
    _capability_check,
    _classify_failure_source,
    _collect_default_fallbacks,
    _count_conflict_detail,
    _disclosure_checks,
    _fail_summary,
    _infer_behavior_layer,
    finalize_generation,
    write_laydown_artifacts,
)

logger = logging.getLogger(__name__)


def _run_health_checks(laydown: Laydown, mission: dict, summary) -> list[dict]:
    """三条运行健康度兜底（兼容包装：透传当前模块 `TRUNCATION_TOLERANCE`）。"""
    return _generation_report._run_health_checks(
        laydown,
        mission,
        summary,
        truncation_tolerance=TRUNCATION_TOLERANCE,
    )


def _spec_failure_report(context: ReportContext, error: str) -> dict:
    """需求事实抽取失败报告（兼容包装：透传当前模块 `publish_manifest`）。"""
    return _generation_report._spec_failure_report(
        context,
        error,
        publish_fn=publish_manifest,
    )


def write_capabilities(run_dir: Path, capability: CapabilityReport) -> None:
    """写入 capabilities.json（兼容包装：透传当前模块 `json`）。"""
    _generation_report.write_capabilities(run_dir, capability, json_mod=json)


def _write_model_calls(result: GenerationResult) -> None:
    """写入模型调用留痕（兼容包装：透传当前模块 `MODEL_CALLS_FILE` 与 `json`）。"""
    _generation_report._write_model_calls(
        result,
        filename=MODEL_CALLS_FILE,
        json_mod=json,
    )


def _attempt_defaults() -> dict[str, Any]:
    """将当前模块的默认实现注入单轮内核，保留既有 monkeypatch 缝隙。"""
    return {
        "render": render,
        "validate_ir": validate_ir,
        "check_platform_types": check_platform_types,
        "check_component_types": check_component_types,
        "check_builtin_types": check_builtin_types,
        "check_instance_components": check_instance_components,
        "run_mission": run_mission,
        "find_evt": find_evt,
        "parse_evt": parse_evt,
        "evaluate": evaluate,
        "parse_orbit_states": parse_orbit_states,
        "parse_air_states": parse_air_states,
        "_files_text": _files_text,
        "_contract_of": _contract_of,
        "_disclosure_checks": _disclosure_checks,
        "_run_health_checks": _run_health_checks,
    }


def _repair_defaults() -> dict[str, Any]:
    """将当前模块的兼容钩子注入修复循环，保留既有 monkeypatch 缝隙。"""
    return {
        "_classify_failure_source": _classify_failure_source,
        "_apply_capability_checks": _apply_capability_checks,
        "_clear_behavior_artifacts": _clear_behavior_artifacts,
        "_prepare_stage_b": _prepare_stage_b,
        "write_laydown_artifacts": write_laydown_artifacts,
    }


def _files_text(files: dict[str, str]) -> str:
    return _generation_attempt._files_text(files)


def _static_precheck_base(
    laydown: Laydown,
    render_fn=None,
    *,
    deps: "GenerationDeps | None" = None,
) -> list[str]:
    return _generation_attempt.static_precheck_base(
        laydown, render_fn, deps=deps, defaults=_attempt_defaults()
    )


def _prepare_stage_b(
    requirement: str,
    laydown: Laydown,
    requirement_spec: RequirementSpec,
    *,
    with_behavior: bool,
    omit_behavior: bool,
    base_static_errors: list[str] | None = None,
    deps: "GenerationDeps | None" = None,
    gateway_for: Callable[[str, bool], ModelGateway] | None = None,
):
    return _generation_attempt.prepare_stage_b(
        requirement,
        laydown,
        requirement_spec,
        with_behavior=with_behavior,
        omit_behavior=omit_behavior,
        base_static_errors=base_static_errors,
        deps=deps,
        gateway_for=gateway_for,
    )


def _clear_behavior_artifacts(run_dir: Path) -> None:
    _generation_attempt.clear_behavior_artifacts(run_dir)


def _contract_of(laydown: Laydown) -> ScenarioContract:
    return _generation_attempt.contract_of(laydown)


def run_attempt(
    laydown: Laydown,
    requirement: str,
    run_dir,
    with_behavior: bool,
    render_fn=None,
    check_patch=None,
    behavior_error: str = "",
    requirement_spec: RequirementSpec | None = None,
    spec_error: str = "",
    *,
    omit_behavior: bool = False,
    override_fragment: str | None = None,
    behavior_layer_hint: str = "",
    deps: "GenerationDeps | None" = None,
    gateway_for: Callable[[str, bool], ModelGateway] | None = None,
    event_emitter: TaskEventEmitter | None = None,
    attempt_no: int = 1,
) -> dict:
    """跑一次“渲染 → 静态检查 → mission → 验收”，产物写进 `run_dir`。"""
    return _generation_attempt.execute_attempt(
        laydown,
        requirement,
        run_dir,
        with_behavior,
        render_fn,
        check_patch,
        behavior_error,
        requirement_spec,
        spec_error,
        omit_behavior=omit_behavior,
        override_fragment=override_fragment,
        behavior_layer_hint=behavior_layer_hint,
        deps=deps,
        gateway_for=gateway_for,
        event_emitter=event_emitter,
        attempt_no=attempt_no,
        defaults=_attempt_defaults(),
    )


def _clean_identifier(value: str | None) -> str | None:
    """将 None、空串或纯空白统一归为 None。"""
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _new_ephemeral_task_id() -> str:
    """为缺少明确标识的独立请求生成唯一临时任务 ID。"""
    return f"req-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class GenerationDeps:
    """可注入的生成流水线依赖；None 表示调用时使用默认模块实现。"""

    get_settings: Callable[[], Any] | None = None
    new_run_id: Callable[[str], str] | None = None
    get_gateway: Callable[..., Any] | None = None
    gateway: ModelGateway | None = None
    behavior_gateway: ModelGateway | None = None
    model_budget_sec: float | None = None
    chat: Callable[..., str] | None = None
    scan: Callable[[RequirementSpec], CapabilityReport] | None = None
    extract_requirement_spec: Callable[[str], tuple[RequirementSpec, str]] | None = None
    write_requirement_spec: Callable[[RequirementSpec, Path], Any] | None = None
    normalize: Callable[[Laydown, RequirementSpec | None], Any] | None = None
    parse_laydown: Callable[..., tuple[Laydown, str]] | None = None
    prepare_behaviors: Callable[..., tuple[Any, Any, str]] | None = None
    parse_atomic_behaviors: Callable[..., tuple[Any, str]] | None = None
    generate_behavior: Callable[..., tuple[str, str]] | None = None
    repair_behavior: Callable[..., tuple[str, str]] | None = None
    repair_laydown: Callable[..., tuple[Laydown | None, str, list[dict]]] | None = None
    render: Callable[[Laydown], Any] | None = None
    run_mission: Callable[..., Any] | None = None
    find_evt: Callable[[Path], Path | None] | None = None
    parse_evt: Callable[[Path], Any] | None = None
    evaluate: Callable[..., tuple[list[dict], dict]] | None = None
    parse_orbit_states: Callable[[str], Any] | None = None
    parse_air_states: Callable[[str], Any] | None = None
    validate_ir: Callable[[Any], list[str]] | None = None
    check_platform_types: Callable[[Any], list[str]] | None = None
    check_component_types: Callable[[Any], list[str]] | None = None
    check_builtin_types: Callable[[Any], list[str]] | None = None
    check_instance_components: Callable[[Any], list[str]] | None = None
    attempt_fn: Callable[..., dict] | None = None
    event_sink: EventSink | None = None


def _dep(deps: GenerationDeps | None, name: str, default: Any) -> Any:
    if deps is None:
        return default
    value = getattr(deps, name)
    return default if value is None else value


def _call_gateway_factory(
    factory: Callable[..., ModelGateway],
    *,
    for_behavior: bool,
    settings: Any,
) -> ModelGateway:
    """兼容旧零参/关键字替身与新配置感知工厂函数。"""
    try:
        params = inspect.signature(factory).parameters
    except (ValueError, TypeError):
        return factory()
    has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if has_kw or "for_behavior" in params:
        kwargs["for_behavior"] = for_behavior
    if has_kw or "settings" in params:
        kwargs["settings"] = settings
    return factory(**kwargs)


def _blueprint_adapters(
    resolved: ResolvedRequest,
    project_root: Path,
) -> tuple[Any, Any, str]:
    from afsim_lg.blueprint.compose import BlueprintRenderer, _patch_checks
    from afsim_lg.blueprint.customer import load as load_customer
    from afsim_lg.blueprint.customer import preflight as preflight_customer

    root_path = resolved.root if resolved.root is not None else project_root
    if resolved.customer_text:
        candidate = Path(resolved.customer_text)
        if not candidate.is_absolute():
            candidate = root_path / candidate
        overrides = load_customer(candidate)
    else:
        overrides = {}
    problems = preflight_customer(overrides, root_path)
    if problems:
        raise ValueError("；".join(problems))
    render_fn = BlueprintRenderer(overrides, resolved.meta, root_path)
    check_patch = (
        resolved.check_patch
        if resolved.check_patch is not None
        else (lambda checks: _patch_checks(checks, overrides))
    )
    chain = "blueprint" if resolved.chain == "laydown" else resolved.chain
    return render_fn, check_patch, chain


class GenerationService:
    """编排需求抽取、结构解析、渲染、仿真验收、修复与报告发布。"""

    def __init__(
        self,
        deps: GenerationDeps | None = None,
        *,
        event_sink: EventSink | None = None,
    ) -> None:
        self.deps = deps
        self.event_sink = event_sink

    def generate(
        self,
        request: GenerationRequest,
        *,
        event_sink: EventSink | None = None,
    ) -> GenerationResult:
        return self._generate(request, event_sink=event_sink)

    def _generate(
        self,
        request: GenerationRequest,
        *,
        event_sink: EventSink | None = None,
    ) -> GenerationResult:
        deps = self.deps
        sink: EventSink = (
            event_sink
            if event_sink is not None
            else (
                self.event_sink
                if self.event_sink is not None
                else (
                    deps.event_sink
                    if deps is not None and deps.event_sink is not None
                    else NullEventSink()
                )
            )
        )
        explicit_task_id = _clean_identifier(request.task_id)
        explicit_run_id = _clean_identifier(request.run_id)
        emitter = TaskEventEmitter(
            sink,
            task_id=explicit_task_id or explicit_run_id or _new_ephemeral_task_id(),
            run_id=explicit_run_id or "",
        )
        try:
            result = self._run_generation(request, deps, emitter)
        except Exception as exc:
            if isinstance(exc, ManifestPublishError):
                emitter.fail("报告发布失败，交付结果未确认，请检查运行目录")
            else:
                emitter.fail(f"执行中断（{type(exc).__name__}）")
            raise
        try:
            _write_model_calls(result)
        except Exception as exc:  # noqa: BLE001 - 旁路留痕失败不得破坏结果或引发终态矛盾
            logger.warning("模型调用留痕写入失败（已忽略）：%s: %s", type(exc).__name__, exc)
        emitter.complete("任务完成")
        return result

    def _run_generation(
        self,
        request: GenerationRequest,
        deps: GenerationDeps | None,
        emitter: TaskEventEmitter,
    ) -> GenerationResult:
        settings = _dep(deps, "get_settings", get_settings)()
        resolved = resolve_request(
            request, requirement_spec_mode=settings.requirement_spec_mode
        )
        render_fn = resolved.render_fn
        check_patch = resolved.check_patch
        chain = resolved.chain
        if is_blueprint_format(resolved.output_format) and render_fn is None:
            render_fn, check_patch, chain = _blueprint_adapters(
                resolved, settings.project_root
            )

        runs_root = resolved.runs_dir if resolved.runs_dir is not None else settings.runs_dir
        prefix = run_prefix_for(resolved.output_format, chain)
        run_ctx = prepare_run(
            runs_root,
            run_id=resolved.run_id,
            prefix=prefix,
            id_factory=deps.new_run_id if deps is not None else None,
        )
        run_id = run_ctx.run_id
        run_dir = run_ctx.run_dir
        emitter.bind(task_id=resolved.task_id or run_id, run_id=run_id)
        emitter.stage_started(STAGE_PARSING, DEFAULT_STAGE_MESSAGES[STAGE_PARSING])
        context = ReportContext(
            run_id=run_id,
            run_dir=run_dir,
            requirement=resolved.requirement,
            chain=chain,
            mode=resolved.effective_mode,
            output_format=resolved.output_format,
            fallback_to_laydown=resolved.fallback_to_laydown,
            meta=resolved.meta,
        )
        spec_summary_field: dict = {}
        budget_sec = (
            deps.model_budget_sec
            if deps is not None and deps.model_budget_sec is not None
            else getattr(settings, "model_budget_sec", None)
        )
        recorder = ModelCallRecorder(run_id=run_id, budget_sec=budget_sec)
        base_gateways: dict[bool, ModelGateway] = {}

        def _stage_gateway(stage: str, *, for_behavior: bool = False) -> ModelGateway:
            if for_behavior not in base_gateways:
                if for_behavior and deps is not None and deps.behavior_gateway is not None:
                    raw = deps.behavior_gateway
                elif deps is not None and deps.gateway is not None:
                    raw = deps.gateway
                else:
                    factory = _dep(deps, "get_gateway", get_gateway)
                    raw = _call_gateway_factory(
                        factory, for_behavior=for_behavior, settings=settings
                    )
                base_gateways[for_behavior] = raw
            purpose = "behavior" if for_behavior else "default"
            return InstrumentedGateway(
                base_gateways[for_behavior],
                recorder,
                stage=stage,
                purpose=purpose,
            )

        def _gateway_for(stage: str, for_behavior: bool = False) -> ModelGateway:
            return _stage_gateway(stage, for_behavior=for_behavior)

        if resolved.explicit_mode is not None and not resolved.requirement.strip():
            empty_laydown = Laydown(scenario="")
            empty_cap = CapabilityReport()
            write_capabilities(run_dir, empty_cap)
            write_laydown_artifacts(run_dir, empty_laydown)
            outcome = ReportOutcome(
                "failed",
                "输入想定文本为空，无法提取部署实体",
                error_code="EMPTY_INPUT",
            )
            report = build_manifest(
                context,
                empty_laydown,
                empty_cap.as_dict(),
                outcome,
                check=_check("输入校验", False, "输入想定文本为空"),
                mission_error="输入想定文本为空",
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        scan_fn = _dep(deps, "scan", scan)
        capability_spec = RequirementSpec(
            raw=resolved.requirement,
            capability_flags=extract_capability_flags(resolved.requirement),
        )
        capability = scan_fn(capability_spec)

        write_capabilities(run_dir, capability)
        hard_unsupported = capability.hard

        if hard_unsupported:
            detail = capability.detail(hard_unsupported)
            # 需求自相矛盾（如同时要求静默与连续搜索）不是能力缺口：报告必须
            # 直接要求确认，不能与“能力边界不支持”混为一谈（S1-CON-02）。
            conflict_only = all(
                item.category in _CONFLICT_CATEGORIES for item in hard_unsupported
            )
            laydown = Laydown(scenario=resolved.requirement.strip()[:100])
            write_laydown_artifacts(run_dir, laydown)
            outcome = ReportOutcome(
                "unsupported" if resolved.explicit_mode is not None else "failed",
                f"{'需求矛盾' if conflict_only else '能力边界不支持'}：{detail}",
                error_code=(
                    "REQUIREMENT_CONFLICT"
                    if conflict_only
                    else "CAPABILITY_HARD_UNSUPPORTED"
                ),
            )
            report = build_manifest(
                context,
                laydown,
                capability.as_dict(),
                outcome,
                check=_check(
                    "需求矛盾" if conflict_only else "能力边界", False, detail
                ),
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        extract_fn = _dep(deps, "extract_requirement_spec", extract_requirement_spec)
        try:
            requirement_spec, spec_error = extract_fn(resolved.requirement)
        except Exception as exc:  # noqa: BLE001 - 抽取异常转成显式失败报告
            err = f"{type(exc).__name__}: {exc}"
            published = _spec_failure_report(context, err)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=ReportOutcome(
                    "failed", err, error_code="SPEC_EXTRACTION_FAILED"
                ),
                model_calls=recorder.snapshot(),
            )
        if spec_error:
            published = _spec_failure_report(context, spec_error)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=ReportOutcome(
                    "failed", spec_error, error_code="SPEC_EXTRACTION_FAILED"
                ),
                model_calls=recorder.snapshot(),
            )

        capability = scan_fn(requirement_spec)
        legacy_residual = [
            fact for fact in requirement_spec.residual if fact.kind == "behavior"
        ]
        legacy_fallback = (
            resolved.with_behavior
            and not requirement_spec.controlled_tactics
            and bool(legacy_residual)
        )
        write_capabilities(run_dir, capability)
        soft_unsupported = capability.soft
        if settings.requirement_spec_mode == "shadow":
            try:
                spec_summary_field = {"requirement_spec_summary": requirement_spec.summary()}
                _dep(deps, "write_requirement_spec", write_requirement_spec)(
                    requirement_spec, run_dir / "requirement_spec.json"
                )
            except Exception as exc:  # noqa: BLE001 - 影子写盘失败不能阻断主线
                try:
                    (run_dir / "requirement_spec.error.txt").write_text(
                        f"{type(exc).__name__}: {exc}", encoding="utf-8"
                    )
                except OSError:
                    pass

        normalize_fn = _dep(deps, "normalize", _normalize)
        custom_parse = deps.parse_laydown if deps is not None else None
        if custom_parse is not None:
            laydown, parse_error = custom_parse(resolved.requirement, spec=requirement_spec)
        else:
            laydown, parse_error = parse_laydown(
                resolved.requirement,
                gateway=_stage_gateway("parse_laydown"),
                spec=requirement_spec,
                normalize_fn=normalize_fn,
            )

        if (
            resolved.explicit_mode in {"laydown", "tactic"}
            and parse_error
            and not laydown.platforms
            and not soft_unsupported
        ):
            from afsim_lg.domain.rules.geometry import _complete_declared_units_spec
            from afsim_lg.domain.rules.quantities import _apply_declared_counts_spec
            from afsim_lg.laydown.fallback_synth import synthesize_laydown

            synth, _ = synthesize_laydown(resolved.requirement, requirement_spec)
            if synth is not None:
                _complete_declared_units_spec(synth, requirement_spec)
                _apply_declared_counts_spec(synth, requirement_spec)
                if not _semantic_problem(synth, resolved.requirement, spec=requirement_spec):
                    normalize_fn(synth, requirement_spec)
                    laydown, parse_error = synth, ""

        write_laydown_artifacts(run_dir, laydown)
        if parse_error:
            (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

        if parse_error and not laydown.platforms and not soft_unsupported:
            outcome = ReportOutcome(
                "failed",
                parse_error,
                error_code="PARSE_FAILED",
                parse_error=parse_error,
            )
            report = build_manifest(
                context,
                laydown,
                capability.as_dict(),
                outcome,
                spec_fields=spec_summary_field,
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        emitter.stage_started(
            STAGE_NORMALIZING, DEFAULT_STAGE_MESSAGES[STAGE_NORMALIZING]
        )
        degradations: list[dict] = degradations_from_laydown(laydown)
        base_laydown = laydown.model_copy(deep=True)
        if resolved.omit_behavior:
            for fact in requirement_spec.controlled_tactics:
                degradations.append(
                    {
                        "code": "BEHAVIOR_OMITTED_IN_LAYDOWN",
                        "stage": "mode_gate",
                        "detail": f"纯态势模式已略过受控战术描述：{fact.alias or fact.key}",
                        "source": "requirement_spec",
                    }
                )
            for fact in legacy_residual:
                degradations.append(
                    {
                        "code": "BEHAVIOR_OMITTED_IN_LAYDOWN",
                        "stage": "mode_gate",
                        "detail": f"纯态势模式已略过行为描述：{fact.text}",
                        "source": "requirement_spec",
                    }
                )

        base_static_errors: list[str] = []
        if (
            not parse_error
            and not resolved.omit_behavior
            and resolved.with_behavior
            and not soft_unsupported
        ):
            base_static_errors = _static_precheck_base(base_laydown, render_fn, deps=deps)

        behavior_residual, behavior_error, l3_fragment, attempted_layer = (
            _prepare_stage_b(
                resolved.requirement,
                laydown,
                requirement_spec,
                with_behavior=resolved.with_behavior,
                omit_behavior=resolved.omit_behavior,
                base_static_errors=base_static_errors,
                deps=deps,
                gateway_for=_gateway_for,
            )
            if not parse_error and not resolved.omit_behavior
            else (None, "", "", "none")
        )
        write_laydown_artifacts(run_dir, laydown)

        def call_attempt(
            target_laydown: Laydown,
            req_text: str,
            target_dir: Path,
            flag_behavior: bool,
            r_fn,
            c_patch,
            beh_err: str,
            req_spec: RequirementSpec,
            s_err: str,
            *,
            attempt_no: int | None = None,
            **kw,
        ) -> dict:
            cur_attempt = emitter.attempt if attempt_no is None else attempt_no
            custom_attempt = deps.attempt_fn if deps is not None else None
            if custom_attempt is not None:
                prefix = "" if cur_attempt <= 1 else f"第 {cur_attempt} 次尝试："
                emitter.stage_started(
                    STAGE_RENDERING,
                    f"{prefix}{DEFAULT_STAGE_MESSAGES[STAGE_RENDERING]}",
                    attempt=cur_attempt,
                )
                result = custom_attempt(
                    target_laydown,
                    req_text,
                    target_dir,
                    flag_behavior,
                    r_fn,
                    c_patch,
                    beh_err,
                    req_spec,
                    s_err,
                    **kw,
                )
                emitter.stage_started(
                    STAGE_EVALUATING,
                    f"{prefix}{DEFAULT_STAGE_MESSAGES[STAGE_EVALUATING]}",
                    attempt=cur_attempt,
                )
                return result
            return run_attempt(
                target_laydown,
                req_text,
                target_dir,
                flag_behavior,
                r_fn,
                c_patch,
                beh_err,
                req_spec,
                s_err,
                deps=deps,
                gateway_for=_gateway_for,
                event_emitter=emitter,
                attempt_no=cur_attempt,
                **kw,
            )

        attempt_kwargs: dict = {"omit_behavior": True} if resolved.omit_behavior else {}
        if l3_fragment:
            attempt_kwargs["override_fragment"] = l3_fragment
            attempt_kwargs["behavior_layer_hint"] = attempted_layer
        elif attempted_layer != "none":
            attempt_kwargs["behavior_layer_hint"] = attempted_layer
        attempt = call_attempt(
            laydown,
            resolved.requirement,
            run_dir,
            resolved.with_behavior,
            render_fn,
            check_patch,
            behavior_error,
            requirement_spec,
            spec_error,
            **attempt_kwargs,
        )
        if (
            legacy_fallback
            and not resolved.omit_behavior
            and behavior_residual is not None
            and not laydown.behaviors
        ):
            attempt["behavior"]["resolution"] = "approximated"
            attempt["behavior"]["unmapped"] = [
                clause.as_dict() for clause in behavior_residual.unmapped
            ]
        _apply_capability_checks(attempt, capability, soft_unsupported)
        behavior_active = not resolved.omit_behavior and (
            attempted_layer != "none"
            or bool(attempt.get("behavior"))
            or bool(laydown.behaviors)
        )
        repairs: list[dict] = []
        failure_source = ""
        fallback_triggered = False
        strict_behavior_failed = False

        if (
            not soft_unsupported
            and not spec_error
            and not parse_error
            and not attempt["passed"]
        ):
            phase = _generation_repair.run_repair_phase(
                attempt=attempt,
                laydown=laydown,
                base_laydown=base_laydown,
                repairs=repairs,
                degradations=degradations,
                behavior_active=behavior_active,
                resolved=resolved,
                requirement_spec=requirement_spec,
                spec_error=spec_error,
                render_fn=render_fn,
                check_patch=check_patch,
                attempted_layer=attempted_layer,
                capability=capability,
                soft_unsupported=soft_unsupported,
                legacy_fallback=legacy_fallback,
                behavior_residual=behavior_residual,
                behavior_error=behavior_error,
                l3_fragment=l3_fragment,
                deps=deps,
                emitter=emitter,
                run_dir=run_dir,
                call_attempt=call_attempt,
                stage_gateway=_gateway_for,
                normalize_fn=normalize_fn,
                defaults=_repair_defaults(),
            )
            attempt = phase.attempt
            laydown = phase.laydown
            base_laydown = phase.base_laydown
            repairs = phase.repairs
            degradations = phase.degradations
            failure_source = phase.failure_source
            fallback_triggered = phase.fallback_triggered
            strict_behavior_failed = phase.strict_behavior_failed
            behavior_residual = phase.behavior_residual
            behavior_error = phase.behavior_error
            l3_fragment = phase.l3_fragment
            attempted_layer = phase.attempted_layer

        fallbacks = _collect_default_fallbacks(laydown, attempt["checks"])
        final_context, outcome, report = finalize_generation(
            context=context,
            laydown=laydown,
            capability=capability,
            attempt=attempt,
            repairs=repairs,
            behavior_residual=behavior_residual,
            spec_summary_field=spec_summary_field,
            resolved=resolved,
            requirement_spec=requirement_spec,
            parse_error=parse_error,
            behavior_error=behavior_error,
            fallbacks=fallbacks,
            degradations=degradations,
            soft_unsupported=soft_unsupported,
            failure_source=failure_source,
            strict_behavior_failed=strict_behavior_failed,
            fallback_triggered=fallback_triggered,
        )
        _write_decisions(run_dir, laydown)
        published = publish_manifest(run_dir, report)
        return GenerationResult.from_report(
            published,
            context=final_context,
            outcome=outcome,
            model_calls=recorder.snapshot(),
        )


def generate(
    request: GenerationRequest,
    *,
    deps: GenerationDeps | None = None,
    event_sink: EventSink | None = None,
) -> GenerationResult:
    """应用服务默认生成入口。"""
    return GenerationService(deps=deps).generate(request, event_sink=event_sink)
