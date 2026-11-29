"""复核能力边界规则里的 `afsim_side` 标注。

`afsim_lg/laydown/capability.py` 的 `_AFSIM_SIDE` 是一份**人工判定**，它回答
「这条不支持是项目没做，还是 AFSIM 也做不到」。判定必须能复核：换 AFSIM 版本、
换安装目录或升级 demo 集之后，跑一次本脚本，看命中数是否还支持原结论。

输出是逐类别一行，格式：类别 / 判定 / 各关键词命中数 / 命中样例。
命中数只作为证据，不自动改判定——0 命中也可能只是命名不同，需要人看。

用法（项目根执行）：

    .venv/Scripts/python.exe scripts/probe_afsim_capability.py
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.afsim.type_catalog import count, load_catalog, search
from afsim_lg.laydown.capability import _AFSIM_SIDE

# 每个类别用来找 AFSIM 侧证据的关键词。与 capability.py 的规则语义对应，
# 但故意不是一一映射：规则是中文需求词，这里要找的是 AFSIM 的模型名。
KEYWORDS: dict[str, tuple[str, ...]] = {
    "weapon_or_sensor": ("cruise", "bomb", "laser", "icbm", "torpedo", "sonar", "anti_ship"),
    "space": ("space_station", "space_mover", "satellite"),
    "space_orbit": ("rendezvous", "dock", "orbit_transfer"),
    "cooperative_engagement_domain": ("cooperative", "datalink", "remote_launch"),
    "countermeasure": ("chaff", "flare", "decoy"),
    "air_refueling": ("refuel", "tanker", "fuel"),
    "satcom_relay": ("crosslink", "satcom", "relay", "laser_comm"),
    "cyber": ("cyber", "malware", "network_attack"),
    "weather": ("weather", "atmosphere", "cloud"),
    "logistics": ("logistics", "resupply", "reload", "maintenance"),
    "rf_detail": ("frequency_agile", "protocol", "frequency"),
    "terrain_environment": ("terrain", "line_of_sight", "clutter", "vegetation"),
    "human_behavior": ("morale", "psych", "human", "crew"),
    "formation_6dof": ("six_dof", "p6dof", "formation"),
}


def main() -> int:
    catalog = load_catalog()
    print(
        f"AFSIM type catalog: {catalog.get('demo_files')} demo files, "
        f"{len(catalog.get('platform_types') or [])} platform_types, "
        f"{sum(len(v) for v in (catalog.get('components') or {}).values())} components"
    )
    print(f"demos: {catalog.get('demos_dir')}")
    print()

    missing = sorted(set(_AFSIM_SIDE) - set(KEYWORDS))
    if missing:
        print(f"未配置复核关键词的类别：{', '.join(missing)}")
        print()

    for category, side in _AFSIM_SIDE.items():
        keywords = KEYWORDS.get(category, ())
        parts: list[str] = []
        samples: list[str] = []
        for keyword in keywords:
            hits = count(keyword, catalog)
            parts.append(f"{keyword}={hits}")
            if hits and len(samples) < 4:
                samples.extend(search(keyword, catalog)[:2])
        deduped = list(dict.fromkeys(samples))[:4]
        print(f"{category:<32} {side:<8} {'  '.join(parts)}")
        if deduped:
            print(f"{'':<32} {'':<8}   e.g. {', '.join(deduped)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
