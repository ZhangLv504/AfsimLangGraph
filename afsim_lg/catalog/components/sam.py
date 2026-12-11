"""sam 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "sam",
    ("ground", "surface"),
    ("架构及其文档/05-历史与归档/历史/阶段22-波次绝对时刻与导弹精度实测.md", "架构及其文档/05-历史与归档/历史/阶段23-导弹命中与离轴包线.md"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
