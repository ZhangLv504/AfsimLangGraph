"""需求能力边界扫描：把已知会静默失真的写法拦下来。

这一层不是完整的 `RequirementSpec`，它只回答一个问题：**需求里有没有当前
明确不支持、或只能近似表达的语义？** 有的话，报告必须写出来，并且不能让
`status=passed` 把“卫星落成侦察机”这类结果当成成功。

规则刻意保持保守：只匹配当前目录里确实没有对应构件的词，避免把
“附近空域”这类含糊表述误判成不支持（那属于歧义，不是能力边界）。
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from afsim_lg.domain.tactics import TIER3_GATES
from afsim_lg.laydown.organization import mixed_battalion_span, plan_organizations
from afsim_lg.laydown.render import ARTILLERY_TABLES, MORTAR_TABLES, ROCKET_TABLES

# (正则, 类别, 原因)
_UNSUPPORTED_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(
            r"(洲际弹道导弹|ICBM|中程弹道导弹|IRBM|潜射弹道导弹|SLBM|分导|多弹头|"
            r"反舰导弹|巡航导弹|激光制导炸弹|制导炸弹|航空炸弹|"
            r"炸弹|航炮|鱼雷|深水炸弹|声呐|声纳)"
        ),
        "weapon_or_sensor",
        "装备目录只有 radar/eoir/esm/jammer/comm 与 10 类火力（aam/sam/gun/"
        "artillery/rocket/mortar/spaa/atgm/arm/tbm），该装备不在目录内",
    ),
    (
        # 空间站/航天器比卫星更宽：轨道、姿态、交会都不在模型里
        re.compile(r"(空间站|空间实验室|轨道站|航天器)"),
        "space",
        "空间站/航天器不在当前目录（当前只支持卫星）",
    ),
    (
        # 交会对接/在轨服务需要相对轨道控制，超出“单星轨道 + 一次切向变轨”；
        # “编队飞行”不能算——那是飞机队形，不是卫星构型
        re.compile(r"(交会对接|在轨服务|在轨编队|伴飞)"),
        "space_orbit",
        "交会对接/在轨编队不在当前目录，当前只支持单星轨道与一次切向变轨",
    ),
    (
        re.compile(
            r"(?:驱逐舰|舰艇|军舰|潜艇).{0,24}(?:A\s*射\s*B\s*导|协同制导|协同接战|协同交战|中继制导|CEC)",
            re.IGNORECASE,
        ),
        "cooperative_engagement_domain",
        "当前 A射B导 生产闭环只支持空中 shooter/tracker 与 aam；水面/水下协同制导未实现",
    ),
    (
        re.compile(r"(箔条|红外诱饵|有源诱饵)"),
        "countermeasure",
        "当前装备目录不含箔条/诱饵弹等消耗性对抗器材",
    ),
    (
        re.compile(r"(空中加油|受油|空中补给)"),
        "air_refueling",
        "当前只生成加油机平台，不建模受油、燃油传输与油量耗尽",
    ),
    (
        re.compile(r"(星间激光|卫星通信中继|跨域卫通|卫星中继)"),
        "satcom_relay",
        "当前未验证星间链路与卫星中继拓扑，不能把普通 comm 视为卫通",
    ),
    (
        re.compile(r"(网络战|网络入侵|赛博攻击|赛博战)"),
        "cyber",
        "当前只建模电磁域传感器、通信与干扰，不含赛博效果模型",
    ),
    (
        re.compile(r"(气象影响|天气影响|风雨雪|云层遮蔽)"),
        "weather",
        "当前想定不含天气对传感、机动和武器的影响",
    ),
    (
        re.compile(r"(后勤补给|维修|再装填|燃料耗尽|补给车)"),
        "logistics",
        "当前不建模后勤补给、维修、再装填与燃料耗尽行为",
    ),
    (
        re.compile(r"(频率捷变|复杂欺骗干扰|协议级通信干扰)"),
        "rf_detail",
        "当前未建立精细射频/协议模型，相关干扰效果只能近似或不予支持",
    ),
    (
        re.compile(r"(地形通视|植被遮蔽|城市峡谷)"),
        "terrain_environment",
        "当前无地形/植被/城市环境数据，不能把几何距离等同于真实通视",
    ),
    (
        re.compile(r"(士气|心理战|意志损耗|人员伤亡)"),
        "human_behavior",
        "当前只仿真平台级物理、信息与火力行为，不含人员/士气模型",
    ),
    (
        re.compile(r"(六自由度|精确队形|密集队形保持)"),
        "formation_6dof",
        "当前只支持简单间距/航路编队，不支持精确六自由度队形控制",
    ),
)

# 软拦类别：确实不支持，但“部分产物”仍有参考价值，允许继续生成工程。
# 编制是聚合单元，退化成若干平台后仍能当近似态势看；车辆/武器/空间这些是
# 构件级缺口，硬拦 —— 放任继续只会在错误构件上堆出一个看起来成功的场景。
_SOFT_CATEGORIES = frozenset({"organization"})

# AFSIM 侧证据：类别 → 判定。回答一个此前混在一起的问题——「不支持」到底是
# 「项目还没做」还是「AFSIM 本身做不到」，两者的路线图含义完全相反。
#
#   has     AFSIM 有对应模型，是项目实现缺口，可进路线图
#   partial AFSIM 只覆盖一部分，其余确属能力上限
#   none    AFSIM 也没有，真·能力上限
#   unknown 未查证，不能当成「有」或「没有」
#
# 依据来自 afsim2.9en 的 demos 类型名与 wsf_plugins 目录名，由
# scripts/probe_afsim_capability.py 复核；换 AFSIM 版本或换安装后必须重跑。
# 与规则表分开维护，是为了让「怎么判」和「AFSIM 有没有」互不牵连。
_AFSIM_SIDE: dict[str, str] = {
    # 巡航/炸弹/激光/ICBM 在 2.9 的 demos 里有模板；鱼雷与声呐查不到类型名
    "weapon_or_sensor": "partial",
    # SPACE_STATION 类型 + wsf_space_mover / wsf_norad_space_mover / wsf_integrating_space_mover
    "space": "has",
    # WSF_RENDEZVOUS_MANEUVER 在文档与类型名里都存在
    "space_orbit": "has",
    # 没有 CEC 专属模型，但 comm/数据链是 AFSIM 既有能力，属可组合实现
    "cooperative_engagement_domain": "partial",
    # WSF_CHAFF_WEAPON / WSF_CHAFF_PARCEL 存在
    "countermeasure": "has",
    # 有 TANKER / FUELING_TRUCK 类型与 fuel 模型，但搜不到 refuel 机制
    "air_refueling": "partial",
    # crosslink / satcom / relay 均无命中，不代表不存在，标未查证
    "satcom_relay": "unknown",
    # core/wsf_cyber 有 202 个文件，49 个 cyber 类型名
    "cyber": "has",
    # atmosphere / weather / cloud 模型存在
    "weather": "has",
    # LOGISTICS_PLATFORM 与 weapon_reload_started/ended 存在，但无补给链
    "logistics": "partial",
    # 有 comm protocol 模型，无 frequency_agile
    "rf_detail": "partial",
    # terrain / line_of_sight_manager / clutter 模型存在
    "terrain_environment": "has",
    # morale / psych / human / crew 全部 0 命中：AFSIM 不建模人员行为
    "human_behavior": "none",
    # p6dof / six_dof / formation 数十个类型，AFSIM 原生支持
    "formation_6dof": "has",
}

_APPROXIMATED_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(
            r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)?\s*(?:[×xX*]|乘)\s*"
            r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)?\s*(?:区域|范围)"
        ),
        "patrol_area",
        "巡逻区域尺寸不解析，当前只生成按速度/时长估算的闭环",
    ),
    (
        # 队形只有“同型沿固定方位直线展开”，几何形状本身不建模
        re.compile(r"(楔形|横队|纵队|菱形|梯队)\s*(?:队形|编队)"),
        "formation_shape",
        "队形形状不建模，当前只按固定方位等间距直线展开",
    ),
    (
        # 航母平台本身可生成，但甲板作业（弹射/拦阻/升降机）与舰载机编成不在模型里
        re.compile(r"(舰载机|舰载航空兵|甲板作业|弹射起飞|拦阻降落)"),
        "carrier_air_wing",
        "舰载机起降/甲板作业未建模，只生成航母平台与普通空中平台",
    ),
    (
        # 目录里没有对应装备的否定句仍不解析：雷达/导弹/干扰机的否定已由
        # `_apply_negations` 确定性裁剪，剩下的声呐、武器挂架等没有可裁剪对象
        re.compile(
            r"(?:不|无需|没有|不带|不携带|不挂载|不需要)\s*"
            r"(?:携带|挂载|装备|带|安装)?\s*"
            r"(?:声呐|鱼雷|航空炸弹|武器挂架|传感器|电子战设备)"
        ),
        "negation",
        "该装备不在目录内，否定语义只能保持“不生成”，无法参与验收",
    ),
    (
        # “其中 N 架负责干扰”要把行为绑到已有平台的真子集上，当前只做数量核对；
        # “其中一架<角色>负责指挥”已由 `_apply_commander_hint` 落到指挥节点
        re.compile(
            r"其中\s*(?:\d+|[二两三四五六七八九十])\s*(?:架|艘|个|部|台)"
        ),
        "anaphora",
        "真子集行为绑定不建模，数量与任务可能落到错误平台",
    ),
    (
        re.compile(r"(长机|僚机|掩护|护航|诱敌|伏击)"),
        "formation_role",
        "编队角色可绑定，掩护按僚机关闭本机雷达、接收长机共享航迹后伴随占位并反击近似",
    ),
    (
        re.compile(r"(低空突防|超低空突防|低空渗透)"),
        "low_alt_penetration",
        "低空突防只能近似为低空高度剖面，当前不含真实地形遮蔽",
    ),
    (
        re.compile(r"(地形掩蔽|地形屏蔽|贴地飞行|NOE|利用地形遮挡)", re.IGNORECASE),
        "terrain_masking",
        "无 DTED 地形数据，不能生成真实地形掩蔽/贴地飞行",
    ),
    (
        re.compile(
            r"动态电子压制|动态\s*SEAD|截获即干扰|按需压制|按需干扰",
            re.IGNORECASE,
        ),
        "dynamic_sead_jamming",
        TIER3_GATES["dynamic_sead_jamming"],
    ),
)


_EMCON_BOUNDARY_RE = re.compile(r"(电磁静默|无线电静默|雷达静默|关闭雷达|关雷达)")
_EMCON_EXIT_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:秒|s)|发现|探测|进入射程).{0,16}"
    r"(?:后|之后).{0,10}(?:开启|打开|恢复|TurnOn)",
    re.IGNORECASE,
)


def _emcon_boundary_items(requirement: str) -> list["CapabilityItem"]:
    """没有明确退出触发的 EMCON 只能近似为持续静默。"""
    match = _EMCON_BOUNDARY_RE.search(requirement)
    if match is None or _EMCON_EXIT_RE.search(requirement):
        return []
    return [
        CapabilityItem(
            "approximated",
            "emcon_unbounded",
            match.group(0),
            "未说明何时解除静默，只能按持续雷达静默近似",
            match.span(),
            "none",
        )
    ]


@dataclass(frozen=True)
class CapabilityItem:
    """一条能力边界判定。"""

    status: str
    category: str
    text: str
    reason: str
    span: tuple[int, int]
    # 处置方式：unsupported 分 hard（直接失败）/ soft（降级生成但记 unsupported）；
    # approximated 不涉及拦截，记 none
    blocking: str = "hard"
    # AFSIM 侧证据（has / partial / none / unknown）：区分「项目没做」与「AFSIM
    # 也做不到」。approximated 项不参与这个判定，保持 unknown。
    afsim_side: str = "unknown"

    def as_dict(self) -> dict:
        """写进 manifest 的精简结构。"""
        return {
            "status": self.status,
            "category": self.category,
            "text": self.text,
            "reason": self.reason,
            "span": list(self.span),
            "blocking": self.blocking,
            "afsim_side": self.afsim_side,
        }


@dataclass(frozen=True)
class CapabilityReport:
    """一次需求扫描的结果。"""

    items: tuple[CapabilityItem, ...] = ()

    @property
    def unsupported(self) -> tuple[CapabilityItem, ...]:
        """明确不支持的项。"""
        return tuple(item for item in self.items if item.status == "unsupported")

    @property
    def approximated(self) -> tuple[CapabilityItem, ...]:
        """只能近似表达的项。"""
        return tuple(item for item in self.items if item.status == "approximated")

    @property
    def hard(self) -> tuple[CapabilityItem, ...]:
        """硬拦项：构件级缺口，必须当次直接失败。"""
        return tuple(item for item in self.unsupported if item.blocking == "hard")

    @property
    def soft(self) -> tuple[CapabilityItem, ...]:
        """软拦项：不支持但可以降级生成，结果只能是 `status=unsupported`。"""
        return tuple(item for item in self.unsupported if item.blocking == "soft")

    @property
    def afsim_gaps(self) -> tuple[CapabilityItem, ...]:
        """AFSIM 有（或部分有）、项目未实现的项：属实现缺口，可进路线图。"""
        return tuple(
            item for item in self.unsupported if item.afsim_side in {"has", "partial"}
        )

    @property
    def afsim_limits(self) -> tuple[CapabilityItem, ...]:
        """AFSIM 本身也没有的项：真·能力上限，不应排进路线图。"""
        return tuple(item for item in self.unsupported if item.afsim_side == "none")

    @property
    def has_org_or_vehicle(self) -> bool:
        """是否涉及编制或车辆级装备——这两种数量不能按平台数统计。"""
        return any(
            item.category in {"organization", "ground_vehicle"} for item in self.items
        )

    def detail(self, items: tuple[CapabilityItem, ...] | None = None) -> str:
        """拼成检查项/报告用的一句话。

        Args:
            items: 要拼接的子集；不传时用全部命中项。软拦检查只需要写软项，
                硬项在早退分支已经报过，重复写会让报告读起来像两份错。

        Returns:
            以中文分号分隔的“原文（原因）”串。
        """
        chosen = self.items if items is None else items
        return "；".join(f"{item.text}（{item.reason}）" for item in chosen)

    def as_dict(self) -> dict:
        """写进 manifest 的完整结构。"""
        return {
            "items": [item.as_dict() for item in self.items],
            "unsupported": len(self.unsupported),
            "approximated": len(self.approximated),
            "blocking": {"hard": len(self.hard), "soft": len(self.soft)},
        }


_CLAUSE_RE = re.compile(r"[^，。；;！？!?\n]+")
_TACTICAL_CLAUSE_WORDS = re.compile(
    r"(发现|探测|攻击|反击|掩护|护航|诱敌|伏击|干扰|静默|关闭|"
    r"共享|上报|指挥|协同|制导|机动|变轨|如果|一旦|当.{0,6}时|"
    r"(?<!方)后(?!者|方)|之后|再|先|然后|随后)"
)
_DEPLOYMENT_CLAUSE_WORDS = re.compile(
    r"(部署|巡逻|飞行|集结|待命|携带|挂载|编成|高度|速度|航路|位置)"
)


@dataclass(frozen=True)
class ClauseSpan:
    """按原文标点切出的子句及其消费状态。"""

    text: str
    span: tuple[int, int]
    kind: str
    consumed: bool = False
    source: str = ""

    def as_dict(self) -> dict:
        """供后续 RequirementSpec/残差报告复用。"""
        return {
            "text": self.text,
            "span": list(self.span),
            "kind": self.kind,
            "consumed": self.consumed,
            "source": self.source,
        }


@dataclass(frozen=True)
class ResidualAudit:
    """子句级语义残差审计结果。"""

    clauses: tuple[ClauseSpan, ...] = ()

    @property
    def unmapped(self) -> tuple[ClauseSpan, ...]:
        """尚未被任何阶段消费的战术/条件子句。"""
        return tuple(
            clause
            for clause in self.clauses
            if clause.kind == "behavior" and not clause.consumed
        )

    def as_dict(self) -> dict:
        """写进后续 manifest 的精简结构。"""
        return {
            "clauses": [clause.as_dict() for clause in self.clauses],
            "unmapped": len(self.unmapped),
        }


def split_clauses(requirement: str) -> tuple[ClauseSpan, ...]:
    """按中文标点切句子，同时保留原文字符区间。"""
    clauses: list[ClauseSpan] = []
    for match in _CLAUSE_RE.finditer(requirement):
        raw = match.group(0)
        left = len(raw) - len(raw.lstrip())
        right = len(raw) - len(raw.rstrip())
        text = raw.strip()
        if not text:
            continue
        if _TACTICAL_CLAUSE_WORDS.search(text):
            kind = "behavior"
        elif _DEPLOYMENT_CLAUSE_WORDS.search(text):
            kind = "deployment"
        else:
            kind = "other"
        clauses.append(
            ClauseSpan(
                text=text,
                span=(match.start() + left, match.end() - right),
                kind=kind,
            )
        )
    return tuple(clauses)


def audit_residual(
    requirement: str, consumed_spans: Iterable[tuple[int, int]] = ()
) -> ResidualAudit:
    """标记未被 Stage 1/Stage 2/能力扫描消费的战术子句。

    S46-1 只预留接口；调用方在 S46-2 接入行为抽取后再传入实际消费区间。
    """
    consumed = tuple(
        (start, end)
        for start, end in consumed_spans
        if 0 <= start < end <= len(requirement)
    )
    clauses: list[ClauseSpan] = []
    for clause in split_clauses(requirement):
        source = next(
            (
                "consumed"
                for start, end in consumed
                if start <= clause.span[0] and clause.span[1] <= end
            ),
            "",
        )
        clauses.append(
            ClauseSpan(
                text=clause.text,
                span=clause.span,
                kind=clause.kind,
                consumed=bool(source),
                source=source,
            )
        )
    return ResidualAudit(tuple(clauses))


# 间瞄火炮：射程必须落在某张射表的带里，落在带外打不中
# “火箭炮兵”属于火箭炮，不能因为含“炮兵”就被管式炮的射程带判掉
_ARTILLERY_WORDS = re.compile(
    r"(自行火炮|自行榴弹炮|榴弹炮|加农炮|间瞄|(?<!火箭)炮兵)"
)
_ROCKET_WORDS = re.compile(r"(火箭炮|火箭弹|多管火箭|rocket)")
_TBM_WORDS = re.compile(r"(弹道导弹|战术弹道导弹|TBM)")
_ARTILLERY_RANGE_RE = re.compile(
    r"(?:射程|打击距离|交战距离)\s*(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)


def _artillery_range_items(requirement: str) -> list["CapabilityItem"]:
    """检查需求的间瞄射程是否落在射表带内。

    152mm 表从 16.95 km 起、155mm 表到 10.4 km 止，中间 10.4–16.95 km 与
    >30.7 km 没有射表。硬拦比“随便挑一张表”诚实：挑错表只会得到一发
    注定脱靶的弹，验收却会判成链路故障。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中带外射程时的判定项；否则空列表。
    """
    if not _ARTILLERY_WORDS.search(requirement):
        return []
    match = _ARTILLERY_RANGE_RE.search(requirement)
    if not match:
        return []
    range_km = float(match.group(1))
    if any(table.min_km <= range_km <= table.max_km for table in ARTILLERY_TABLES):
        return []
    bands = "、".join(
        f"{table.min_km:g}–{table.max_km:g}" for table in ARTILLERY_TABLES
    )
    return [
        CapabilityItem(
            "unsupported",
            "artillery_range",
            match.group(0),
            f"间瞄射程只覆盖 {bands} km，{range_km:g} km 没有可用射表",
            match.span(),
            "hard",
        )
    ]


def _rocket_range_items(requirement: str) -> list["CapabilityItem"]:
    """检查需求的火箭炮射程是否落在火箭炮射表带内。

    四张火箭表连续覆盖 2–52 km；<2 km 与 >52 km 没有射表。与管式炮一样
    硬拦，不用“挑张最近的表”糊过去——挑错表只会得到一发注定脱靶的弹。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中带外射程时的判定项；否则空列表。
    """
    if not _ROCKET_WORDS.search(requirement):
        return []
    match = _ARTILLERY_RANGE_RE.search(requirement)
    if not match:
        return []
    range_km = float(match.group(1))
    if any(table.min_km <= range_km <= table.max_km for table in ROCKET_TABLES):
        return []
    bands = "、".join(
        f"{table.min_km:g}–{table.max_km:g}" for table in ROCKET_TABLES
    )
    return [
        CapabilityItem(
            "unsupported",
            "rocket_range",
            match.group(0),
            f"火箭炮射程只覆盖 {bands} km，{range_km:g} km 没有可用射表",
            match.span(),
            "hard",
        )
    ]


def _tbm_range_items(requirement: str) -> list["CapabilityItem"]:
    """检查需求的弹道导弹射程是否落在 50–300 km 的支持带内。

    模板按 300 km 级装订；更远虽然 mover 能飞（600 km 探针也命中），但飞行
    时间会超过 10 分钟，超出常规仿真窗口，v1 直接硬拦。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中带外射程时的判定项；否则空列表。
    """
    if not _TBM_WORDS.search(requirement):
        return []
    match = _ARTILLERY_RANGE_RE.search(requirement)
    if not match:
        return []
    range_km = float(match.group(1))
    if 50.0 <= range_km <= 300.0:
        return []
    return [
        CapabilityItem(
            "unsupported",
            "tbm_range",
            match.group(0),
            f"弹道导弹只支持 50–300 km，{range_km:g} km 超出当前弹道模板",
            match.span(),
            "hard",
        )
    ]


_MORTAR_WORDS = re.compile(r"(迫击炮|mortar)")
_SPAA_WORDS = re.compile(r"(自行高炮|高射炮|高炮|spaa)")
_ATGM_WORDS = re.compile(r"(反坦克导弹|反坦克炮|atgm)")


def _vehicle_range_items(requirement: str) -> list["CapabilityItem"]:
    """检查三类地面车辆火力的射程是否落在各自模板带内。

    迫击炮有两张射表（1.6–5.15 km），高炮是 3 km 直线弹道，反坦克导弹的
    慢推模板按 4 km 装订。射程带外硬拦，比“把需求射程直接写进模板”诚实：
    射表查不到时引擎只会得到一发注定脱靶的弹。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中带外射程时的判定项；否则空列表。
    """
    match = _ARTILLERY_RANGE_RE.search(requirement)
    if not match:
        return []
    range_km = float(match.group(1))
    bands: tuple[tuple[re.Pattern[str], str, str, str, bool], ...] = (
        (
            _MORTAR_WORDS,
            "mortar_range",
            "迫击炮",
            "、".join(
                f"{table.min_km:g}–{table.max_km:g}" for table in MORTAR_TABLES
            ),
            any(table.min_km <= range_km <= table.max_km for table in MORTAR_TABLES),
        ),
        (
            _SPAA_WORDS,
            "spaa_range",
            "自行高炮",
            "0.5–6",
            0.5 <= range_km <= 6.0,
        ),
        (
            _ATGM_WORDS,
            "atgm_range",
            "反坦克导弹",
            "1–6",
            1.0 <= range_km <= 6.0,
        ),
    )
    items: list[CapabilityItem] = []
    for words, category, label, band, in_range in bands:
        if not words.search(requirement) or in_range:
            continue
        items.append(
            CapabilityItem(
                "unsupported",
                category,
                match.group(0),
                f"{label}只支持 {band} km，{range_km:g} km 超出当前弹道模板",
                match.span(),
                "hard",
            )
        )
    return items


# 卫星轨道的三类条件项：TLE 要原文，椭圆与变轨要参数
_TLE_WORDS = re.compile(
    r"(两行根数|两行元素|TLE|轨道根数|六根数|开普勒根数)", re.IGNORECASE
)
_TLE_LINE = re.compile(r"^\s*1 [0-9]{5}[A-Z].{20,}\s*$", re.MULTILINE)
_ELLIPSE_WORDS = re.compile(r"(椭圆轨道|大椭圆)")
_ELLIPSE_PARAMS = re.compile(r"(近地点|远地点|偏心率)")
_BURN_WORDS = re.compile(r"(变轨|轨道机动|机动转移)")
_BURN_PARAMS = re.compile(r"(速度增量|Δv|delta[-_ ]?v)", re.IGNORECASE)


def _orbit_items(requirement: str) -> list[CapabilityItem]:
    """卫星轨道的条件型边界：同一句话，给了参数就支持，没给就只能近似。

    - TLE/六根数：必须粘两行根数原文，只写名称无法推算轨道 → 硬拦；
    - 椭圆轨道：没给近/远地点或偏心率时只能生成圆轨道 → 近似；
    - 变轨：没给时刻与速度增量时不生成机动段 → 近似。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中的能力边界项。
    """
    items: list[CapabilityItem] = []
    tle = _TLE_WORDS.search(requirement)
    if tle and not _TLE_LINE.search(requirement):
        items.append(
            CapabilityItem(
                "unsupported",
                "space_orbit",
                tle.group(0),
                "TLE/六根数需要给出两行根数原文（两行各 69 字符），只写名称无法推算轨道",
                tle.span(),
            )
        )
    ellipse = _ELLIPSE_WORDS.search(requirement)
    if ellipse and not _ELLIPSE_PARAMS.search(requirement):
        items.append(
            CapabilityItem(
                "approximated",
                "orbit_ellipse",
                ellipse.group(0),
                "未给近地点/远地点或偏心率，按圆轨道生成",
                ellipse.span(),
                "none",
            )
        )
    burn = _BURN_WORDS.search(requirement)
    if burn and not _BURN_PARAMS.search(requirement):
        items.append(
            CapabilityItem(
                "approximated",
                "orbit_burn",
                burn.group(0),
                "未给时刻与速度增量，不生成机动段",
                burn.span(),
                "none",
            )
        )
    return items


# 编制：只有“营/连 + 每连 K 辆”这一族写法能确定性展开，其余仍软拦
_ORG_LEVEL_WORDS = re.compile(
    r"(合成营|合成旅|装甲营|炮兵营|火炮营|导弹营|防空营|工兵营|通信营|"
    r"保障营|保障分队|指挥所群)"
)
_ORG_UNIT_COUNT = re.compile(
    r"(?:\d+|[一二三四五六七八九十])\s*(?:个|支)?\s*(?:[\u4e00-\u9fa5]{0,3})?"
    r"(?:旅|团|营|连|排|群|分队)"
)


def _organization_items(requirement: str) -> list[CapabilityItem]:
    """编制条目：能展开成“营×连×每连数量”时放行，其余写法继续软拦。

    软拦的语义不变——编制是聚合单元，展开成若干平台后仍能当近似态势看，
    所以只记 unsupported 不直接失败。

    Args:
        requirement: 用户原始需求。

    Returns:
        命中的能力边界项；可解析时为空。
    """
    # 混编营要先挡：`plan_organizations` 会把“2 个坦克连和 1 个机步连”拆成
    # 两条独立的连级计划，数量看着都对，但营级聚合与跨兵种指挥链没有——
    # 这种“看起来能展开”的写法最危险，不能因为解析出了计划就放行
    items: list[CapabilityItem] = []
    covered: list[tuple[int, int]] = []
    mixed = mixed_battalion_span(requirement)
    if mixed:
        start, end, text = mixed
        covered.append((start, end))
        items.append(
            CapabilityItem(
                "unsupported",
                "organization",
                text.strip(),
                "混编营/合成单位不在当前 Laydown 模型"
                "（一个营下辖两种兵种连需要跨平台指挥链）",
                (start, end),
                "soft",
            )
        )
    elif plan_organizations(requirement, lambda _text, _pos: "any"):
        return []
    for pattern in (_ORG_UNIT_COUNT, _ORG_LEVEL_WORDS):
        for match in pattern.finditer(requirement):
            start, end = match.span()
            # “1 个合成营”会被两条规则各命中一次（含数量 / 纯兵种写法），
            # 只保留外层那次，否则同一条编制会被报成两项
            if any(outer[0] <= start and end <= outer[1] for outer in covered):
                continue
            covered.append((start, end))
            items.append(
                CapabilityItem(
                    "unsupported",
                    "organization",
                    match.group(0),
                    "编制层级/聚合单元不在当前 Laydown 模型"
                    "（支持旅/团—营—连单一兵种，混编与合成单位不支持）",
                    match.span(),
                    "soft",
                )
            )
    return items


def scan(requirement: str) -> CapabilityReport:
    """扫描需求里的能力边界项。

    Args:
        requirement: 用户原始需求。

    Returns:
        按出现位置排序的判定列表；全部在当前范围内时为空。
    """
    items: list[CapabilityItem] = []
    for pattern, category, reason in _UNSUPPORTED_RULES:
        blocking = "soft" if category in _SOFT_CATEGORIES else "hard"
        side = _AFSIM_SIDE.get(category, "unknown")
        for match in pattern.finditer(requirement):
            items.append(
                CapabilityItem(
                    "unsupported",
                    category,
                    match.group(0),
                    reason,
                    match.span(),
                    blocking,
                    side,
                )
            )
    items.extend(_artillery_range_items(requirement))
    items.extend(_rocket_range_items(requirement))
    items.extend(_vehicle_range_items(requirement))
    items.extend(_tbm_range_items(requirement))
    items.extend(_orbit_items(requirement))
    items.extend(_organization_items(requirement))
    for pattern, category, reason in _APPROXIMATED_RULES:
        for match in pattern.finditer(requirement):
            items.append(
                CapabilityItem(
                    "approximated", category, match.group(0), reason, match.span(), "none"
                )
            )

    items.extend(_emcon_boundary_items(requirement))

    # 同一条文本可能被“显式规则 + 通用规则”各命中一次，按区间/类别去重
    unique: list[CapabilityItem] = []
    seen: set[tuple[str, str, tuple[int, int]]] = set()
    for item in items:
        key = (item.status, item.category, item.span)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    unique.sort(key=lambda item: item.span[0])
    return CapabilityReport(tuple(unique))


__all__ = [
    "CapabilityItem",
    "CapabilityReport",
    "ClauseSpan",
    "ResidualAudit",
    "audit_residual",
    "scan",
    "split_clauses",
]
