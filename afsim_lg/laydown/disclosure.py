"""默认取值披露：把位置、航路、区域尺寸等默认翻成报告可读的告警（F3）。

`auto_notes` 是写给人看的散文，最终报告只认 `checks` 里的 warning；这里把
“用了哪一类默认值”翻成稳定 code，保证同一默认值每次都以同一条警告出现。
新增默认逻辑时只需在 `_NOTE_RULES` 里补一行，不必改报告组装。
"""

from __future__ import annotations

from afsim_lg.domain.requirement.model import RequirementSpec
from afsim_lg.laydown.schema import Laydown

DEFAULT_POSITION = "DEFAULT_POSITION"
DEFAULT_SEPARATION = "DEFAULT_SEPARATION"
DEFAULT_ROUTE = "DEFAULT_ROUTE"
DEFAULT_PATROL_AREA = "DEFAULT_PATROL_AREA"

# (auto_notes 片段, code, 检查项名)：片段取自 `domain/rules/geometry.py` 的留痕原文。
_NOTE_RULES: tuple[tuple[str, str, str], ...] = (
    ("初始重合，已按", DEFAULT_SEPARATION, "默认间距"),
    ("单点航路，沿", DEFAULT_ROUTE, "默认航路"),
    ("按巡逻生成", DEFAULT_PATROL_AREA, "默认巡逻区"),
)


def default_disclosures(
    laydown: Laydown, spec: RequirementSpec
) -> list[dict[str, str]]:
    """按“位置 → 间距 → 航路 → 区域尺寸”的固定顺序返回默认取值披露项。

    Args:
        laydown: 已归一化的部署结构，`auto_notes` 记录本次自动调整。
        spec: 需求事实；某阵营没有任何坐标事实时，其平台属于默认落位。

    Returns:
        `{code, name, detail}` 列表；同一 code 合并为一条，没有默认值时为空。
    """
    items: list[dict[str, str]] = []
    missing = _default_position_names(laydown, spec)
    if missing:
        items.append(
            {
                "code": DEFAULT_POSITION,
                "name": "默认位置",
                "detail": "原文未声明坐标，按默认任务区落位：" + "、".join(missing),
            }
        )

    merged: dict[str, dict[str, str]] = {}
    for note in getattr(laydown, "auto_notes", None) or []:
        for marker, code, name in _NOTE_RULES:
            if marker not in note:
                continue
            entry = merged.setdefault(code, {"code": code, "name": name, "detail": note})
            if note not in entry["detail"]:
                entry["detail"] += "；" + note
            break
    items.extend(merged.values())
    return items


def _default_position_names(laydown: Laydown, spec: RequirementSpec) -> list[str]:
    """列出原文没有坐标事实、只能按默认任务区落位的平台（带实际坐标）。"""
    declared_sides = {fact.side for fact in spec.positions if fact.side}
    names: list[str] = []
    for platform in laydown.platforms:
        # 轨道平台走初态参数、编队成员走相对锚点，都不属于“默认落位”
        if platform.domain == "space" or platform.relative is not None:
            continue
        if platform.side in declared_sides:
            continue
        point = platform.route[0] if platform.route else None
        where = f"{point.lat:.2f}°N, {point.lon:.2f}°E" if point is not None else "任务区中心"
        names.append(f"{platform.name}（{where}）")
    return names