"""解析与归一化共用的平台总数提示，验收层不读取原文。"""

from afsim_lg.domain.requirement import RequirementSpec


def _platform_count_hint(requirement: str) -> int:
    """原文平台总数提示；唯一实现在 `domain/requirement/raw.py`，这里只做转发。

    解析补位、归一化留痕与验收软告警必须同源，任何口径修改都在
    `extract_platform_count_hint` 一处完成，避免生产端与验收端再次分叉。
    """
    from afsim_lg.domain.requirement.raw import extract_platform_count_hint

    return extract_platform_count_hint(requirement)


def _platform_count_hint_from_spec(spec: RequirementSpec) -> int:
    """读取抽取层固化的总数提示，不重新解释原文。"""
    return spec.platform_count_hint or 0
