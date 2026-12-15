"""装备规则：角色补齐、火力参数、装备裁剪与否定语义。"""

import re

from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.rules.geometry import (
    FIRE_WORDS,
    _clause_spans,
    _instance_points,
    _point_distance,
)
from afsim_lg.domain.rules.quantities import (
    _missile_quantity,
    _missile_quantity_from_spec,
    _side_before,
    _side_quantities,
    _side_quantities_from_spec,
    _weapon_range,
    _weapon_range_from_spec,
)
from afsim_lg.laydown.platforms import model_by_key, model_by_name, model_mentioned
from afsim_lg.laydown.render import (
    DEFAULT_ARM_RANGE_KM,
    DEFAULT_ATGM_RANGE_KM,
    DEFAULT_MORTAR_RANGE_KM,
    DEFAULT_SPAA_RANGE_KM,
    DEFAULT_TBM_RANGE_KM,
    artillery_table,
    default_fire_range_km,
    mortar_table,
    rocket_table,
    resolve_routes,
)
from afsim_lg.laydown.roles import ROLES, default_role_for, role_by_key, role_by_name, role_mentioned
from afsim_lg.laydown.roles import aam_policy_for
from afsim_lg.laydown.schema import ComponentRef, Laydown, PlatformSpec

# 需求词 → 必须具备的装备组合（命中任一即可）。验收要对着需求原文判，
# 不能只看由部署态反推的契约：那样渲染器写什么就验什么，恒真。
EQUIPMENT_WORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("雷达",), ("radar",)),
    (("光电", "红外"), ("eoir",)),
    (("侦察",), ("esm", "eoir")),
    (("干扰", "压制"), ("jammer",)),
    (("数据链", "通信", "组网", "共享"), ("comm",)),
    (("导弹", "火力", "打击", "交战", "发射"), ("aam", "sam", "atgm", "arm", "tbm")),
    (("反辐射", "反辐射导弹", "压制防空", "SEAD"), ("arm",)),
    (("弹道导弹", "战术弹道导弹", "TBM"), ("tbm",)),
    (("迫击炮",), ("mortar",)),
    (("自行高炮", "高射炮", "高炮", "防空炮"), ("spaa",)),
    (("反坦克导弹", "反坦克炮"), ("atgm",)),
)


# 雷达作用距离：“探测 80 公里”“作用距离 120 公里”
RADAR_RANGE_RE = re.compile(
    r"(?:探测|发现|作用|搜索)[^，。；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)


# 域与装备的物理约束：违反即视为模型臆造，不靠引擎兜底
DOMAIN_FORBIDDEN = {
    "subsurface": {
        "radar": "潜艇不挂雷达",
        "aam": "潜艇不挂空空导弹",
        "gun": "潜艇不挂直瞄火炮",
        "artillery": "潜艇不挂间瞄火炮",
        "rocket": "潜艇不挂火箭炮",
        "mortar": "潜艇不挂迫击炮",
        "spaa": "潜艇不挂高炮",
        "atgm": "潜艇不挂反坦克导弹",
        "arm": "潜艇不挂反辐射导弹",
        "tbm": "潜艇不挂弹道导弹",
    },
    "ground": {"aam": "地面平台不挂空空导弹", "arm": "地面平台不挂反辐射导弹"},
    "surface": {
        "aam": "水面平台不挂空空导弹",
        "arm": "水面平台不挂反辐射导弹",
        "tbm": "水面平台不挂弹道导弹",
        "mortar": "水面平台不挂迫击炮",
        "atgm": "水面平台不挂反坦克导弹",
    },
    "air": {
        "sam": "空中平台不挂地空导弹",
        "gun": "空中平台不挂直瞄火炮",
        "artillery": "空中平台不挂间瞄火炮",
        "rocket": "空中平台不挂火箭炮",
        "mortar": "空中平台不挂迫击炮",
        "spaa": "空中平台不挂高炮",
        # atgm 不在这里：武装直升机对地攻击挂的就是反坦克导弹，
        # 由 `_apply_fire_equipment` 只在“对地攻击”语义下补，其余情况会被需求裁剪
        "tbm": "空中平台不挂弹道导弹",
    },
}


# 只对“会改变场景性质”的装备做“需求未提及”约束。传感器（radar/eoir/esm）
# 属于机型常识，加严会误杀“战斗机默认带雷达”这类合理默认。
EQUIPMENT_TERMS = {
    "jammer": ("干扰", "压制", "电子战", "电子对抗"),
    # “迎击/拦截/抗击”同样表示要开火：战斗机默认挂弹后靠这几个词放行，
    # 否则“发现目标后迎击”会被当成“需求未提及武器”把默认 aam 裁掉
    "aam": (
        "导弹", "空空", "空对空", "火力", "打击", "攻击", "反击", "交战", "发射",
        "开火", "击落", "迎击", "拦截", "抗击",
    ),
    "sam": ("导弹", "地空", "防空", "火力", "打击", "攻击", "反击", "交战", "发射", "开火"),
    "rocket": ("火箭炮", "火箭弹", "齐射"),
    "arm": ("反辐射", "反辐射导弹", "压制防空", "雷达压制", "SEAD"),
    "tbm": ("弹道导弹", "战术弹道导弹", "TBM"),
    "mortar": ("迫击炮",),
    "spaa": ("自行高炮", "高炮", "高射炮", "防空炮"),
    "atgm": ("反坦克导弹", "反坦克炮", "反坦克", "对地攻击", "对地打击", "反装甲", "打坦克"),
}


# 显式点名空空导弹的写法。只有这些才允许突破角色的 never 档：
# “开火/交战”只说明要打仗，不能证明预警机真的挂了空空导弹。
# Spec 侧的写法是事实里的 phrase，legacy 侧直接匹配需求原文。
EXPLICIT_AAM_TERMS = ("空空导弹", "空对空导弹")
EXPLICIT_AAM_PHRASES = ("空空", "空对空", "空空导弹", "空对空导弹")


# 会真的开火的装备。直瞄火炮与导弹共用交战判定，但默认射程不同——
# 坦克主炮 3 km，导弹 12 km，混用会让“超出射程只验挂载”判错。
FIRE_EQUIPMENT = (
    "aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"
)


def _clear_unrequested_ranges(laydown: Laydown) -> None:
    """需求没写射程时清掉模型填的射程，让渲染与行为统一走弹种默认表。

    射程是场景事实：同一句“发现目标后迎击”，模型可能填 80、也可能填 200，
    两次运行的交战距离就完全不同。需求没写时由 `default_fire_range_km`
    按弹种给默认值，模型值只作为“被忽略”的证据留痕。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        if platform.weapon_range_km is None:
            continue
        if not set(FIRE_EQUIPMENT) & set(platform.equipment):
            continue
        previous = platform.weapon_range_km
        default = default_fire_range_km(platform.equipment)
        platform.weapon_range_km = None
        laydown.auto_notes.append(
            f"{platform.name} 需求未写射程，忽略模型给的 {previous:g} km，"
            f"按弹种默认 {default:g} km"
        )


def _role_aam_policy(platform: PlatformSpec) -> str:
    """平台的空空导弹许可档位。

    Args:
        platform: 待判平台；`role` 未知时按平台名兜底识别。

    Returns:
        `default`、`explicit` 或 `never`；未知角色为 `never`。
    """
    role = role_by_key(platform.role) or role_by_name(platform.name)
    return aam_policy_for(role.key if role is not None else platform.role)


def _drop_illegal_aam(
    platform: PlatformSpec, laydown: Laydown, *, explicit: bool
) -> None:
    """按角色策略移除 never 档平台上的 aam，并留痕。

    Args:
        platform: 待处理平台。
        laydown: 部署结构；`auto_notes` 就地追加。
        explicit: 需求是否显式点名“空空导弹/空对空导弹”；为真时保留并留痕，
            避免把用户明确要求的挂载静默删掉。
    """
    if "aam" not in platform.equipment or _role_aam_policy(platform) != "never":
        return
    if explicit:
        laydown.auto_notes.append(
            f"{platform.name} 的角色不允许空空导弹，但需求显式点名，按需求保留"
        )
        return
    platform.equipment.remove("aam")
    laydown.auto_notes.append(
        f"{platform.name} 的角色不允许空空导弹，已移除 aam"
    )


def _fire_range_km(platform: PlatformSpec) -> float:
    """平台的火力射程（km）：需求给了就用需求的，否则按弹种取默认值。"""
    if "tbm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_TBM_RANGE_KM, DEFAULT_TBM_RANGE_KM
        )
    if "arm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_ARM_RANGE_KM, DEFAULT_ARM_RANGE_KM
        )
    if "mortar" in platform.equipment:
        table = mortar_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or DEFAULT_MORTAR_RANGE_KM, table.max_km)
    if "spaa" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_SPAA_RANGE_KM, DEFAULT_SPAA_RANGE_KM
        )
    if "atgm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_ATGM_RANGE_KM, DEFAULT_ATGM_RANGE_KM
        )
    if "rocket" in platform.equipment:
        table = rocket_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if "artillery" in platform.equipment:
        table = artillery_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if platform.weapon_range_km:
        return platform.weapon_range_km
    return default_fire_range_km(platform.equipment)


# 对地攻击语义：武直/攻击机要挂反坦克导弹，而不是空空导弹
GROUND_ATTACK_RE = re.compile(r"对地|地面目标|反装甲|装甲目标|打坦克|攻击装甲|压制地面")


def _resolve_arm_mix(laydown: Laydown) -> None:
    """同平台同时挂反辐射导弹与常规导弹时只保留 arm。

    反辐射弹的导引头与引信自成一套，和 AAM/SAM 共用 `shooter` 脚本会按
    `FIRE_ITEMS` 顺序选中 AAM，结果是“拿空空弹打雷达站”。需求写反辐射时
    arm 才是主武器，其余弹种移除并留痕。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        if "arm" not in platform.equipment:
            continue
        dropped = [item for item in ("aam", "sam") if item in platform.equipment]
        for item in dropped:
            platform.equipment.remove(item)
        if dropped:
            laydown.auto_notes.append(
                f"{platform.name} 挂反辐射导弹，移除常规弹种 {'、'.join(dropped)}"
            )


def _resolve_indirect_mix(laydown: Laydown) -> None:
    """同一平台同时挂管式炮与火箭炮时，只保留角色对应的那一种。

    两族共用 `weapon arty` 实例名，且各有一套射表脚本；同时渲染会让同名
    类型出现两份火力块，`platform_type` 合并时互相覆盖。角色是需求侧的
    事实，按角色留一种并留痕，比让两份脚本抢目标诚实。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        if not {"artillery", "rocket"} <= set(platform.equipment):
            continue
        keep, drop = (
            ("rocket", "artillery")
            if platform.role == "mlrs"
            else ("artillery", "rocket")
        )
        platform.equipment.remove(drop)
        laydown.auto_notes.append(
            f"{platform.name} 同时挂了 artillery 与 rocket，"
            f"按角色保留 {keep}，移除 {drop}"
        )


def _apply_fire_equipment(laydown: Laydown, requirement: str) -> None:
    """需求要求火力却没挂武器时，按角色优先、域兜底补齐。

    模型经常只写“发射导弹”的文字、忘了给平台挂武器，反复重试也不改。
    “要打击就得有武器”是确定事实，按角色补齐比拒绝更可靠；角色缺省时再
    按域给 aam/sam（空中/地面水面）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if not any(word in requirement for word in FIRE_WORDS):
        return
    fire_sides: set[str] = set()
    for word in FIRE_WORDS:
        start = 0
        while True:
            pos = requirement.find(word, start)
            if pos < 0:
                break
            side = _side_before(requirement, pos)
            if side:
                fire_sides.add(side)
            start = pos + len(word)
    for platform in laydown.platforms:
        if fire_sides and platform.side not in fire_sides:
            continue
        # 已经挂火力的平台不再补：按平台判断而不是看全场景，
        # 否则对面坦克挂了一门炮就会让本方的直升机一架武器都补不上
        if set(FIRE_EQUIPMENT) & set(platform.equipment):
            continue
        # 直升机的对地攻击挂反坦克导弹：按域兜底会给成 aam（空空），打不到地面目标
        role = role_by_key(platform.role) or role_by_name(platform.name)
        if (
            role is not None
            and role.key == "helicopter"
            and GROUND_ATTACK_RE.search(requirement)
        ):
            if "atgm" not in platform.equipment:
                platform.equipment.append("atgm")
                laydown.auto_notes.append(
                    f"{platform.name} 是直升机且需求要求对地攻击，补齐 atgm"
                )
            continue
        # 角色已经说明该挂什么炮时优先按角色补：火箭炮补成 sam 会打错弹种
        item = (
            "arm"
            if "反辐射" in requirement and platform.domain == "air"
            else "tbm"
            if platform.role == "tbm_launcher"
            else "rocket"
            if platform.role == "mlrs"
            else "artillery"
            if platform.role == "spg"
            else "mortar"
            if platform.role == "mortar"
            else "spaa"
            if platform.role == "spaa"
            else "atgm"
            if platform.role == "atgm"
            else "gun"
            if platform.role in ("tank", "ifv")
            else "aam"
            if platform.domain == "air"
            else "sam"
            if platform.domain in ("ground", "surface")
            else None
        )
        if not item:
            continue
        # 与 Spec 入口保持同一套角色策略：never 档不补空空导弹
        if item == "aam" and _role_aam_policy(platform) == "never":
            laydown.auto_notes.append(
                f"{platform.name} 的角色不允许空空导弹，未补 aam"
            )
            continue
        platform.equipment.append(item)
        laydown.auto_notes.append(
            f"{platform.name} 需求要求火力，按角色/域补齐 {item}"
        )


def _apply_weapon_params(laydown: Laydown, requirement: str) -> None:
    """把需求里的“N 枚”“射程 N 公里”落到火力平台上。

    模型经常只挂火力、不管弹量与射程；这两项直接决定仿真行为，
    所以按需求确定性赋值并留痕，而不是等验收判失败。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    # 弹药参数只落导弹/反坦克导弹：直瞄的弹量与射程由角色默认值决定，
    # 拿“射程 80 公里”去改坦克主炮只会造出一个不真实的高射程炮
    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    range_km = _weapon_range(requirement)
    if not range_km:
        _clear_unrequested_ranges(laydown)
    if not fire:
        return
    quantity = _missile_quantity(requirement)
    demands = _side_quantities(requirement)
    if demands:
        # 按方写法优先：“红方 4 枚、蓝方 2 枚”不能互相覆盖；
        # 没写弹量的一方保持模型给的值，不拿别人的数字套
        for platform in fire:
            want = demands.get(platform.side)
            if want and platform.weapon_quantity != want:
                platform.weapon_quantity = want
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {want} 枚"
                )
    elif quantity:
        for platform in fire:
            if platform.weapon_quantity != quantity:
                platform.weapon_quantity = quantity
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {quantity} 枚"
                )
    if range_km:
        for platform in fire:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} 交战射程按需求设为 {range_km:g} km"
                )


def _apply_indirect_range(laydown: Laydown, range_km: float | None) -> None:
    """给间瞄火力定射程：需求写了用需求的，没写就按实际交战距离选表。

    管式炮与火箭炮是两套射表，射程带也不同（管式 2.5–30.7 km、火箭 2–52 km）。
    需求落在带外时由 `capability` 在解析前判掉；这里只处理“没写射程”的情况——
    用最近的敌方距离落进本族的某张表，并留痕，避免炮兵对着够不到的目标空等。

    Args:
        laydown: 部署结构，就地修改。
        range_km: 需求写明的射程；None 表示按距离推断。
    """
    families = (
        ("rocket", rocket_table, "火箭炮"),
        ("artillery", artillery_table, "间瞄"),
        ("mortar", mortar_table, "迫击炮"),
    )
    platforms = [
        (platform, picker, label)
        for item, picker, label in families
        for platform in laydown.platforms
        if item in platform.equipment
    ]
    if not platforms:
        return
    if range_km:
        for platform, _, label in platforms:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} {label}射程按需求设为 {range_km:g} km"
                )
        return
    points = _instance_points(laydown, resolve_routes(laydown))
    for platform, picker, _ in platforms:
        if platform.weapon_range_km:
            continue
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] == platform.side or second[0] == platform.side)
            ),
            default=None,
        )
        if nearest is None:
            continue
        table = picker(nearest)
        platform.weapon_range_km = table.max_km
        laydown.auto_notes.append(
            f"{platform.name} 未写射程，按最近敌方 {nearest:.0f} km 选 {table.label}"
            f"（{table.min_km:g}–{table.max_km:g} km）"
        )


def _upgrade_declared_roles(laydown: Laydown, requirement: str) -> None:
    """需求点名具体角色时，把只写了上位角色的平台升级过去。

    “侦察卫星”是“卫星”的具体化（`satellite.covers` 里就有 `recon_satellite`）。
    模型常只写 `role: satellite`，随后被语义检查判“需求提到侦察卫星但没有
    对应 role”——它每轮都这么写，重试三轮也过不去。需求既然点名了具体角色，
    就按需求升级，前提是该角色还没有平台认领、且上位角色只有一台候选。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    declared = {
        role.key
        for platform in laydown.platforms
        if (role := role_by_key(platform.role) or role_by_name(platform.name))
    }
    for role in ROLES:
        if role.key in declared or not role_mentioned(requirement, role):
            continue
        # 上位角色：它的 covers 里含这个具体角色（“卫星”被“侦察卫星”覆盖）
        parents = [
            other for other in ROLES if other.key in declared and role.key in other.covers
        ]
        if len(parents) != 1:
            continue
        candidates = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name))
            is parents[0]
        ]
        if len(candidates) != 1:
            continue
        candidates[0].role = role.key
        declared.discard(parents[0].key)
        declared.add(role.key)
        laydown.auto_notes.append(
            f"{candidates[0].name} 需求点名{role.label}，角色由 {parents[0].label} 升级"
        )


def _tle_identifier_tokens(orbit_tle: list[str]) -> set[str]:
    """两行根数里可当“标识符”的完整词元（小写）。

    按空白分词后做等值集合，不做跨字段拼接：两行 TLE 连起来去空白后，`B20`
    （`90037B` 尾部 + `20216…` 开头）、`37B`（`90037B` 片段）这类巧合子串
    都会命中，把正文里真正点名的型号静默清掉。第 1 行的星号与分类字母在
    标准写法里连写为 `20580U`；若被空格拆成 `20580 U`，相邻两段拼接后同样
    算标识，同时登记去掉分类字母的星号 `20580`。单字符词元（行号 `0`/`1`/`2`
    与分类字母 `U`）不可能是装备型号，不收入集合。
    """
    tokens: set[str] = set()
    for index, line in enumerate(orbit_tle):
        if not isinstance(line, str):
            continue
        parts = line.casefold().split()
        tokens.update(part for part in parts if len(part) >= 2)
        if index == 0 and len(parts) >= 2 and parts[0] == "1":
            satellite = parts[1]
            if satellite and satellite[-1].isalpha():
                tokens.add(satellite[:-1])
            if len(parts) >= 3 and len(parts[2]) == 1 and parts[2].isalpha():
                tokens.add(satellite + parts[2])
    return tokens


def _drop_tle_identifier_mention(laydown: Laydown, platform: PlatformSpec) -> None:
    """清掉“型号提及”其实就是本平台两行根数里的标识符的情形（如 `20580U`）。

    TLE 第 1 行的 `20580U` 是星号与国际编号，不是需求点名的装备型号。它在原文
    里确实出现（就在那两行根数内），因此能通过“型号必须在原文出现”的锚定，
    随后又必在机型/资产库里查不到，最终被记成一条 `DEFAULT_FALLBACK`——轨道
    参数明明全来自根数，报告却说“使用角色默认配置”，属误报降级。
    判定只用结构化字段：把提及与 TLE 行各自按空白切成词元后做大小写无感的
    等值比对，提及等于本平台 TLE 里的某个完整词元（或第 1 行被空格拆开的
    星号/分类字母组合）才算 TLE 标识（这里刻意不做标点归一与正则，规则层
    保持“可确定性复算、不碰原文”的约束）。

    Args:
        laydown: 部署结构，就地改 `auto_notes`。
        platform: 待检查的平台。
    """
    mention = (platform.model_mention or "").strip()
    if not mention or not platform.orbit_tle:
        return
    mention_key = "".join(mention.casefold().split())
    if not mention_key or mention_key not in _tle_identifier_tokens(platform.orbit_tle):
        return
    platform.model_mention = None
    _append_note_once(
        laydown,
        f"{platform.name} 按两行根数部署，型号提及「{mention}」是 TLE 标识，不作为点名型号",
    )


def _apply_models(laydown: Laydown, requirement: str) -> None:
    """按机型补角色、域、固有传感器与飞行包线。

    机型是比角色更具体的一层：需求写“歼-20”时，角色“战斗机”只能给出
    5000–13000 m 的通用包线，而歼-20 的升限是 18000 m；雷达特征与对 1 m²
    目标的探测距离更是角色完全给不出的。这一层必须在 `_apply_roles` **之前**
    跑，让角色从机型反推，而不是反过来覆盖机型。

    **需求没点名型号就一律不认**：7B 看到“无人机”会顺手填 `wl2`，等于给一条
    普通需求悄悄套上翼龙-2 的雷达特征与包线，实测能把一个通过的想定改成不通
    过。型号是需求侧的事实，只能由需求给出。

    key 不认识时按平台名兜底（`red_j20_1` → 歼-20）；都认不出就把未知 key
    丢掉并留痕，避免渲染层拿一个查不到的型号去拼类型名。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求，用于确认型号确实是用户点名的。
    """
    for platform in laydown.platforms:
        _drop_tle_identifier_mention(laydown, platform)
        model = model_by_key(platform.model) or model_by_name(platform.name)
        if model is None:
            if platform.model:
                raw_model = platform.model
                laydown.auto_notes.append(
                    f"{platform.name} 的机型「{raw_model}」不在机型目录里，已忽略"
                )
                laydown.record_default_fallback(
                    f"{platform.name} 型号「{raw_model}」不在审校机型目录中，"
                    f"已使用角色 {platform.role or platform.domain} 默认配置"
                )
                platform.model = None
            continue
        if not model_mentioned(requirement, model):
            laydown.auto_notes.append(
                f"{platform.name} 指向{model.label}，但需求未点名型号，按类别处理"
            )
            platform.model = None
            continue
        _apply_curated_model(laydown, platform, model)


def _infer_role(platform: PlatformSpec):
    role = role_by_key(platform.role) or role_by_name(platform.name)
    if role is not None or platform.domain != "air":
        return role
    if "jammer" in platform.equipment:
        return role_by_key("ew_aircraft")
    if any(token in platform.name.lower() for token in ("fighter", "plane")):
        return role_by_key("fighter")
    return None


def _apply_roles(laydown: Laydown) -> None:
    """按角色补齐域、必备装备与高度速度，并把纠偏写进 `auto_notes`。

    模型经常把反潜机写成潜艇、给预警机不挂雷达。角色是需求侧已知的事实，
    这里按 roles.py 的目录确定性纠正，比要求 7B 每次自己判断可靠。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        role = _infer_role(platform)
        if not role:
            raw_role = (platform.role or "").strip()
            if not raw_role and platform.equipment:
                continue
            mobile = len(platform.route) >= 2 or any(
                (point.speed_kts or 0.0) > 0.0 for point in platform.route
            )
            role = default_role_for(platform.domain, mobile=mobile)
            eq_text = "/".join(role.equipment) or "几何传感器"
            if raw_role:
                reason = (
                    f"{platform.name} 角色「{raw_role}」不在 {len(ROLES)} 种角色目录中，"
                    f"已按 {platform.domain} 域回退默认角色 {role.key}（装备 {eq_text}）"
                )
            else:
                reason = (
                    f"{platform.name} 未提供角色与装备，"
                    f"已按 {platform.domain} 域回退默认角色 {role.key}（装备 {eq_text}）"
                )
            laydown.record_default_fallback(reason)
            platform.role = role.key
        elif platform.role != role.key:
            laydown.auto_notes.append(
                f"{platform.name} 未提供有效角色，按名称/装备回填为 {role.key}"
            )
        platform.role = role.key
        if platform.domain != role.domain:
            laydown.auto_notes.append(
                f"{platform.name} 角色为{role.label}，域由 {platform.domain} 纠正为 {role.domain}"
            )
            platform.domain = role.domain
        for item in role.equipment:
            if item not in platform.equipment:
                platform.equipment.append(item)
                laydown.auto_notes.append(
                    f"{platform.name} 角色为{role.label}，补齐 {item}"
                )
        if not platform.route:
            continue
        point = platform.route[0]
        # 卫星没有飞行包线：高度由 orbit_alt_km 决定，route 的 alt_m/speed 只是
        # 星下点的地面属性，按飞机/舰船包线夹会把 561 km 夹成 0 m
        if platform.domain == "space":
            continue
        # 机型包线比角色包线具体（歼-20 升限 18000 m，fighter 角色只到 13000 m），
        # `_apply_models` 已经按机型夹过一次，这里不能再按角色往回夹
        model = model_by_key(platform.model)
        low_alt, high_alt = role.alt_m
        if not (model and model.alt_m):
            clamped_alt = min(max(point.alt_m, low_alt), high_alt)
            if clamped_alt != point.alt_m:
                laydown.auto_notes.append(
                    f"{platform.name} 高度 {point.alt_m:g} m 超出{role.label}包线，"
                    f"夹到 {clamped_alt:g} m"
                )
                point.alt_m = clamped_alt
        if point.speed_kts is not None and not (model and model.speed_kts):
            low_speed, high_speed = role.speed_kts
            clamped_speed = min(max(point.speed_kts, low_speed), high_speed)
            if clamped_speed != point.speed_kts:
                laydown.auto_notes.append(
                    f"{platform.name} 速度 {point.speed_kts:g} kt 超出{role.label}包线，"
                    f"夹到 {clamped_speed:g} kt"
                )
                point.speed_kts = clamped_speed


def _prune_space_equipment(platform: PlatformSpec, laydown: Laydown) -> None:
    """卫星装备裁剪（legacy/Spec 双轨共用）：保留 comm 并并入已链接资产的载荷族。

    传感器渲染固定为对地几何传感器抽象，但装备声明须如实反映资产载荷
    （B-1）；未链接资产时行为与旧版一致（仅保留 comm）。填充幂等。
    """
    allowed = {"comm"}
    asset_families: list[str] = []
    asset_key = getattr(platform, "asset_key", None)
    if asset_key:
        catalog = default_catalog()
        if asset_key in catalog:
            for sensor in catalog.get(asset_key).sensors or ():
                family = getattr(sensor, "family", None)
                if family in {"radar", "eoir", "esm", "jammer"} and family not in asset_families:
                    asset_families.append(family)
                    allowed.add(family)
    kept = [item for item in platform.equipment if str(item) in allowed]
    dropped = [str(item) for item in platform.equipment if str(item) not in allowed]
    added = [family for family in asset_families if family not in {str(i) for i in kept}]
    for family in added:
        kept.append(ComponentRef(family))
    if dropped or platform.commander or added:
        if dropped:
            laydown.auto_notes.append(
                f"{platform.name} 是卫星，非载荷装备 {'、'.join(dropped)} 已移除"
                "（传感器固定为对地几何传感器抽象）"
            )
        if added:
            laydown.auto_notes.append(
                f"{platform.name} 按链接资产 {asset_key} 的载荷声明装备"
                f"（{'、'.join(added)}，传感器仍为对地几何抽象）"
            )
        platform.equipment = kept
        platform.commander = False


def _prune_equipment(laydown: Laydown, requirement: str) -> None:
    """去掉与平台域矛盾、或需求没要求的武器/电子战装备。

    这类装备一旦留下就会改变场景性质（潜艇挂雷达、巡逻舰挂干扰机），
    与其让验收判失败，不如在解析层按事实纠正并留痕。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for platform in laydown.platforms:
        # v1 卫星传感器固定为对地几何传感器；comm 是类型里可正常渲染的组件，需保留
        if platform.domain == "space":
            _prune_space_equipment(platform, laydown)
            continue
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items():
            if item in platform.equipment:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name}（{platform.domain}）{reason}，已移除 {item}"
                )
        for item, terms in EQUIPMENT_TERMS.items():
            if item in platform.equipment and not any(
                word in requirement for word in terms
            ):
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 挂了需求未提及的 {item}，已移除"
                )
        # 与 Spec 入口一致：never 档平台不允许挂空空导弹
        _drop_illegal_aam(
            platform,
            laydown,
            explicit=any(term in requirement for term in EXPLICIT_AAM_TERMS),
        )


# 否定与限定：装备词之前出现这些说法时，语义是“不要”或“只要”
NEGATION_WORDS = ("不携带", "不带", "不挂", "不装", "不配", "不具备", "没有", "不含")


ONLY_WORDS = ("只携带", "只挂", "只装", "仅有", "只有")


# 否定/限定判定用的装备说法。比 EQUIPMENT_TERMS 细：传感器也要能被否定，
# 否则“不携带雷达”会被角色补齐逻辑原样加回来。
NEGATABLE_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("radar", ("雷达",)),
    ("eoir", ("光电", "红外")),
    ("esm", ("电子侦察", "侦察设备", "ESM")),
    ("comm", ("数据链", "通信", "电台")),
    ("jammer", ("干扰机", "干扰吊舱", "干扰设备", "电子战吊舱")),
    ("aam", ("空空导弹",)),
    ("sam", ("地空导弹", "防空导弹")),
    ("atgm", ("反坦克导弹",)),
    ("arm", ("反辐射导弹", "反辐射")),
    ("tbm", ("弹道导弹", "战术弹道导弹")),
    ("rocket", ("火箭炮", "火箭弹")),
    ("mortar", ("迫击炮",)),
    ("spaa", ("高炮", "高射炮")),
    ("gun", ("主炮", "航炮", "机关炮")),
    # 泛指“导弹”：同句没点名具体弹种时按整个导弹族处理
    ("missile", ("导弹",)),
)


MISSILE_FAMILY = frozenset({"aam", "sam", "atgm", "arm", "tbm"})


def _negatable_in(window: str) -> set[str]:
    """一段文字里提到的装备 key；泛指“导弹”时展开成整个导弹族。"""
    found: set[str] = set()
    generic = False
    for item, terms in NEGATABLE_TERMS:
        if not any(term in window for term in terms):
            continue
        if item == "missile":
            generic = True
        else:
            found.add(item)
    # “空空导弹”同时命中“导弹”：具体弹种更精确，不再展开整个导弹族
    if generic and not (found & MISSILE_FAMILY):
        found |= MISSILE_FAMILY
    return found


def _negation_rules(
    requirement: str,
) -> list[tuple[str | None, frozenset[str], frozenset[str]]]:
    """抽出需求里的否定与限定规则，按小句归因到阵营。

    只认“否定词 + 14 字内出现装备词”这一种写法，宁可漏检也不要误伤：
    “不具备反舰能力”没有装备词，不会被当成“不要反舰导弹”。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营或 None, 被否定的装备集合, 只保留的装备集合) 列表。
    """
    rules: list[tuple[str | None, frozenset[str], frozenset[str]]] = []
    for start, end in _clause_spans(requirement):
        clause = requirement[start:end]
        negated: set[str] = set()
        only: set[str] = set()
        for markers, bucket in ((NEGATION_WORDS, negated), (ONLY_WORDS, only)):
            for marker in markers:
                pos = clause.find(marker)
                while pos >= 0:
                    window_start = pos + len(marker)
                    bucket |= _negatable_in(clause[window_start : window_start + 14])
                    pos = clause.find(marker, pos + 1)
        if not negated and not only:
            continue
        rules.append((_side_before(requirement, end), frozenset(negated), frozenset(only)))
    return rules


def _apply_negations(laydown: Laydown, requirement: str) -> None:
    """按需求里的“不携带 X”“只携带 X”裁剪装备。

    角色补齐是“按角色给满”，否定语义是“用户明确不要”，两者冲突时以用户为准。
    这一步必须放在所有补装备的逻辑之后，否则补回来的装备会把用户的话覆盖掉。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    rules = _negation_rules(requirement)
    if not rules:
        return
    for platform in laydown.platforms:
        applicable = [rule for rule in rules if rule[0] is None or rule[0] == platform.side]
        if not applicable:
            continue
        negated = set().union(*(rule[1] for rule in applicable))
        only = set().union(*(rule[2] for rule in applicable))
        for item in list(platform.equipment):
            if item in negated:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求写明不携带 {item}，已从装备中移除"
                )
        if not only:
            continue
        # “只携带 X”只约束火力：传感器与通信是平台能飞能看的基础，不在携带范畴
        for item in list(platform.equipment):
            if item in FIRE_EQUIPMENT and item not in only:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求限定只携带 {'、'.join(sorted(only))}，"
                    f"已移除 {item}"
                )


def _resolve_tbm_mix(laydown: Laydown) -> None:
    """弹道导弹发射车只保留 `tbm`：同平台的防空/直瞄/间瞄火力都移除。

    7B 看到“导弹”会给发射车补 `sam`，于是类型名和武器块里同时出现两套
    火力；弹道导弹发射车在 v1 就是单一用途平台，保留一种并留痕。

    Args:
        laydown: 部署结构，就地修改。
    """
    other_fire = (
        "aam", "sam", "arm", "gun", "spaa", "atgm", "artillery", "rocket", "mortar"
    )
    for platform in laydown.platforms:
        if "tbm" not in platform.equipment:
            continue
        dropped = [item for item in other_fire if item in platform.equipment]
        for item in dropped:
            platform.equipment.remove(item)
        if dropped:
            laydown.auto_notes.append(
                f"{platform.name} 为弹道导弹发射车，移除其它火力 {'、'.join(dropped)}"
            )


def _append_note_once(laydown: Laydown, note: str) -> None:
    if note not in laydown.auto_notes:
        laydown.auto_notes.append(note)


def _apply_curated_model(laydown: Laydown, platform: PlatformSpec, model) -> None:
    """把 19 个内置审校机型的角色、域、固有装备与飞行包线落到平台。"""
    platform.model = model.key
    platform.asset_key = model.key
    if platform.role != model.role:
        laydown.auto_notes.append(
            f"{platform.name} 机型为{model.label}，role 由 "
            f"{platform.role or '空'} 纠正为 {model.role}"
        )
        platform.role = model.role
    role = role_by_key(model.role)
    if role and platform.domain != role.domain:
        laydown.auto_notes.append(
            f"{platform.name} 机型为{model.label}，域由 "
            f"{platform.domain} 纠正为 {role.domain}"
        )
        platform.domain = role.domain
    for item in model.equipment:
        if item not in platform.equipment:
            platform.equipment.append(item)
            laydown.auto_notes.append(
                f"{platform.name} 机型为{model.label}，补齐 {item}"
            )
    if not platform.route:
        return
    point = platform.route[0]
    if model.alt_m:
        low_alt, high_alt = model.alt_m
        clamped_alt = min(max(point.alt_m, low_alt), high_alt)
        if clamped_alt != point.alt_m:
            laydown.auto_notes.append(
                f"{platform.name} 高度 {point.alt_m:g} m 超出{model.label}包线，"
                f"夹到 {clamped_alt:g} m"
            )
            point.alt_m = clamped_alt
    if model.speed_kts and point.speed_kts is not None:
        low_speed, high_speed = model.speed_kts
        clamped_speed = min(max(point.speed_kts, low_speed), high_speed)
        if clamped_speed != point.speed_kts:
            laydown.auto_notes.append(
                f"{platform.name} 速度 {point.speed_kts:g} kt 超出{model.label}包线，"
                f"夹到 {clamped_speed:g} kt"
            )
            point.speed_kts = clamped_speed


# R3.2：装备归一化只读取 RequirementSpec；原文 helper 保留给未迁移模块与 legacy。
def _apply_models_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按单位事实与原文点名链接统一资产库，并纠正内置机型角色与包线。"""
    declared_models = {unit.model_key for unit in spec.units if unit.model_key}
    side_by_model: dict[str, set[str]] = {}
    unit_models_by_side_role: dict[tuple[str, str], set[str]] = {}
    unit_assets_by_side_role: dict[tuple[str, str], set[str]] = {}
    unit_assets_by_side: dict[str, set[str]] = {}
    for unit in spec.units:
        if unit.side and unit.model_key:
            side_by_model.setdefault(unit.model_key, set()).add(unit.side)
            if model_by_key(unit.model_key) is not None and unit.role_key:
                unit_models_by_side_role.setdefault((unit.side, unit.role_key), set()).add(
                    unit.model_key
                )
                unit_role = role_by_key(unit.role_key)
                if unit_role is not None:
                    for covered in unit_role.covers:
                        unit_models_by_side_role.setdefault((unit.side, covered), set()).add(
                            unit.model_key
                        )
        if unit.side and unit.asset_key:
            unit_assets_by_side_role.setdefault((unit.side, unit.role_key), set()).add(
                unit.asset_key
            )
            # 通用角色声明的资产同时登记到被覆盖角色下，recon 平台也能按角色找到（B-1）
            unit_role_obj = role_by_key(unit.role_key)
            if unit_role_obj is not None:
                for covered in unit_role_obj.covers:
                    unit_assets_by_side_role.setdefault((unit.side, covered), set()).add(
                        unit.asset_key
                    )
            unit_assets_by_side.setdefault(unit.side, set()).add(unit.asset_key)
    catalog = None
    for platform in laydown.platforms:
        _drop_tle_identifier_mention(laydown, platform)
        pending_model_fallback: str | None = None
        pending_mention_fallback: str | None = None
        pending_ambiguous_note: str | None = None
        model = model_by_key(platform.model) or model_by_name(platform.name)
        if model is None:
            if platform.model:
                raw_model = platform.model
                laydown.auto_notes.append(
                    f"{platform.name} 的机型「{raw_model}」不在机型目录里，已忽略"
                )
                pending_model_fallback = (
                    f"{platform.name} 型号「{raw_model}」不在审校机型目录中，"
                    f"已使用角色 {platform.role or platform.domain} 默认配置"
                )
                platform.model = None
        elif model.key not in declared_models:
            laydown.auto_notes.append(
                f"{platform.name} 指向{model.label}，但需求未点名型号，按类别处理"
            )
            platform.model = None
        elif (
            model.key in side_by_model
            and platform.side not in side_by_model[model.key]
        ):
            laydown.auto_notes.append(
                f"{platform.name} 错挂{model.label}（需求归属其它阵营），已清除错配型号"
            )
            platform.model = None
        else:
            _apply_curated_model(laydown, platform, model)
            continue

        if platform.asset_key is None and platform.model_mention:
            if catalog is None:
                catalog = default_catalog()
            resolution = catalog.resolve(platform.model_mention)
            profile = resolution.profile
            if profile is None and resolution.kind == "miss":
                # 裸数字提及兜底（B-5）：仅当 Spec 事实背书（declared 型号或
                # 同侧单位资产）且补“型”后唯一命中时才采纳，零原文访问
                mention_text = platform.model_mention.strip()
                if mention_text.isdigit():
                    retry = catalog.resolve(f"{mention_text}型")
                    if retry.profile is not None and (
                        retry.profile.key in declared_models
                        or retry.profile.key
                        in unit_assets_by_side.get(platform.side, ())
                    ):
                        resolution, profile = retry, retry.profile
            if profile is not None:
                role_obj = role_by_key(platform.role)
                effective_domain = role_obj.domain if role_obj is not None else platform.domain
                if effective_domain and profile.domain != effective_domain:
                    _append_note_once(
                        laydown,
                        f"{platform.name} 点名「{platform.model_mention}」指向资产 "
                        f"{profile.key}（{profile.domain}），与当前 {effective_domain} 域冲突，保持原平台",
                    )
                    continue
                if profile.tier == "curated":
                    if profile.key in declared_models or (
                        platform.role and platform.role == profile.role_key
                    ):
                        curated = model_by_key(profile.key)
                        if curated is not None:
                            _apply_curated_model(laydown, platform, curated)
                    continue
                platform.asset_key = profile.key
                if (
                    not platform.role
                    and profile.role_key
                    and profile.role_key_source in {"direct", "approximate"}
                ):
                    platform.role = profile.role_key
                _append_note_once(
                    laydown,
                    f"{platform.name} 按点名型号「{platform.model_mention}」链接到资产 "
                    f"{profile.key}（{resolution.kind}）",
                )
            elif resolution.kind == "ambiguous":
                preview = "、".join(resolution.candidates[:3])
                pending_ambiguous_note = (
                    f"{platform.name} 点名型号「{platform.model_mention}」存在多个候选"
                    f"（{preview}），保持角色模板"
                )
                pending_mention_fallback = (
                    f"{platform.name} 点名型号「{platform.model_mention}」未唯一匹配具体资产"
                    f"（ambiguous），已使用角色 {platform.role or platform.domain} 默认配置"
                )
            elif resolution.kind != "ambiguous":
                pending_mention_fallback = (
                    f"{platform.name} 点名型号「{platform.model_mention}」未匹配具体资产"
                    f"（{resolution.kind}），已使用角色 {platform.role or platform.domain} 默认配置"
                )

        if (
            platform.model is None
            and platform.asset_key is None
            and pending_ambiguous_note is None
            and platform.role
            and platform.side
        ):
            model_keys = set(unit_models_by_side_role.get((platform.side, platform.role)) or ())
            p_role = role_by_key(platform.role)
            if p_role is not None:
                for covered in p_role.covers:
                    model_keys.update(
                        unit_models_by_side_role.get((platform.side, covered)) or ()
                    )
            if len(model_keys) == 1:
                curated = model_by_key(next(iter(model_keys)))
                if curated is not None:
                    _apply_curated_model(laydown, platform, curated)
                    _append_note_once(
                        laydown,
                        f"{platform.name} 按需求单位事实回填审校机型 {curated.key}",
                    )
                    continue

        if platform.asset_key is None and platform.side:
            keys = unit_assets_by_side_role.get((platform.side, platform.role))
            if not keys and role_by_key(platform.role) is None:
                # 平台角色缺失/无效时（apply_models 先于 apply_roles）：同侧
                # 单位资产唯一时按侧回填，不依赖模型角色写得规范（B-1）；
                # 有效角色平台不走此兜底，避免同侧其它资产串台（B-2 守卫）
                side_assets = unit_assets_by_side.get(platform.side) or set()
                if len(side_assets) == 1:
                    keys = side_assets
            if keys and len(keys) == 1:
                if catalog is None:
                    catalog = default_catalog()
                candidate_key = next(iter(keys))
                if candidate_key in catalog:
                    profile = catalog.get(candidate_key)
                    role_obj = role_by_key(platform.role)
                    effective_domain = role_obj.domain if role_obj is not None else platform.domain
                    if profile.tier == "corpus" and (
                        not effective_domain or profile.domain == effective_domain
                    ):
                        platform.asset_key = profile.key
                        _append_note_once(
                            laydown,
                            f"{platform.name} 按需求单位事实链接到资产 {profile.key}",
                        )

        if (
            platform.asset_key is None
            and platform.side
            and pending_ambiguous_note is None
        ):
            side_keys = unit_assets_by_side.get(platform.side)
            if side_keys:
                if catalog is None:
                    catalog = default_catalog()
                used_keys = {
                    item.asset_key
                    for item in laydown.platforms
                    if item.side == platform.side and item.asset_key
                }
                role_obj = role_by_key(platform.role)
                effective_domain = (
                    role_obj.domain if role_obj is not None else platform.domain
                )
                norm_name = platform.name.lower().replace("_", "")
                matched_profiles = []
                for candidate_key in side_keys:
                    if candidate_key in used_keys or candidate_key not in catalog:
                        continue
                    profile = catalog.get(candidate_key)
                    if profile.tier != "corpus":
                        continue
                    if effective_domain and profile.domain != effective_domain:
                        continue
                    if (
                        role_obj is not None
                        and profile.role_key
                        and profile.role_key != role_obj.key
                        and profile.role_key not in role_obj.covers
                    ):
                        continue
                    tokens = [
                        tok
                        for tok in candidate_key.lower().split("_")
                        if len(tok) >= 4 and tok.isalpha()
                    ]
                    if any(tok in norm_name for tok in tokens):
                        matched_profiles.append(profile)
                if len(matched_profiles) == 1:
                    matched_profile = matched_profiles[0]
                    platform.asset_key = matched_profile.key
                    if (
                        not platform.role
                        and matched_profile.role_key
                        and matched_profile.role_key_source in {"direct", "approximate"}
                    ):
                        platform.role = matched_profile.role_key
                    _append_note_once(
                        laydown,
                        f"{platform.name} 按平台名特征词与需求单位事实链接到资产 {matched_profile.key}",
                    )

        if platform.model is None and platform.asset_key is None:
            if pending_ambiguous_note:
                _append_note_once(laydown, pending_ambiguous_note)
            if pending_model_fallback:
                laydown.record_default_fallback(pending_model_fallback)
            if pending_mention_fallback:
                laydown.record_default_fallback(pending_mention_fallback)


def _prune_equipment_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按装备事实裁剪域矛盾或需求未提及的武器与电子战装备。"""
    requested = {
        item
        for fact in spec.equipment
        if fact.polarity == "positive"
        for item in {fact.item, *fact.value.get("requested_items", [])}
    }
    for platform in laydown.platforms:
        if platform.domain == "space":
            _prune_space_equipment(platform, laydown)
            continue
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items():
            if item in platform.equipment:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name}（{platform.domain}）{reason}，已移除 {item}"
                )
        for item in EQUIPMENT_TERMS:
            if item in platform.equipment and item not in requested:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 挂了需求未提及的 {item}，已移除"
                )
        # 角色策略为 never 的平台不允许挂空空导弹：模型给预警机/轰炸机
        # 补 aam 属于臆造载机能力，除非需求显式点名“空空导弹”
        _drop_illegal_aam(
            platform,
            laydown,
            explicit=any(
                fact.polarity == "positive"
                and fact.item == "aam"
                and fact.value.get("phrase") in EXPLICIT_AAM_PHRASES
                for fact in spec.equipment
            ),
        )


def _apply_fire_equipment_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按火力事实及角色优先、域兜底补齐武器，保留原有归因与说明。"""
    fire_facts = [
        fact
        for fact in spec.equipment
        if fact.value.get("fire", False)
    ]
    if not fire_facts:
        return
    fire_sides = {fact.side for fact in fire_facts if fact.side}
    ground_attack = any(
        fact.polarity == "positive" and fact.value.get("ground_attack", False)
        for fact in spec.equipment
    )
    anti_radiation = any(
        fact.polarity == "positive" and fact.item == "arm" for fact in spec.equipment
    )
    for platform in laydown.platforms:
        if fire_sides and platform.side not in fire_sides:
            continue
        if set(FIRE_EQUIPMENT) & set(platform.equipment):
            continue
        role = role_by_key(platform.role) or role_by_name(platform.name)
        if (
            role is not None
            and role.key == "helicopter"
            and ground_attack
        ):
            if "atgm" not in platform.equipment:
                platform.equipment.append("atgm")
                laydown.auto_notes.append(
                    f"{platform.name} 是直升机且需求要求对地攻击，补齐 atgm"
                )
            continue
        item = (
            "arm"
            if anti_radiation and platform.domain == "air"
            else "tbm"
            if platform.role == "tbm_launcher"
            else "rocket"
            if platform.role == "mlrs"
            else "artillery"
            if platform.role == "spg"
            else "mortar"
            if platform.role == "mortar"
            else "spaa"
            if platform.role == "spaa"
            else "atgm"
            if platform.role == "atgm"
            else "gun"
            if platform.role in ("tank", "ifv")
            else "aam"
            if platform.domain == "air"
            else "sam"
            if platform.domain in ("ground", "surface")
            else None
        )
        if not item:
            continue
        # 角色策略为 never 时不补空空导弹：预警机/轰炸机/无人机上的“开火”
        # 只说明需求要打，不能据此给它们装空战武器。真要空战就让行为编译器
        # fail-closed，而不是造一个不存在的载机能力
        if item == "aam" and _role_aam_policy(platform) == "never":
            laydown.auto_notes.append(
                f"{platform.name} 的角色不允许空空导弹，未补 aam"
            )
            continue
        platform.equipment.append(item)
        laydown.auto_notes.append(
            f"{platform.name} 需求要求火力，按角色/域补齐 {item}"
        )


def _apply_negations_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按装备事实的否定与唯一限定裁剪平台装备。"""
    for platform in laydown.platforms:
        applicable = [
            fact
            for fact in spec.equipment
            if fact.side is None or fact.side == platform.side
        ]
        if not applicable:
            continue
        negated = {
            fact.item for fact in applicable if fact.polarity == "negative"
        }
        only = {fact.item for fact in applicable if fact.polarity == "only"}
        for item in list(platform.equipment):
            if item in negated:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求写明不携带 {item}，已从装备中移除"
                )
        if not only:
            continue
        for item in list(platform.equipment):
            if item in FIRE_EQUIPMENT and item not in only:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求限定只携带 {'、'.join(sorted(only))}，"
                    f"已移除 {item}"
                )


def _apply_weapon_params_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按武器参数事实落地弹量与射程，保持按方优先和默认值口径。"""
    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    # 需求没写射程时先清掉模型值：即使本函数没有导弹平台可处理（只有炮/间瞄），
    # 也不能让模型填的数字留在 Laydown 里影响渲染与行为
    range_km = _weapon_range_from_spec(spec)
    if not range_km:
        _clear_unrequested_ranges(laydown)
    if not fire:
        return
    quantity = _missile_quantity_from_spec(spec)
    demands = _side_quantities_from_spec(spec)
    if demands:
        for platform in fire:
            want = demands.get(platform.side)
            if want and platform.weapon_quantity != want:
                platform.weapon_quantity = want
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {want} 枚"
                )
    elif quantity:
        for platform in fire:
            if platform.weapon_quantity != quantity:
                platform.weapon_quantity = quantity
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {quantity} 枚"
                )
    if range_km:
        for platform in fire:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} 交战射程按需求设为 {range_km:g} km"
                )


def _apply_indirect_range_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按武器参数事实或最近敌方距离为间瞄火力选射程。"""
    range_km = _weapon_range_from_spec(spec)
    families = (
        ("rocket", rocket_table, "火箭炮"),
        ("artillery", artillery_table, "间瞄"),
        ("mortar", mortar_table, "迫击炮"),
    )
    platforms = [
        (platform, picker, label)
        for item, picker, label in families
        for platform in laydown.platforms
        if item in platform.equipment
    ]
    if not platforms:
        return
    if range_km:
        for platform, _, label in platforms:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} {label}射程按需求设为 {range_km:g} km"
                )
        return
    points = _instance_points(laydown, resolve_routes(laydown))
    for platform, picker, _ in platforms:
        if platform.weapon_range_km:
            continue
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] == platform.side or second[0] == platform.side)
            ),
            default=None,
        )
        if nearest is None:
            continue
        table = picker(nearest)
        platform.weapon_range_km = table.max_km
        laydown.auto_notes.append(
            f"{platform.name} 未写射程，按最近敌方 {nearest:.0f} km 选 {table.label}"
            f"（{table.min_km:g}–{table.max_km:g} km）"
        )


def _upgrade_declared_roles_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按单位事实点名的具体角色升级唯一的上位角色平台。"""
    declared = {
        role.key
        for platform in laydown.platforms
        if (role := role_by_key(platform.role) or role_by_name(platform.name))
    }
    mentioned = {unit.role_key for unit in spec.units}
    for role in ROLES:
        if role.key in declared or role.key not in mentioned:
            continue
        parents = [
            other for other in ROLES if other.key in declared and role.key in other.covers
        ]
        if len(parents) != 1:
            continue
        candidates = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name))
            is parents[0]
        ]
        if len(candidates) != 1:
            continue
        candidates[0].role = role.key
        declared.discard(parents[0].key)
        declared.add(role.key)
        laydown.auto_notes.append(
            f"{candidates[0].name} 需求点名{role.label}，角色由 {parents[0].label} 升级"
        )
