"""P0 纯净基础想定门禁：只允许纯部署，不允许任何行为或近似。

纯净模式不是第三条生成链路，而是在现有 `laydown` / `controlled` 链路上加一道
门禁：生成前拒绝会引入行为的需求，生成后审计报告里是否混入了行为规则、近似
能力或残留片段。这样“纯净”只改变判定，不改变部署结构本身。
"""

from __future__ import annotations

from dataclasses import dataclass

from afsim_lg.domain.requirement.model import RequirementSpec
from afsim_lg.laydown.capability import CapabilityReport, ResidualAudit
from afsim_lg.laydown.schema import Laydown

PURE_LEVEL = "P0"


@dataclass(frozen=True)
class PurityViolation:
    """一条让 P0 不成立的原因。"""

    category: str
    detail: str

    def as_dict(self) -> dict:
        return {"category": self.category, "detail": self.detail}


def _dedupe(violations: list[PurityViolation]) -> list[PurityViolation]:
    """同一原因只保留一次；顺序按首次出现。"""
    seen: set[tuple[str, str]] = set()
    unique: list[PurityViolation] = []
    for item in violations:
        key = (item.category, item.detail)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def precheck(
    spec: RequirementSpec,
    capability: CapabilityReport,
    *,
    has_controlled_phrase: bool = False,
) -> list[PurityViolation]:
    """生成前检查：P0 只接受纯部署需求。

    Args:
        spec: 已抽取的需求事实。
        capability: 能力边界扫描结果。
        has_controlled_phrase: 原文是否命中受控行为短语；用于兜住事实抽取遗漏。

    Returns:
        违规列表；为空表示可以进入生成。
    """
    violations: list[PurityViolation] = []
    for fact in spec.controlled_tactics:
        violations.append(
            PurityViolation("behavior_tactic", f"{fact.key}（{fact.alias}）")
        )
    if has_controlled_phrase and not spec.controlled_tactics:
        violations.append(
            PurityViolation("behavior_phrase", "需求命中受控行为短语，但未进入纯部署")
        )
    for fact in spec.residual:
        if fact.kind == "behavior":
            violations.append(PurityViolation("behavior_residual", fact.text))
    for item in capability.approximated:
        violations.append(
            PurityViolation(
                "approximated_capability", f"{item.text}（{item.reason}）"
            )
        )
    for item in capability.unsupported:
        violations.append(
            PurityViolation(
                "unsupported_capability", f"{item.text}（{item.reason}）"
            )
        )
    return _dedupe(violations)


def audit(
    attempt: dict,
    laydown: Laydown,
    capability: CapabilityReport,
    residual: ResidualAudit | None = None,
) -> list[PurityViolation]:
    """生成后审计：即使预检通过，也不允许行为通道或近似项混进结果。"""
    violations: list[PurityViolation] = []
    behavior = attempt.get("behavior") or {}
    mode = str(behavior.get("mode") or "")
    if mode:
        violations.append(PurityViolation("behavior_channel", f"行为通道 {mode}"))
    rules = behavior.get("rules") or []
    if rules:
        violations.append(PurityViolation("behavior_rules", f"{len(rules)} 条行为规则"))
    unmapped = behavior.get("unmapped") or []
    if unmapped:
        violations.append(
            PurityViolation("behavior_unmapped", f"{len(unmapped)} 条未映射行为")
        )
    if residual is not None and residual.unmapped:
        violations.append(
            PurityViolation(
                "behavior_residual", f"{len(residual.unmapped)} 条行为残差"
            )
        )
    if getattr(laydown, "behaviors", None):
        violations.append(
            PurityViolation(
                "laydown_behaviors", f"{len(laydown.behaviors)} 条 Laydown 行为"
            )
        )
    if any(getattr(platform, "altitude_profile", None) for platform in laydown.platforms):
        violations.append(PurityViolation("altitude_profile", "存在高度行为剖面"))
    for item in capability.approximated:
        violations.append(
            PurityViolation(
                "approximated_capability", f"{item.text}（{item.reason}）"
            )
        )
    for item in capability.unsupported:
        violations.append(
            PurityViolation(
                "unsupported_capability", f"{item.text}（{item.reason}）"
            )
        )
    for reason in getattr(laydown, "default_fallbacks", []) or []:
        violations.append(PurityViolation("default_fallback", str(reason)))
    for item in attempt.get("checks") or []:
        if item.get("fallback") and item.get("detail"):
            violations.append(
                PurityViolation("default_fallback", str(item["detail"]))
            )
    return _dedupe(violations)


def summary(violations: list[PurityViolation]) -> dict:
    """写进 manifest / CLI 摘要的纯净度字段。"""
    return {
        "purity": {
            "enabled": True,
            "level": PURE_LEVEL,
            "pure": not violations,
            "violations": [item.as_dict() for item in violations],
        }
    }


def check(violations: list[PurityViolation]) -> dict:
    """纯净度检查项，供 GUI 与 manifest 的 checks 统一展示。"""
    if not violations:
        return {"name": "纯净度", "ok": True, "detail": "P0 纯部署通过"}
    detail = "；".join(f"{item.category}：{item.detail}" for item in violations)
    return {"name": "纯净度", "ok": False, "detail": detail[:800]}


__all__ = [
    "PURE_LEVEL",
    "PurityViolation",
    "audit",
    "check",
    "precheck",
    "summary",
]
