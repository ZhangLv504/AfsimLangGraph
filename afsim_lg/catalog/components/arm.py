"""arm 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "arm",
    ("air",),
    ("Doc/历史/阶段29-反辐射导弹与辐射源门控.md", "workspace/experiments/arm_probe/probe_on.txt"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
