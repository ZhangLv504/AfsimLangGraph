"""能力边界判定：把 RequirementSpec 中的边界事实映射为报告与处置级别。"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.model import CapabilityFlagFact


_SOFT_CATEGORIES = frozenset(
    {
        "organization",
        "iads_chain_incomplete",
        "iads_multi",
        "iads_multi_target",
        "iads_variant",
    }
)
_AFSIM_SIDE: dict[str, str] = {
    "weapon_or_sensor": "partial",
    "space": "has",
    "space_orbit": "has",
    "cooperative_engagement_domain": "partial",
    "iads_chain_incomplete": "has",
    "iads_multi": "has",
    "iads_multi_target": "has",
    "iads_variant": "has",
    "iads_iff": "has",
    "countermeasure": "has",
    "air_refueling": "partial",
    "satcom_relay": "unknown",
    "cyber": "has",
    "weather": "has",
    "logistics": "partial",
    "rf_detail": "partial",
    "terrain_environment": "has",
    "human_behavior": "none",
    "formation_6dof": "has",
}


@dataclass(frozen=True)
class CapabilityItem:
    """一条能力边界判定。"""

    status: str
    category: str
    text: str
    reason: str
    span: tuple[int, int]
    blocking: str = "hard"
    afsim_side: str = "unknown"

    def as_dict(self) -> dict:
        """写进 manifest 的精简结构。"""
        return {
            "status": self.status,
            "category": self.category,
            "text": self.text,
            "reason": self.reason,
            "span": list(self.span),
            "blocking": self.blocking,
            "afsim_side": self.afsim_side,
        }


@dataclass(frozen=True)
class CapabilityReport:
    """一次需求扫描的结果。"""

    items: tuple[CapabilityItem, ...] = ()

    @property
    def unsupported(self) -> tuple[CapabilityItem, ...]:
        """明确不支持的项。"""
        return tuple(item for item in self.items if item.status == "unsupported")

    @property
    def approximated(self) -> tuple[CapabilityItem, ...]:
        """只能近似表达的项。"""
        return tuple(item for item in self.items if item.status == "approximated")

    @property
    def hard(self) -> tuple[CapabilityItem, ...]:
        """硬拦项：构件级缺口，必须当次直接失败。"""
        return tuple(item for item in self.unsupported if item.blocking == "hard")

    @property
    def soft(self) -> tuple[CapabilityItem, ...]:
        """软拦项：不支持但可以降级生成，结果只能是 `status=unsupported`。"""
        return tuple(item for item in self.unsupported if item.blocking == "soft")

    @property
    def afsim_gaps(self) -> tuple[CapabilityItem, ...]:
        """AFSIM 有（或部分有）、项目未实现的项：属实现缺口，可进路线图。"""
        return tuple(
            item for item in self.unsupported if item.afsim_side in {"has", "partial"}
        )

    @property
    def afsim_limits(self) -> tuple[CapabilityItem, ...]:
        """AFSIM 本身也没有的项：真·能力上限，不应排进路线图。"""
        return tuple(item for item in self.unsupported if item.afsim_side == "none")

    @property
    def has_org_or_vehicle(self) -> bool:
        """是否涉及编制或车辆级装备——这两种数量不能按平台数统计。"""
        return any(
            item.category in {"organization", "ground_vehicle"} for item in self.items
        )

    def detail(self, items: tuple[CapabilityItem, ...] | None = None) -> str:
        """拼成检查项/报告用的一句话。"""
        chosen = self.items if items is None else items
        return "；".join(f"{item.text}（{item.reason}）" for item in chosen)

    def as_dict(self) -> dict:
        """写进 manifest 的完整结构。"""
        return {
            "items": [item.as_dict() for item in self.items],
            "unsupported": len(self.unsupported),
            "approximated": len(self.approximated),
            "blocking": {"hard": len(self.hard), "soft": len(self.soft)},
        }


_CLAUSE_RE = re.compile(r"[^，。；;！？!?\n]+")
_TACTICAL_CLAUSE_WORDS = re.compile(
    r"(发现|探测|攻击|反击|掩护|护航|诱敌|伏击|干扰|静默|关闭|"
    r"共享|上报|指挥(?!所|中心|部|控制中心)|协同(?!巡逻)|制导|(?:未受控|规避|蛇形|战术)机动|机动(?:转移|规避|绕避)|变轨|如果|一旦|当.{0,6}时|"
    r"(?<!方)后(?!者|方)|之后|再|先|然后|随后)"
)
_DEPLOYMENT_CLAUSE_WORDS = re.compile(
    r"(部署|巡逻|飞行|集结|待命|携带|挂载|编成|高度|速度|航路|位置)"
)


@dataclass(frozen=True)
class ClauseSpan:
    """按原文标点切出的子句及其消费状态。"""

    text: str
    span: tuple[int, int]
    kind: str
    consumed: bool = False
    source: str = ""

    def as_dict(self) -> dict:
        """供后续 RequirementSpec/残差报告复用。"""
        return {
            "text": self.text,
            "span": list(self.span),
            "kind": self.kind,
            "consumed": self.consumed,
            "source": self.source,
        }


@dataclass(frozen=True)
class ResidualAudit:
    """子句级语义残差审计结果。"""

    clauses: tuple[ClauseSpan, ...] = ()

    @property
    def unmapped(self) -> tuple[ClauseSpan, ...]:
        """尚未被任何阶段消费的战术/条件子句。"""
        return tuple(
            clause
            for clause in self.clauses
            if clause.kind == "behavior" and not clause.consumed
        )

    def as_dict(self) -> dict:
        """写进后续 manifest 的精简结构。"""
        return {
            "clauses": [clause.as_dict() for clause in self.clauses],
            "unmapped": len(self.unmapped),
        }


def split_clauses(requirement: str) -> tuple[ClauseSpan, ...]:
    """按中文标点切句子，同时保留原文字符区间。"""
    clauses: list[ClauseSpan] = []
    for match in _CLAUSE_RE.finditer(requirement):
        raw = match.group(0)
        left = len(raw) - len(raw.lstrip())
        right = len(raw) - len(raw.rstrip())
        text = raw.strip()
        if not text:
            continue
        if _TACTICAL_CLAUSE_WORDS.search(text):
            kind = "behavior"
        elif _DEPLOYMENT_CLAUSE_WORDS.search(text):
            kind = "deployment"
        else:
            kind = "other"
        clauses.append(
            ClauseSpan(
                text=text,
                span=(match.start() + left, match.end() - right),
                kind=kind,
            )
        )
    return tuple(clauses)


def audit_residual(
    requirement: str, consumed_spans: Iterable[tuple[int, int]] = ()
) -> ResidualAudit:
    """标记未被 Stage 1/Stage 2/能力扫描消费的战术子句。"""
    consumed = tuple(
        (start, end)
        for start, end in consumed_spans
        if 0 <= start < end <= len(requirement)
    )
    clauses: list[ClauseSpan] = []
    for clause in split_clauses(requirement):
        source = next(
            (
                "consumed"
                for start, end in consumed
                if start <= clause.span[0] and clause.span[1] <= end
            ),
            "",
        )
        clauses.append(
            ClauseSpan(
                text=clause.text,
                span=clause.span,
                kind=clause.kind,
                consumed=bool(source),
                source=source,
            )
        )
    return ResidualAudit(tuple(clauses))


def _item_from_flag(flag: CapabilityFlagFact) -> CapabilityItem:
    if flag.status == "approximated":
        blocking = "none"
        afsim_side = "unknown"
    else:
        blocking = "soft" if flag.category in _SOFT_CATEGORIES else "hard"
        afsim_side = (
            flag.afsim_side
            if flag.afsim_side is not None
            else _AFSIM_SIDE.get(flag.category, "unknown")
        )
    return CapabilityItem(
        status=flag.status,
        category=flag.category,
        text=flag.text or flag.ref.quote,
        reason=flag.reason,
        span=(flag.ref.start, flag.ref.end),
        blocking=blocking,
        afsim_side=afsim_side,
    )


def scan(spec: RequirementSpec | str) -> CapabilityReport:
    """读取 Spec 能力事实并映射处置级别；字符串入口仅供 legacy 调用。"""
    if isinstance(spec, str):
        from afsim_lg.domain.requirement import extract_requirement_spec

        spec, _ = extract_requirement_spec(spec)
    items: list[CapabilityItem] = []
    seen: set[tuple[str, str, int, int]] = set()
    for flag in spec.capability_flags:
        key = (flag.status, flag.category, flag.ref.start, flag.ref.end)
        if key in seen:
            continue
        seen.add(key)
        items.append(_item_from_flag(flag))
    for fact in spec.residual:
        if fact.kind != "behavior":
            continue
        if spec.controlled_tactics and any(
            flag.status == "approximated" for flag in spec.capability_flags
        ):
            continue
        items.append(
            CapabilityItem(
                status="approximated",
                category=(
                    "behavior_residual" if spec.controlled_tactics else "behavior_fallback"
                ),
                text=(
                    "受控行为存在未映射残差"
                    if spec.controlled_tactics
                    else "自由行为片段兜底"
                ),
                reason=(
                    "受控战术未覆盖该行为小句"
                    if spec.controlled_tactics
                    else "当前受控词库未覆盖，只能使用显式标注的自由行为片段兜底"
                ),
                span=(fact.ref.start, fact.ref.end),
                blocking="none",
                afsim_side="unknown",
            )
        )
    items.sort(key=lambda item: item.span[0])
    return CapabilityReport(tuple(items))


__all__ = [
    "CapabilityItem",
    "CapabilityReport",
    "ClauseSpan",
    "ResidualAudit",
    "audit_residual",
    "scan",
    "split_clauses",
]
