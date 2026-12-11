"""阶段 46 战术行为 IR：纯领域结构，不依赖部署、渲染或模型端口。"""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator

MemberSlot = Literal["leader", "wingman", "flagship", "escort", "vanguard"]
SelectorKind = Literal["side", "group", "slot", "trigger_target", "nearest_hostile"]


class Selector(BaseModel):
    """统一对象选择器，指向阵营、平台组、实例槽位或触发目标。"""

    kind: SelectorKind
    side: Literal["red", "blue", "green", "white"] | None = None
    platform_name: str | None = None
    slot: MemberSlot | None = None

    @model_validator(mode="after")
    def _require_kind_conditions(self) -> "Selector":
        if self.kind == "side" and self.side is None:
            raise ValueError("kind 为 side 时必须提供 side")
        if self.kind == "slot" and self.slot is None:
            raise ValueError("kind 为 slot 时必须提供 slot")
        return self


TriggerType = Literal[
    "on_start",
    "on_time",
    "on_interval",
    "on_detect",
    "on_in_range",
    "on_track_received",
    "on_message_received",
    "on_under_attack",
    "on_track_lost",
]

ActionOp = Literal[
    "set_altitude_profile",
    "sensor_off",
    "sensor_on",
    "hold_fire",
    "engage_target",
    "share_track",
    "send_message",
    "maneuver_intercept",
    "maneuver_escort",
    "maneuver_evade",
    "jam_on",
    "jam_off",
    "cease_fire",
    "assign_task",
    "set_speed_profile",
    "maneuver_orbit",
]


class TriggerSpec(BaseModel):
    type: TriggerType
    observer: Selector | None = None
    target: Selector | None = None
    range_km: float | None = Field(default=None, gt=0)
    time_sec: float | None = Field(default=None, ge=0)
    interval_sec: float | None = Field(default=None, gt=0)


class ActionSpec(BaseModel):
    op: ActionOp
    target: Selector | None = None
    protect: Selector | None = None
    sensor: str | None = None
    weapon: str | None = None
    message_type: str | None = None
    profile: Literal["low", "medium", "high"] | None = None
    altitude_m: float | None = None
    speed_mps: float | None = Field(default=None, gt=0)
    duration_sec: float | None = Field(default=None, gt=0)
    count: int | None = Field(default=None, gt=0)
    interval_sec: float | None = Field(default=None, gt=0)
    frequency_mhz: float | None = Field(default=None, gt=0)
    bandwidth_mhz: float | None = Field(default=None, gt=0)


class AltitudeProfileSpec(BaseModel):
    """绑定对象的高度剖面；未给显式高度时由编译器按档位和平台包线处理。"""

    actor: Selector
    profile: Literal["low", "medium", "high"]
    altitude_m: float | None = Field(default=None, gt=0)
    source_quote: str


class BehaviorRule(BaseModel):
    id: str
    source_quote: str
    actor: Selector
    initial_state: list[Literal["hold_fire", "emcon_radar_off"]] = Field(default_factory=list)
    trigger: TriggerSpec
    actions: list[ActionSpec] = Field(min_length=1)
    macro_key: str | None = None
    resolution: Literal["exact", "approximated"] = "exact"
    approximation_note: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _fill_macro_actions(cls, value):
        """命中受控宏时补动作；显式动作优先，且不与宏共享可变对象。"""
        if not isinstance(value, dict):
            return value
        macro_key = value.get("macro_key")
        if macro_key is None:
            return value
        macro = TACTIC_MACRO_BY_KEY.get(macro_key)
        if macro is None:
            raise ValueError(f"未知战术宏：{macro_key}")
        result = {**value}
        if not result.get("actions"):
            result["actions"] = [action.model_dump() for action in macro.actions]
        if "resolution" not in value and macro.grounding_level == "approximated":
            result["resolution"] = "approximated"
        if not result.get("approximation_note") and macro.grounding_level == "approximated":
            result["approximation_note"] = macro.approximation_note
        return result


class UnmappedBehavior(BaseModel):
    source_quote: str
    reason: str
    category: str = "tactic_unmapped"


@dataclass(frozen=True)
class TacticMacro:
    key: str
    tier: Literal[1, 2, 3]
    aliases: tuple[str, ...]
    requires_equipment: tuple[str, ...]
    requires_comm: bool
    grounding_level: Literal["exact", "approximated", "unsupported"]
    approximation_note: str
    verifier_kind: str
    actions: tuple[ActionSpec, ...]


TACTIC_MACROS: tuple[TacticMacro, ...] = (
    TacticMacro(
        key="low_alt_penetration",
        tier=1,
        aliases=("低空突防", "低空渗透", "超低空突防", "低空接近"),
        requires_equipment=(),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="设置 400 m msl 低空高度剖面，挂载 FloatGrid 高程瓦片并开启地面雷达地形遮蔽检查。",
        verifier_kind="altitude_profile",
        actions=(ActionSpec(op="set_altitude_profile", profile="low"),),
    ),
    TacticMacro(
        key="targeted_attack",
        tier=1,
        aliases=("定向目标攻击", "攻击长机", "打击预警机", "优先打高价值目标"),
        requires_equipment=("radar",),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="目标可绑定到具体实例或槽位；武器类型由已配置装备决定。",
        verifier_kind="target_match",
        actions=(
            ActionSpec(op="hold_fire"),
            ActionSpec(op="engage_target"),
        ),
    ),
    TacticMacro(
        key="detect_and_counterattack",
        tier=1,
        aliases=("发现后反击", "探测后迎击", "见敌开火", "发现后交战"),
        requires_equipment=("radar",),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="只消费真实航迹，探测建立后才允许对触发目标开火。",
        verifier_kind="detection_before_fire",
        actions=(
            ActionSpec(op="hold_fire"),
            ActionSpec(op="engage_target", target=Selector(kind="trigger_target")),
        ),
    ),
    TacticMacro(
        key="emcon_ingress",
        tier=1,
        aliases=("电磁静默", "EMCON", "雷达静默", "关雷达接近"),
        requires_equipment=("radar",),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="仅约束雷达开关机，不隐含通信发射静默。",
        verifier_kind="sensor_state",
        actions=(
            ActionSpec(op="sensor_off", sensor="radar"),
            ActionSpec(op="sensor_on", sensor="radar"),
        ),
    ),
    TacticMacro(
        key="wingman_cover",
        tier=2,
        aliases=("僚机掩护", "长僚协同", "二号机护航", "僚机护航"),
        requires_equipment=("comm",),
        requires_comm=True,
        grounding_level="exact",
        approximation_note="长机通过数据链实时共享航迹，僚机静默接管航迹后执行伴随机动与迎击反击，并由遥测位移、伴随间距与发射时序闭环验收。",
        verifier_kind="wingman_cover",
        actions=(
            ActionSpec(op="share_track"),
            ActionSpec(op="maneuver_escort"),
            ActionSpec(op="engage_target", target=Selector(kind="trigger_target")),
        ),
    ),
    TacticMacro(
        key="escort_guard",
        tier=2,
        aliases=("护航巡逻", "前方护航", "伴随护航", "前出护航", "护航"),
        requires_equipment=(),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="护航机按相对受护目标阵位动态伴随跟随，并在受护目标周边出现敌方威胁航迹时前出迎击，由遥测伴随包线验收。",
        verifier_kind="escort_guard",
        actions=(ActionSpec(op="maneuver_escort"),),
    ),
    TacticMacro(
        key="dynamic_sead_jamming",
        tier=3,
        aliases=("动态电子压制", "动态SEAD", "截获即干扰", "按需压制", "按需干扰"),
        requires_equipment=("esm", "jammer"),
        requires_comm=False,
        grounding_level="exact",
        approximation_note=(
            "通过 WSF_ESM_SENSOR reports_pulsewidth 与 WsfRF_Jammer::StartJammingTrack "
            "从 ESM 航迹自动解算中心频率与脉宽倒数带宽（1/PW）实施噪声压制。"
        ),
        verifier_kind="dynamic_sead_jamming",
        actions=(ActionSpec(op="jam_on", weapon="jammer"),),
    ),
    TacticMacro(
        key="cooperative_engagement",
        tier=3,
        aliases=("A射B导", "A 射 B 导", "协同制导", "协同接战", "协同交战", "中继制导", "CEC"),
        requires_equipment=("radar", "comm"),
        requires_comm=True,
        grounding_level="exact",
        approximation_note="A 机雷达保持关闭，B 机真实雷达持续跟踪并通过显式 uplink 更新导弹。",
        verifier_kind="cooperative_engagement",
        actions=(
            ActionSpec(op="hold_fire"),
            ActionSpec(op="engage_target", target=Selector(kind="trigger_target")),
        ),
    ),
    TacticMacro(
        key="detect_and_report",
        tier=2,
        aliases=(
            "发现目标后发送",
            "发现后发送",
            "一旦发现目标就向",
            "航迹数大于 0 就向",
            "收到目标航迹消息就向",
            "仿真时间超过",
        ),
        requires_equipment=(),
        requires_comm=True,
        grounding_level="exact",
        approximation_note="按触发条件由发信平台经 datalink 显式发送 WsfMessage 至指定接收方。",
        verifier_kind="message_report",
        actions=(ActionSpec(op="send_message", message_type="REPORT"),),
    ),
    TacticMacro(
        key="periodic_report",
        tier=2,
        aliases=("定时发送", "周期发送", "定时上报", "周期通报"),
        requires_equipment=(),
        requires_comm=True,
        grounding_level="exact",
        approximation_note="按固定时间间隔经 datalink 周期发送 WsfMessage 至指定接收方。",
        verifier_kind="message_report",
        actions=(ActionSpec(op="send_message", message_type="STATUS_REPORT"),),
    ),
    TacticMacro(
        key="detect_jam_fire",
        tier=2,
        aliases=(
            "先探测再干扰后发射",
            "探测后干扰再发射",
            "先探测目标，再实施电子干扰，随后发射",
        ),
        requires_equipment=("radar", "jammer"),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="探测建立后先开启噪声干扰，延时 2 秒再按射程发射武器，确保探测→干扰→发射严格时序。",
        verifier_kind="detect_jam_fire",
        actions=(
            ActionSpec(op="hold_fire"),
            ActionSpec(op="jam_on", weapon="jammer"),
            ActionSpec(op="engage_target", target=Selector(kind="trigger_target")),
        ),
    ),
    TacticMacro(
        key="per_unit_salvo",
        tier=1,
        aliases=("各发射一枚导弹", "各发射1枚导弹", "分别发射一枚", "每架各发射"),
        requires_equipment=("radar",),
        requires_comm=False,
        grounding_level="exact",
        approximation_note="按平台实例各自计数，探测到目标后每架最多发射指定枚数。",
        verifier_kind="per_unit_salvo",
        actions=(
            ActionSpec(op="hold_fire"),
            ActionSpec(op="engage_target", target=Selector(kind="trigger_target"), count=1),
        ),
    ),
)

TACTIC_MACRO_BY_KEY: dict[str, TacticMacro] = {
    macro.key: macro for macro in TACTIC_MACROS
}

CONTROLLED_PHRASES = tuple(
    sorted(
        {
            alias
            for macro in TACTIC_MACROS
            if macro.tier <= 2 or macro.key in {"dynamic_sead_jamming", "cooperative_engagement"}
            for alias in macro.aliases
        },
        key=len,
        reverse=True,
    )
)
TARGETED_ATTACK_RE = re.compile(
    r"(?:攻击|打击|优先攻击|优先打击)\s*(?:红方|蓝方|绿方|白方|敌方|我方)?\s*"
    r"(?:高价值目标)?\s*(?:长机|僚机|预警机|指挥所|指挥节点|雷达站|防空阵地|航母|加油机|高价值目标|指定目标)"
)
COUNTERATTACK_RE = re.compile(
    r"(?:发现|探测)(?:到)?目标后[\s，,；;]*(?:再|立即|随即|实施|进行)*\s*"
    r"(?:反击|交战|迎击|开火)"
    r"|见敌(?:即)?(?:开火|拦截|迎击)"
)
WINGMAN_COVER_RE = re.compile(
    r"(?:(?:发现|探测)(?:到)?[^，。；;\n]{0,16}?后)?(?:僚机掩护|由僚机[^。；;\n]{0,40}?掩护[^。；;\n]{0,40}?反击)"
)
ESCORT_GUARD_RE = re.compile(
    r"(?:(?:另有|红方|蓝方|绿方|白方|我方|敌方)?\s*(?:\d+|[一二两三四五六七八九十])?\s*(?:架|艘)?[^，。；;\n]{0,20}?)?"
    r"(?:护航巡逻|伴随护航|前出护航|护航)"
)
DYNAMIC_SEAD_RE = re.compile(
    r"(?:(?:发现|探测)(?:到)?[^，。；;\n]{0,16}?后(?:实施|进行)?)?"
    r"(?:动态电子压制|动态\s*SEAD|截获即干扰|按需压制|按需干扰)",
    re.IGNORECASE,
)
COOPERATIVE_RE = re.compile(
    r"(?:A\s*射\s*B\s*导(?:\s*(?:协同制导|协同接战|协同交战))?"
    r"|协同制导|协同接战|协同交战|中继制导|\bCEC\b)",
    re.IGNORECASE,
)
DETECT_REPORT_RE = re.compile(
    r"(?:"
    r"(?:一旦)?(?:发现|探测)(?:到)?[^，。；;\n]{0,24}?(?:后|就)"
    r"|一旦(?:收到[^，。；;\n]{0,16}?航迹[^，。；;\n]{0,8}?|航迹数?\s*(?:大于|>)\s*0|仿真时间\s*(?:超过|大于|达到|>=|>)\s*\d+(?:\.\d+)?\s*(?:秒|s|分钟|min))"
    r"\s*(?:就|立即|随即)?"
    r")\s*向[^，。；;\n]{1,32}?(?:发送|通报)[^，。；;\n]{0,16}?(?:消息|航迹|告警|情报|摘要|引导|坐标|敌情|状态)"
)
PERIODIC_REPORT_RE = re.compile(
    r"(?:每隔|每)\s*\d+(?:\.\d+)?\s*(?:秒|s|分钟|min)[^，。；;\n]{0,6}?向[^，。；;\n]{1,32}?(?:发送|通报)[^，。；;\n]{0,16}?(?:消息|航迹|告警|情报|摘要|引导|坐标|敌情|状态)"
)
DETECT_JAM_FIRE_RE = re.compile(
    r"(?:(?:红方|蓝方|绿方|白方|我方|敌方)[^，。；;\n]{0,8}?)?"
    r"(?:先)?(?:探测|发现)(?:到)?[^。；;\n]{0,16}?[，,；;\s]*"
    r"(?:再|然后|随后)(?:实施|开启|进行)?[^。；;\n]{0,10}?(?:电子干扰|噪声干扰|干扰压制|干扰)"
    r"[，,；;\s]*(?:再|然后|随后|后)(?:实施|进行)?[^。；;\n]{0,10}?(?:发射|开火|攻击|打击)[^，。；;\n]{0,12}"
)
PER_UNIT_SALVO_RE = re.compile(
    r"(?:每架|每艘|每辆|各自|分别)[^，。；;\n]{0,20}?"
    r"(?:(?:发现|探测)(?:到)?[^，。；;\n]{0,12}?后)?[^，。；;\n]{0,8}?"
    r"(?:各|分别)?(?:发射|开火|齐射)\s*(?:\d+|[一二两三四五六七八九十])\s*枚[^，。；;\n]{0,8}"
)
CONTROLLED_TACTIC_REGEXES = (
    ("detect_jam_fire", DETECT_JAM_FIRE_RE),
    ("per_unit_salvo", PER_UNIT_SALVO_RE),
    ("targeted_attack", TARGETED_ATTACK_RE),
    ("detect_and_counterattack", COUNTERATTACK_RE),
    ("wingman_cover", WINGMAN_COVER_RE),
    ("escort_guard", ESCORT_GUARD_RE),
    ("dynamic_sead_jamming", DYNAMIC_SEAD_RE),
    ("cooperative_engagement", COOPERATIVE_RE),
    ("detect_and_report", DETECT_REPORT_RE),
    ("periodic_report", PERIODIC_REPORT_RE),
)


def has_controlled_tactic(raw: str) -> bool:
    """判断是否命中现有受控战术，不把普通攻击或交战整体行为化。"""
    if not raw:
        return False
    lowered = raw.lower()
    return any(phrase.lower() in lowered for phrase in CONTROLLED_PHRASES) or any(
        pattern.search(raw) for _, pattern in CONTROLLED_TACTIC_REGEXES
    ) or bool(re.search(r"\bEMCON\b", raw, re.IGNORECASE))

TIER3_GATES: dict[str, str] = {
    "dynamic_sead_jamming": (
        "已证实 WSF_ESM_SENSOR reports_pulsewidth → WsfRF_Jammer::StartJamming(technique, trk) "
        "从航迹自动解算频率与脉宽倒数带宽（1/PW）且 Noise_J/N >= 10 dB；已准入为 exact"
    ),
    "cooperative_engagement": (
        "探针 7 已证实 A 雷达全程关闭、B 真实雷达持续跟踪、显式 "
        "WSF_UPLINK_PROCESSOR、无 WSF_PERFECT_TRACKER、30 次中段更新并命中；"
        "已准入为 exact，生产验收要求多次上行先于命中"
    ),
}


class BehaviorSpecPayload(BaseModel):
    """Stage 2 普通 JSON 抽取结果，仅包含三个行为相关列表。"""

    altitude_profiles: list[AltitudeProfileSpec] = Field(default_factory=list)
    behaviors: list[BehaviorRule] = Field(default_factory=list)
    unmapped_behaviors: list[UnmappedBehavior] = Field(default_factory=list)
