"""需求路由：判断一次需求该走纯态势模板，还是要在态势之上追加行为层。

两条路径解决的问题不同：部署态是有限组合，模板能确定性渲染；带条件时序
的需求组合开放，只能在渲染好的工程上追加 `edit platform` 片段。判定用可解释
的模式匹配，理由随结果一起输出，避免使用者不知道为什么走了某条路。
"""

import re

# 条件时序：动词与“后/之后”之间常夹着目标词，必须用模式而不是精确词
BEHAVIOR_PATTERNS = (
    (r"(发现|探测|识别|定位|确认|告警).{0,8}(后|之后|以后)", "条件触发"),
    (r"(一旦|随后|然后|接着|紧接着)", "先后顺序"),
    (r"(先.{0,12}再|依次|逐个)", "多步流程"),
    (r"(协同|接力|转火|接管|交替)", "协同"),
    (r"(每隔|定时|每\s*\d+\s*秒|周期)", "周期动作"),
)

# 出现这些词说明以部署描述为主，可抵消较弱的时序信号
STRUCTURE_MARKERS = ("部署", "巡逻", "驻守", "配置", "携带", "挂载", "编成")


def detect_mode(requirement: str) -> tuple[str, str]:
    """判断需求应走哪条生成路径。

    Args:
        requirement: 用户自然语言需求。

    Returns:
        (模式, 理由)。模式为 `laydown`（纯态势）或 `laydown+behavior`
        （态势模板之上追加行为片段）。
    """
    hits = [
        (name, match.group(0))
        for pattern, name in BEHAVIOR_PATTERNS
        for match in [re.search(pattern, requirement)]
        if match
    ]
    structure = [word for word in STRUCTURE_MARKERS if word in requirement]
    if not hits:
        return "laydown", "只描述部署与装备，没有时序或条件逻辑"
    # 只有一处弱时序信号、且整体在讲部署时，模板自带的定时开火已经够用
    if len(hits) == 1 and structure:
        return "laydown", f"只有一处时序线索（{hits[0][1]}），以部署描述为主"
    detail = "、".join(f"{name}：{text}" for name, text in hits[:3])
    return "laydown+behavior", f"含行为语义（{detail}）"
