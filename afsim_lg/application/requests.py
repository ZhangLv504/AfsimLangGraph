"""应用层生成请求、参数校验与旧参数兼容映射。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from afsim_lg.application.formats import (
    OUTPUT_FORMAT_KEYS,
    format_from_chain,
    supports_customer_override,
)

VALID_MODES = ("laydown", "tactic")
# 有效格式键集中在 application.formats；此处保留旧名字供既有调用方引用
VALID_OUTPUT_FORMATS = OUTPUT_FORMAT_KEYS
VALID_SPEC_MODES = ("off", "shadow")


def resolve_customer_path(raw: str | Path | None, project_root: Path) -> Path | None:
    """把客户组件覆盖表路径解析为绝对路径；空值返回 None。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    customer = Path(text)
    if not customer.is_absolute():
        customer = project_root / customer
    return customer


@dataclass(frozen=True)
class GenerationRequest:
    """CLI、Web 与兼容入口共用的生成请求。"""

    requirement: str
    mode: str | None = None
    output_format: str | None = None
    run_id: str | None = None
    with_behavior: bool = False
    chain: str = "laydown"
    customer_path: str | Path | None = None
    root: str | Path | None = None
    runs_dir: Path | None = None
    fallback_to_laydown: bool = True
    render_fn: Callable[[Any], dict[str, str]] | None = None
    check_patch: Callable[[list[dict]], list[dict]] | None = None
    meta: dict | None = None
    task_id: str | None = None


@dataclass(frozen=True)
class ResolvedRequest:
    """已完成参数校验和默认推导的只读请求。"""

    requirement: str
    explicit_mode: str | None
    effective_mode: str
    with_behavior: bool
    omit_behavior: bool
    output_format: str
    chain: str
    run_id: str | None
    runs_dir: Path | None
    customer_text: str
    root: Path | None
    fallback_to_laydown: bool
    render_fn: Callable[[Any], dict[str, str]] | None
    check_patch: Callable[[list[dict]], list[dict]] | None
    meta: dict
    task_id: str | None = None


def resolve_request(
    request: GenerationRequest,
    *,
    requirement_spec_mode: str = "shadow",
) -> ResolvedRequest:
    """校验生成请求并把旧参数映射为正交 mode × output_format 口径。"""
    if requirement_spec_mode not in VALID_SPEC_MODES:
        raise ValueError(f"未知 AFSIM_REQUIREMENT_SPEC：{requirement_spec_mode}")
    if request.mode is not None and request.mode not in VALID_MODES:
        raise ValueError(f"未知 mode：{request.mode}")
    if request.output_format is not None and request.output_format not in VALID_OUTPUT_FORMATS:
        raise ValueError(f"未知 output_format：{request.output_format}")

    effective_format = request.output_format or format_from_chain(request.chain)
    customer_text = (
        str(request.customer_path).strip() if request.customer_path is not None else ""
    )
    if customer_text and not supports_customer_override(effective_format):
        raise ValueError("customer_path 仅在 output_format='blueprint' 时有效")

    omit_behavior = request.mode == "laydown"
    if omit_behavior:
        with_behavior = False
    elif request.mode == "tactic":
        with_behavior = True
    else:
        with_behavior = request.with_behavior
    effective_mode = (
        request.mode
        if request.mode is not None
        else ("tactic" if with_behavior else "laydown")
    )
    # 不拷贝 meta：渲染器会把组件清单与客户覆盖写回同一个字典。
    meta = request.meta if request.meta is not None else {}
    root = Path(request.root) if request.root is not None else None
    runs_dir = Path(request.runs_dir) if request.runs_dir is not None else None
    raw_task_id = str(request.task_id).strip() if request.task_id is not None else ""
    task_id = raw_task_id or None

    return ResolvedRequest(
        requirement=request.requirement,
        explicit_mode=request.mode,
        effective_mode=effective_mode,
        with_behavior=with_behavior,
        omit_behavior=omit_behavior,
        output_format=effective_format,
        chain=request.chain,
        run_id=request.run_id,
        runs_dir=runs_dir,
        customer_text=customer_text,
        root=root,
        fallback_to_laydown=request.fallback_to_laydown,
        render_fn=request.render_fn,
        check_patch=request.check_patch,
        meta=meta,
        task_id=task_id,
    )
