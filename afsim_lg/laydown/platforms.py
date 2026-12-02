"""机型目录：从 `curated_overlay.json` 单一事实源加载审校机型，映射角色、RCS、传感器与包线。

`roles.py` 回答的是“这是哪一类平台”（战斗机/预警机/无人机），一个类别覆盖
几十种机型，包线只能取交集；真实想定里用户点名的却是具体机型（“红方 2 架
歼-20”），而两型同属 fighter 也可能在雷达特征上差两个数量级。这一层补上
“机型”，让解析、校验与渲染能共用同一份事实。

**数值口径（决定了这张表怎么用）**

- `radar_rcs_m2` 是**迎头量级**的公开估计值，不是实测数据，也不区分姿态角。
  AFSIM 的 `radar_signature` 支持方位角分档，这里刻意只用单值：多分档需要
  每个机型一套表，维护成本远超当前收益。
- `radar_range_km` 是“对 1 m² 目标”的探测距离，对应 AFSIM 的
  `one_m2_detect_range`，不是“对任何目标都能看这么远”。实际发现距离约为
  `range × RCS^0.25`：200 km 的雷达看 0.005 m² 的目标只有约 53 km。
- 两个字段都允许为 `None`：留空表示沿用模板默认（80 nm 雷达、引擎默认签名），
  行为与加机型之前完全一致。
"""

from dataclasses import dataclass
from functools import lru_cache
import re

from afsim_lg.assets.compiler import load_curated_overlay

_SEPARATORS = frozenset({" ", "_", "-", "/", "\\"})
_SEP_PATTERN = r"[\s_\-/\\]?"


@dataclass(frozen=True)
class PlatformModel:
    """一种具体机型的固定属性。

    `role` 指向 `roles.py` 的角色 key：机型决定“具体是谁”，角色决定“归哪一类”，
    因此机型条目不重复描述域与必备装备的通用规则，只补角色给不出的东西。
    """

    key: str
    label: str
    # 需求或平台名里可能出现的写法；匹配前按边界与分隔符归一化
    aliases: tuple[str, ...]
    role: str
    # 迎头雷达特征（m^2）；None 表示沿用引擎默认（等效 1000 m^2）
    radar_rcs_m2: float | None = None
    # 对 1 m^2 目标的探测距离（km）；None 表示沿用模板默认 80 nm
    radar_range_km: float | None = None
    # 机型包线；None 表示沿用角色包线
    alt_m: tuple[float, float] | None = None
    speed_kts: tuple[float, float] | None = None
    # 机型固有传感器（不含火力：火力一律由需求决定，见 `_prune_equipment`）
    equipment: tuple[str, ...] = ()
    # 是否写进主线 7B 提示词；晋升经典装备设为 False，防止提示词膨胀
    in_prompt: bool = False


def _load_models() -> tuple[PlatformModel, ...]:
    """从 `curated_overlay.json` 构建内置审校机型表，避免双表维护漂移。"""
    entries = load_curated_overlay()
    models: list[PlatformModel] = []
    for item in entries:
        alt_raw = item.get("alt_m")
        speed_raw = item.get("speed_kts")
        models.append(
            PlatformModel(
                key=str(item["key"]).strip().lower(),
                label=str(item["label"]),
                aliases=tuple(str(alias) for alias in (item.get("aliases") or ())),
                role=str(item["role_key"]),
                radar_rcs_m2=item.get("radar_rcs_m2"),
                radar_range_km=item.get("radar_range_km"),
                alt_m=(float(alt_raw[0]), float(alt_raw[1])) if alt_raw else None,
                speed_kts=(float(speed_raw[0]), float(speed_raw[1])) if speed_raw else None,
                equipment=tuple(str(eq) for eq in (item.get("default_equipment") or ())),
                in_prompt=bool(item.get("in_prompt", False)),
            )
        )
    return tuple(models)


MODELS: tuple[PlatformModel, ...] = _load_models()
PROMPT_MODELS: tuple[PlatformModel, ...] = tuple(model for model in MODELS if model.in_prompt)
MODEL_BY_KEY = {model.key: model for model in MODELS}


def model_by_key(key: str | None) -> PlatformModel | None:
    """按 key 取机型；未知 key 返回 None。"""
    return MODEL_BY_KEY.get((key or "").strip().lower())


def _normalize(text: str) -> str:
    """去掉分隔符并转小写，让“歼-20 / 歼 20 / J-20”落到同一个键上。"""
    lowered = text.lower()
    for char in _SEPARATORS:
        lowered = lowered.replace(char, "")
    return lowered


def _is_ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


@lru_cache(maxsize=512)
def _alias_regex(alias: str) -> re.Pattern[str] | None:
    """编译带词边界且容忍分隔符的别名正则，避免 F-35C 误中 f35a。"""
    compact = _normalize(alias)
    if not compact:
        return None
    body = _SEP_PATTERN.join(re.escape(ch) for ch in compact)
    # 仅对 ASCII 字母数字加前后边界，保证中文语境紧邻量词/助词仍可命中
    head = r"(?<![A-Za-z0-9])" if _is_ascii_alnum(compact[0]) else ""
    tail = r"(?![A-Za-z0-9])" if _is_ascii_alnum(compact[-1]) else ""
    return re.compile(f"{head}{body}{tail}", re.IGNORECASE)


def _match_compact_with_boundaries(name: str, compact_name: str, orig_indices: list[int], key: str) -> bool:
    """无正则实现边界检查，满足 Pipeline 调用图禁用正则的 AST 门禁。"""
    check_head = _is_ascii_alnum(key[0])
    check_tail = _is_ascii_alnum(key[-1])
    start = 0
    while True:
        pos = compact_name.find(key, start)
        if pos < 0:
            return False
        head_idx = orig_indices[pos]
        tail_idx = orig_indices[pos + len(key) - 1]
        head_ok = not check_head or head_idx == 0 or not _is_ascii_alnum(name[head_idx - 1])
        tail_ok = not check_tail or tail_idx + 1 >= len(name) or not _is_ascii_alnum(name[tail_idx + 1])
        if head_ok and tail_ok:
            return True
        start = pos + 1


def model_by_name(name: str) -> PlatformModel | None:
    """按平台名里的机型片段认机型，例如 `blue_f35a_1` → F-35A。

    同一名字命中多个别名时取最长的一条：`j10c` 同时命中 `j10` 与 `j10c`，
    取长的才不会把歼-10C 认成歼-10；ASCII 别名强制词边界防止 `red_sub_2`
    被 `b-2` 误匹配。
    """
    chars: list[str] = []
    orig_indices: list[int] = []
    for idx, ch in enumerate(name.lower()):
        if ch in _SEPARATORS:
            continue
        chars.append(ch)
        orig_indices.append(idx)
    compact_name = "".join(chars)
    best: tuple[int, PlatformModel] | None = None
    for model in MODELS:
        for alias in model.aliases:
            key = _normalize(alias)
            if key and _match_compact_with_boundaries(name, compact_name, orig_indices, key):
                if best is None or len(key) > best[0]:
                    best = (len(key), model)
    return best[1] if best else None


def model_mentioned(requirement: str, model: PlatformModel) -> bool:
    """需求是否点名了这个机型（中英文写法都算，ASCII 型号严格卡词边界）。"""
    for alias in model.aliases:
        pattern = _alias_regex(alias)
        if pattern is not None and pattern.search(requirement):
            return True
    return False


def catalog_text(*, prompt_only: bool = False) -> str:
    """生成机型清单；主线 prompt 传入 `prompt_only=True` 仅保留原始 19 型防膨胀。"""
    items = PROMPT_MODELS if prompt_only else MODELS
    lines = []
    for model in items:
        parts = [f"- {model.key}（{model.label}）：role {model.role}"]
        if model.radar_rcs_m2 is not None:
            parts.append(f"迎头 RCS {model.radar_rcs_m2:g} m2")
        if model.radar_range_km is not None:
            parts.append(f"对 1 m2 目标探测 {model.radar_range_km:g} km")
        if model.alt_m:
            parts.append(f"高度 {model.alt_m[0]:g}-{model.alt_m[1]:g} m")
        if model.speed_kts:
            parts.append(f"速度 {model.speed_kts[0]:g}-{model.speed_kts[1]:g} kt")
        if model.equipment:
            parts.append("固有 " + "/".join(model.equipment))
        lines.append("，".join(parts))
    return "\n".join(lines)
