"""tbm 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "tbm",
    ("ground",),
    ("架构及其文档/05-历史与归档/历史/阶段30-弹道导弹与弹药4比4.md", "workspace/experiments/tbm_probe/probe_300_lofted.txt"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
