"""gun 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "gun",
    ("ground", "surface"),
    ("workspace/experiments/direct_fire_probe/main.txt", "架构及其文档/05-历史与归档/历史/阶段31-地面车辆剩余火力.md"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
