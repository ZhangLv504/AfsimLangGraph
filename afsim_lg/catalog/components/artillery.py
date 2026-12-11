"""artillery 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "artillery",
    ("ground",),
    ("workspace/experiments/fires_probe/types/fires_all_indirect_fire.txt", "架构及其文档/05-历史与归档/历史/阶段11-火力参数与航路净化.md"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
