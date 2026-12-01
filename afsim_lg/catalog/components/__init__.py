"""内置组件族注册。"""

from afsim_lg.catalog.components import (
    aam,
    arm,
    artillery,
    atgm,
    comm,
    eoir,
    esm,
    gun,
    jammer,
    mortar,
    radar,
    rocket,
    sam,
    spaa,
    tbm,
)
from afsim_lg.catalog.components import iads, processors

__all__ = [
    "aam", "arm", "artillery", "atgm", "comm", "eoir", "esm", "gun",
    "iads", "jammer", "mortar", "radar", "rocket", "sam", "spaa", "tbm",
    "processors",
]
