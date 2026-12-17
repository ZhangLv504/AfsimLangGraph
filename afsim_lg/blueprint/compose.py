"""把部署结构组装成 AFSIM 原生的三层工程。

三层是引擎自己的组织方式（`demos/shooter` 就这么写），不是本项目的发明：

    globals.txt        全局定义：雷达特征、天线、气动、战斗部、导弹平台与武器类型
    components/*.txt   组件蓝图：一组件一文件，`sensor 名字 基类型 ... end_sensor`
    main.txt           平台层：include 前两层 + platform_type 只写引用 + 平台实例

这样做的收益是**可替换**：客户给一部雷达，只把 `sensor radar <类型>` 这一行的
类型换掉，mover、航迹处理器、数据链、武器挂载全都不动；客户只想改几个参数时，
用派生组件（`sensor 客户雷达 默认雷达` + 差异）即可，不用重写整块。

与单文件链路的取舍：参数（探测距离、频率、弹量、射程）在**生成期**决定，参数
不同的组合各生成一个具名组件——AFSIM 的组件是静态类型，装到平台上改不了
`mode` 内的参数，指纹命名是唯一稳妥的落地方式。
"""

from dataclasses import dataclass, field
from pathlib import Path
import re

from afsim_lg.afsim_ir import (
    BlueprintFile,
    Component as IRComponent,
    PlatformInstance,
    PlatformType,
    Scenario,
    TextBlock,
    parse_type_components,
    serialize_blueprint,
)
from afsim_lg.catalog import build as build_component
from afsim_lg.catalog import get as get_component
from afsim_lg.blueprint import catalog
from afsim_lg.blueprint.customer import CustomerComponent
from afsim_lg.config import get_settings
from afsim_lg.laydown.layout import place_instance_route
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.render import (
    DEFAULT_MORTAR_RANGE_KM,
    FIRE_ITEMS,
    ROCKET_SALVO,
    default_fire_range_km,
    _artillery_block,
    _artillery_weapon_block,
    _space_type_block,
    artillery_table,
    mortar_table,
    rocket_table,
    EVENT_ENABLES,
    IADS_EVENT_NAMES,
    _globals,
    _model_signature_name,
    _platform_instance,
    build_platform_component,
    build_sensor_builds,
    iads_chains,
    iads_instances,
    iads_platform_names,
    iads_platform_types,
    render_type_name,
    instance_creation_sec,
    instance_names,
    mover_of,
    resolve_routes,
    sensor_spec_params,
    type_name,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec

# 派生覆盖可以写成 "default"，表示“派生自本场景按参数生成的那个预设”
DEFAULT_BASE = "default"


@dataclass
class Blueprint:
    """一次蓝图装配的产物。"""

    files: dict[str, str]
    # 用到（或为派生而生成）的组件 key，按文件名排序
    components: tuple[str, ...] = ()
    # 槽位 → 客户覆盖摘要，写进 manifest
    overrides: dict[str, dict] = field(default_factory=dict)
    ir: Scenario | None = None


def _scene_weapon_range(platform: PlatformSpec) -> float:
    """交战门限（米）：与单文件链路共用弹种默认射程表。"""
    if platform.weapon_range_km:
        return platform.weapon_range_km * 1000.0
    return default_fire_range_km(platform.equipment) * 1000.0


def _component_for_slot(slot: str, platform: PlatformSpec, laydown: Laydown, controls=None) -> IRComponent:
    if slot in {"radar", "eoir", "esm", "jammer"}:
        defaults, overrides, protected = sensor_spec_params(
            platform,
            slot,
            laydown.radar_frequency_mhz,
            laydown.radar_range_km,
            controls,
        )
        return build_platform_component(
            platform, slot, defaults, overrides=overrides, protected=protected
        ).component
    definition = get_component(slot)
    if slot == "track_proc":
        params = {
            "side": platform.side,
            "reporting": "comm" in platform.equipment or platform.commander,
        }
    elif slot == "shooter":
        item = next(item for item in FIRE_ITEMS if item in platform.equipment)
        params = {
            "item": item,
            "range_m": _scene_weapon_range(platform),
        }
        # 与单文件链路一致：SAM 显式射程时包线取平台射程（B-2）
        if item == "sam" and platform.weapon_range_km:
            params["envelope_km"] = float(platform.weapon_range_km)
    else:
        params = {}
    return build_component(definition.key, params).component


class _Collector:
    """组件收集器：同 key 必须同文本，否则是参数指纹漏了字段。"""

    def __init__(self) -> None:
        self.items: dict[str, IRComponent] = {}

    def __call__(self, component: IRComponent) -> list[str]:
        node = component
        existing = self.items.get(node.key)
        if existing is not None and existing.text != node.text:
            raise ValueError(
                f"组件 {node.key} 被生成了两份不同内容："
                "参数指纹没有覆盖全部可变参数"
            )
        self.items[node.key] = node
        return catalog.mount_lines(component)

    def keys(self) -> list[str]:
        return sorted(self.items)


def _resolve_base(
    slot: str,
    override: CustomerComponent,
    laydown: Laydown,
    template: PlatformSpec,
    collector: _Collector,
) -> str:
    """把覆盖配置的 base 解析成实际存在的组件类型名。

    `"default"` 是给配置作者用的省心写法：自动落到本场景按参数生成的那个预设，
    免得让客户去猜 `RADAR_148KM_9000MHZ` 这种指纹名字。
    """
    if override.base != DEFAULT_BASE:
        if override.base not in collector.items:
            raise ValueError(
                f"槽位「{slot}」的派生基类型 {override.base} 没有定义；"
                f"可用 {DEFAULT_BASE} 或已生成的组件：{collector.keys()}"
            )
        return override.base or ""
    if slot not in {"radar", "eoir", "esm"}:
        raise ValueError(
            f"槽位「{slot}」不支持 base=default，请写明确的组件类型名"
        )
    component = _component_for_slot(slot, template, laydown)
    collector(component)
    return component.key


def _mount_slot(
    slot: str,
    platform: PlatformSpec,
    laydown: Laydown,
    overrides: dict[str, CustomerComponent],
    collector: _Collector,
    controls=None,
) -> list[str]:
    """挂载一个传感器/处理器槽位：有客户覆盖就换引用，否则走预设。"""
    override = overrides.get(slot)
    if override is not None:
        instance = {
            "radar": "radar",
            "eoir": "eoir",
            "esm": "esm",
            "jammer": "jammer",
            "track_proc": "track_proc",
            "shooter": "shooter",
        }[slot]
        keyword = (
            "sensor"
            if slot in {"radar", "eoir", "esm"}
            else ("weapon" if slot == "jammer" else "processor")
        )
        return [f"   {keyword} {instance} {override.type_name}", f"   end_{keyword}"]
    if slot in {"radar", "eoir", "esm", "jammer"}:
        lines: list[str] = []
        for built in build_sensor_builds(
            platform,
            slot,
            laydown.radar_frequency_mhz,
            laydown.radar_range_km,
            controls,
        ):
            lines += collector(built.component)
        return lines
    component = _component_for_slot(slot, platform, laydown, controls)
    return collector(component)


def _platform_type_block(
    platform: PlatformSpec,
    laydown: Laydown,
    overrides: dict[str, CustomerComponent],
    collector: _Collector,
    controls=None,
    type_label: str | None = None,
) -> list[str]:
    """平台类型：mover 内联，传感器/处理器只写引用，武器与数据链写挂载。"""
    model = model_by_key(platform.model)
    lines = [f"platform_type {type_label or type_name(platform)} WSF_PLATFORM"]
    if model and model.radar_rcs_m2 is not None:
        # 签名块名只有 render 一处定义，蓝图链路复用它，避免两边各写一份
        lines.append(f"   radar_signature {_model_signature_name(model)}")
    if platform.domain == "space":
        # 卫星不参与组件化：轨道 mover 与对地传感器复用单文件链路的同一段文本
        lines += _space_type_block(platform)
        lines.append("end_platform_type")
        return lines
    if platform.domain == "air":
        lines.append("   spatial_domain air")
    lines += [f"   mover {mover_of(platform)}", "   end_mover", ""]

    if "mortar" in platform.equipment:
        # 迫击炮与榴弹炮共用隐式武器链路，差别在射表族与战斗部
        table = mortar_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    if "rocket" in platform.equipment:
        # 火箭炮与管式炮共用隐式武器链路，差别在 elevation 表与齐射发数
        table = rocket_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(
            table, platform.weapon_range_km or table.max_km, ROCKET_SALVO
        )
    if "artillery" in platform.equipment:
        # 间瞄不走组件化：射表与武器同名，整块复用单文件链路的文本
        table = artillery_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    for slot in ("radar", "eoir", "esm", "jammer"):
        if slot in platform.equipment:
            lines += _mount_slot(slot, platform, laydown, overrides, collector, controls)
    lines += catalog.weapon_mounts(platform, controls)
    if (
        set(FIRE_ITEMS) & set(platform.equipment)
        and platform.name not in getattr(controls, "skip_shooter", frozenset())
    ):
        lines += _mount_slot("shooter", platform, laydown, overrides, collector, controls)
    if (
        "radar" in platform.equipment
        or "comm" in platform.equipment
        or (
            "esm" in platform.equipment
            and platform.name in getattr(controls, "reports_side", frozenset())
        )
    ):
        lines += _mount_slot("track_proc", platform, laydown, overrides, collector, controls)
    lines += catalog.comm_mounts(platform)

    lines.append("end_platform_type")
    return lines


def _customer_blocks(
    overrides: dict[str, CustomerComponent],
    laydown: Laydown,
    template: PlatformSpec,
    collector: _Collector,
    root: Path,
) -> tuple[dict[str, str], str]:
    """收集客户组件文件与派生块。

    Returns:
        (客户文件映射, 派生块文本)；没有客户覆盖时都是空。
    """
    files: dict[str, str] = {}
    derived: list[str] = []
    for slot in sorted(overrides):
        override = overrides[slot]
        for name in override.files:
            path = Path(name)
            if not path.is_absolute():
                path = root / path
            content = path.read_text(encoding="utf-8")
            target = f"customer/{path.name}"
            if target in files and files[target] != content:
                raise ValueError(f"客户组件文件重名：{path.name}")
            files[target] = content
        block_lines = []
        # 只有写了 base 才是“派生”；只给 files 的整体替换不需要生成任何块
        if override.base is not None and override.keyword is not None:
            base = _resolve_base(slot, override, laydown, template, collector)
            block_lines.append(f"{override.keyword} {override.type_name} {base}")
            block_lines += [f"   {line}" for line in override.overrides]
            block_lines.append(f"end_{override.keyword}")
            derived.append("\n".join(block_lines) + "\n")
    return files, "\n".join(derived)


def _compose_legacy(
    laydown: Laydown,
    overrides: dict[str, CustomerComponent] | None = None,
    root: Path | None = None,
) -> Blueprint:
    """按三层结构装配工程。

    Args:
        laydown: 已归一化的部署结构。
        overrides: 客户组件覆盖表；空表示全部走预设。
        root: 客户文件相对路径的解析基准，默认工程根。

    Returns:
        文件名到内容的映射（含 main.txt / globals.txt / components/*）。

    Raises:
        ValueError: 组件内容冲突、派生基类型缺失、客户文件缺失。
    """
    from afsim_lg.laydown.behavior_compiler import BehaviorControls, behavior_controls
    from afsim_lg.laydown.terrain import needs_low_alt_terrain

    overrides = overrides or {}
    root = root or get_settings().project_root
    collector = _Collector()
    routes = resolve_routes(laydown)
    controls = behavior_controls(laydown) if getattr(laydown, "behaviors", None) else None
    if needs_low_alt_terrain(laydown):
        if controls is None:
            controls = BehaviorControls(terrain_masking=True)
        else:
            controls.terrain_masking = True

    # 同型且行为控制一致的平台共用 platform_type；控制不同必须拆分类型。
    iads_names = iads_platform_names(laydown)
    seen: dict[str, PlatformSpec] = {}
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        seen.setdefault(render_type_name(platform, controls), platform)

    main: list[str] = [
        f"# 想定：{laydown.scenario}",
        f"# 生成方式：蓝图链路（平台类型 + 组件蓝图 + 全局定义），"
        f"时长 {laydown.duration_sec:g} 秒",
        "",
    ]

    type_lines: list[str] = []
    for platform in seen.values():
        type_lines += _platform_type_block(
            platform,
            laydown,
            overrides,
            collector,
            controls,
            type_label=render_type_name(platform, controls),
        )
        type_lines.append("")
    # IADS 族专属类型块由模板确定性生成，不拆分到客户可覆盖组件
    for platform_type in iads_platform_types(laydown):
        type_lines += list(platform_type.lines)
        type_lines.append("")

    customer_files, derived = (
        _customer_blocks(overrides, laydown, next(iter(seen.values())), collector, root)
        if overrides and seen
        else ({}, "")
    )

    # include 顺序：全局定义 → 客户自带文件 → 预设组件 → 派生块（依赖基类型）
    main.append("include_once globals.txt")
    for name in sorted(customer_files):
        main.append(f"include_once {name}")
    for key in collector.keys():
        main.append(f"include_once {collector.items[key].filename}")
    if derived:
        main.append("include_once components/customer_overrides.txt")
    main.append("")

    main += type_lines
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        route = routes[platform.name]
        for index, name in enumerate(instance_names(platform)):
            placed = place_instance_route(platform, route, index)
            main += _platform_instance(
                platform,
                name,
                placed,
                instance_creation_sec(platform, index),
                index=index,
                type_label=render_type_name(platform, controls),
                laydown=laydown,
            )
            main.append("")
    for instance in iads_instances(laydown):
        main += list(instance.lines)
        main.append("")

    event_names = list(EVENT_ENABLES)
    if iads_chains(laydown):
        event_names += IADS_EVENT_NAMES
    if getattr(laydown, "behaviors", None):
        event_names += ["SENSOR_TURNED_OFF", "SENSOR_TURNED_ON"]
    if any(
        rule.macro_key == "cooperative_engagement"
        or getattr(getattr(rule, "trigger", None), "type", None) == "on_track_lost"
        for rule in getattr(laydown, "behaviors", [])
    ):
        event_names += [
            "SENSOR_TRACK_UPDATED",
            "SENSOR_TRACK_DROPPED",
            "LOCAL_TRACK_INITIATED",
            "LOCAL_TRACK_UPDATED",
            "LOCAL_TRACK_DROPPED",
        ]
    main.append("event_output")
    main.append("   file output/events.evt")
    # 与单文件格式保持一致：事件只换排版不换内容，物理行数降到与记录数同级
    main.append("   print_single_line_per_event true")
    main += [f"   enable {name}" for name in event_names]
    main.append("end_event_output")
    main.append("")
    main.append(f"end_time {laydown.duration_sec:g} sec")
    main.append("")

    files: dict[str, str] = {"globals.txt": "\n".join(_globals(laydown, routes)) + "\n"}
    files.update(customer_files)
    for key in collector.keys():
        component = collector.items[key]
        files[component.filename] = component.text
    if derived:
        files["components/customer_overrides.txt"] = derived
    files["main.txt"] = "\n".join(main)

    return Blueprint(
        files=files,
        components=tuple(collector.keys()),
        overrides={
            slot: item.summary() for slot, item in sorted(overrides.items())
        },
    )


_TYPE_LINE = re.compile(r"^platform_type\s+(\S+)\s+(\S+)")
_PLATFORM_LINE = re.compile(r"^platform\s+(\S+)\s+(\S+)")


def _blueprint_ir(blueprint: Blueprint, laydown: Laydown) -> Scenario:
    main_lines = tuple(blueprint.files["main.txt"].splitlines())
    platform_types: list[PlatformType] = []
    index = 0
    while index < len(main_lines):
        match = _TYPE_LINE.match(main_lines[index])
        if match is None:
            index += 1
            continue
        end = index + 1
        while end < len(main_lines) and main_lines[end] != "end_platform_type":
            end += 1
        block = main_lines[index : end + 1]
        platform_types.append(
            PlatformType(
                name=match.group(1),
                base_type=match.group(2),
                lines=block,
                components=parse_type_components(block),
            )
        )
        index = end + 1

    platforms = tuple(
        PlatformInstance(
            name=match.group(1),
            type_name=match.group(2),
            lines=(line,),
        )
        for line in main_lines
        if (match := _PLATFORM_LINE.match(line)) is not None
    )
    components: list[IRComponent] = []
    for name, text in blueprint.files.items():
        if not name.startswith("components/") or name.endswith("customer_overrides.txt"):
            continue
        key = Path(name).stem.upper()
        first = text.splitlines()[0].split() if text.splitlines() else []
        components.append(
            IRComponent(
                key=key,
                family=key.split("_", 1)[0].lower(),
                name=key,
                base_type=first[2] if len(first) >= 3 else None,
                text=text,
            )
        )
    event_start = main_lines.index("event_output")
    event_end = main_lines.index("end_event_output", event_start) + 1
    return Scenario(
        duration_sec=laydown.duration_sec,
        globals=(TextBlock("globals", blueprint.files["globals.txt"]),),
        platform_types=tuple(platform_types),
        platforms=platforms,
        event_output=TextBlock("event_output", "\n".join(main_lines[event_start:event_end])),
        main_lines=main_lines,
        files=tuple(BlueprintFile(name, text) for name, text in blueprint.files.items()),
        components=tuple(components),
        metadata=(("chain", "blueprint"),),
    )


def compose(
    laydown: Laydown,
    overrides: dict[str, CustomerComponent] | None = None,
    root: Path | None = None,
) -> Blueprint:
    """通过 IR 序列化三层蓝图；IADS 族全局定义入 globals、模板类型与实例入 main。"""
    legacy = _compose_legacy(laydown, overrides, root)
    ir = _blueprint_ir(legacy, laydown)
    files = serialize_blueprint(ir)
    return Blueprint(
        files=files,
        components=legacy.components,
        overrides=legacy.overrides,
        ir=ir,
    )


def render_blueprint(
    laydown: Laydown,
    overrides: dict[str, CustomerComponent] | None = None,
    root: Path | None = None,
) -> dict[str, str]:
    """给 `deploy(render_fn=...)` 用的渲染入口，只返回文件映射。"""
    return compose(laydown, overrides, root).files


class BlueprintRenderer:
    """可调用的三层渲染器，同时把组件清单写回报告的 meta。"""

    def __init__(
        self,
        overrides: dict[str, CustomerComponent],
        meta: dict,
        root: Path | None = None,
    ) -> None:
        self.overrides = overrides
        self.meta = meta
        self.root = root

    def __call__(self, laydown: Laydown) -> dict[str, str]:
        blueprint = compose(laydown, self.overrides, self.root)
        self.meta["components"] = list(blueprint.components)
        self.meta["customer"] = blueprint.overrides
        return blueprint.files


def _patch_checks(checks: list[dict], overrides: dict[str, CustomerComponent]) -> list[dict]:
    """客户组件接管雷达后，把“探测距离”从数值比对降级为说明。"""
    if not overrides:
        return checks
    patch_radar = "radar" in overrides
    patched: list[dict] = []
    for check in checks:
        if patch_radar and check["name"] == "探测距离":
            item = overrides["radar"]
            patched.append(
                {
                    "name": "探测距离",
                    "ok": True,
                    "detail": (
                        f"客户组件 {item.type_name} 接管雷达，未校验数值"
                        f"（原检查：{check['detail']}）"
                    ),
                }
            )
            continue
        patched.append(check)
    detail = "；".join(
        f"{slot} → {item.type_name}" + (f"（派生自 {item.base}）" if item.base else "")
        for slot, item in sorted(overrides.items())
    )
    patched.append({"name": "客户组件", "ok": True, "detail": detail})
    return patched


__all__ = ["Blueprint", "BlueprintRenderer", "_patch_checks", "compose", "render_blueprint"]
