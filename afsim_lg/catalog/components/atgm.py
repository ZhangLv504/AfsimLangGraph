"""atgm 组件族。"""

from afsim_lg.catalog.components._weapon import register_weapon

register_weapon(
    "atgm",
    ("air", "ground"),
    ("Doc/历史/阶段31-地面车辆剩余火力.md", "Doc/历史/阶段36-裁决层与编制旅团.md", "workspace/experiments/s31_probe/generated/atgm/main.txt"),
    ("WEAPON_FIRED", "WEAPON_HIT"),
)
