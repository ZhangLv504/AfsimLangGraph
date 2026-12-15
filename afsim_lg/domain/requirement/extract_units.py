"""单位事实抽取：确定性优先，模型单位抽取仅作显式可选增强。"""

import re

from afsim_lg.assets import default_catalog
from afsim_lg.constants import SIDE_WORDS
from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import (
    RequirementSpec,
    RequirementSpecPayload,
    SourceRef,
    UnitFact,
    UnitFactPayload,
)
from afsim_lg.domain.requirement.raw import (
    ROLE_COUNT_EXCLUDES,
    SIDE_TERMS,
    _MODEL_COUNT_PATTERNS,
    _ROLE_COUNT_PATTERNS,
    _side_before,
)
from afsim_lg.domain.requirement.vocab import COMMANDER_RE
from afsim_lg.laydown.platforms import MODELS, model_by_name
from afsim_lg.laydown.roles import (
    ROLES,
    alias_pattern,
    is_landmark_mention,
    role_by_key,
)
from afsim_lg.ports.model import ModelGateway, validate_structured


def _role_catalog() -> str:
    return "\n".join(
        f"- {role.key}: {role.label}（{'、'.join(role.aliases)}）"
        for role in ROLES
    )


REQUIREMENT_SPEC_SYSTEM = f"""你是需求事实抽取器。只输出 JSON，不解释。
把用户需求里明确提到的平台单位拆成 units；不要生成部署坐标、不要补默认值、不要推导编制总数。
units 必须按原文出现顺序输出；不同阵营、不同平台短语各占一项，不能合并或遗漏。

每个 unit 只输出两个字段：
- quote: 原文里一段连续文字，必须包含平台/型号词；有明确数量时也要包含数量词。
  没写数量就只引用平台词，例如“蓝方战斗机”。
- role_key: 从下面目录选；合成营/合成旅这类没有具体平台角色的编制写 battalion。

不要输出 side、count、per_unit、model_word 或字符位置；这些全部由代码从 quote 与原文解析。

示例：
- “红方 2 架战斗机…蓝方 1 架预警机…” → 两个 unit，quote 分别为“红方 2 架战斗机”“蓝方 1 架预警机”。
- “红方 2 架歼-20 和 2 架歼-16…” → 两个 unit，role_key 都是 fighter，quote 分别为“红方 2 架歼-20”“2 架歼-16”；不要给不相邻的第二项补“红方”。
- “红方 1 个地面雷达站” → role_key=radar_site，quote=“红方 1 个地面雷达站”。
- “1 个装甲营下辖 3 个坦克连，每连 3 辆坦克” → 只输出车辆 unit：role_key=tank、quote=“每连 3 辆坦克”。
- “红方 2 个坦克连，每连 3 辆” → 只输出 role_key=tank、quote=“每连 3 辆”。
- “红方 1 个合成营…” → role_key=battalion、quote=“红方 1 个合成营”。

角色目录：
{_role_catalog()}
"""

_NUMBER = r"[0-9]+|[一二两三四五六七八九十]+"
# 平台量词统一一处定义：座/处/栋是设施量词（“1 座机场”），同样是在数平台，
# 不能只让原文计数看见、单位事实看不见，也不能只在部分正则里补
_PLATFORM_CLASSIFIERS = r"架|艘|辆|台|部|门|颗|个|座|处|栋"
_COUNT_RE = re.compile(
    rf"(?P<number>{_NUMBER})\s*(?P<classifier>{_PLATFORM_CLASSIFIERS})"
)
_PER_UNIT_RE = re.compile(
    rf"每(?:个)?连\s*(?:装备|配属|编有|有)?\s*(?P<number>{_NUMBER})\s*(?:辆|门|台|部)"
)
_CN_DIGITS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _number(text: str) -> int:
    if text.isdigit():
        return int(text)
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0)
        return tens * 10 + ones
    return _CN_DIGITS.get(text, 0)


def _alias_match(quote: str, alias: str) -> re.Match | None:
    escaped = re.escape(alias)
    if (
        alias.endswith(("型", "式"))
        and len(alias) >= 2
        and alias[-2].isascii()
        and alias[-2].isalnum()
    ):
        prefix = re.escape(alias[:-1])
        suffix = re.escape(alias[-1])
        if alias[:-1].isascii():
            return re.search(
                rf"(?<![A-Za-z0-9-]){prefix}\s*{suffix}", quote, re.IGNORECASE
            )
        return re.search(rf"{prefix}\s*{suffix}", quote, re.IGNORECASE)
    if alias.isascii():
        pattern = rf"(?<![A-Za-z0-9-]){escaped}(?![A-Za-z0-9-])"
        return re.search(pattern, quote, re.IGNORECASE)
    # 混合中文与字母数字（如 轰-6K、歼-16D）需忽略大小写并锁住尾部 ASCII 边界
    if alias and alias[-1].isascii() and alias[-1].isalnum():
        return re.search(rf"{escaped}(?![A-Za-z0-9-])", quote, re.IGNORECASE)
    return re.search(escaped, quote, re.IGNORECASE)


def _longest_alias(quote: str, aliases) -> str | None:
    matches = [(len(alias), alias) for alias in aliases if _alias_match(quote, alias)]
    return max(matches)[1] if matches else None


_FACILITY_QUALIFIERS = ("指挥型", "指挥控制", "指挥中心", "地面型", "雷达站", "设施")
_CORPUS_TAIL_STOP_RE = re.compile(
    r"(?:在|从|向|往|于|与|和|、|，|。|；|;|配备|搭载|携带|挂载|执行|进行|实施|起飞|巡逻|飞行|航行|潜航|部署|接近|警戒|探测|发射|拦截|突防|编队|分|每)"
)
_QUOTE_LEAD_QTY_RE = re.compile(
    rf"^(?:红方|我方|蓝方|敌方|绿方|白方)?\s*(?:\d+|[一二两三四五六七八九十]+)\s*(?:{_PLATFORM_CLASSIFIERS})\s*"
)


def _is_facility_modifier(text: str, end: int) -> bool:
    """型号后紧跟指挥/设施词时属于设施定语（如 E-2D 指挥型），不是独立飞机。"""
    window = text[end : end + 8]
    return any(word in window for word in _FACILITY_QUALIFIERS)


def _mentioned_roles(quote: str) -> set[str]:
    matches: list[tuple[int, int, str]] = []
    for role in ROLES:
        for alias in role.aliases:
            match = _alias_match(quote, alias)
            if match:
                matches.append((match.start(), match.end(), role.key))
    for model in MODELS:
        for alias in model.aliases:
            match = _alias_match(quote, alias)
            if match and not _is_facility_modifier(quote, match.end()):
                matches.append((match.start(), match.end(), model.role))
    selected: list[tuple[int, int, str]] = []
    for start, end, role_key in sorted(matches, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(start < other_end and end > other_start for other_start, other_end, _ in selected):
            continue
        selected.append((start, end, role_key))
    return {role_key for _, _, role_key in selected}


def _corpus_model_after_quantity(tail: str) -> tuple[str, str] | None:
    """尝试把量词后的非内置型号短语（如“苏-57”）确定性解析为资产库角色。"""
    clipped = tail[:24]
    stop = _CORPUS_TAIL_STOP_RE.search(clipped)
    if stop:
        clipped = clipped[: stop.start()]
    full_prefix = clipped.strip()
    if not full_prefix:
        return None
    parts = full_prefix.split()
    candidates: list[str] = [full_prefix]
    if len(parts) >= 2:
        two_word = f"{parts[0]} {parts[1]}"
        if two_word not in candidates:
            candidates.append(two_word)
    if len(parts) >= 2 and parts[0] not in candidates:
        candidates.append(parts[0])
    catalog = default_catalog()
    for token in candidates:
        res = catalog.resolve(token)
        profile = res.profile
        if profile is None or profile.role_key_source not in {"direct", "approximate"}:
            continue
        role_key = profile.role_key
        if not role_key or role_by_key(role_key) is None:
            continue
        end = tail.find(token) + len(token)
        if _is_facility_modifier(tail, end):
            continue
        conflict = _mentioned_roles(tail[end : end + 8])
        if conflict - {role_key}:
            continue
        return token, role_key
    return None


def _role_words(quote: str, role_key: str) -> tuple[str, str | None]:
    if role_key == "sam_battalion":
        word = _longest_alias(quote, ("防空导弹营", "防空营"))
        if word is None:
            raise ValueError(f"quote 中没有防空营：{quote}")
        # 允许“红旗-9B防空导弹营”这类带 sam_site 型号前置修饰的编制短语
        if _mentioned_roles(quote) - {"sam_site"} != {role_key}:
            raise ValueError(f"sam_battalion quote 不得夹带其他平台角色：{quote}")
        return word, None
    if role_key == "battalion":
        word = _longest_alias(
            quote,
            ("合成营", "合成旅", "混编营", "装甲营", "防空营", "机步营", "营", "旅"),
        )
        if word is None:
            raise ValueError(f"quote 中没有营/旅建制：{quote}")
        if _mentioned_roles(quote):
            raise ValueError(f"battalion quote 不得夹带具体平台角色：{quote}")
        return word, None

    model_matches = [
        (len(alias), alias)
        for model in MODELS
        for alias in model.aliases
        if (m := _alias_match(quote, alias)) is not None
        and not _is_facility_modifier(quote, m.end())
    ]
    model_word = max(model_matches)[1] if model_matches else None
    if model_word is not None:
        model = model_by_name(model_word)
        if model is None or model.role != role_key:
            raise ValueError(f"型号“{model_word}”与角色 {role_key} 不对应")
        if _mentioned_roles(quote) != {role_key}:
            raise ValueError(f"quote 包含多个角色或角色与 {role_key} 不对应：{quote}")
        return model_word, model.key

    role = role_by_key(role_key)
    if role is None:
        raise ValueError(f"未知角色 key：{role_key}")
    word = _longest_alias(quote, role.aliases)
    if word is None:
        remainder = _QUOTE_LEAD_QTY_RE.sub("", quote).strip()
        if remainder:
            res = default_catalog().resolve(remainder)
            if (
                res.profile is not None
                and res.profile.role_key == role_key
                and all(
                    m == role_key
                    or (
                        (parent := role_by_key(m)) is not None
                        and role_key in parent.covers
                    )
                    for m in _mentioned_roles(quote)
                )
            ):
                return remainder, None
        raise ValueError(f"quote 中没有角色 {role_key} 的原文词：{quote}")
    if _mentioned_roles(quote) != {role_key}:
        raise ValueError(f"quote 包含多个角色或角色与 {role_key} 不对应：{quote}")
    return word, None


def _per_unit(quote: str, role_key: str) -> int | None:
    matches = list(_PER_UNIT_RE.finditer(quote))
    if not matches:
        if role_key not in {"battalion", "sam_battalion"} and "每连" in quote:
            raise ValueError(f"quote 有“每连”但无法解析每连数量：{quote}")
        return None
    if role_key in {"battalion", "sam_battalion"}:
        raise ValueError("battalion 是建制事实，不能把每连数量挂到建制上")
    values = {_number(match.group("number")) for match in matches}
    if len(values) != 1 or next(iter(values)) <= 0:
        raise ValueError(f"quote 包含多个或非正每连数量，请拆分：{quote}")
    return next(iter(values))


def _direct_count(quote: str, role_key: str) -> int | None:
    per_unit_matches = list(_PER_UNIT_RE.finditer(quote))
    if role_key not in {"battalion", "sam_battalion"} and re.search(
        r"[营连旅团]", quote
    ) and not re.search(r"[辆门台部]", quote):
        raise ValueError(f"编制短语不是平台数量事实：{quote}")
    matches = []
    for match in _COUNT_RE.finditer(quote):
        if any(match.start() < per.end() and match.end() > per.start() for per in per_unit_matches):
            continue
        if "每" in quote[max(0, match.start() - 2) : match.start()]:
            continue
        tail = quote[match.end() :]
        if role_key not in {"battalion", "sam_battalion"} and re.match(
            r"\s*(?:\S{0,6})?(?:营|连|旅|团|批)", tail
        ):
            continue
        matches.append(match)
    if per_unit_matches and matches:
        raise ValueError(f"同一 quote 同时含每连数量和直接数量，请拆分：{quote}")
    if per_unit_matches:
        return None
    if len(matches) > 1:
        raise ValueError(f"一个 quote 包含多个平台数量，请拆分：{quote}")
    if not matches:
        return None
    value = _number(matches[0].group("number"))
    if value <= 0:
        raise ValueError(f"平台数量必须为正：{quote}")
    return value


def _side_entry(
    raw: str, side: str, word: str, start: int, end: int
) -> tuple[str, SourceRef]:
    position = raw.find(word, start, end)
    if position < 0:
        raise ValueError(f"原文找不到阵营词：{word}")
    return side, SourceRef(quote=word, start=position, end=position + len(word))


def _sides(
    raw: str, quote: str, start: int, end: int, *, allow_adjacent: bool = False
) -> list[tuple[str, SourceRef]]:
    present = [(side, word) for word, side in SIDE_TERMS.items() if word in quote]
    unique_sides = {side for side, _ in present}
    if len(unique_sides) == 2:
        if "各" not in quote:
            raise ValueError(f"同一 quote 含两个阵营但没有“各”：{quote}")
        first: dict[str, str] = {}
        for side, word in present:
            first.setdefault(side, word)
        return [_side_entry(raw, side, word, start, end) for side, word in first.items()]
    if len(unique_sides) == 1:
        side, word = present[0]
        return [_side_entry(raw, side, word, start, end)]
    side_start = _last_side_start(raw, start)
    if side_start is None:
        raise ValueError(f"quote 没有侧别且前方没有阵营：{quote}")
    lead = raw[max(0, start - 4) : start]
    ambiguous = ("其中", "分别", "各") if allow_adjacent else ("另有", "其中", "分别", "各")
    if any(word in lead for word in ambiguous) or any(
        word in quote[:4] for word in ambiguous
    ):
        raise ValueError(f"quote 没有侧别且含歧义指代，不能继承：{quote}")
    segment: dict[str, str] = {}
    for word, side in SIDE_TERMS.items():
        if word in raw[side_start:end]:
            segment.setdefault(side, word)
    if len(segment) != 1:
        raise ValueError(f"quote 没有侧别且前方出现多个阵营，不能继承：{quote}")
    side, word = next(iter(segment.items()))
    return [_side_entry(raw, side, word, side_start, end)]


def _has_role_word(quote: str, role_key: str) -> bool:
    if role_key == "battalion":
        return any(word in quote for word in ("营", "旅"))
    role = role_by_key(role_key)
    if role and any(_alias_match(quote, alias) for alias in role.aliases):
        return True
    return any(
        model.role == role_key
        and any(_alias_match(quote, alias) for alias in model.aliases)
        for model in MODELS
    )


def _last_side_start(raw: str, before: int) -> int | None:
    sentence_start = max(raw.rfind(mark, 0, before) for mark in ("；", ";", "。"))
    candidates = [
        raw.rfind(word, sentence_start + 1, before)
        for word in SIDE_TERMS
    ]
    positions = [position for position in candidates if position >= 0]
    return max(positions) if positions else None


def _last_role_alias_start(raw: str, role_key: str, before: int) -> int | None:
    aliases = []
    role = role_by_key(role_key)
    if role:
        aliases.extend(role.aliases)
    aliases.extend(
        alias
        for model in MODELS
        if model.role == role_key
        for alias in model.aliases
    )
    positions = []
    for alias in aliases:
        match = _alias_match(raw[:before], alias)
        if match:
            positions.append(match.start())
    return max(positions) if positions else None


def _find_source(raw: str, quote: str, cursor: int) -> tuple[int, int] | None:
    if not quote:
        return None
    pattern = r"\s*".join(re.escape(char) for char in quote if not char.isspace())
    match = re.search(pattern, raw[cursor:])
    if match is None:
        return None
    start = cursor + match.start()
    return start, cursor + match.end()


def _mark_commanders(requirement: str, units: list[UnitFact]) -> list[UnitFact]:
    """按现行“负责指挥”口径标出指挥节点，并扩展来源覆盖指挥短语。"""
    marked = list(units)
    for match in COMMANDER_RE.finditer(requirement):
        side = _side_before(requirement, match.start())
        window = requirement[max(0, match.start() - 12) : match.start()]
        role = next(
            (
                item
                for item in ROLES
                for alias in item.aliases
                if not alias.isascii() and alias in window
            ),
            None,
        )
        candidates = [
            (index, unit)
            for index, unit in enumerate(marked)
            if (side is None or unit.side == side)
            and (role is None or unit.role_key == role.key)
        ]
        if not candidates:
            continue
        index, unit = candidates[0]
        ref = source_ref(
            requirement,
            min(unit.ref.start, match.start()),
            max(unit.ref.end, match.end()),
        )
        marked[index] = unit.model_copy(update={"commander": True, "ref": ref})
    return marked


def _corpus_asset_in_quote(quote: str, role_key: str, role_word: str) -> str | None:
    """从单位片段抽取出表外语料资产 key（Tier=corpus 且资产角色与声明一致或被其覆盖）。

    声明用通用角色（如 `satellite`）而资产细化角色为 `recon_satellite` 时经
    `covers` 认定一致——否则 Haiyang/Jilin 等点名卫星的确定性链接恒丢失（B-1）。
    """
    body = _QUOTE_LEAD_QTY_RE.sub("", quote).strip()
    if body.endswith(role_word):
        remainder = body[: -len(role_word)].strip()
        if remainder.endswith("型"):
            remainder = remainder[:-1].strip()
    else:
        remainder = body
    candidate = remainder or role_word
    if not candidate:
        return None
    # 点名常带载荷修饰词（“Haiyang 海洋卫星”），整串解析会 miss；
    # 依次尝试整串、首词、去掉尾部修饰词的余串，命中即按覆盖口径认定
    attempts = [candidate]
    parts = candidate.split()
    if len(parts) > 1:
        attempts.append(parts[0])
        attempts.append(" ".join(parts[:-1]))
    declared_role = role_by_key(role_key)
    for attempt in dict.fromkeys(attempts):
        profile = default_catalog().resolve(attempt).profile
        if profile is None or profile.tier != "corpus":
            continue
        if profile.role_key == role_key:
            return profile.key
        if declared_role is not None and profile.role_key in declared_role.covers:
            return profile.key
    return None


def _build_units(
    requirement: str, payloads: list[UnitFactPayload], *, allow_adjacent: bool = False
) -> list[UnitFact]:
    units: list[UnitFact] = []
    cursor = 0
    for item in payloads:
        quote = item.quote.strip()
        found = _find_source(requirement, quote, cursor)
        if found is None:
            for word in SIDE_TERMS:
                if quote.startswith(word):
                    trimmed = quote[len(word) :].lstrip()
                    found = _find_source(requirement, trimmed, cursor)
                    if found is not None:
                        quote = trimmed
                        break
        if found is None:
            role = role_by_key(item.role_key)
            aliases = list(role.aliases) if role else []
            aliases.extend(
                alias
                for model in MODELS
                if model.role == item.role_key
                for alias in model.aliases
            )
            for alias in sorted(set(aliases), key=len, reverse=True):
                if quote.endswith(alias):
                    trimmed = quote[: -len(alias)].rstrip()
                    found = _find_source(requirement, trimmed, cursor)
                    if found is not None:
                        quote = trimmed
                        break
        if found is None:
            raise ValueError(f"原文找不到后续单位片段：{quote}")
        start, end = found
        quote = requirement[start:end]
        if not _has_role_word(quote, item.role_key) and _PER_UNIT_RE.search(quote):
            role = role_by_key(item.role_key)
            aliases = list(role.aliases) if role else []
            aliases.extend(
                alias
                for model in MODELS
                if model.role == item.role_key
                for alias in model.aliases
            )
            after = requirement[end : end + 10]
            following = [(len(alias), alias) for alias in aliases if alias in after]
            if following:
                end += after.index(max(following)[1]) + len(max(following)[1])
                quote = requirement[start:end]
            role_start = _last_role_alias_start(requirement, item.role_key, start)
            if role_start is not None and not _has_role_word(quote, item.role_key):
                start = role_start
                quote = requirement[start:end]
                end = start + len(quote)
        generic_role_words = {
            ("radar_site", "雷达"): "雷达",
            ("fighter", "飞机"): "飞机",
            ("ew_aircraft", "干扰机"): "干扰机",
        }
        generic = next(
            (word for (role_key, suffix), word in generic_role_words.items() if item.role_key == role_key and quote.endswith(suffix)),
            None,
        )
        if generic is not None:
            role_word, model_key = generic, None
        else:
            role_word, model_key = _role_words(quote, item.role_key)
        count = _direct_count(quote, item.role_key)
        if (
            count is None
            and item.role_key in {
                "command_post", "radar_site", "ew_station", "comm_hub",
                "observation_post", "carrier", "destroyer", "awacs",
            }
            and re.search(
                rf"向\s*(?:红方|蓝方|我方|敌方|绿方|白方)?\s*{re.escape(quote)}[^，。；;\n]{{0,12}}(?:发送|通报)",
                requirement,
            )
        ):
            count = 1
        per_unit = _per_unit(quote, item.role_key)
        sides = _sides(requirement, quote, start, end, allow_adjacent=allow_adjacent)
        if not sides:
            raise ValueError(f"无法从原文确定单位阵营：{quote}")
        ref = source_ref(requirement, start, end)
        asset_key = (
            _corpus_asset_in_quote(quote, item.role_key, role_word)
            if model_key is None
            else None
        )
        for side, side_source in sides:
            units.append(
                UnitFact(
                    side=side,
                    role_key=item.role_key,
                    role_word=role_word,
                    count=count,
                    model_word=role_word if model_key else None,
                    model_key=model_key,
                    asset_key=asset_key,
                    per_unit=per_unit,
                    ref=ref,
                    side_ref=side_source,
                )
            )
        cursor = end
    for side in ("red", "blue", "green", "white"):
        words = [word for word, owner in SIDE_TERMS.items() if owner == side]
        hit = next((word for word in words if word in requirement), None)
        if hit and not any(unit.side == side for unit in units):
            raise ValueError(f"需求提到{hit}，但 units 里没有该阵营的平台")
    return _mark_commanders(requirement, units)


def extract_model_units(
    requirement: str, gateway: ModelGateway
) -> tuple[list[UnitFact], str]:
    """可选的模型单位增强；失败时最多重试三次。"""
    error = ""
    for _ in range(3):
        try:
            payload = gateway.structured(
                REQUIREMENT_SPEC_SYSTEM
                + (f"\n上一次抽取失败：{error}" if error else ""),
                requirement,
                schema=RequirementSpecPayload,
            )
            parsed = validate_structured(
                RequirementSpecPayload, payload, gateway=gateway
            )
            return _build_units(requirement, parsed.units), ""
        except ValueError as exc:
            error = str(exc)[:500]
    return [], error


def _deterministic_payloads(requirement: str) -> list[UnitFactPayload]:
    candidates: list[tuple[int, int, int, str, str]] = []
    for model, pattern in _MODEL_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            if _is_facility_modifier(requirement, match.end()):
                continue
            if re.match(r"\s*(?:防空导弹营|防空营|营|连|旅|团|批)", requirement[match.end() :]):
                continue
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            if not _side_before(requirement, match.start()):
                continue
            candidates.append((match.start(), match.end(), 3, model.role, match.group(0)))
    # 量词后直接出现非内置表型号（如“1 架苏-57”）时，由资产库确定性解析其角色
    qty_prefix_re = re.compile(
        rf"(\d+|[一二两三四五六七八九十]+)\s*(?:{_PLATFORM_CLASSIFIERS})\s*"
    )
    for match in qty_prefix_re.finditer(requirement):
        lead = requirement[max(0, match.start() - 3) : match.start()]
        if any(word in lead for word in ROLE_COUNT_EXCLUDES):
            continue
        if not _side_before(requirement, match.start()):
            continue
        tail = requirement[match.end() : match.end() + 32]
        hit = _corpus_model_after_quantity(tail)
        if hit is None:
            continue
        token, role_key = hit
        pos = tail.find(token)
        end = match.end() + pos + len(token)
        candidates.append(
            (match.start(), end, 2, role_key, requirement[match.start() : end])
        )
    for role_key, pattern in _ROLE_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            if role_key == "command_post" and "防空" in match.group(0):
                continue
            if role_key == "sam_site" and ("发射车" in match.group(0) or "发射器" in match.group(0)):
                continue
            if not _side_before(requirement, match.start()):
                continue
            if re.match(r"\s*(?:营|连|旅|团|批)", requirement[match.end() :]):
                continue
            candidates.append((match.start(), match.end(), 2, role_key, match.group(0)))
    for role in ROLES:
        aliases = [alias for alias in role.aliases if not alias.isascii()]
        if role.key == "airbase":
            # 重叠别名（“机场设施”含“机场”）按最长优先一次匹配完，短别名
            # 不再进长别名内部二次命中，否则地标判定看到的后缀会变成“设施起飞”
            alias_exprs = [f"(?P<alias>{alias_pattern(tuple(aliases)).pattern})"]
        else:
            alias_exprs = [f"(?P<alias>{re.escape(alias)})" for alias in aliases]
        for alias_expr in alias_exprs:
            pattern = re.compile(
                rf"(\d+|[一二两三四五六七八九十]+)\s*(?:{_PLATFORM_CLASSIFIERS})\s*"
                rf"(?P<gap>[\u4e00-\u9fa5]{{0,6}}?)" + alias_expr
            )
            for match in pattern.finditer(requirement):
                lead = requirement[max(0, match.start() - 3) : match.start()]
                if any(word in lead for word in ROLE_COUNT_EXCLUDES if word != "另"):
                    continue
                # 量词与角色词之间夹着另一个平台或并列连词时，数量属于前面那个平台：
                # 否则“2 架战斗机从机场起飞”会被拼成 role_key=airbase 的候选并在
                # _role_words 因 quote 同时含 fighter 与 airbase 抛错，整条需求硬失败
                gap = match.group("gap")
                if _mentioned_roles(gap) or re.search(r"[和与及]", gap):
                    continue
                alias_start = match.start("alias")
                if role.key == "airbase" and is_landmark_mention(
                    requirement, alias_start, match.end()
                ):
                    continue
                if role.key == "command_post" and "防空" in match.group(0):
                    continue
                if role.key == "sam_site" and (
                    "发射车" in match.group(0) or "发射器" in match.group(0)
                ):
                    continue
                if not _side_before(requirement, match.start()):
                    continue
                if re.match(r"\s*(?:营|连|旅|团|批)", requirement[match.end() :]):
                    continue
                candidates.append((match.start(), match.end(), 2, role.key, match.group(0)))
    side_pattern = r"(?:红方|我方|蓝方|敌方|绿方|白方)"
    for role in ROLES:
        aliases = [alias for alias in role.aliases if not alias.isascii()]
        if role.key == "airbase":
            alias_exprs = [f"(?:{alias_pattern(tuple(aliases)).pattern})"]
        else:
            alias_exprs = [re.escape(alias) for alias in aliases]
        for alias_expr in alias_exprs:
            pattern = re.compile(
                side_pattern + r"(?:与|和|、)" + side_pattern + r"各\s*"
                + rf"(\d+|[一二两三四五六七八九十]+)\s*(?:{_PLATFORM_CLASSIFIERS})\s*"
                + alias_expr
            )
            for match in pattern.finditer(requirement):
                candidates.append((match.start(), match.end(), 4, role.key, match.group(0)))
    for match in re.finditer(
        r"(\d+|[一二两三四五六七八九十]+)\s*个?\s*(合成营|合成旅|混编营|装甲营|防空营|机步营|炮兵营|营|旅)",
        requirement,
    ):
        if _side_before(requirement, match.start()):
            role_key = "sam_battalion" if "防空" in match.group(2) else "battalion"
            candidates.append((match.start(), match.end(), 2, role_key, match.group(0)))
    per_unit_matches = list(_PER_UNIT_RE.finditer(requirement))
    for match in per_unit_matches:
        role = role_at(requirement[match.end() : match.end() + 10], 10) or role_at(requirement, match.end())
        if role is not None:
            candidates.append((match.start(), match.end(), 1, role.key, match.group(0)))
    for match in re.finditer(r"(\d+|[一二两三四五六七八九十]+)\s*部\s*雷达(?!站)", requirement):
        if _side_before(requirement, match.start()):
            candidates.append((match.start(), match.end(), 2, "radar_site", match.group(0)))
    for word, role_key in (("飞机", "fighter"), ("干扰机", "ew_aircraft")):
        pattern = re.compile(
            rf"(\d+|[一二两三四五六七八九十]+)\s*(?:{_PLATFORM_CLASSIFIERS})\s*" + re.escape(word)
        )
        for match in pattern.finditer(requirement):
            if _side_before(requirement, match.start()):
                candidates.append((match.start(), match.end(), 2, role_key, match.group(0)))
    for role in ROLES:
        aliases = [
            alias
            for alias in role.aliases
            if not alias.isascii() and alias not in {"营", "连", "旅", "团", "批"}
        ]
        if role.key == "airbase":
            patterns = [alias_pattern(tuple(aliases))]
        else:
            patterns = [re.compile(re.escape(alias)) for alias in aliases]
        for pattern in patterns:
            for match in pattern.finditer(requirement):
                if re.match(r"\s*(?:营|连|旅|团|批)", requirement[match.end() :]):
                    continue
                if any(per.start() <= match.start() < per.end() for per in per_unit_matches):
                    continue
                if role.key == "airbase" and is_landmark_mention(
                    requirement, match.start(), match.end()
                ):
                    # “从机场起飞 / 飞往机场 / 在机场附近”是地标，不是要部署机场
                    continue
                lead = requirement[max(0, match.start() - 8) : match.start()]
                if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                    continue
                start = match.start()
                wider = requirement[max(0, start - 20) : start]
                counted_matches = list(_COUNT_RE.finditer(wider))
                counted = counted_matches[-1] if counted_matches else None
                if counted:
                    # 数量词与角色词之间不能夹着另一个平台或分隔标点，避免跨单位借用数量；
                    # 取最近的一个量词，“2 架战斗机、1 座机场”里的“1 座”才属于机场
                    gap = wider[counted.end() :]
                    if not _mentioned_roles(gap) and not re.search(
                        r"[，。；;、和与及]", gap
                    ):
                        start = max(0, start - 20) + counted.start()
                if _side_before(requirement, start):
                    candidates.append(
                        (start, match.end(), 0, role.key, requirement[start : match.end()])
                    )
    if any(priority == 1 for _, _, priority, _, _ in candidates):
        candidates = [item for item in candidates if item[3] != "battalion"]
    candidates.sort(key=lambda item: (item[0], -item[2], -(item[1] - item[0])))
    # 同一角色的相邻别名（如“卡车后勤运输车”）合并为单个单位，避免拆成两台
    merged: list[tuple[int, int, int, str, str]] = []
    for candidate in candidates:
        if merged:
            previous = merged[-1]
            gap = requirement[previous[1] : candidate[0]]
            if (
                candidate[3] == previous[3]
                and 0 <= candidate[0] - previous[1] <= 2
                and not _mentioned_roles(gap)
                and not re.search(r"[和与及、,，\d]", gap)
                and not _COUNT_RE.match(candidate[4])
            ):
                continue
        merged.append(candidate)
    candidates = merged
    kept: list[tuple[int, int, int, str, str]] = []
    for candidate in candidates:
        start, end, _, _, _ = candidate
        if any(start < other_end and end > other_start for other_start, other_end, _, _, _ in kept):
            continue
        kept.append(candidate)
    return [
        UnitFactPayload(quote=quote, role_key=role_key)
        for _, _, _, role_key, quote in sorted(kept, key=lambda item: item[0])
    ]


def extract_units(requirement: str) -> tuple[list[UnitFact], str]:
    """默认确定性抽取单位事实，不调用模型。"""
    try:
        return _build_units(requirement, _deterministic_payloads(requirement), allow_adjacent=True), ""
    except ValueError as exc:
        return [], str(exc)[:500]


def aggregate_unit_counts(
    spec: RequirementSpec,
) -> dict[tuple[str | None, str, str | None], int]:
    """按阵营、角色与型号汇总原文明确数量；未写数量不补 1。"""
    counts: dict[tuple[str | None, str, str | None], int] = {}
    for unit in spec.units:
        if unit.count is None:
            continue
        key = (unit.side, unit.role_key, unit.model_key)
        counts[key] = counts.get(key, 0) + unit.count
    return counts


_SUBSET_COUNT_RE = re.compile(
    rf"其中\s*(?P<number>{_NUMBER})\s*(?P<classifier>架|艘|辆|台|部|门|颗|个)"
)

# 量词只能与同类单位相加：架=空中、艘=水面/水下、辆/门/台/部=地面、颗=轨道。
# 「个」等通用量词不设限，按该阵营全部单位合计。
_CLASSIFIER_DOMAINS: dict[str, frozenset[str]] = {
    "架": frozenset({"air"}),
    "艘": frozenset({"surface", "subsurface"}),
    "辆": frozenset({"ground"}),
    "门": frozenset({"ground"}),
    "台": frozenset({"ground"}),
    "部": frozenset({"ground"}),
    "颗": frozenset({"space"}),
}


def _unit_domain(unit: UnitFact) -> str | None:
    """取单位所属领域；角色未知时返回 None（按“类别不明，不排除”处理）。"""
    role = role_by_key(unit.role_key or "")
    return role.domain if role is not None else None


def subset_count_conflicts(spec: RequirementSpec, requirement: str) -> list[dict]:
    """找出“共 N 架……其中 M 架”里子集大于同类总数的矛盾（S1-CON-03）。

    只判确定矛盾（M > 该阵营同类单位数量之和）：阵营按“其中”之前最近的阵营词
    归属，同类按量词对应的领域筛（架只算空中，艘只算水面/水下，颗只算轨道）。
    子集不大于总数、阵营归属不到、或该阵营没有数量事实时不判——缺事实不是矛盾。
    返回值只描述原文冲突，调用方只能披露，不得据此改数量。
    """
    conflicts: list[dict] = []
    for match in _SUBSET_COUNT_RE.finditer(requirement):
        subset = _number(match.group("number"))
        side = side_at(requirement, match.start())
        if side is None:
            continue
        classifier = match.group("classifier")
        allowed = _CLASSIFIER_DOMAINS.get(classifier)
        total = 0
        for unit in spec.units:
            if not unit.count or unit.side != side:
                continue
            domain = _unit_domain(unit)
            if allowed is not None and domain is not None and domain not in allowed:
                continue
            total += unit.count
        if total <= 0 or subset <= total:
            continue
        conflict = {
            "side": side,
            "side_label": SIDE_WORDS.get(side, "该方"),
            "classifier": classifier,
            "total": total,
            "subset": subset,
            "quote": match.group(0),
        }
        if conflict not in conflicts:
            conflicts.append(conflict)
    return conflicts
