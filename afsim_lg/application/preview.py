"""S3-2 生成前需求确认：只读预览，不调用模型、不写运行目录。

复用确定性需求事实抽取（`extract_requirement_spec`）、能力边界扫描
（`laydown.capability.scan`）与数量矛盾核对（`subset_count_conflicts`），
把“识别到的平台 / 歧义缺失默认值 / 冲突 / 能力边界”整理给前端确认。
"""

from __future__ import annotations

from typing import Any

from afsim_lg.acceptance.requirement_checks import _timed_overflows
from afsim_lg.constants import SIDE_WORDS
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.extract_units import subset_count_conflicts
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.schema import Laydown

DEFAULT_DURATION_SEC = 300.0


def _marker(
    severity: str,
    kind: str,
    code: str,
    title: str,
    detail: str,
    quote: str = "",
) -> dict[str, Any]:
    return {
        "severity": severity,
        "kind": kind,
        "code": code,
        "title": title,
        "detail": detail,
        "quote": quote,
    }


def build_requirement_preview(requirement: str) -> dict[str, Any]:
    """生成前只读预览（确定性口径，无 LLM、无磁盘/数据库写入）。"""
    spec, extraction_error = extract_requirement_spec(requirement)
    report = scan(spec)

    conflict_markers: list[dict[str, Any]] = []
    capabilities: list[dict[str, Any]] = []
    for item in report.items:
        if item.category == "emcon_conflict":
            conflict_markers.append(
                _marker(
                    "error",
                    "conflict",
                    "REQUIREMENT_CONFLICT",
                    "需求互斥",
                    item.reason,
                    item.text,
                )
            )
            continue
        capabilities.append(
            {
                "status": item.status,
                "category": item.category,
                "blocking": item.blocking,
                "text": item.text,
                "reason": item.reason,
            }
        )

    for conflict in subset_count_conflicts(spec, requirement):
        conflict_markers.append(
            _marker(
                "error",
                "conflict",
                "REQUIREMENT_COUNT_CONFLICT",
                "数量矛盾",
                f"{conflict['side_label']}总数 {conflict['total']}，但「{conflict['quote']}」"
                f"其中 {conflict['subset']} 已超出总数；生成时按总数处理并降级披露",
                str(conflict.get("quote") or ""),
            )
        )

    units: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    if extraction_error:
        markers.append(
            _marker(
                "error",
                "missing",
                "PREVIEW_EXTRACTION_ERROR",
                "需求抽取异常",
                extraction_error,
            )
        )

    seen_side: set[str] = set()
    seen_count: set[str] = set()
    for unit in spec.units:
        role = role_by_key(unit.role_key)
        role_label = role.label if role is not None else unit.role_key
        side_label = SIDE_WORDS.get(unit.side, "阵营未明确") if unit.side else "阵营未明确"
        quote = unit.ref.quote
        units.append(
            {
                "side": unit.side,
                "side_label": side_label,
                "role_key": unit.role_key,
                "role_label": role_label,
                "count": unit.count,
                "model_word": unit.model_word,
                "quote": quote,
            }
        )
        if unit.side is None and quote not in seen_side:
            seen_side.add(quote)
            markers.append(
                _marker(
                    "warning",
                    "ambiguous",
                    "PREVIEW_UNIT_SIDE_MISSING",
                    "阵营不明确",
                    f"「{quote}」未识别到阵营，生成时可能归属不准确",
                    quote,
                )
            )
        if unit.count is None and quote not in seen_count:
            seen_count.add(quote)
            markers.append(
                _marker(
                    "info",
                    "missing",
                    "PREVIEW_UNIT_COUNT_MISSING",
                    "数量未写明",
                    f"{side_label}{role_label}「{quote}」未写数量，生成时按存在/默认方式处理",
                    quote,
                )
            )

    if not spec.units and not extraction_error:
        markers.append(
            _marker(
                "error",
                "missing",
                "PREVIEW_NO_UNITS",
                "未识别到平台单位",
                "未抽取到可部署平台；非场景文本或描述不完整的输入在生成时会被拒绝",
            )
        )

    duration_sec: float | None = None
    for fact in spec.timing:
        if fact.kind != "duration":
            continue
        value = fact.value.get("duration_sec")
        if isinstance(value, (int, float)) and value > 0:
            duration_sec = float(value)
            break
    duration_is_default = duration_sec is None
    if duration_is_default:
        duration_sec = DEFAULT_DURATION_SEC
        markers.append(
            _marker(
                "info",
                "default",
                "PREVIEW_DEFAULT_DURATION",
                "默认仿真时长",
                f"原文未写明仿真时长，生成时将按默认 {DEFAULT_DURATION_SEC:g} 秒处理",
            )
        )

    # F1 时间一致性：绝对动作时刻/转向/变速/波次超出仿真时长；空平台只核对需求侧事实
    for overflow in _timed_overflows(
        spec, Laydown(duration_sec=float(duration_sec), platforms=[])
    ):
        conflict_markers.append(
            _marker(
                "error",
                "conflict",
                "TIMED_EVENT_BEYOND_DURATION",
                "时间矛盾",
                overflow["detail"],
            )
        )

    has_position_relation = any(
        fact.relation != "formation_spacing" for fact in spec.relations
    )
    if spec.units and not spec.positions and not has_position_relation:
        markers.append(
            _marker(
                "info",
                "default",
                "PREVIEW_DEFAULT_POSITION",
                "位置未明确",
                "未解析到明确坐标或相对位置，生成时将按默认任务区落位并在结果中披露",
            )
        )

    hard = any(item.status == "unsupported" and item.blocking == "hard" for item in report.items)
    soft = any(item.status == "unsupported" and item.blocking == "soft" for item in report.items)
    blocking = "hard" if hard else "soft" if soft else "none"
    return {
        "requirement": requirement,
        "units": units,
        "markers": [*conflict_markers, *markers],
        "capabilities": capabilities,
        "summary": {
            "unit_count": len(spec.units),
            "declared_count": sum(int(unit.count) for unit in spec.units if unit.count),
            "side_count": len({unit.side for unit in spec.units if unit.side}),
            "duration_sec": duration_sec,
            "duration_is_default": duration_is_default,
            "blocking": blocking,
            "unsupported": sum(
                1 for item in capabilities if item["status"] == "unsupported"
            ),
            "approximated": sum(
                1 for item in capabilities if item["status"] == "approximated"
            ),
            "has_conflicts": bool(conflict_markers),
        },
    }
