"""rocket 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "rocket",
    ("ground",),
    ("架构及其文档/05-历史与归档/历史/阶段27-火箭炮与分级杀伤.md", "workspace/experiments/fires_probe/types/fires_all_indirect_fire.txt"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
