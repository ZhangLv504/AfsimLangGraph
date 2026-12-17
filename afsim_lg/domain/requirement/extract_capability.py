"""能力边界事实抽取：只在需求层识别边界，不决定最终处置级别。"""

import re

from afsim_lg.domain.requirement.common import side_at, source_ref
from afsim_lg.domain.requirement.extract_formation import _HOLDING_RE
from afsim_lg.domain.requirement.extract_iads import extract_iads
from afsim_lg.domain.requirement.extract_units import extract_units
from afsim_lg.domain.requirement.model import CapabilityFlagFact
from afsim_lg.laydown.organization import (
    mixed_battalion_span,
    plan_mixed_battalion,
    plan_organizations,
)
from afsim_lg.laydown.render import ARTILLERY_TABLES, MORTAR_TABLES, ROCKET_TABLES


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
        re.compile(r"(空间站|空间实验室|轨道站|航天器)"),
        "space",
        "空间站/航天器不在当前目录（当前只支持卫星）",
    ),
    (
        re.compile(r"(交会对接|在轨服务|在轨编队|伴飞)"),
        "space_orbit",
        "交会对接/在轨编队不在当前目录，当前只支持单星轨道与一次切向变轨",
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
        # 与队形事实抽取共用 `extract_formation._HOLDING_RE`：单一口径才不会在
        # 收紧对象词表时与事实层分叉（2026-12-15 复核 P1-01）。
        _HOLDING_RE,
        "formation_holding",
        "静态初始队形已支持几何摆位，但飞行中动态保持/跟随长机未建模",
    ),
    (
        re.compile(r"(舰载机|舰载航空兵|甲板作业|弹射起飞|拦阻降落)"),
        "carrier_air_wing",
        "舰载机起降/甲板作业未建模，只生成航母平台与普通空中平台",
    ),
    (
        re.compile(
            r"(?:不|无需|没有|不带|不携带|不挂载|不需要)\s*"
            r"(?:携带|挂载|装备|带|安装)?\s*"
            r"(?:声呐|鱼雷|航空炸弹|武器挂架|传感器|电子战设备)"
        ),
        "negation",
        "该装备不在目录内，否定语义只能保持“不生成”，无法参与验收",
    ),
    (
        re.compile(r"其中\s*(?:\d+|[二两三四五六七八九十])\s*(?:架|艘|个|部|台)"),
        "anaphora",
        "真子集行为绑定不建模，数量与任务可能落到错误平台",
    ),
    (
        re.compile(r"(诱敌|伏击)"),
        "formation_role",
        "编队诱敌/伏击行为未单独建模，当前只生成编队占位与普通探测交战",
    ),
    (
        re.compile(r"(地形掩蔽|地形屏蔽|贴地飞行|NOE|利用地形遮挡)", re.IGNORECASE),
        "terrain_masking",
        "无 DTED 地形数据，不能生成真实地形掩蔽/贴地飞行",
    ),
)

_IADS_WORD_RE = re.compile(r"\bIADS\b", re.IGNORECASE)
_IADS_IFF_RE = re.compile(r"(友方|友军|中立|敌我识别|\bIFF\b|未知目标)", re.IGNORECASE)
_IADS_IFF_UNSUPPORTED_RE = re.compile(r"(未知目标|不明目标|友方误伤|友军实弹|误击)")
_IADS_SIMULTANEOUS_INTERCEPT_RE = re.compile(r"(同时拦截|并发拦截|多方向同时)")
_IADS_MAX_TARGETS = 8

_EMCON_BOUNDARY_RE = re.compile(r"(电磁静默|无线电静默|雷达静默|关闭雷达|关雷达)")
_EMCON_EXIT_RE = re.compile(
    r"(?:第?\s*\d+(?:\.\d+)?\s*(?:秒|s)|发现|探测|进入射程).{0,16}"
    r"(?:后|之后|时|时刻)?.{0,10}(?:开启|打开|恢复|开机|TurnOn)",
    re.IGNORECASE,
)
# 同一时段“静默”与“连续主动搜索”互斥：这是需求自相矛盾，不是能力缺口，
# 必须显式要求确认，不能静默择一生成（S1-CON-02）。
_EMCON_SILENT_RE = re.compile(r"(电磁静默|无线电静默|雷达静默|关闭雷达|关雷达|雷达关机)")
_RADAR_ACTIVE_RE = re.compile(
    r"(?:开启|打开|开机|启动|启用)(?:雷达|搜索)|雷达(?:开机|搜索)|"
    r"(?:连续|持续|不断|不停)(?:开启|进行)?(?:雷达)?搜索|主动搜索"
)
# 只认显式同时性；先后关系（“之后/随后/再”）与绝对时刻作用域都按合法时序处理。
_SIMULTANEOUS_RE = re.compile(r"(同时|同一时间|同一时段|一并|与此同时)")
_SEQUENCE_RE = re.compile(r"(之后|随后|然后|接着|继而|再|先)")
_TIME_SCOPE_RE = re.compile(
    r"(?:第?\s*\d+(?:\.\d+)?\s*(?:秒|分钟|min|s)\s*(?:前|内|后|之后|之前|时)|"
    r"(?:发现|探测|进入射程|临空|接敌|一旦).{0,12}?(?:后|之后|时|再))"
)
# 被否定的搜索词（“关闭雷达搜索”）不是主动搜索证据。
_SEARCH_NEGATED_RE = re.compile(r"(关闭|停止|取消|暂停|中断|结束)")
_ARTILLERY_WORDS = re.compile(
    r"(自行火炮|自行榴弹炮|榴弹炮|加农炮|间瞄|(?<!火箭)炮兵)"
)
_ROCKET_WORDS = re.compile(r"(火箭炮|火箭弹|多管火箭|rocket)")
_TBM_WORDS = re.compile(r"(弹道导弹|战术弹道导弹|TBM)")
_ARTILLERY_RANGE_RE = re.compile(
    r"(?:射程|打击距离|交战距离)\s*(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)
_MORTAR_WORDS = re.compile(r"(迫击炮|mortar)")
_SPAA_WORDS = re.compile(r"(自行高炮|高射炮|高炮|spaa)")
_ATGM_WORDS = re.compile(r"(反坦克导弹|反坦克炮|atgm)")
_TLE_WORDS = re.compile(
    r"(两行根数|两行元素|TLE|轨道根数|六根数|开普勒根数)", re.IGNORECASE
)
_TLE_LINE = re.compile(r"^\s*1 [0-9]{5}[A-Z].{20,}\s*$", re.MULTILINE)
_ELLIPSE_WORDS = re.compile(r"(椭圆轨道|大椭圆)")
_ELLIPSE_PARAMS = re.compile(r"(近地点|远地点|偏心率)")
_BURN_WORDS = re.compile(r"(变轨|轨道机动|机动转移)")
_BURN_PARAMS = re.compile(
    r"(?:速度增量|Δv|delta[-_ ]?v|(?:加速|减速|切向)?变轨[^，。；;\n]{0,8}?\d+(?:\.\d+)?\s*(?:米每秒|米/秒|m/s))",
    re.IGNORECASE,
)
_ORG_LEVEL_WORDS = re.compile(
    r"(合成营|合成旅|装甲营|炮兵营|火炮营|导弹营|防空营|工兵营|通信营|"
    r"保障营|保障分队|指挥所群)"
)
_ORG_UNIT_COUNT = re.compile(
    r"(?:\d+|[一二三四五六七八九十])\s*(?:个|支)?\s*(?:[\u4e00-\u9fa5]{0,3})?"
    r"(?:旅|团|营|连|排|群|分队)"
)


def _flag(
    raw: str,
    status: str,
    category: str,
    reason: str,
    span: tuple[int, int],
    *,
    blocking: str = "hard",
    text: str | None = None,
    afsim_side: str | None = None,
) -> CapabilityFlagFact:
    return CapabilityFlagFact(
        status=status,
        category=category,
        text=text,
        blocking=blocking,
        reason=reason,
        afsim_side=afsim_side,
        ref=source_ref(raw, span[0], span[1]),
    )


def _regex_flags(
    raw: str,
    rules: tuple[tuple[re.Pattern[str], str, str], ...],
    status: str,
    *,
    blocking: str = "hard",
) -> list[CapabilityFlagFact]:
    flags: list[CapabilityFlagFact] = []
    for pattern, category, reason in rules:
        for match in pattern.finditer(raw):
            flags.append(
                _flag(raw, status, category, reason, match.span(), blocking=blocking)
            )
    return flags


def _range_flags(raw: str) -> list[CapabilityFlagFact]:
    match = _ARTILLERY_RANGE_RE.search(raw)
    if match is None:
        return []
    range_km = float(match.group(1))
    flags: list[CapabilityFlagFact] = []
    if _ARTILLERY_WORDS.search(raw) and not any(
        table.min_km <= range_km <= table.max_km for table in ARTILLERY_TABLES
    ):
        bands = "、".join(f"{table.min_km:g}–{table.max_km:g}" for table in ARTILLERY_TABLES)
        flags.append(
            _flag(
                raw,
                "unsupported",
                "artillery_range",
                f"间瞄射程只覆盖 {bands} km，{range_km:g} km 没有可用射表",
                match.span(),
            )
        )
    if _ROCKET_WORDS.search(raw) and not any(
        table.min_km <= range_km <= table.max_km for table in ROCKET_TABLES
    ):
        bands = "、".join(f"{table.min_km:g}–{table.max_km:g}" for table in ROCKET_TABLES)
        flags.append(
            _flag(
                raw,
                "unsupported",
                "rocket_range",
                f"火箭炮射程只覆盖 {bands} km，{range_km:g} km 没有可用射表",
                match.span(),
            )
        )
    mortar_bands = "、".join(f"{table.min_km:g}–{table.max_km:g}" for table in MORTAR_TABLES)
    vehicle_rules = (
        (
            _MORTAR_WORDS,
            "mortar_range",
            "迫击炮",
            mortar_bands,
            any(table.min_km <= range_km <= table.max_km for table in MORTAR_TABLES),
        ),
        (_SPAA_WORDS, "spaa_range", "自行高炮", "0.5–6", 0.5 <= range_km <= 6.0),
        (_ATGM_WORDS, "atgm_range", "反坦克导弹", "1–6", 1.0 <= range_km <= 6.0),
    )
    for words, category, label, band, in_range in vehicle_rules:
        if words.search(raw) and not in_range:
            flags.append(
                _flag(
                    raw,
                    "unsupported",
                    category,
                    f"{label}只支持 {band} km，{range_km:g} km 超出当前弹道模板",
                    match.span(),
                )
            )
    if _TBM_WORDS.search(raw) and not 50.0 <= range_km <= 300.0:
        flags.append(
            _flag(
                raw,
                "unsupported",
                "tbm_range",
                f"弹道导弹只支持 50–300 km，{range_km:g} km 超出当前弹道模板",
                match.span(),
            )
        )
    return flags


def _orbit_flags(raw: str) -> list[CapabilityFlagFact]:
    flags: list[CapabilityFlagFact] = []
    tle = _TLE_WORDS.search(raw)
    if tle and not _TLE_LINE.search(raw):
        flags.append(
            _flag(
                raw,
                "unsupported",
                "space_orbit",
                "TLE/六根数需要给出两行根数原文（两行各 69 字符），只写名称无法推算轨道",
                tle.span(),
                afsim_side="unknown",
            )
        )
    ellipse = _ELLIPSE_WORDS.search(raw)
    if ellipse and not _ELLIPSE_PARAMS.search(raw):
        flags.append(
            _flag(
                raw,
                "approximated",
                "orbit_ellipse",
                "未给近地点/远地点或偏心率，按圆轨道生成",
                ellipse.span(),
                blocking="none",
            )
        )
    burn = _BURN_WORDS.search(raw)
    if burn and not _BURN_PARAMS.search(raw):
        flags.append(
            _flag(
                raw,
                "approximated",
                "orbit_burn",
                "未给时刻与速度增量，不生成机动段",
                burn.span(),
                blocking="none",
            )
        )
    return flags


def _organization_flags(raw: str) -> list[CapabilityFlagFact]:
    flags: list[CapabilityFlagFact] = []
    iads_spans = [(fact.ref.start, fact.ref.end) for fact in extract_iads(raw)]
    covered: list[tuple[int, int]] = []
    # 显式分连混编营（B-3 MVP）已可展开：整段跨度记为已覆盖，不产软拦；
    # 其余混编跨度（裸合成营/合成旅/构成不明的总数式）继续软拦
    mixed_plan = plan_mixed_battalion(raw, lambda _text, _pos: "any")
    if mixed_plan is not None:
        covered.append(mixed_plan.span)
        # 双侧共存：同需求另一方单兵种营计划跨度一并覆盖，
        # 避免组织词表把已可展开的单兵种营误报软拦（B-3.1）
        for plan in plan_organizations(raw, lambda _text, _pos: "any"):
            covered.append(plan.span)
    else:
        mixed = mixed_battalion_span(raw)
        if mixed:
            start, end, text = mixed
            covered.append((start, end))
            flags.append(
                _flag(
                    raw,
                    "unsupported",
                    "organization",
                    "混编营/合成单位不在当前 Laydown 模型"
                    "（一个营下辖两种兵种连需要跨平台指挥链）",
                    (start, end),
                    blocking="soft",
                    text=text.strip(),
                )
            )
        elif plan_organizations(raw, lambda _text, _pos: "any"):
            return []
    for pattern in (_ORG_UNIT_COUNT, _ORG_LEVEL_WORDS):
        for match in pattern.finditer(raw):
            start, end = match.span()
            if "防空" in match.group(0):
                continue
            if any(outer[0] < end and start < outer[1] for outer in iads_spans):
                continue
            if any(outer[0] <= start and end <= outer[1] for outer in covered):
                continue
            covered.append((start, end))
            flags.append(
                _flag(
                    raw,
                    "unsupported",
                    "organization",
                    "编制层级/聚合单元不在当前 Laydown 模型"
                    "（支持旅/团—营—连单一兵种，混编与合成单位不支持）",
                    match.span(),
                    blocking="soft",
                )
            )
    return flags


def _iads_flags(raw: str) -> list[CapabilityFlagFact]:
    facts = extract_iads(raw)
    if not facts:
        match = _IADS_WORD_RE.search(raw)
        if match is None:
            return []
        return [
            _flag(
                raw,
                "unsupported",
                "iads_variant",
                "IADS 只支持显式五节点单链模板，当前写法不在支持范围",
                match.span(),
                blocking="soft",
            )
        ]
    fact = facts[0]
    span = (fact.ref.start, fact.ref.end)
    dual_nodes = (
        fact.commander == 1
        and fact.battalions == 2
        and fact.early_warning_radars == 1
        and fact.acquisition_radars == 2
        and fact.tracking_radars == 2
        and fact.launchers == 2
    )
    if fact.multiple and not fact.dual_battalion:
        if dual_nodes:
            reason = (
                "IADS 双防空营只支持 2 架敌方 UCAV 目标（每营 1 个）；当前目标数量/类型不在支持范围"
            )
        else:
            reason = (
                "IADS 只支持单营单链或双防空营完整委派模板"
                "（1 个防空指挥所 + 1 部预警雷达 + 2 个防空营各配 TAR/TTR/发射器 + 2 个目标）；"
                "3 营及以上、多指挥所/分布式 C2 不支持"
            )
        return [
            _flag(
                raw,
                "unsupported",
                "iads_multi",
                reason,
                span,
                blocking="soft",
            )
        ]
    if not fact.complete:
        return [
            _flag(
                raw,
                "unsupported",
                "iads_chain_incomplete",
                "IADS 单链需要同时显式给出防空指挥所、防空营、预警雷达、搜索雷达、"
                "跟踪雷达、防空导弹发射器和敌方空中目标",
                span,
                blocking="soft",
            )
        ]
    flags: list[CapabilityFlagFact] = []
    if _IADS_IFF_RE.search(raw):
        reason: str | None = None
        if fact.neutral_side is None:
            reason = "未提供非敌对目标，IFF 过滤无法验证，只按官方敌我权限生成"
        elif _IADS_IFF_UNSUPPORTED_RE.search(raw):
            reason = "未知目标或友方/中立实弹 IFF 处置仍不支持"
        if reason is not None:
            flags.append(
                _flag(
                    raw,
                    "approximated",
                    "iads_iff",
                    reason,
                    span,
                    blocking="none",
                )
            )
    units, _ = extract_units(raw)
    _declared_targets = [
        unit
        for unit in units
        if unit.side == fact.target_side and unit.role_key == fact.target_role
    ]
    _target_pool = [u for u in _declared_targets if u.count] or _declared_targets
    total_target_uavs = sum(unit.count or 1 for unit in _target_pool)
    multi_reason: str | None = None
    if _IADS_SIMULTANEOUS_INTERCEPT_RE.search(raw):
        multi_reason = "IADS 单发射器按序接战，不支持单发射器同时并发拦截多目标"
    elif total_target_uavs > _IADS_MAX_TARGETS:
        multi_reason = f"IADS 单链单发射器最多支持 {_IADS_MAX_TARGETS} 架目标的分批拦截"
    if multi_reason is not None:
        flags.append(
            _flag(
                raw,
                "unsupported",
                "iads_multi_target",
                multi_reason,
                span,
                blocking="soft",
            )
        )
    return flags


def _emcon_flags(raw: str) -> list[CapabilityFlagFact]:
    match = _EMCON_BOUNDARY_RE.search(raw)
    if match is None or _EMCON_EXIT_RE.search(raw):
        return []
    return [
        _flag(
            raw,
            "approximated",
            "emcon_unbounded",
            "未说明何时解除静默，只能按持续雷达静默近似",
            match.span(),
            blocking="none",
        )
    ]


def _emcon_conflict_flags(raw: str) -> list[CapabilityFlagFact]:
    """识别“同一时段既要求静默、又要求连续主动搜索”的需求自相矛盾。

    只在原文给出显式同时性（“同时/同一时段/一并”）时成立：出现先后标记
    （“之后/随后/再”）或绝对时刻作用域（“第 60 秒后开机”）属于合法时序，
    不判冲突；双方阵营可确认且不同时也不判冲突（蓝方搜索不违反红方静默）。
    命中即按硬拦处置，让入口直接要求确认，而不是静默择一生成。
    """
    silent_hits = list(_EMCON_SILENT_RE.finditer(raw))
    active_hits = list(_RADAR_ACTIVE_RE.finditer(raw))
    if not silent_hits or not active_hits:
        return []
    flags: list[CapabilityFlagFact] = []
    for silent in silent_hits:
        for active in active_hits:
            if _SEARCH_NEGATED_RE.search(raw[max(0, active.start() - 6) : active.start()]):
                continue
            if silent.start() < active.start():
                between = raw[silent.end() : active.start()]
                span = (silent.start(), active.end())
            else:
                between = raw[active.end() : silent.start()]
                span = (active.start(), silent.end())
            if not (
                _SIMULTANEOUS_RE.search(between)
                or _SIMULTANEOUS_RE.search(raw[max(0, span[0] - 8) : span[0]])
            ):
                continue
            if _SEQUENCE_RE.search(between):
                continue
            if _TIME_SCOPE_RE.search(raw[max(0, span[0] - 12) : span[1]]):
                continue
            silent_side = side_at(raw, silent.start())
            active_side = side_at(raw, active.start())
            if silent_side and active_side and silent_side != active_side:
                continue
            flags.append(
                _flag(
                    raw,
                    "unsupported",
                    "emcon_conflict",
                    "同一时段同时要求雷达静默与连续主动雷达搜索，两项要求互斥，"
                    "无法在同一想定内同时满足；请确认以哪一项为准后再生成",
                    span,
                    blocking="hard",
                )
            )
            break
    return flags


_AIR_COOP_TRACKER_RE = re.compile(
    r"(预警机|空警|战斗机|侦察机|无人机|awacs|e-?2d|e-?3g|kj-?\d+)",
    re.IGNORECASE,
)


def _cooperative_domain_flags(raw: str) -> list[CapabilityFlagFact]:
    pattern = re.compile(
        r"(?:驱逐舰|舰艇|军舰|潜艇).{0,24}(?:A\s*射\s*B\s*导|协同制导|协同接战|协同交战|中继制导|CEC)",
        re.IGNORECASE,
    )
    match = pattern.search(raw)
    if match is None or _AIR_COOP_TRACKER_RE.search(raw):
        return []
    return [
        _flag(
            raw,
            "unsupported",
            "cooperative_engagement_domain",
            "当前 A射B导 生产闭环只支持空中/海空协同（需空中跟踪平台）；纯水面/水下协同制导未实现",
            match.span(),
        )
    ]


def _weapon_model_flags(raw: str) -> list[CapabilityFlagFact]:
    """需求点名具体武器型号时，导引头参数未审校，必须显式披露为近似。

    与 `apply_weapon_models` Pass 用同一套型号识别，保证“报告近似”与
    “实际绑定导引头”口径一致，不会出现绑了却没报告的情况。
    """
    from afsim_lg.domain.requirement.extract_loadout import extract_weapon_models

    flags: list[CapabilityFlagFact] = []
    for fact in extract_weapon_models(raw):
        flags.append(
            _flag(
                raw,
                "approximated",
                "weapon_seeker",
                "弹载导引头参数来自 CMO 语料且为 needs_review，只支持主动雷达型；"
                "半主动/红外/激光仍按理想跟踪近似",
                (fact.ref.start, fact.ref.end),
                blocking="none",
                afsim_side="has",
            )
        )
    return flags


def extract_capability_flags(raw: str) -> list[CapabilityFlagFact]:
    """抽取能力边界事实；硬拦、软拦与 AFSIM 侧证据由消费层映射。"""
    flags = _regex_flags(raw, _UNSUPPORTED_RULES, "unsupported")
    flags.extend(_cooperative_domain_flags(raw))
    flags.extend(_range_flags(raw))
    flags.extend(_orbit_flags(raw))
    flags.extend(_organization_flags(raw))
    flags.extend(_iads_flags(raw))
    flags.extend(
        _regex_flags(raw, _APPROXIMATED_RULES, "approximated", blocking="none")
    )
    flags.extend(_weapon_model_flags(raw))
    flags.extend(_emcon_flags(raw))
    flags.extend(_emcon_conflict_flags(raw))
    unique: list[CapabilityFlagFact] = []
    seen: set[tuple[str, str, int, int]] = set()
    for flag in flags:
        key = (flag.status, flag.category, flag.ref.start, flag.ref.end)
        if key in seen:
            continue
        seen.add(key)
        unique.append(flag)
    unique.sort(key=lambda flag: flag.ref.start)
    return unique
