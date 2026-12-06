"""为 AFSIM Wizard 生成带 3D 模型 icon 的只读视图副本。

背景：AFSIM 的 `icon` 是自由字符串，Wizard/Mystic 先按模型名精确匹配，再按
`models.txt` 的 alias 回退。发布包只带部分机型模型，所以这里分两级注入：

1. 机型命中（`platform.model` 或其别名能解析到 AFSIM 模型）→ 用真实模型；
2. 未点名机型时退回角色默认模型 → 明确标记为近似，供人工判断。

只写 `main.wizard.txt` 与 `wizard_view.json`，不改 `main.txt`、不改部署结构与
验收报告；Wizard 里的修改也不会回写主线。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from afsim_lg.config import get_settings
from afsim_lg.laydown.build_ir.common import instance_names
from afsim_lg.laydown.platforms import MODEL_BY_KEY
from afsim_lg.laydown.schema import Laydown

# 本项目机型 key → AFSIM `models.txt` 中可解析的模型名/别名。
# 只放同一机型族、且发布包确实带模型的映射；跨族一律不做。
ICON_SYNONYMS: dict[str, tuple[str, ...]] = {
    "fa18e": ("f-18e",),  # 官方 alias：f-18e → ea18（发布包只有 EA-18G 模型）
    "f35c": ("f35",),
    "f15ex": ("f15e",),
    "b1b": ("b-1",),
    "e3g": ("e3_awacs",),
    "e2d": ("e-2c",),
    "cvn68": ("nimitz",),
    "m1a2": ("m1",),
    "j10c": ("j10",),
    "j11b": ("j11",),
    "h6k": ("h6",),
}

# 未点名机型时的角色默认模型。全部是显示近似，不参与任何验收。
ROLE_ICONS: dict[str, str] = {
    "fighter": "f16",
    "awacs": "e3_awacs",
    "asw_aircraft": "p3",
    "ew_aircraft": "ea18",
    "tanker": "kc-135",
    "uav": "reaper",
    "bomber": "b52",
    "recon_aircraft": "u-2",
    "transport": "c-17",
    "helicopter": "uh60",
    "recon_ship": "trawler",
    "destroyer": "cruiser",
    "frigate": "jiangwei",
    "amphibious": "lha",
    "carrier": "carrier",
    "submarine": "submarine",
    "tank": "m1",
    "ifv": "bmp-2",
    "truck": "truck",
    "spg": "2s1",
    "mlrs": "giant_tel",
    "mortar": "mortar_launcher",
    "spaa": "zsu-23-4",
    "atgm": "humvee_mg",
    "radar_site": "ground_radar",
    "sam_site": "sa-10_launcher",
    "command_post": "c4i",
    "iads_cmdr": "c4i",
    "sam_battalion": "command_truck",
    "ew_radar": "bigbird_radar",
    "acq_radar": "bigbird_radar",
    "ttr": "tinshield_radar_shortmast",
    "sam_launcher": "sa-10_launcher",
    "comm_hub": "c4i",
    "ew_station": "uta_jam",
    "observation_post": "tower",
    "satellite": "cubesat",
    "recon_satellite": "cubesat",
    "tbm_launcher": "scud_launcher",
}

_PLATFORM_RE = re.compile(r"^platform\s+(\S+)\s+(\S+)\s*$")
_END_PLATFORM_RE = re.compile(r"^\s*end_platform\b")
_EXISTING_ICON_RE = re.compile(r"^\s*icon\s+\S+")
_SEPARATORS = str.maketrans({"/": "-", "_": "-", " ": "-"})


@dataclass(frozen=True)
class IconAssignment:
    """一个平台实例的 icon 决定。"""

    platform: str
    icon: str
    source: str  # "model" | "role"
    approximate: bool
    model_key: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "icon": self.icon,
            "source": self.source,
            "approximate": self.approximate,
            "model_key": self.model_key,
        }


@dataclass(frozen=True)
class WizardView:
    """一次 Wizard 视图构建结果。"""

    text: str
    assignments: tuple[IconAssignment, ...]
    skipped: tuple[str, ...]

    @property
    def approximate(self) -> int:
        return sum(1 for item in self.assignments if item.approximate)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "applied": len(self.assignments),
            "approximate": self.approximate,
            "skipped": list(self.skipped),
            "platforms": [item.as_dict() for item in self.assignments],
        }


@lru_cache(maxsize=4)
def load_model_tokens(path_text: str) -> tuple[frozenset[str], dict[str, str]]:
    """解析 `models.txt`，返回模型名集合与 alias → 模型名映射。"""
    models: set[str] = set()
    aliases: dict[str, str] = {}
    path = Path(path_text)
    if not path.is_file():
        return frozenset(), {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        parts = text.split()
        if len(parts) >= 2 and parts[0] == "model":
            models.add(parts[1].lower())
        elif len(parts) >= 3 and parts[0] == "alias":
            aliases[parts[1].lower()] = parts[2].lower()
    return frozenset(models), aliases


def _candidates(model_key: str) -> list[str]:
    """机型 key 的候选写法：显式同族映射 + key/标签/别名 + 分隔符变体。"""
    model = MODEL_BY_KEY.get(model_key)
    label = model.label if model else ""
    label_ascii = re.split(r"[\u4e00-\u9fff]", label)[0].strip()
    values: list[str] = list(ICON_SYNONYMS.get(model_key, ()))
    values.extend([model_key, label_ascii, label])
    if model:
        values.extend(model.aliases)
    candidates: list[str] = []
    for value in values:
        text = (value or "").strip()
        if not text:
            continue
        for variant in (text, text.translate(_SEPARATORS)):
            lowered = variant.lower()
            if lowered and lowered not in candidates:
                candidates.append(lowered)
    return candidates


def resolve_model_icon(
    model_key: str,
    models: frozenset[str],
    aliases: dict[str, str],
) -> str | None:
    """把本项目机型 key 解析成 AFSIM 模型名；解析不到返回 None。"""
    for candidate in _candidates(model_key):
        if candidate in models:
            return candidate
        alias = aliases.get(candidate)
        if alias:
            return alias
    return None


def _block_has_icon(lines: list[str], start: int) -> bool:
    for line in lines[start + 1 :]:
        if _END_PLATFORM_RE.match(line):
            return False
        if _EXISTING_ICON_RE.match(line):
            return True
    return False


def build_view(
    main_text: str,
    laydown: dict,
    models_txt: Path,
) -> WizardView:
    """按 laydown 的机型/角色，把 `icon` 注入 main.txt 的平台块。"""
    models, aliases = load_model_tokens(str(models_txt))
    laydown_obj = Laydown.model_validate(laydown)

    planned: dict[str, IconAssignment] = {}
    skipped: list[str] = []
    for platform in laydown_obj.platforms:
        icon = None
        source = "model"
        approximate = False
        model_key = platform.model
        if model_key:
            icon = resolve_model_icon(model_key, models, aliases)
        if icon is None:
            role_icon = ROLE_ICONS.get(str(platform.role or ""))
            if role_icon and role_icon in models:
                icon = role_icon
                source = "role"
                approximate = True
        if icon is None:
            skipped.append(platform.name)
            continue
        for name in instance_names(platform):
            planned[name] = IconAssignment(
                platform=name,
                icon=icon,
                source=source,
                approximate=approximate,
                model_key=model_key,
            )

    lines = main_text.splitlines()
    output: list[str] = []
    assignments: list[IconAssignment] = []
    for index, line in enumerate(lines):
        output.append(line)
        match = _PLATFORM_RE.match(line)
        if match is None:
            continue
        name = match.group(1)
        assignment = planned.get(name)
        if assignment is None:
            continue
        if _block_has_icon(lines, index):
            continue
        output.append(f"   icon {assignment.icon}")
        assignments.append(assignment)
    if main_text.endswith("\n"):
        output.append("")
    return WizardView("\n".join(output), tuple(assignments), tuple(skipped))


def write_view(run_dir: str | Path) -> WizardView | None:
    """为 run 目录生成 `main.wizard.txt` 与 `wizard_view.json`。

    Returns:
        构建结果；缺 main.txt / laydown.json 或没有任何可注入平台时返回 None。
    """
    root = Path(run_dir)
    main_path = root / "main.txt"
    laydown_path = root / "laydown.json"
    if not main_path.is_file() or not laydown_path.is_file():
        return None
    try:
        laydown = json.loads(laydown_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    settings = get_settings()
    models_txt = settings.afsim_home / "resources" / "models" / "models.txt"
    view = build_view(main_path.read_text(encoding="utf-8"), laydown, models_txt)
    if not view.assignments:
        return view
    (root / "main.wizard.txt").write_text(view.text, encoding="utf-8")
    (root / "wizard_view.json").write_text(
        json.dumps(view.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return view
