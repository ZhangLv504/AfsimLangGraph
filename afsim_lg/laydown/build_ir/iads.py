"""IADS 单链的 AFSIM IR：官方 demo 的确定性模板子集。"""

from __future__ import annotations

from afsim_lg.afsim_ir import PlatformInstance, PlatformType, parse_type_components
from afsim_lg.laydown.schema import IadsChainSpec, Laydown, MissionSpec
from afsim_lg.laydown.layout import place_instance_route
from afsim_lg.laydown.build_ir.common import (
    _route_block,
    instance_creation_sec,
    instance_names,
    to_dms,
)

IADS_EVENT_NAMES = [
    "BM_SENSOR_CUE",
    "BM_SENSOR_DROP_CUE",
    "BM_SENSOR_TRACKING",
    "BM_ASSIGNMENT_CREATION",
    "BM_ASSIGNMENT_STATUS",
    "BM_ASSIGNMENT_CANCEL",
    "BM_CANTCO_ASSIGNMENT",
    "WEAPON_FIRE_REQUESTED",
]


def iads_chains(laydown: Laydown) -> list[tuple[MissionSpec, IadsChainSpec]]:
    return [
        (mission, mission.iads)
        for mission in laydown.missions
        if mission.iads is not None
    ]


def _platform_by_name(laydown: Laydown, name: str):
    return next((p for p in laydown.platforms if p.name == name), None)


def _is_ucav_target(laydown: Laydown, name: str) -> bool:
    platform = _platform_by_name(laydown, name)
    return platform is not None and platform.role == "uav"


_UCAV_BM_MIN_ALT_M = 9144.0
_UCAV_BM_SPEED_MIN_KTS = 250.0
_UCAV_BM_SPEED_MAX_KTS = 600.0


def _bm_target_kind(laydown: Laydown, chain: IadsChainSpec) -> str:
    """目标类型/高度/速度决定 BM 目标带：ucav 仅覆盖 high 高度带与 med 速度带。"""
    if chain.bm_target_kind in {"ucav", "any"}:
        return chain.bm_target_kind
    if chain.battalions:
        return "any"
    target = _platform_by_name(laydown, chain.target)
    if target is None or target.role != "uav":
        return "any"
    first = target.route[0] if target.route else None
    alt_m = first.alt_m if first is not None else None
    speed_kts = (
        first.speed_kts
        if first is not None and first.speed_kts is not None
        else 460.0
    )
    if alt_m is None or alt_m < _UCAV_BM_MIN_ALT_M:
        return "any"
    if not (_UCAV_BM_SPEED_MIN_KTS <= speed_kts < _UCAV_BM_SPEED_MAX_KTS):
        return "any"
    return "ucav"


def _chain_target_names(chain: IadsChainSpec) -> list[str]:
    return [
        chain.target,
        *(battalion.target for battalion in chain.battalions),
    ]


def _iads_sam_quantity(laydown: Laydown) -> int:
    """全局 IADS_SAM_WEAPON 弹量与全部发射器最大备弹保持一致。"""
    quantities = []
    for _, chain in iads_chains(laydown):
        for battalion in chain.effective_battalions():
            launcher = _platform_by_name(laydown, battalion.launcher)
            if launcher is not None:
                quantities.append(max(4, int(launcher.weapon_quantity or 4)))
    return max(quantities, default=4)


def iads_platform_names(laydown: Laydown) -> set[str]:
    """跳过集只含地面节点与 UCAV 目标；非 UCAV 目标走常规渲染路径（B-4）。"""
    names: set[str] = set()
    for _, chain in iads_chains(laydown):
        names.update({chain.commander, chain.early_warning_radar})
        for battalion in chain.effective_battalions():
            names.update(
                {
                    battalion.battalion,
                    battalion.acquisition_radar,
                    battalion.tracking_radar,
                    battalion.launcher,
                }
            )
        for target_name in _chain_target_names(chain):
            if _is_ucav_target(laydown, target_name):
                names.add(target_name)
        if chain.neutral_target is not None and _is_ucav_target(laydown, chain.neutral_target):
            names.add(chain.neutral_target)
    return names


def _type_label(side: str, role: str) -> str:
    return f"{side.upper()}_{role.upper()}"


def _common_signatures() -> list[str]:
    return [
        "   infrared_signature VEHICLE_INFRARED_SIGNATURE",
        "   optical_signature VEHICLE_OPTICAL_SIGNATURE",
        "   radar_signature VEHICLE_RADAR_SIGNATURE",
    ]


def _track_manager(report: str | None = None) -> list[str]:
    lines = [
        "   processor data_mgr WSF_TRACK_PROCESSOR",
        "      purge_interval 60 seconds",
        "      report_interval 1 sec",
        "      fused_track_reporting on",
        "      raw_track_reporting off",
        "      unchanged_track_reporting disable",
        "      circular_report_rejection on",
    ]
    if report:
        lines.append(f"      report_to commander via {report}")
    lines.append("   end_processor")
    return lines


def _comm_master(network: str, links: tuple[str, ...]) -> list[str]:
    lines = [
        f"   comm {network} RED_DATALINK",
        "      network_name <local:master>",
        *(f"      internal_link {link}" for link in links),
        "   end_comm",
    ]
    return lines


def _comm_slave(network: str, links: tuple[str, ...]) -> list[str]:
    lines = [
        f"   comm {network} RED_DATALINK",
        "      network_name <local:slave>",
        *(f"      internal_link {link}" for link in links),
        "   end_comm",
    ]
    return lines


def _processor(key: str, values: dict | None = None) -> list[str]:
    from afsim_lg.catalog import build as build_component

    return list(build_component(key, values).lines) if values else list(build_component(key).lines)


def _iads_cmdr_block(
    label: str, target_kind: str = "ucav", *, pk_zero: bool = False
) -> list[str]:
    bm_params: dict = {"target_kind": target_kind}
    if pk_zero:
        # P0 Case3b：上级 BM 只做 DELEGATE，pk=0 保证 COMMANDED 下沉到营级 BM
        bm_params["score_pk"] = 0
    return [
        f"platform_type {label} WSF_PLATFORM",
        "   icon TWIN_BOX",
        "   category ENGAGEMENT",
        *_common_signatures(),
        *_comm_master("sub_net", ("track_manager", "dissemination")),
        "   processor track_manager WSF_TRACK_PROCESSOR",
        "      purge_interval 60 seconds",
        "      circular_report_rejection on",
        "   end_processor",
        *_processor("iads_battle_manager", bm_params),
        *_processor("iads_disseminate_c2"),
        *_processor("iads_asset_manager"),
        "end_platform_type",
    ]


def _sam_battalion_block(
    label: str, *, with_bm: bool = False, target_kind: str = "any"
) -> list[str]:
    lines = [
        f"platform_type {label} WSF_PLATFORM",
        "   icon TWIN_BOX",
        "   category ENGAGEMENT",
        *_common_signatures(),
        *_comm_slave("cmdr_net", ("data_mgr", "dissemination")),
        *_comm_master("sub_net", ("data_mgr", "dissemination")),
        *_track_manager("cmdr_net to sub_net"),
        *_processor("iads_asset_manager"),
        *_processor("iads_sensors_manager"),
        *_processor("iads_disseminate_c2"),
    ]
    if with_bm:
        # P0 Case3b：营级 BM 承接上级 DELEGATE，commit_authority=false / Shoot-1
        lines += _processor(
            "iads_battle_manager",
            {
                "target_kind": target_kind,
                "commit_authority": False,
                "shot_doctrine": "Shoot-1",
            },
        )
    lines.append("end_platform_type")
    return lines


def _ew_radar_block(label: str) -> list[str]:
    return [
        f"platform_type {label} WSF_PLATFORM",
        "   icon Ground_Radar",
        "   category 2D_RADAR",
        *_common_signatures(),
        *_comm_slave("sub_net", ("dissemination",)),
        "   sensor ew_radar EW_RADAR",
        "      on",
        "      internal_link data_mgr",
        "      ignore_same_side",
        "   end_sensor",
        "   processor data_mgr WSF_LINKED_PROCESSOR",
        "      report_to commander via sub_net",
        "   end_processor",
        *_processor("iads_asset_manager"),
        *_processor("iads_disseminate_c2"),
        "end_platform_type",
    ]


def _acq_radar_block(label: str) -> list[str]:
    return [
        f"platform_type {label} WSF_PLATFORM",
        "   icon Ground_Radar",
        "   category ACQUISITION",
        *_common_signatures(),
        *_comm_slave("sub_net", ("dissemination",)),
        "   sensor acq_radar ACQ_RADAR",
        "      off",
        "      internal_link data_mgr",
        "      ignore_same_side",
        "   end_sensor",
        "   processor data_mgr WSF_LINKED_PROCESSOR",
        "      report_to commander via sub_net",
        "   end_processor",
        *_processor("iads_asset_manager"),
        *_processor("iads_disseminate_c2"),
        "   aux_data",
        "      double max_range = 92600",
        "   end_aux_data",
        "end_platform_type",
    ]


def _ttr_block(label: str) -> list[str]:
    return [
        f"platform_type {label} WSF_PLATFORM",
        "   icon Flap_Lid",
        "   category FIRE_CONTROL",
        *_common_signatures(),
        *_comm_slave("datalink", ("dissemination",)),
        "   sensor ttr TTR_RADAR",
        "      off",
        "      internal_link data_mgr",
        "      ignore_same_side",
        "   end_sensor",
        "   processor data_mgr WSF_LINKED_PROCESSOR",
        "      report_to commander via datalink to sub_net",
        "   end_processor",
        *_processor("iads_disseminate_c2"),
        *_processor("iads_asset_manager"),
        "   aux_data",
        "      double max_range = 64820",
        "      double pk = .7",
        "   end_aux_data",
        "end_platform_type",
    ]


def _sam_launcher_block(label: str, quantity: int = 4) -> list[str]:
    return [
        f"platform_type {label} WSF_PLATFORM",
        "   icon SA-10_Launcher",
        *_common_signatures(),
        *_comm_slave("cmdr_net", ("data_mgr", "dissemination")),
        *_track_manager(),
        *_processor("iads_disseminate_c2"),
        *_processor("iads_asset_manager"),
        *_processor("iads_weapons_manager_sam"),
        "   weapon sam IADS_SAM_WEAPON",
        f"      quantity {quantity}",
        "   end_weapon",
        "   script WsfBMInterceptCalcResult can_intercept(WsfWeapon weapon, WsfTrack track)",
        '      WsfBMInterceptCalcResult result = SAM_LaunchComputer (track, weapon.Platform(), "no-zone", 0);',
        "      return result;",
        "   end_script",
        "end_platform_type",
    ]


def _ucav_block() -> list[str]:
    return [
        "platform_type UCAV WSF_PLATFORM",
        "   icon UCAV",
        "   infrared_signature UCAV_INFRARED_SIGNATURE",
        "   optical_signature UCAV_OPTICAL_SIGNATURE",
        "   radar_signature UCAV_RADAR_SIGNATURE",
        "   aux_data",
        '      string TARGET_SUBTYPE = "ucav"',
        "   end_aux_data",
        "   mover WSF_AIR_MOVER",
        "      default_radial_acceleration 1.5 g",
        "      at_end_of_path remove",
        "   end_mover",
        "end_platform_type",
    ]


def _type_block(
    role: str,
    label: str,
    *,
    weapon_quantity: int = 4,
    target_kind: str = "ucav",
    pk_zero: bool = False,
    battalion_bm: bool = False,
) -> list[str]:
    if role == "sam_launcher":
        return _sam_launcher_block(label, quantity=weapon_quantity)
    if role == "iads_cmdr":
        return _iads_cmdr_block(label, target_kind, pk_zero=pk_zero)
    if role == "sam_battalion":
        return _sam_battalion_block(
            label, with_bm=battalion_bm, target_kind=target_kind
        )
    builders = {
        "ew_radar": _ew_radar_block,
        "acq_radar": _acq_radar_block,
        "ttr": _ttr_block,
    }
    return builders[role](label)


def iads_platform_types(laydown: Laydown) -> list[PlatformType]:
    types: list[PlatformType] = []
    seen_labels: set[str] = set()
    for _, chain in iads_chains(laydown):
        dual = bool(chain.battalions)
        target_kind = _bm_target_kind(laydown, chain)
        for name, role in (
            (chain.commander, "iads_cmdr"),
            (chain.battalion, "sam_battalion"),
            (chain.early_warning_radar, "ew_radar"),
            (chain.acquisition_radar, "acq_radar"),
            (chain.tracking_radar, "ttr"),
            (chain.launcher, "sam_launcher"),
        ):
            platform = next(item for item in laydown.platforms if item.name == name)
            label = (
                f"{platform.side.upper()}_SAM_BATTALION_BM"
                if role == "sam_battalion" and dual
                else _type_label(platform.side, role)
            )
            if label in seen_labels:
                continue
            seen_labels.add(label)
            lines = _type_block(
                role,
                label,
                weapon_quantity=max(4, int(platform.weapon_quantity or 4)),
                target_kind=target_kind,
                pk_zero=dual and role == "iads_cmdr",
                battalion_bm=dual and role == "sam_battalion",
            )
            types.append(
                PlatformType(
                    name=label,
                    base_type="WSF_PLATFORM",
                    lines=tuple(lines),
                    components=parse_type_components(tuple(lines)),
                )
            )
        # UCAV 类型块仅在链上存在 UCAV 目标/中立目标时产出，避免死定义
        target_names = _chain_target_names(chain)
        if chain.neutral_target is not None:
            target_names.append(chain.neutral_target)
        if any(_is_ucav_target(laydown, target_name) for target_name in target_names):
            if "UCAV" not in seen_labels:
                seen_labels.add("UCAV")
                lines = _ucav_block()
                types.append(
                    PlatformType(
                        name="UCAV",
                        base_type="WSF_PLATFORM",
                        lines=tuple(lines),
                        components=parse_type_components(tuple(lines)),
                    )
                )
    return types


def _command_parents(chain: IadsChainSpec) -> dict[str, str]:
    parents = {chain.early_warning_radar: chain.commander}
    for battalion in chain.effective_battalions():
        parents[battalion.battalion] = chain.commander
        parents[battalion.acquisition_radar] = battalion.battalion
        parents[battalion.tracking_radar] = battalion.battalion
        parents[battalion.launcher] = battalion.battalion
    return parents


def iads_instances(laydown: Laydown) -> list[PlatformInstance]:
    instances: list[PlatformInstance] = []
    for _, chain in iads_chains(laydown):
        dual = bool(chain.battalions)
        parents = _command_parents(chain)
        battalions = chain.effective_battalions()
        if dual:
            node_specs = [
                (chain.commander, "iads_cmdr"),
                (chain.early_warning_radar, "ew_radar"),
            ]
            for battalion in battalions:
                node_specs.extend(
                    [
                        (battalion.battalion, "sam_battalion"),
                        (battalion.acquisition_radar, "acq_radar"),
                        (battalion.tracking_radar, "ttr"),
                        (battalion.launcher, "sam_launcher"),
                    ]
                )
        else:
            node_specs = [
                (chain.commander, "iads_cmdr"),
                (chain.battalion, "sam_battalion"),
                (chain.early_warning_radar, "ew_radar"),
                (chain.acquisition_radar, "acq_radar"),
                (chain.tracking_radar, "ttr"),
                (chain.launcher, "sam_launcher"),
            ]
        for name, role in node_specs:
            platform = next(item for item in laydown.platforms if item.name == name)
            label = (
                f"{platform.side.upper()}_SAM_BATTALION_BM"
                if role == "sam_battalion" and dual
                else _type_label(platform.side, role)
            )
            point = platform.route[0]
            commander = parents.get(platform.name, "SELF")
            lines = [
                f"platform {platform.name} {label}",
                f"   side {platform.side}",
                f"   commander {commander}",
                f"   command_chain ARMY {commander}",
                f"   position {to_dms(point.lat, True)} {to_dms(point.lon, False)} "
                f"altitude {point.alt_m:g} m msl",
                "end_platform",
            ]
            instances.append(
                PlatformInstance(
                    name=platform.name, type_name=label, lines=tuple(lines)
                )
            )
        target_names = _chain_target_names(chain)
        if chain.neutral_target is not None:
            target_names.append(chain.neutral_target)
        for target_name in target_names:
            target = next(item for item in laydown.platforms if item.name == target_name)
            if target.role != "uav":
                # 非 UCAV 目标由常规平台循环渲染（含计数/分批），此处不重复产出
                continue
            for idx, inst_name in enumerate(instance_names(target)):
                placed_route = place_instance_route(target, target.route, idx)
                creation_sec = instance_creation_sec(target, idx)
                lines = [
                    f"platform {inst_name} UCAV",
                    f"   side {target.side}",
                ]
                if creation_sec > 0:
                    lines.append(f"   creation_time {creation_sec:g} sec")
                lines += [
                    *_route_block(placed_route, "   "),
                    "end_platform",
                ]
                instances.append(
                    PlatformInstance(name=inst_name, type_name="UCAV", lines=tuple(lines))
                )
    return instances


def _iff_mapping(laydown: Laydown) -> list[str]:
    """带 IFF 的链输出官方映射：链阵营 friend、敌方 foe、中立目标 neutral。"""
    for _, chain in iads_chains(laydown):
        if not chain.iff or chain.neutral_target is None:
            continue
        sides = {platform.name: platform.side for platform in laydown.platforms}
        side = sides[chain.launcher]
        foe = sides[chain.target]
        neutral = sides[chain.neutral_target]
        return [
            "iff_mapping",
            f"   side {side}",
            f"      reports friend for_side {side}",
            f"      reports foe for_side {foe}",
            f"      reports neutral for_side {neutral}",
            "   end_side",
            "end_iff_mapping",
            "",
        ]
    return []


def iads_globals(laydown: Laydown) -> list[str]:
    sam_quantity = _iads_sam_quantity(laydown)
    lines: list[str] = _iff_mapping(laydown)
    lines += [
        "infrared_signature VEHICLE_INFRARED_SIGNATURE",
        "   constant 1000 watts/steradian",
        "end_infrared_signature",
        "",
        "optical_signature VEHICLE_OPTICAL_SIGNATURE",
        "   constant 10 m^2",
        "end_optical_signature",
        "",
        "radar_signature VEHICLE_RADAR_SIGNATURE",
        "   constant 10 m^2",
        "end_radar_signature",
        "",
        "infrared_signature UCAV_INFRARED_SIGNATURE",
        "   constant 10 watts/steradian",
        "end_infrared_signature",
        "",
        "optical_signature UCAV_OPTICAL_SIGNATURE",
        "   constant 1 m^2",
        "end_optical_signature",
        "",
        "radar_signature UCAV_RADAR_SIGNATURE",
        "   constant 1 m^2",
        "end_radar_signature",
        "",
        "infrared_signature SAM_INFRARED_SIGNATURE",
        "   constant 1 watts/steradian",
        "end_infrared_signature",
        "",
        "optical_signature SAM_OPTICAL_SIGNATURE",
        "   constant 1 m^2",
        "end_optical_signature",
        "",
        "radar_signature SAM_RADAR_SIGNATURE",
        "   constant 1 m^2",
        "end_radar_signature",
        "",
        "comm RED_DATALINK WSF_COMM_TRANSCEIVER",
        "   transfer_rate 100 mbits/sec",
        "end_comm",
        "",
        "antenna_pattern EW_RADAR_ANTENNA",
        "   genap_pattern",
        "      peak_gain 20 dB",
        "      minimum_gain -10.0 db",
        "      aperture_shape elliptical",
        "      azimuth_distribution cosine",
        "      azimuth_beamwidth 10 deg",
        "      azimuth_exponent 1.0",
        "      elevation_distribution cosine",
        "      elevation_beamwidth 20 deg",
        "      elevation_exponent 1.0",
        "end_antenna_pattern",
        "",
        "sensor EW_RADAR WSF_RADAR_SENSOR",
        "   category EW",
        "   one_m2_detect_range 100.0 nm",
        "   antenna_height 6.0 m",
        "   frame_time 20.0 sec",
        "   scan_mode azimuth",
        "   azimuth_scan_limits -180 deg 180 deg",
        "   transmitter",
        "      antenna_pattern EW_RADAR_ANTENNA",
        "      beam_tilt 10.0 deg",
        "      power 1000.0 kw",
        "      frequency 200 mhz",
        "      internal_loss 2 db",
        "   end_transmitter",
        "   receiver",
        "      antenna_pattern EW_RADAR_ANTENNA",
        "      beam_tilt 10.0 deg",
        "      bandwidth 2.0 mhz",
        "      noise_power -160 dBw",
        "      internal_loss 7 dB",
        "   end_receiver",
        "   probability_of_false_alarm 1.0e-6",
        "   required_pd 0.5",
        "   swerling_case 1",
        "   hits_to_establish_track 3 5",
        "   hits_to_maintain_track 1 3",
        "   track_quality 0.5",
        "   reports_location",
        "   reports_velocity",
        "   reports_type",
        "   reports_iff",
        "end_sensor",
        "",
        "antenna_pattern ACQ_RADAR_ANTENNA",
        "   genap_pattern",
        "      peak_gain 30 dB",
        "      minimum_gain -10.0 db",
        "      aperture_shape rectangular",
        "      azimuth_distribution cosine",
        "      azimuth_beamwidth 5 deg",
        "      azimuth_exponent 1.0",
        "      elevation_distribution cosine",
        "      elevation_beamwidth 5 deg",
        "      elevation_exponent 1.0",
        "end_antenna_pattern",
        "",
        "sensor ACQ_RADAR WSF_RADAR_SENSOR",
        "   category TAR",
        "   one_m2_detect_range 50.0 nm",
        "   antenna_height 5.0 m",
        "   frame_time 10.0 sec",
        "   scan_mode azimuth_and_elevation",
        "   azimuth_scan_limits -180 deg 180 deg",
        "   elevation_scan_limits 0.0 deg 50.0 deg",
        "   send_track_drop_on_turn_off true",
        "   transmitter",
        "      antenna_pattern ACQ_RADAR_ANTENNA",
        "      power 1000.0 kw",
        "      frequency 3000 mhz",
        "      internal_loss 2 db",
        "   end_transmitter",
        "   receiver",
        "      antenna_pattern ACQ_RADAR_ANTENNA",
        "      bandwidth 2.0 mhz",
        "      noise_power -160 dBw",
        "      internal_loss 7 dB",
        "   end_receiver",
        "   probability_of_false_alarm 1.0e-6",
        "   required_pd 0.5",
        "   swerling_case 1",
        "   hits_to_establish_track 3 5",
        "   hits_to_maintain_track 1 3",
        "   track_quality 0.8",
        "   reports_range",
        "   reports_bearing",
        "   reports_elevation",
        "   reports_iff",
        "end_sensor",
        "",
        "antenna_pattern TTR_RADAR_ANTENNA",
        "   sine_pattern",
        "      peak_gain 35 dB",
        "      minimum_gain -10.0 db",
        "      azimuth_beamwidth 1 deg",
        "      elevation_beamwidth 1 deg",
        "   end_sine_pattern",
        "end_antenna_pattern",
        "",
        "sensor TTR_RADAR WSF_RADAR_SENSOR",
        "   category TTR",
        "   selection_mode multiple",
        "   slew_mode azimuth_and_elevation",
        "   azimuth_slew_limits -180 deg 180 deg",
        "   elevation_slew_limits 0.0 deg 80.0 deg",
        "   send_track_drop_on_turn_off true",
        "   mode_template",
        "      one_m2_detect_range 35.0 nm",
        "      antenna_height 4.0 m",
        "      transmitter",
        "         antenna_pattern TTR_RADAR_ANTENNA",
        "         power 1000.0 kw",
        "         frequency 9500 mhz",
        "         internal_loss 2 db",
        "      end_transmitter",
        "      receiver",
        "         antenna_pattern TTR_RADAR_ANTENNA",
        "         bandwidth 500.0 khz",
        "         noise_power -160 dBw",
        "         internal_loss 7 dB",
        "      end_receiver",
        "      probability_of_false_alarm 1.0e-6",
        "      required_pd 0.5",
        "      swerling_case 1",
        "      reports_range",
        "      reports_bearing",
        "      reports_elevation",
        "      reports_velocity",
        "   end_mode_template",
        "   mode ACQUIRE",
        "      maximum_request_count 1",
        "      scan_mode azimuth_and_elevation",
        "      azimuth_scan_limits -5 deg 5 deg",
        "      elevation_scan_limits -5 deg 5 deg",
        "      frame_time 2.0 sec",
        "      hits_to_establish_track 3 5",
        "      hits_to_maintain_track 1 3",
        "      track_quality 0.9",
        "      on_success TRACK",
        "   end_mode",
        "   mode TRACK",
        "      maximum_request_count 6",
        "      scan_mode azimuth_and_elevation",
        "      azimuth_scan_limits -1 deg 1 deg",
        "      elevation_scan_limits -1 deg 1 deg",
        "      frame_time 1.0 sec",
        "      hits_to_establish_track 3 5",
        "      hits_to_maintain_track 1 3",
        "      track_quality 1.0",
        "   end_mode",
        "end_sensor",
        "",
        "platform_type IADS_SAM WSF_PLATFORM",
        "   icon SA-10_Missile",
        "   infrared_signature SAM_INFRARED_SIGNATURE",
        "   optical_signature SAM_OPTICAL_SIGNATURE",
        "   radar_signature SAM_RADAR_SIGNATURE",
        "   mover WSF_STRAIGHT_LINE_MOVER",
        "      average_speed 2643.0 kts",
        "      maximum_lateral_acceleration 20.0 g",
        "      guidance_mode lead_pursuit",
        "   end_mover",
        "   processor fuse WSF_AIR_TARGET_FUSE",
        "      max_time_of_flight_to_detonate 27.0 sec",
        "   end_processor",
        "   processor seeker WSF_PERFECT_TRACKER",
        "      update_interval 0.5 s",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon_effects IADS_SAM_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 100.0 m 0.7",
        "end_weapon_effects",
        "",
        "weapon IADS_SAM_WEAPON WSF_EXPLICIT_WEAPON",
        "   launched_platform_type IADS_SAM",
        "   weapon_effects IADS_SAM_EFFECT",
        f"   quantity {sam_quantity}",
        "   firing_delay 0.5 sec",
        "   salvo_interval 5.0 sec",
        "   slew_mode azimuth_and_elevation",
        "   azimuth_slew_limits -180.0 deg 180.0 deg",
        "   elevation_slew_limits 10.0 deg 70.0 deg",
        "end_weapon",
        "",
        "script WsfBMInterceptCalcResult SAM_LaunchComputer(WsfTrack aTrack,",
        "                                                          WsfPlatform aLauncher,",
        "                                                          string aEnvelopeName,",
        "                                                          double aLaunchDelay)",
        "   WsfBMInterceptCalcResult result = WsfBMInterceptCalcResult();",
        "   result.SetCantIntercept();",
        "   double tgtAlt = aLauncher.RelativeAltitudeOf(aTrack);",
        "   double maxTOF = 27.0;",
        "   double avgSpd = 2643.0 * 1852.0 / 3600.0;",
        "   double maxRng = maxTOF * avgSpd;",
        "   WsfWaypoint intercept = WsfWaypoint();",
        "   double tti = WsfBMUtils.InterceptLocation2DNoProject(aTrack, aLauncher, intercept, avgSpd);",
        "   if ((tti > 0.0) && (tti < maxTOF))",
        "   {",
        "      result.SetCanIntercept (true);",
        "      result.SetTTI (tti);",
        "      double lat = intercept.Latitude();",
        "      double lon = intercept.Longitude();",
        "      WsfGeoPoint point;",
        "      point = point.Construct(lat, lon, tgtAlt);",
        "      result.SetPredPoint (point);",
        "      result.SetWeaponMaxRange (maxRng);",
        "      result.SetEstimatedPK (0.7);",
        "   }",
        "   return result;",
        "end_script",
        "",
    ]
    return lines
