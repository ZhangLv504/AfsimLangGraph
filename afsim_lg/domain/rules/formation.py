"""静态编队队形与大规模同型布势归一化（Slice 1 F1）。

把需求侧 `FormationFact`（形状词/布势词）与编队间距事实展开成
`PlatformSpec.layout` + 局部航向系 `formation_slots`。槽位只存
`(forward_m, right_m)`，由 `laydown/layout.py` 在渲染/取证时按最终
参考航向旋转为地理坐标——本 Pass 位于航向归一化之前，绝不提前烘焙
经纬度。动态队形保持不在此列，仍由能力边界报告近似。
"""

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.model import FormationFact
from afsim_lg.laydown.layout import compute_layout_offsets
from afsim_lg.laydown.schema import FormationSlot, Laydown, LayoutSpec, PlatformSpec

_SHAPE_LABELS = {
    "line": "横队",
    "column": "纵队",
    "wedge": "楔形",
    "diamond": "菱形",
    "echelon": "梯队",
    "grid": "集结网格",
}

# §10.8 大规模默认：仅地面、数量达阈值且未显式指定间距时按紧凑网格展开
_LARGE_GROUND_THRESHOLD = 8
_LARGE_GROUND_SPACING_M = 100.0


def _per_wave(platform: PlatformSpec) -> int:
    if platform.wave_count <= 1:
        return platform.count
    return -(-platform.count // platform.wave_count)


def _fact_matches(fact: FormationFact, platform: PlatformSpec) -> bool:
    if fact.side is not None and fact.side != platform.side:
        return False
    if fact.role_key is not None and fact.role_key != platform.role:
        return False
    return True


def _best_fact(
    facts: list[FormationFact], platform: PlatformSpec
) -> FormationFact | None:
    """取最具体的匹配事实：角色命中优先于仅阵营命中，同级取最早出现。"""
    best: FormationFact | None = None
    best_score = -1
    for fact in facts:
        if not _fact_matches(fact, platform):
            continue
        score = (2 if fact.role_key else 0) + (1 if fact.side else 0)
        if score > best_score:
            best, best_score = fact, score
    return best


def _spacing_fact_km(spec: RequirementSpec, platform: PlatformSpec) -> float | None:
    """与平台匹配的显式编队间距事实（公里）；无则 None。"""
    for fact in spec.relations:
        if fact.relation != "formation_spacing":
            continue
        if fact.subject_side is not None and fact.subject_side != platform.side:
            continue
        value = fact.value.get("distance_km") or fact.distance_km
        if value:
            return float(value)
    return None


def _note(laydown: Laydown, text: str) -> None:
    if text not in laydown.auto_notes:
        laydown.auto_notes.append(text)


def _apply_platform_layout(
    laydown: Laydown,
    platform: PlatformSpec,
    *,
    shape: str,
    spacing_m: float,
    files: int | None,
    heading_deg: float | None,
    center_on_anchor: bool,
    word: str | None,
    defaulted: bool,
    holding: bool = False,
) -> None:
    per_wave = _per_wave(platform)
    effective_shape = shape
    if shape == "diamond" and per_wave != 4:
        effective_shape = "wedge"
        _note(
            laydown,
            f"{platform.name} 菱形队形只定义 4 机标准站位，"
            f"当前每波 {per_wave} 台，按楔形静态展开",
        )
    offsets, leader = compute_layout_offsets(
        effective_shape,
        per_wave,
        spacing_m,
        files=files,
        center_on_anchor=center_on_anchor,
    )
    platform.layout = LayoutSpec(
        shape=shape,  # type: ignore[arg-type]
        spacing_m=spacing_m,
        files=files,
        heading_deg=heading_deg,
        center_on_anchor=center_on_anchor,
    )
    if spacing_m > 0:
        platform.spacing_km = round(spacing_m / 1000.0, 6)
    platform.formation_slots = [
        FormationSlot(forward_m=forward, right_m=right)
        for _ in range(platform.wave_count)
        for forward, right in offsets
    ]
    platform.formation_leader_index = leader
    platform.formation_holding = holding
    label = _SHAPE_LABELS.get(shape, shape)
    if defaulted:
        _note(
            laydown,
            f"{platform.name} 为地面同型装备 {platform.count} 台且未指定间距，"
            f"按集结地域网格以 {spacing_m:g} m 间距展开（锚点为中心）",
        )
    elif holding:
        _note(
            laydown,
            f"{platform.name} 按需求“{word}”以{label}队形展开并启用动态保持"
            f"（间距 {spacing_m:g} m；僚机跟随长机）",
        )
    else:
        _note(
            laydown,
            f"{platform.name} 按需求“{word}”以{label}静态布势展开"
            f"（间距 {spacing_m:g} m；仅初始站位，动态保持未建模）",
        )


def _apply_formation_shape_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版静态队形/布势展开；只消费已抽取事实，不重读原文。"""
    for platform in laydown.platforms:
        platform.formation_holding = False
        if platform.domain == "space":
            continue
        if platform.count <= 1:
            continue
        fact = _best_fact(spec.formation, platform)
        spacing_km = _spacing_fact_km(spec, platform)
        if fact is not None:
            spacing_m = (
                fact.spacing_m
                if fact.spacing_m is not None
                else spacing_km * 1000.0
                if spacing_km is not None
                else _LARGE_GROUND_SPACING_M
                if fact.shape == "grid" and platform.domain == "ground"
                else platform.spacing_km * 1000.0
            )
            if spacing_m <= 0:
                _note(
                    laydown,
                    f"{platform.name} 编队间距为 0，未展开静态队形",
                )
                continue
            # Slice 3 白名单：仅 air 域战术形状（非 grid）可启用动态保持；
            # 其余情形（地面/海上/grid）不置位，由验收层 fail-closed 报告
            holding_ok = (
                bool(fact.holding)
                and platform.domain == "air"
                and fact.shape != "grid"
            )
            if fact.holding and not holding_ok:
                _note(
                    laydown,
                    f"{platform.name} 命中动态保持词，但仅 air 域战术队形支持动态保持，"
                    "当前按静态初始站位展开（验收将明确报告不通过）",
                )
            _apply_platform_layout(
                laydown,
                platform,
                shape=fact.shape,
                spacing_m=spacing_m,
                files=fact.files,
                heading_deg=fact.heading_deg,
                center_on_anchor=(
                    fact.center_on_anchor
                    if fact.center_on_anchor is not None
                    else fact.shape == "grid"
                ),
                word=fact.word or fact.shape,
                defaulted=False,
                holding=holding_ok,
            )
            continue
        # 无显式形状/布势词：仅地面大规模同型装备按集结网格展开（§10.8），
        # 其余（含全部空中/海上与地面小规模）保持旧直线展开，0 快照冲击。
        if (
            platform.domain == "ground"
            and platform.count >= _LARGE_GROUND_THRESHOLD
            and spacing_km is None
        ):
            _apply_platform_layout(
                laydown,
                platform,
                shape="grid",
                spacing_m=_LARGE_GROUND_SPACING_M,
                files=None,
                heading_deg=None,
                center_on_anchor=True,
                word=None,
                defaulted=True,
            )
