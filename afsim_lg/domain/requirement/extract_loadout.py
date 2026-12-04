"""装备、武器参数与传感参数事实抽取。"""

import re

from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import (
    EquipmentFact,
    SensingFact,
    WeaponModelFact,
    WeaponParamFact,
)
from afsim_lg.domain.requirement.raw import (
    CN_NUMBERS,
    EQUIPMENT_TERMS,
    EQUIPMENT_WORDS,
    FIRE_WORDS,
    MISSILE_QTY_RE,
    NEGATION_WORDS,
    NEGATABLE_TERMS,
    ONLY_WORDS,
    RADAR_RANGE_RE,
    SIDE_TERMS,
    WEAPON_RANGE_RE,
    _clause_spans,
    _negatable_in,
)
from afsim_lg.domain.requirement.vocab import GROUND_ATTACK_RE

_SIDE_BY_WORD = dict(SIDE_TERMS)


def _fact_side(raw: str, position: int, fallback: str | None) -> str | None:
    ref = side_ref(raw, position)
    return _SIDE_BY_WORD.get(ref.quote) if ref is not None else fallback


def _number(raw: str) -> int:
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw, 0)


def _negated_fire_position(clause: str, position: int) -> bool:
    return any(
        marker in clause[max(0, position - 6) : position]
        for marker in ("不参与", "不进行", "不实施", "不执行", "不展开")
    )


_PLATFORM_NOUNS: tuple[str, ...] = (
    "攻击型核潜艇",
    "攻击核潜艇",
    "两栖攻击舰",
    "攻击机",
    "强击机",
    "侦察车",
)


def _mask_platform_nouns(clause: str) -> str:
    """屏蔽平台型号名词里的“攻击/侦察”，等长替换以保留后续位置偏移量。"""
    masked = clause
    for phrase in _PLATFORM_NOUNS:
        if phrase in masked:
            # 替换整个词为等长空格，防止“攻击/侦察”误触发火力或传感器事实
            masked = masked.replace(phrase, " " * len(phrase))
    return masked


def extract_equipment(raw: str) -> list[EquipmentFact]:
    """抽取装备肯定、否定与唯一限定。"""
    facts: list[EquipmentFact] = []
    for start, end in _clause_spans(raw):
        clause = raw[start:end]
        masked_clause = _mask_platform_nouns(clause)
        side = side_at(raw, end)
        role = role_at(raw, end)
        requested_items = sorted(
            item
            for item, terms in EQUIPMENT_TERMS.items()
            if any(term in masked_clause for term in terms)
        )
        ground_attack = bool(GROUND_ATTACK_RE.search(masked_clause))
        fire = any(word in masked_clause for word in FIRE_WORDS)
        for markers, polarity in ((NEGATION_WORDS, "negative"), (ONLY_WORDS, "only")):
            for marker in markers:
                position = clause.find(marker)
                while position >= 0:
                    window = clause[position + len(marker) : position + len(marker) + 14]
                    for item in sorted(_negatable_in(window)):
                        match_start = start + position
                        match_end = min(end, start + position + len(marker) + len(window))
                        facts.append(
                            EquipmentFact(
                                side=side,
                                role_key=role.key if role else None,
                                item=item,
                                polarity=polarity,
                                value={"fire": fire},
                                ref=source_ref(raw, match_start, match_end),
                                side_ref=side_ref(raw, match_start),
                            )
                        )
                    position = clause.find(marker, position + 1)
        for terms, items in EQUIPMENT_WORDS:
            position = next(
                (masked_clause.find(term) for term in terms if term in masked_clause),
                -1,
            )
            if position < 0:
                continue
            if any(
                fact.ref.start <= start + position < fact.ref.end
                and fact.polarity in {"negative", "only"}
                for fact in facts
            ):
                continue
            if len(items) > 1 and set(items) <= {"aam", "sam", "atgm", "arm", "tbm"}:
                if _negated_fire_position(masked_clause, position):
                    continue
                item = "fire"
            elif set(items) == {"esm", "eoir"}:
                item = "esm_or_eoir"
            else:
                item = items[0]
            term = next(term for term in terms if term in masked_clause)
            # “雷达卫星”是天基平台角色词，不应拆出对地面/机载雷达的额外装备要求
            if (
                item == "radar"
                and term == "雷达"
                and masked_clause[position + len(term) :].lstrip().startswith("卫星")
            ):
                continue
            facts.append(
                EquipmentFact(
                    side=_fact_side(raw, start + position, side),
                    role_key=role.key if role else None,
                    item=item,
                    polarity="positive",
                    value={
                        "requested_items": requested_items,
                        "ground_attack": ground_attack,
                        "fire": fire,
                        "phrase": term,
                        "fire_position": start + position if fire else None,
                    },
                    ref=(
                        source_ref(raw, start, end)
                        if item == "fire"
                        else source_ref(raw, start + position, start + position + len(term))
                    ),
                    side_ref=side_ref(raw, start + position),
                )
            )
        generic_fire = {
            "导弹", "火力", "打击", "攻击", "反击", "交战", "发射", "开火", "击落",
            "迎击", "拦截", "抗击",
        }
        for item, terms in EQUIPMENT_TERMS.items():
            if any(fact.item == item and fact.polarity == "positive" for fact in facts):
                continue
            term = next(
                (
                    candidate
                    for candidate in terms
                    if candidate in masked_clause
                    and not (item in {"aam", "sam"} and candidate in generic_fire)
                ),
                None,
            )
            if term is None:
                continue
            position = masked_clause.find(term)
            # “雷达卫星”是天基平台角色词，不应拆出对地面/机载雷达的额外装备要求
            if (
                term == "雷达"
                and masked_clause[position + len(term) :].lstrip().startswith("卫星")
            ):
                continue
            absolute = start + position
            if any(
                fact.ref.start <= absolute < fact.ref.end
                and fact.polarity in {"negative", "only"}
                for fact in facts
            ):
                continue
            facts.append(
                EquipmentFact(
                    side=_fact_side(raw, absolute, side),
                    role_key=role.key if role else None,
                    item=item,
                    polarity="positive",
                    value={
                        "requested_items": requested_items,
                        "ground_attack": ground_attack,
                        "fire": fire,
                        "phrase": term,
                        "fire_position": absolute if fire else None,
                    },
                    ref=source_ref(raw, absolute, absolute + len(term)),
                    side_ref=side_ref(raw, absolute),
                )
            )
        if not any(
            fact.item == "fire"
            and fact.polarity == "positive"
            and start <= fact.ref.start < end
            for fact in facts
        ):
            term = next((word for word in FIRE_WORDS if word in masked_clause), None)
            if term:
                position = masked_clause.find(term)
                absolute = start + position
                if _negated_fire_position(clause, position):
                    facts.append(
                        EquipmentFact(
                            side=side,
                            role_key=role.key if role else None,
                            item="fire",
                            polarity="negative",
                            value={"fire": True},
                            ref=source_ref(raw, start, end),
                            side_ref=side_ref(raw, absolute),
                        )
                    )
                    continue
                if any(
                    fact.ref.start <= absolute < fact.ref.end
                    and fact.polarity in {"negative", "only"}
                    for fact in facts
                ):
                    continue
                facts.append(
                    EquipmentFact(
                        side=_fact_side(raw, absolute, side),
                        role_key=role.key if role else None,
                        item="fire",
                        polarity="positive",
                        value={
                            "requested_items": requested_items,
                            "ground_attack": ground_attack,
                            "fire": True,
                            "phrase": term,
                            "fire_position": absolute,
                        },
                        ref=source_ref(raw, start, end),
                        side_ref=side_ref(raw, absolute),
                    )
                )
    return facts


def _weapon_family(role_key: str | None) -> str | None:
    """从 `weapon_aam` 这类角色键取武器族；不是武器角色时返回 None。

    语料的 `role_key` 常为空，真正的角色 id 落在 `role_id`，调用方两者都传。
    """
    if not role_key or not role_key.startswith("weapon_"):
        return None
    family = role_key[len("weapon_") :]
    return family or None


_PLATFORM_SUFFIX_RE = re.compile(
    r"^\s*(?:防空阵地|防空系统|防空导弹营|防空营|反导系统|发射车|雷达站|指挥所|战车|步战车|坦克|潜艇|驱逐舰|护卫舰|航母|航空母舰|卫星)"
)


def extract_weapon_models(raw: str, *, units: list | None = None) -> list[WeaponModelFact]:
    """抽取需求点名的武器型号，供渲染层查表绑定导引头参数。

    只认资产库里的完整型号别名；泛称（“空空导弹”）与歧义别名由
    `WeaponCatalog.mentions` 直接拒绝，不产生事实；已被单位事实认领为
    平台/阵地型号（如 `1 个 HQ-22 防空阵地`）的跨度也不重复算作武器型号。
    """
    from afsim_lg.assets import default_weapon_catalog

    catalog = default_weapon_catalog()
    if not len(catalog):
        return []
    hits = catalog.mentions(raw)
    if not hits:
        return []
    if units is None:
        from afsim_lg.domain.requirement.extract_units import extract_units

        units, _ = extract_units(raw)
    unit_spans = [(unit.ref.start, unit.ref.end) for unit in units]
    facts: list[WeaponModelFact] = []
    for weapon, quote, start, end in hits:
        if any(u_start <= start and end <= u_end for u_start, u_end in unit_spans):
            continue
        if _PLATFORM_SUFFIX_RE.match(raw[end : end + 10]):
            continue
        family = _weapon_family(weapon.role_id or weapon.role_key)
        if family is None:
            continue
        role = role_at(raw, start)
        facts.append(
            WeaponModelFact(
                ref=source_ref(raw, start, end),
                side=side_at(raw, start),
                side_ref=side_ref(raw, start),
                role_key=role.key if role is not None else None,
                weapon_key=weapon.key,
                weapon_family=family,
                label=weapon.label,
            )
        )
    return facts


def extract_weapon_params(raw: str) -> list[WeaponParamFact]:
    """抽取弹量、射程、弹匣深度与装填增量。"""
    facts: list[WeaponParamFact] = []
    for match in MISSILE_QTY_RE.finditer(raw):
        facts.append(
            WeaponParamFact(
                side=side_at(raw, match.start()),
                kind="quantity",
                value=_number(match.group(1)),
                unit="枚",
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for match in WEAPON_RANGE_RE.finditer(raw):
        value = float(match.group(1) or match.group(2))
        facts.append(
            WeaponParamFact(
                side=side_at(raw, match.start()),
                kind="range_km",
                value=value,
                unit="km",
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for pattern, kind, unit in (
        (re.compile(r"每(?:轮|次)\s*(?:发射\s*)?(\d+|[一二两三四五六七八九十]+)\s*枚"), "magazine_depth", "枚"),
        (re.compile(r"每次\s*装填\s*(\d+|[一二两三四五六七八九十]+)\s*枚"), "reload_increment", "枚"),
    ):
        for match in pattern.finditer(raw):
            facts.append(
                WeaponParamFact(
                    side=side_at(raw, match.start()),
                    kind=kind,
                    value=_number(match.group(1)),
                    unit=unit,
                    ref=source_ref(raw, match.start(), match.end()),
                    side_ref=side_ref(raw, match.start()),
                )
            )
    return facts


def extract_sensing(raw: str) -> list[SensingFact]:
    """抽取雷达探测距离；频率只在需求显式给出时记录。"""
    facts: list[SensingFact] = []
    for match in RADAR_RANGE_RE.finditer(raw):
        facts.append(
            SensingFact(
                kind="radar_range_km",
                value=float(match.group(1)),
                unit="km",
                ref=source_ref(raw, match.start(), match.end()),
            )
        )
    for match in re.finditer(r"(?:雷达)?频率\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)\s*(MHz|GHz|兆赫)", raw, re.IGNORECASE):
        value = float(match.group(1))
        if match.group(2).lower() == "ghz":
            value *= 1000
        facts.append(
            SensingFact(
                kind="radar_frequency_mhz",
                value=value,
                unit="MHz",
                ref=source_ref(raw, match.start(), match.end()),
            )
        )
    return facts
