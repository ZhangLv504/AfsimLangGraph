"""组件预设：把已验证的传感器/处理器块抽成“具名组件”。

AFSIM 允许在全局作用域定义 `sensor 名字 基类型`，平台类型里只写
`sensor 实例名 组件名` 引用它（`demos/shooter` 就是这种写法，实测 2.9 通过）。
于是同一部雷达只定义一次、多个平台类型共用；客户给一部雷达时，只换引用名，
平台类型其余部分（mover、处理器、数据链、挂载）一律不动。

组件还能被**派生**：`sensor 客户雷达 默认雷达` 后只写差异命令。实测派生会继承
发射机/接收机/天线，覆写 `one_m2_detect_range` 立即生效，所以“默认预设 + 客户
只改几个参数”不需要客户重写整块。

文本不另起一套：全部取自 `laydown/render.py` 里已经跑通的块函数，去缩进、改名
即可，避免两份参数体系漂移。
"""

from dataclasses import dataclass

from afsim_lg.laydown.render import (
    DEFAULT_ARM_RANGE_KM,
    DEFAULT_ATGM_RANGE_KM,
    DEFAULT_FIRE_GAP_SEC,
    DEFAULT_TBM_RANGE_KM,
    DEFAULT_GUN_RANGE_KM,
    DEFAULT_RADAR_RANGE_NM,
    DEFAULT_SPAA_RANGE_KM,
    FIRE_ITEMS,
    MISSILE_LAUNCH_ENVELOPE_KM,
    _comm_block,
    _eoir_block,
    _esm_block,
    _jammer_block,
    _radar_block,
    _shooter_block,
    _track_processor,
    _weapon_block,
)
from afsim_lg.laydown.schema import PlatformSpec

@dataclass(frozen=True)
class Component:
    """一个具名组件：定义文本 + 在平台类型里的挂载行。"""

    key: str
    text: str
    # 挂载行（不含缩进），如 `sensor radar RADAR_148KM_9000MHZ`；
    # 干扰机是"武器 + 控制处理器"两件套，所以这里允许有多条
    mounts: tuple[str, ...]

    @property
    def filename(self) -> str:
        """组件文件路径：一组件一文件，名字与组件 key 一致。"""
        return f"components/{self.key.lower()}.txt"


def _dedent(lines: list[str]) -> list[str]:
    """把平台类型内部的三空格缩进去掉，变成全局定义的格式。"""
    return [line[3:] if line.startswith("   ") else line for line in lines]


def _rehead(lines: list[str], old: str, new: str) -> str:
    """改写组件头（实例名 → 组件名），其余行原样保留。"""
    text = "\n".join(_dedent(lines)).replace(old, new, 1)
    return text + "\n"


def _end_keyword(mount: str) -> str:
    """挂载行首词决定闭合关键字：`sensor ...` → `end_sensor`。"""
    return f"end_{mount.split()[0]}"


def mount_lines(component: Component) -> list[str]:
    """把组件挂载成 platform_type 内的三空格缩进块。"""
    lines: list[str] = []
    for mount in component.mounts:
        lines.append(f"   {mount}")
        lines.append(f"   {_end_keyword(mount)}")
    return lines


def _range_label(range_km: float | None) -> str:
    """探测距离进名字：没给距离时用模板默认值，名字与产物保持一致。"""
    return f"{round(range_km):g}KM" if range_km else f"{DEFAULT_RADAR_RANGE_NM:g}NM"


def radar(
    range_km: float | None,
    frequency_mhz: float,
    *,
    reports_side: bool = False,
    initially_on: bool = True,
) -> Component:
    """搜索雷达预设：参数进名字，保证“一参数组合一组件”。"""
    key = f"RADAR_{_range_label(range_km)}_{frequency_mhz:g}MHZ".replace(".", "P")
    if reports_side:
        key += "_SIDE"
    if not initially_on:
        key += "_OFF"
    return Component(
        key=key,
        text=_rehead(
            _radar_block(
                frequency_mhz,
                range_km,
                reports_side=reports_side,
                initially_on=initially_on,
            ),
            "sensor radar WSF_RADAR_SENSOR",
            f"sensor {key} WSF_RADAR_SENSOR",
        ),
        mounts=(f"sensor radar {key}",),
    )


def eoir() -> Component:
    """光电/红外侦察预设：无参数，全场共用一个。"""
    return Component(
        key="EOIR_DEFAULT",
        text=_rehead(
            _eoir_block(), "sensor eoir WSF_EOIR_SENSOR", "sensor EOIR_DEFAULT WSF_EOIR_SENSOR"
        ),
        mounts=("sensor eoir EOIR_DEFAULT",),
    )


def esm(frequency_mhz: float, reports_side: bool = False) -> Component:
    """被动电子侦察预设：频段随场景雷达频率走。"""
    key = f"ESM_{frequency_mhz:g}MHZ" + ("_SIDE" if reports_side else "")
    return Component(
        key=key,
        text=_rehead(
            _esm_block(frequency_mhz, reports_side=reports_side),
            "sensor esm WSF_ESM_SENSOR",
            f"sensor {key} WSF_ESM_SENSOR",
        ),
        mounts=(f"sensor esm {key}",),
    )


def jammer(frequency_mhz: float, auto_start: bool = True) -> Component:
    """噪声干扰预设；行为接管时不生成静态开机处理器。

    脚本里 `PLATFORM.Weapon("jammer")` 认的是**实例名**，所以挂载行固定写
    `weapon jammer ...`，只有组件类型名带参数指纹。
    """
    key = f"JAMMER_{frequency_mhz:g}MHZ" + ("" if auto_start else "_BEHAVIOR")
    text = "\n".join(_dedent(_jammer_block(frequency_mhz, auto_start=auto_start)))
    text = text.replace(
        "weapon jammer WSF_RF_JAMMER", f"weapon {key}_RF WSF_RF_JAMMER", 1
    ).replace(
        "processor ecm WSF_SCRIPT_PROCESSOR",
        f"processor {key}_CTRL WSF_SCRIPT_PROCESSOR",
        1,
    )
    mounts = [f"weapon jammer {key}_RF"]
    if auto_start:
        mounts.append(f"processor ecm {key}_CTRL")
    return Component(
        key=key,
        text=text + "\n",
        mounts=tuple(mounts),
    )


def shooter(item: str, range_m: float) -> Component:
    """自动交战脚本预设：弹种与射程进名字，不同射程各自一份。

    直瞄（`gun`/`spaa`）与反坦克导弹的包线、离轴和发射节奏和空空导弹不同：
    炮塔全向、高炮 1 s 连射、反坦克导弹 5 s 一发，必须把这些参数一并传下去，
    否则蓝图链路会退化成“导弹式”的 40 km/45°/3 s。
    """
    key = f"SHOOTER_{item.upper()}_{round(range_m)}M"
    direct = item in ("gun", "spaa")
    anti_radiation = item == "arm"
    ballistic = item == "tbm"
    envelope_km = (
        DEFAULT_SPAA_RANGE_KM
        if item == "spaa"
        else DEFAULT_ATGM_RANGE_KM
        if item == "atgm"
        else DEFAULT_GUN_RANGE_KM
        if item == "gun"
        else DEFAULT_ARM_RANGE_KM
        if anti_radiation
        else DEFAULT_TBM_RANGE_KM
        if ballistic
        else MISSILE_LAUNCH_ENVELOPE_KM
    )
    fire_gap_sec = (
        1.0
        if item == "spaa"
        else 5.0
        if item == "atgm"
        else DEFAULT_FIRE_GAP_SEC
    )
    return Component(
        key=key,
        text=_rehead(
            _shooter_block(
                item,
                range_m,
                envelope_km,
                omni=direct or item == "atgm",
                emitter_only=anti_radiation,
                fire_gap_sec=fire_gap_sec,
            ),
            "processor shooter WSF_SCRIPT_PROCESSOR",
            f"processor {key} WSF_SCRIPT_PROCESSOR",
        ),
        mounts=(f"processor shooter {key}",),
    )


def track_proc(platform: PlatformSpec) -> Component:
    """航迹处理器预设：是否对外上报取决于该平台有没有数据链。

    上报目标是本阵营网络，所以名字必须带阵营——红蓝各一份，不能共用。
    """
    reporting = "comm" in platform.equipment or platform.commander
    key = f"TRACK_PROC_{platform.side.upper()}" + ("_RPT" if reporting else "")
    return Component(
        key=key,
        text=_rehead(
            _track_processor(platform),
            "processor track_proc WSF_TRACK_PROCESSOR",
            f"processor {key} WSF_TRACK_PROCESSOR",
        ),
        mounts=(f"processor track_proc {key}",),
    )


def weapon_mounts(platform: PlatformSpec, controls=None) -> list[str]:
    """武器挂载：弹量与装填是**挂载参数**，留在平台类型里，不进组件。

    武器类型（`weapon AAM WSF_EXPLICIT_WEAPON`）本来就在全局定义里，这条
    链路保持原样，不做组件化。
    """
    lines: list[str] = []
    for item in FIRE_ITEMS:
        if item in platform.equipment:
            lines += _weapon_block(
                item,
                platform.weapon_quantity,
                platform.magazine_depth,
                platform.reload_increment,
                cooperative=platform.name
                in getattr(controls, "coop_shooters", frozenset()),
            )
    return lines


def comm_mounts(platform: PlatformSpec) -> list[str]:
    """数据链挂载：加入本方网络与内部连线属于挂载配置，留在平台类型里。"""
    if "comm" in platform.equipment or platform.commander:
        return _comm_block(platform)
    return []


__all__ = [
    "Component",
    "comm_mounts",
    "eoir",
    "esm",
    "jammer",
    "mount_lines",
    "radar",
    "shooter",
    "track_proc",
    "weapon_mounts",
]
