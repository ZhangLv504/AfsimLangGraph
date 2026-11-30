"""需求路由：按需求事实选择受控战术编译、自由片段兜底或纯部署。"""

from afsim_lg.domain.requirement.model import RequirementSpec


def detect_mode(spec: RequirementSpec) -> tuple[str, str]:
    """按战术事实与行为残差判断需求应走哪条生成路径。

    Args:
        spec: 已抽取的需求事实。

    Returns:
        (模式, 理由)。模式为 `laydown`、`controlled` 或 `legacy`。
    """
    if spec.controlled_tactics:
        keys = "、".join(dict.fromkeys(fact.key for fact in spec.controlled_tactics))
        return "controlled", f"命中受控战术词库（{keys}），走确定性行为编译"
    residual = [fact.text for fact in spec.residual if fact.kind == "behavior"]
    if residual:
        detail = "、".join(residual[:3])
        return "legacy", f"存在未映射行为小句（{detail}），走显式近似兜底"
    return "laydown", "没有受控战术或未映射行为，只生成部署态"
