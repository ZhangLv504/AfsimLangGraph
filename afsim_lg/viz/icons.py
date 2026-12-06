"""前端军标：把部署态平台映射成稳定的 `icon_key` 与军标分类。

映射分两级，与 `wizard_view.py` 的 AFSIM 模型图标规则同源：

1. 点名机型 → `ICON_SYNONYMS` 同族映射（如 `j10c → j10`），否则用机型 key 本身；
2. 未点名机型 → `ROLE_ICONS` 的角色默认值。

两级都拿不到时返回空串，由前端按域兜底，不在后端编造图标。

`category` 是前端 `web/public/icons/<category>.svg` 的文件名：所有军标画成
**白色单色字形**，具体颜色由 CZML 的 `billboard.color` 按阵营着色，因此
一个分类只需要一份资源，阵营配色不会漂移。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from afsim_lg.wizard_view import ICON_SYNONYMS, ROLE_ICONS

# 阵营配色：与规划文档第 6.1 节一致，前端图例与 CZML 共用同一份事实
SIDE_COLORS: dict[str, str] = {
    "red": "#ef4444",
    "blue": "#3b82f6",
    "green": "#22c55e",
    "white": "#e2e8f0",
}
UNKNOWN_SIDE_COLOR = "#94a3b8"

# 事件配色：时间轴刻度、事件连线与三维动画共用
EVENT_COLORS: dict[str, str] = {
    "DETECTION": "#38bdf8",
    "FIRE": "#f97316",
    "HIT": "#facc15",
    "MISS": "#fbbf24",
    "KILL": "#ef4444",
    "JAMMING": "#a855f7",
    "MESSAGE": "#22c55e",
    "BM_ASSIGNMENT": "#eab308",
}

# 军标分类白名单：前端必须为每个分类提供同名 SVG
ICON_CATEGORIES: tuple[str, ...] = (
    "fighter",
    "awacs",
    "bomber",
    "uav",
    "tanker",
    "transport",
    "helicopter",
    "patrol",
    "recon",
    "carrier",
    "warship",
    "submarine",
    "armor",
    "artillery",
    "sam",
    "spaag",
    "radar",
    "command",
    "jammer",
    "tower",
    "satellite",
    "launcher",
    "vehicle",
    "generic",
)

# wizard_view 的 icon key → 军标分类；不在表里的 key 退化到角色表
_CATEGORY_BY_ICON: dict[str, str] = {
    "f16": "fighter",
    "f-16": "fighter",
    "f15": "fighter",
    "f-15": "fighter",
    "f15e": "fighter",
    "f-15e": "fighter",
    "f22": "fighter",
    "f-22": "fighter",
    "f35": "fighter",
    "f-35": "fighter",
    "f18": "fighter",
    "f/a-18": "fighter",
    "f-18e": "fighter",
    "ea18": "fighter",
    "j10": "fighter",
    "j11": "fighter",
    "j20": "fighter",
    "j-20": "fighter",
    "su27": "fighter",
    "su-27": "fighter",
    "su35": "fighter",
    "mig29": "fighter",
    "e3_awacs": "awacs",
    "e-3": "awacs",
    "e-2c": "awacs",
    "b52": "bomber",
    "b-52": "bomber",
    "b-1": "bomber",
    "b1b": "bomber",
    "h6": "bomber",
    "reaper": "uav",
    "predator": "uav",
    "global_hawk": "uav",
    "kc-135": "tanker",
    "kc135": "tanker",
    "c-17": "transport",
    "c17": "transport",
    "c130": "transport",
    "uh60": "helicopter",
    "uh-60": "helicopter",
    "p3": "patrol",
    "p-3": "patrol",
    "p8": "patrol",
    "u-2": "recon",
    "u2": "recon",
    "rc-135": "recon",
    "nimitz": "carrier",
    "carrier": "carrier",
    "cruiser": "warship",
    "destroyer": "warship",
    "jiangwei": "warship",
    "trawler": "warship",
    "lha": "warship",
    "frigate": "warship",
    "submarine": "submarine",
    "m1": "armor",
    "m1a2": "armor",
    "bmp-2": "armor",
    "bmp2": "armor",
    "2s1": "artillery",
    "giant_tel": "launcher",
    "mortar_launcher": "artillery",
    "sa10_tel": "sam",
    "zsu-23-4": "spaag",
    "humvee_mg": "vehicle",
    "truck": "vehicle",
    "command_truck": "vehicle",
    "ground_radar": "radar",
    "bigbird_radar": "radar",
    "tinshield_radar_shortmast": "radar",
    "c4i": "command",
    "uta_jam": "jammer",
    "tower": "tower",
    "cubesat": "satellite",
    "scud_launcher": "launcher",
}

# 角色 → 分类兜底：机型没解析出 icon 时仍能给出可读军标
_CATEGORY_BY_ROLE: dict[str, str] = {
    "fighter": "fighter",
    "awacs": "awacs",
    "bomber": "bomber",
    "uav": "uav",
    "tanker": "tanker",
    "transport": "transport",
    "helicopter": "helicopter",
    "asw_aircraft": "patrol",
    "recon_aircraft": "recon",
    "ew_aircraft": "jammer",
    "carrier": "carrier",
    "destroyer": "warship",
    "frigate": "warship",
    "recon_ship": "warship",
    "amphibious": "warship",
    "submarine": "submarine",
    "tank": "armor",
    "ifv": "armor",
    "spg": "artillery",
    "mortar": "artillery",
    "mlrs": "launcher",
    "sam_site": "sam",
    "sam_launcher": "sam",
    "sam_battalion": "sam",
    "spaa": "spaag",
    "atgm": "vehicle",
    "truck": "vehicle",
    "radar_site": "radar",
    "ew_radar": "radar",
    "acq_radar": "radar",
    "ttr": "radar",
    "command_post": "command",
    "iads_cmdr": "command",
    "comm_hub": "command",
    "ew_station": "jammer",
    "observation_post": "tower",
    "satellite": "satellite",
    "recon_satellite": "satellite",
    "tbm_launcher": "launcher",
}

# 域兜底：连角色都没有时也不至于没有图标
_CATEGORY_BY_DOMAIN: dict[str, str] = {
    "air": "fighter",
    "ground": "vehicle",
    "surface": "warship",
    "subsurface": "submarine",
    "space": "satellite",
}


def icon_key(platform: dict[str, Any] | Any) -> str:
    """规范化 icon key：机型同族映射优先，其次机型 key，最后角色默认。

    Args:
        platform: 部署态平台字典，或任何带 `model` / `role` 属性的对象。

    Returns:
        小写 icon key；无法判定时为空串。
    """
    if isinstance(platform, dict):
        model = str(platform.get("model") or "").strip().lower()
        role = str(platform.get("role") or "").strip().lower()
    else:
        model = str(getattr(platform, "model", "") or "").strip().lower()
        role = str(getattr(platform, "role", "") or "").strip().lower()
    if model:
        synonyms = ICON_SYNONYMS.get(model)
        if synonyms:
            return synonyms[0]
        return model
    return ROLE_ICONS.get(role, "")


def icon_category(platform: dict[str, Any] | Any) -> str:
    """军标分类：icon key → 角色 → 域 → `generic`，始终返回白名单内的值。"""
    if isinstance(platform, dict):
        role = str(platform.get("role") or "").strip().lower()
        domain = str(platform.get("domain") or "").strip().lower()
    else:
        role = str(getattr(platform, "role", "") or "").strip().lower()
        domain = str(getattr(platform, "domain", "") or "").strip().lower()
    key = icon_key(platform)
    category = _CATEGORY_BY_ICON.get(key) or _CATEGORY_BY_ROLE.get(role)
    if category:
        return category
    return _CATEGORY_BY_DOMAIN.get(domain, "generic")


def icon_image(category: str) -> str:
    """前端军标资源路径；未知分类退回通用军标。"""
    safe = category if category in ICON_CATEGORIES else "generic"
    return f"/icons/{safe}.svg"


def side_color(side: str) -> str:
    """阵营主色（十六进制）。"""
    return SIDE_COLORS.get(str(side or "").lower(), UNKNOWN_SIDE_COLOR)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    text = color.lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except (ValueError, IndexError):
        return 148, 163, 184


def rgba(color: str, alpha: int = 255) -> list[int]:
    """十六进制色 → CZML 的 `rgba` 数组，alpha 取 0–255。"""
    red, green, blue = _hex_to_rgb(color)
    return [red, green, blue, max(0, min(255, int(alpha)))]


def side_rgba(side: str, alpha: int = 255) -> list[int]:
    """阵营色的 CZML rgba。"""
    return rgba(side_color(side), alpha)


def event_rgba(event_type: str, alpha: int = 255) -> list[int]:
    """事件类型色的 CZML rgba。"""
    return rgba(EVENT_COLORS.get(event_type, "#94a3b8"), alpha)


# 近景 3D 模型清单：由 scripts/import_res_models.py 按类别生成
# （分类 → {file, scale, source}）。清单缺失或损坏时全部回退军标，
# 不让可选资产缺失拖垮三维链路。
_MODEL_MANIFEST_PATH = Path(__file__).with_name("model_manifest.json")


@lru_cache(maxsize=1)
def _model_manifest() -> dict[str, Any]:
    """读取模型清单（进程内缓存）；读不到时返回空字典。"""
    try:
        data = json.loads(_MODEL_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def model_for_category(category: str) -> tuple[str, float] | None:
    """军标分类 → 近景模型的 `(uri, scale)`，uri 相对站点根；无模型返回 None。

    只用清单里文件名的基名拼 URI，防止清单被写坏时带出路径穿越。
    """
    entry = _model_manifest().get(category)
    if not isinstance(entry, dict):
        return None
    filename = entry.get("file")
    scale = entry.get("scale")
    if not isinstance(filename, str) or not filename:
        return None
    if not isinstance(scale, (int, float)) or isinstance(scale, bool) or scale <= 0:
        return None
    return (f"/models/{Path(filename).name}", float(scale))
