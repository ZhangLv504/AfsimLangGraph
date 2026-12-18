"""平台角色目录：把“预警机 / 反潜机 / 驱逐舰”映射成域、装备与飞行包线。

模型只负责把需求拆成平台，但“反潜机属于空中平台”“预警机必须有雷达”
这类常识不该让它每次重新判断——7B 在这上面并不可靠（实测把反潜机写成
潜艇、给潜艇挂雷达）。把常识做成表，解析后按角色确定性地补齐与纠偏，
prompt、校验与渲染就共用同一份定义。

未来要接可视化界面时，这张表也可以直接变成“可拖拽机型库”。
"""

import re
from dataclasses import dataclass

from afsim_lg.constants import SIDE_TERMS


@dataclass(frozen=True)
class Role:
    """一种平台角色的固定属性。"""

    key: str
    label: str
    # 需求或平台名里可能出现的写法，用于识别；英文写法按整词匹配
    aliases: tuple[str, ...]
    domain: str
    # 该角色的必备装备，缺失时由解析层补齐
    equipment: tuple[str, ...]
    # 典型飞行包线，超出时按边界夹取
    alt_m: tuple[float, float]
    speed_kts: tuple[float, float]
    # 角色专属 mover；为空时按 domain 取默认。直升机与固定站点靠它区分
    mover: str | None = None
    # 上位角色：列出的具体角色也能满足本角色（侦察卫星也是卫星）。
    # 别名有包含关系时（“侦察卫星”含“卫星”）靠它避免误报“角色未声明”
    covers: tuple[str, ...] = ()
    # 空空导弹许可：default=默认挂载；explicit=需求要求火力时才补；
    # never=永不补，空战行为交行为编译器 fail-closed。未知角色一律 never，
    # 这样新增角色忘标记时是拦截而不是静默获得空战能力
    aam_policy: str = "never"


ROLES: tuple[Role, ...] = (
    Role(
        "fighter", "战斗机",
        ("战斗机", "歼击机", "fighter"),
        "air", ("radar", "aam"), (3000.0, 13000.0), (300.0, 800.0),
        aam_policy="default",
    ),
    Role(
        "awacs", "预警机",
        ("预警机", "awacs"),
        "air", ("radar", "comm"), (7000.0, 12000.0), (250.0, 500.0),
    ),
    Role(
        "asw_aircraft", "反潜机",
        ("反潜机", "巡逻机", "asw"),
        "air", ("radar", "comm"), (300.0, 5000.0), (180.0, 400.0),
    ),
    Role(
        "ew_aircraft", "电子战飞机",
        ("电子战飞机", "电子战机", "电子对抗飞机", "ew aircraft"),
        "air", ("radar", "jammer", "comm"), (6000.0, 12000.0), (350.0, 650.0),
        aam_policy="explicit",
    ),
    Role(
        "tanker", "加油机",
        ("加油机", "tanker"),
        "air", ("comm",), (6000.0, 11000.0), (280.0, 450.0),
    ),
    Role(
        "uav", "无人机",
        ("无人作战飞机", "无人机", "UCAV", "uav", "drone"),
        "air", ("radar", "comm"), (200.0, 9000.0), (60.0, 260.0),
    ),
    Role(
        "bomber", "轰炸机",
        ("轰炸机", "bomber"),
        "air", ("radar",), (3000.0, 13000.0), (300.0, 620.0),
    ),
    Role(
        "recon_aircraft", "侦察机",
        ("侦察机", "电子侦察机", "recon"),
        "air", ("radar", "eoir"), (6000.0, 15000.0), (350.0, 700.0),
    ),
    Role(
        "transport", "运输机",
        ("运输机", "transport"),
        "air", ("comm",), (3000.0, 10000.0), (250.0, 500.0),
    ),
    Role(
        "helicopter", "直升机",
        ("直升机", "helicopter"),
        "air", ("radar",), (30.0, 3000.0), (0.0, 190.0),
        "WSF_ROTORCRAFT_MOVER",
        # 武装直升机可以自卫空战，但只在需求要求火力时补，默认不挂
        aam_policy="explicit",
    ),
    Role(
        # 电子侦察船：被动收电子情报，自己不开雷达（开雷达就成了被侦察的目标）
        "recon_ship", "电子侦察船",
        ("电子侦察船", "电子侦察舰", "侦察船", "情报收集船", "测量船", "recon ship"),
        "surface", ("esm", "eoir", "comm"), (0.0, 0.0), (0.0, 20.0),
    ),
    Role(
        "destroyer", "驱逐舰",
        ("驱逐舰", "destroyer"),
        "surface", ("radar", "comm"), (0.0, 0.0), (0.0, 32.0),
    ),
    Role(
        "frigate", "护卫舰",
        ("护卫舰", "frigate"),
        "surface", ("radar", "comm"), (0.0, 0.0), (0.0, 30.0),
    ),
    Role(
        "amphibious", "两栖舰",
        ("两栖舰", "登陆舰", "amphibious"),
        "surface", ("radar", "comm"), (0.0, 0.0), (0.0, 22.0),
    ),
    Role(
        # 弹道导弹发射车：目标按坐标装订，弹道由 WSF_TBM_MOVER 解算
        "tbm_launcher", "弹道导弹发射车",
        ("战术弹道导弹发射车", "弹道导弹发射车", "火箭军发射车", "tbm launcher"),
        "ground", ("tbm",), (0.0, 0.0), (0.0, 25.0),
    ),
    Role(
        # 航母只建平台层：甲板作业不在模型里，舰载机需求由 capability 标近似
        "carrier", "航空母舰",
        ("航空母舰", "航母", "carrier"),
        "surface", ("radar", "comm"), (0.0, 0.0), (0.0, 30.0),
    ),
    Role(
        "missile_boat", "导弹艇",
        ("导弹艇", "missile boat"),
        "surface", ("radar",), (0.0, 0.0), (0.0, 40.0),
    ),
    Role(
        "submarine", "潜艇",
        ("潜艇", "submarine"),
        "subsurface", ("comm",), (-400.0, -20.0), (3.0, 25.0),
    ),
    Role(
        "tank", "坦克",
        ("主战坦克", "坦克", "tank"),
        "ground", ("gun",), (0.0, 0.0), (0.0, 30.0),
    ),
    Role(
        "ifv", "步战车",
        ("步战车", "步兵战车", "装甲车", "侦察车", "ifv"),
        "ground", ("gun",), (0.0, 0.0), (0.0, 35.0),
    ),
    Role(
        "truck", "运输车",
        ("运输车", "卡车", "后勤车", "后勤保障车", "truck"),
        "ground", ("comm",), (0.0, 0.0), (0.0, 40.0),
    ),
    Role(
        "spg", "自行火炮",
        ("自行火炮", "自行榴弹炮", "榴弹炮", "加农炮", "spg", "artillery"),
        "ground", ("artillery",), (0.0, 0.0), (0.0, 25.0),
    ),
    Role(
        "mlrs", "火箭炮",
        # 别名按长度降序排列：role_by_name 取最长命中，避免“火箭炮”吃掉
        # “多管火箭炮”后角色标签变短
        ("多管火箭炮", "自行火箭炮", "火箭炮兵", "火箭炮", "mlrs"),
        "ground", ("rocket",), (0.0, 0.0), (0.0, 25.0),
    ),
    Role(
        "mortar", "迫击炮",
        ("自行迫击炮", "迫击炮", "mortar"),
        "ground", ("mortar",), (0.0, 0.0), (0.0, 25.0),
    ),
    Role(
        "spaa", "自行高炮",
        ("自行高炮", "高射炮", "防空炮", "高炮", "spaa", "aaa"),
        "ground", ("spaa",), (0.0, 0.0), (0.0, 30.0),
    ),
    Role(
        "atgm", "反坦克导弹发射车",
        ("反坦克导弹发射车", "反坦克导弹", "反坦克炮", "atgm"),
        "ground", ("atgm",), (0.0, 0.0), (0.0, 30.0),
    ),
    Role(
        "satellite", "卫星",
        ("卫星", "航天器", "satellite"),
        # 卫星没有航路：星下点来自 route[0]，初态由 orbit_alt_km/orbit_incl_deg 决定
        "space", (), (0.0, 0.0), (0.0, 0.0),
        covers=("recon_satellite",),
    ),
    Role(
        "recon_satellite", "侦察卫星",
        ("侦察卫星", "成像卫星", "recon satellite"),
        "space", (), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        # 机场只做平台层：跑道、起降与停机坪作业不在模型里，与航母同一取舍
        "airbase", "机场",
        # 别名按长度降序：role_by_name 取最长命中，“空军基地”不该退化成“基地”
        ("空军基地", "航空基地", "机场设施", "机场", "airfield", "airbase", "airport"),
        # 机场是地面固定设施。目录缺这一项时，模型写的 airfield 只能用 domain
        # 决定的默认角色，实测按 surface 退成“通用水面平台”：渲染成舰船、被海
        # 陆检查当舰处理，还要参与整场景入海平移
        "ground", ("radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "radar_site", "雷达站",
        ("雷达站", "地面雷达", "radar station", "radar site"),
        # 固定站点走地面 mover：用 WSF_SURFACE_MOVER 会把雷达站当成舰船，
        # 既语义不对，也会被“整场景入海”与海陆检查当成水面平台处理
        "ground", ("radar",), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "sam_site", "地空导弹阵地",
        ("地空导弹阵地", "防空阵地", "sam site", "防空导弹阵地"),
        "ground", ("radar", "sam"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "command_post", "指挥所",
        ("指挥控制中心", "指挥所", "指挥中心", "command post"),
        "ground", ("comm", "radar"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "iads_cmdr", "IADS 防空指挥所",
        ("防空指挥所", "防空指挥中心", "防空指挥节点", "IADS 指挥所"),
        "ground", ("comm",), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "sam_battalion", "防空营",
        ("防空导弹营", "防空营"),
        "ground", ("comm",), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "ew_radar", "预警雷达",
        ("早期预警雷达", "预警雷达站", "预警雷达", "EW 雷达"),
        "ground", ("radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "acq_radar", "搜索雷达",
        ("目标指示雷达", "目标捕获雷达", "搜索雷达", "警戒雷达"),
        "ground", ("radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "ttr", "跟踪雷达",
        ("跟踪照射雷达", "跟踪雷达", "制导雷达", "火控雷达"),
        "ground", ("radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "sam_launcher", "防空导弹发射器",
        ("防空导弹发射器", "地空导弹发射器", "防空导弹发射车", "地空导弹发射车", "SAM 发射器"),
        "ground", ("sam", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    # 下面三类是固定站点里“只做保障、不带火力”的形态，构件全部复用现有
    # 组件，差别只在必备装备与别名；速度包线为 0，渲染成定点平台
    Role(
        "comm_hub", "通信枢纽",
        ("通信枢纽", "通信中心", "通信站", "comm hub"),
        "ground", ("comm",), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "ew_station", "电子对抗站",
        # 别名不带单独的“对抗站”以外的泛化词：需求里的“干扰”既可能是
        # 空中电子战机也可能是地面站，交给装备词表判断，角色只认明确写法
        ("电子对抗站", "对抗站", "干扰站", "ew station"),
        # 带 comm：对抗站要把侦察到的辐射源航迹报给指挥所，不给数据链
        # 引擎会提示“track processor 无外部链路”，站内航迹也就出不去
        "ground", ("esm", "jammer", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "observation_post", "观通站",
        ("观通站", "观测通信站", "观察通信站", "observation post"),
        "ground", ("eoir", "radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
)

ROLE_BY_KEY = {role.key: role for role in ROLES}
# 别名词 → 角色：模型常把角色写成需求里的说法（`airfield`／`驱逐舰`）而不是
# 目录 key。只做等值命中，不做子串猜测，仍是确定性查表
ROLE_BY_ALIAS: dict[str, Role] = {}
for _role in ROLES:
    for _alias in _role.aliases:
        ROLE_BY_ALIAS.setdefault(_alias.strip().lower(), _role)
del _role, _alias
# 角色同义词 → 目录角色 key：模型把角色写成**同名装备**而不是目录 key 时用。
# 实测 g56 模型把“火箭炮”输出成 role="rocket"（equipment 词表里的装备名，
# 对应目录角色 mlrs），早先按未知角色回退 default_surface，既渲染错域又触发
# 需求补平台重复。只收“装备名 → 唯一角色”的等值映射，刻意不并入 ROLES 别名：
# 避免 role_by_name 用子串把 red_rocket 猜成 mlrs，也不扩大 role_mentioned。
ROLE_SYNONYMS: dict[str, str] = {
    "rocket": "mlrs",
}
DEFAULT_FALLBACK_ROLES: tuple[Role, ...] = (
    Role(
        "default_air", "通用空中平台", (),
        "air", ("radar", "comm"), (200.0, 15000.0), (60.0, 800.0),
        aam_policy="explicit",
    ),
    Role(
        "default_surface", "通用水面平台", (),
        "surface", ("radar", "comm"), (0.0, 0.0), (0.0, 40.0),
    ),
    Role(
        "default_ground_static", "通用地面固定站点", (),
        "ground", ("radar", "comm"), (0.0, 0.0), (0.0, 0.0),
    ),
    Role(
        "default_ground_mobile", "通用地面机动平台", (),
        "ground", ("comm",), (0.0, 0.0), (0.0, 40.0),
    ),
    Role(
        "default_subsurface", "通用水下平台", (),
        "subsurface", ("comm",), (-400.0, -20.0), (3.0, 25.0),
    ),
    Role(
        "default_space", "通用航天平台", (),
        "space", (), (0.0, 0.0), (0.0, 0.0),
    ),
)
DEFAULT_ROLE_BY_KEY = {role.key: role for role in DEFAULT_FALLBACK_ROLES}
IADS_ROLES = frozenset(
    {
        "iads_cmdr", "sam_battalion", "ew_radar",
        "acq_radar", "ttr", "sam_launcher",
    }
)

# 需求里出现这些角色词时，至少要有一个平台声明该角色（“干扰机”不算，
# 它既可能是空中平台也可能是地面站，由装备检查负责）
REQUIRED_ROLE_WORDS = tuple(
    role
    for role in ROLES
    if role.key not in {"ew_aircraft"} and role.key not in IADS_ROLES
)


def role_by_key(key: str | None) -> Role | None:
    """按 key 取角色；key 写成别名词（`airfield`／`驱逐舰`）时同样命中。

    只做等值匹配：模型把角色写成需求原文的说法时（实测 `airfield`），早先一律
    算未知角色、按 domain 回退默认角色，机场就这样退成了通用水面平台。别名表
    与 key 表分开查，未知写法仍然返回 None 交给回退逻辑留痕。
    """
    normalized = (key or "").strip().lower()
    if not normalized:
        return None
    return (
        ROLE_BY_KEY.get(normalized)
        or DEFAULT_ROLE_BY_KEY.get(normalized)
        or ROLE_BY_ALIAS.get(normalized)
    )


def role_synonym(raw_role: str | None) -> Role | None:
    """把模型写出的角色同义词（同名装备写法）归一为目录角色。

    只查 `ROLE_SYNONYMS` 等值表，不做子串猜测；未命中返回 None，由调用方
    保持原口径（未知角色仍走 `DEFAULT_FALLBACK` 回退）。

    Args:
        raw_role: 模型填写的 role 字段原值。

    Returns:
        命中的目录角色；未命中或空值返回 None。
    """
    normalized = (raw_role or "").strip().lower()
    if not normalized:
        return None
    mapped = ROLE_SYNONYMS.get(normalized)
    if mapped is None:
        return None
    return ROLE_BY_KEY.get(mapped)


def is_default_role(key: str | None) -> bool:
    """判断角色 key 是否为中性默认兜底角色。"""
    return (key or "").strip().lower() in DEFAULT_ROLE_BY_KEY


def default_role_for(domain: str | None, *, mobile: bool = False) -> Role:
    """按物理域取中性默认角色（不入 7B 提示词、不冒充具体作战角色）。"""
    normalized = (domain or "").strip().lower()
    if normalized == "air":
        return DEFAULT_ROLE_BY_KEY["default_air"]
    if normalized == "surface":
        return DEFAULT_ROLE_BY_KEY["default_surface"]
    if normalized == "ground":
        return DEFAULT_ROLE_BY_KEY[
            "default_ground_mobile" if mobile else "default_ground_static"
        ]
    if normalized == "subsurface":
        return DEFAULT_ROLE_BY_KEY["default_subsurface"]
    if normalized == "space":
        return DEFAULT_ROLE_BY_KEY["default_space"]
    return DEFAULT_ROLE_BY_KEY["default_air" if mobile else "default_ground_static"]


def aam_policy_for(role_key: str | None) -> str:
    """返回角色对空空导弹的许可档位。

    Args:
        role_key: 角色 key；None 或未知角色同样按 never 处理。

    Returns:
        `default`（默认挂载）、`explicit`（需求要求火力才补）或 `never`。
    """
    role = role_by_key(role_key)
    return role.aam_policy if role is not None else "never"


def role_by_name(name: str) -> Role | None:
    """按平台名里的英文片段猜角色，例如 `blue_awacs` → 预警机。

    下划线先换成空格，`red_radar_station` 才能命中 "radar station"；
    同一名字命中多个别名时取最长的一条，避免 `red_recon_uav` 被认成无人机。
    """
    lowered = name.lower().replace("_", " ").replace("-", " ")
    best: tuple[int, Role] | None = None
    for role in ROLES:
        for alias in role.aliases:
            if alias.isascii() and alias in lowered:
                if best is None or len(alias) > best[0]:
                    best = (len(alias), role)
    return best[1] if best else None


# 地标/起降点语境：角色词前紧贴这些方位、趋向词，或后紧贴这些方位后缀时，
# 说的是“从哪起飞 / 飞往哪 / 在哪附近”，不是要部署一个该角色平台。
_LANDMARK_BEFORE = (
    "从", "自", "由", "往", "向", "到", "至", "在", "于", "离", "距",
    "返回", "飞往", "飞向", "驶往", "驶向", "开往", "开向", "抵达", "到达",
    "降落", "着陆", "撤离", "离开", "靠近", "接近", "逼近", "撤回", "回到",
)
_LANDMARK_AFTER = (
    "附近", "周边", "周围", "一带", "上空", "起降", "起飞", "降落", "着陆", "方向",
)
_EXPLICIT_COUNT_BEFORE_RE = re.compile(
    r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:座|处|栋|个|架|艘|辆|台|部|门|颗)\s*$"
)
_EXPLICIT_COUNT_AFTER_RE = re.compile(
    r"^(?:\d+|[一二两三四五六七八九十]+)\s*(?:座|处|栋|个)"
)


def is_landmark_mention(text: str, start: int, end: int) -> bool:
    """角色词是否只作地标/起降点出现（“从机场起飞”“飞往机场”“在机场附近”）。

    这类提及说的是起飞点、目的地或参照位置，不是要部署一个该角色平台；
    显式数量（“1 座机场”“机场 1 座”）或直接作主语的“红方机场”不算地标。
    """
    before = text[max(0, start - 6) : start].rstrip()
    after = text[end : end + 4].lstrip()
    if _EXPLICIT_COUNT_BEFORE_RE.search(before) or _EXPLICIT_COUNT_AFTER_RE.match(after):
        return False
    for side_word in SIDE_TERMS:
        if before.endswith(side_word):
            before = before[: -len(side_word)].rstrip()
            break
    if any(before.endswith(word) for word in _LANDMARK_BEFORE):
        return True
    return any(after.startswith(word) for word in _LANDMARK_AFTER)


def alias_pattern(aliases: tuple[str, ...]) -> re.Pattern[str]:
    """按长度降序拼成单条别名正则，做非重叠最长匹配。

    别名存在包含关系时（“机场设施”含“机场”），逐个别名 finditer 会让短别名
    在长别名内部二次命中：地标判定只看到后缀“设施起飞”，漏掉真正的地标语境，
    把长别名已经跳过的话又当普通提及算回来。
    """
    ordered = sorted(aliases, key=len, reverse=True)
    return re.compile("|".join(re.escape(alias) for alias in ordered))


def role_mentioned(requirement: str, role: Role) -> bool:
    """需求是否点名了这个角色（中英文写法都算）。

    “反坦克导弹发射车”里含“坦克”，但那不是坦克平台；做角色覆盖检查时要
    先把“反坦克”这一类修饰剥掉，否则会被误判成“需求还点名了坦克”。
    机场常作起降地标出现（“从机场起飞”“在机场附近”），这类提及不算点名部署，
    否则模型没为它建平台就会被语义检查判“需求提到机场但没有 airbase 平台”。
    """
    text = requirement
    if role.key == "tank":
        text = text.replace("反坦克", "")
    if role.key == "airbase":
        return any(
            not is_landmark_mention(text, match.start(), match.end())
            for match in alias_pattern(role.aliases).finditer(text)
        )
    return any(alias in text for alias in role.aliases)


def catalog_text() -> str:
    """给 prompt 用的角色清单，一行一个角色。"""
    lines = []
    for role in ROLES:
        equipment = "/".join(role.equipment) or "无"
        if role.domain == "space":
            # 卫星没有高度/速度包线，轨道由 orbit_alt_km/orbit_incl_deg 决定
            lines.append(
                f"- {role.key}（{role.label}）：space，无固定包线，"
                "轨道由 orbit_alt_km/orbit_incl_deg 决定"
            )
            continue
        altitude = (
            f"{role.alt_m[0]:g}m" if role.alt_m[0] == role.alt_m[1]
            else f"{role.alt_m[0]:g}-{role.alt_m[1]:g}m"
        )
        speed = (
            f"{role.speed_kts[0]:g}kt" if role.speed_kts[0] == role.speed_kts[1]
            else f"{role.speed_kts[0]:g}-{role.speed_kts[1]:g}kt"
        )
        lines.append(
            f"- {role.key}（{role.label}）：{role.domain}，必备 {equipment}，"
            f"高度 {altitude}，速度 {speed}"
        )
    return "\n".join(lines)
