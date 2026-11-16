"""AFSIM 2.9 内置类型名，用于编译前的类型存在性与类别校验。

数据来源（构建时离线提取，不随运行读取）：
- 存在性全集：`documentation/html/wsf-modelindex.html` 的官方 Model Index。
- 类别映射：`demos/` 全库中 `命令 <名字> <WSF_类型>` 的真实用法，只保留
  在 demos 里只出现于单一上下文的类型；跨上下文的类型不做类别校验。

类别校验只对 `CONTEXT_TYPES` 里的类型生效，其余内置类型仅校验是否存在，
避免把官方合法但 demos 未覆盖的用法误判为错误。
"""

# 官方模型索引里的全部类型名，用于拦截拼写错误与幻觉类型
BUILTIN_TYPES: frozenset[str] = frozenset(
    {
        "WSF_ACCESS_DURATION_MOE",
        "WSF_ACOUSTIC_SENSOR",
        "WSF_AERO",
        "WSF_AGILITY_EFFECT",
        "WSF_AIR_MOVER",
        "WSF_AIR_TARGET_FUSE",
        "WSF_AIR_TO_AIR_LAUNCH_COMPUTER",
        "WSF_ALPHA_BETA_FILTER",
        "WSF_ALPHA_BETA_GAMMA_FILTER",
        "WSF_ARGO8_MOVER",
        "WSF_ASSET_MANAGER",
        "WSF_ATA_LAUNCH_COMPUTER",
        "WSF_ATG_LAUNCH_COMPUTER",
        "WSF_BALLISTIC_LAUNCH_COMPUTER",
        "WSF_BALLISTIC_MISSILE_LAUNCH_COMPUTER",
        "WSF_BATTLE_MANAGER",
        "WSF_BEAM_DIRECTOR",
        "WSF_BRAWLER_FUEL",
        "WSF_BRAWLER_MOVER",
        "WSF_BRAWLER_PLATFORM",
        "WSF_BRAWLER_PROCESSOR",
        "WSF_CARLTON_LETHALITY",
        "WSF_CHAFF_PARCEL",
        "WSF_CHAFF_WEAPON",
        "WSF_COHERENT_SENSOR_PROCESSOR",
        "WSF_COMM_EFFECT",
        "WSF_COMM_MEDIUM_GUIDED",
        "WSF_COMM_MEDIUM_UNGUIDED",
        "WSF_COMM_NETWORK_AD_HOC",
        "WSF_COMM_NETWORK_DIRECTED_RING",
        "WSF_COMM_NETWORK_GENERIC",
        "WSF_COMM_NETWORK_MESH",
        "WSF_COMM_NETWORK_MESH_LEGACY",
        "WSF_COMM_NETWORK_P2P",
        "WSF_COMM_NETWORK_RING",
        "WSF_COMM_NETWORK_STAR",
        "WSF_COMM_PROTOCOL_IGMP",
        "WSF_COMM_RCVR",
        "WSF_COMM_ROUTER",
        "WSF_COMM_ROUTER_PROTOCOL_AD_HOC",
        "WSF_COMM_ROUTER_PROTOCOL_LEGACY",
        "WSF_COMM_ROUTER_PROTOCOL_MULTICAST",
        "WSF_COMM_ROUTER_PROTOCOL_OSPF",
        "WSF_COMM_ROUTER_PROTOCOL_RIP",
        "WSF_COMM_TRANSCEIVER",
        "WSF_COMM_XMTR",
        "WSF_COMPOSITE_GRID",
        "WSF_COMPOSITE_OPTICAL_SIGNATURE",
        "WSF_COMPOSITE_SENSOR",
        "WSF_COVERAGE_TIME_MOE",
        "WSF_COVER_PULSE_EFFECT",
        "WSF_CUED_LASER_WEAPON",
        "WSF_CYBER_COMPOSITE_TRIGGER",
        "WSF_CYBER_DETONATE_EFFECT",
        "WSF_CYBER_MAN_IN_THE_MIDDLE_EFFECT",
        "WSF_CYBER_SCRIPT_EFFECT",
        "WSF_CYBER_SCRIPT_EFFECT_ENHANCED",
        "WSF_CYBER_TOGGLE_COMMS_EFFECT",
        "WSF_CYBER_TOGGLE_PROCESSORS_EFFECT",
        "WSF_CYBER_TOGGLE_SENSORS_EFFECT",
        "WSF_CYBER_TOGGLE_WEAPONS_EFFECT",
        "WSF_CYBER_TRACK_MANAGER_EFFECT",
        "WSF_CYBER_TRACK_PROCESSOR_EFFECT",
        "WSF_CYBER_TRIGGER",
        "WSF_CYBER_WEAPONS_RETARGET_EFFECT",
        "WSF_CYBER_WEAPONS_UNTARGETED_EFFECT",
        "WSF_DELAY_PROCESSOR",
        "WSF_DIRECTION_FINDER_PROCESSOR",
        "WSF_DISSEMINATE_C2",
        "WSF_DISTANCE_STEPPED_GRID",
        "WSF_DUMP_MESSAGE_PROCESSOR",
        "WSF_EA_TECHNIQUE",
        "WSF_ELECTRONIC_ATTACK",
        "WSF_ELECTRONIC_PROTECT",
        "WSF_ENGAGE_LAUNCH_PK_TABLE_LETHALITY",
        "WSF_EOIR_SENSOR",
        "WSF_EP_TECHNIQUE",
        "WSF_ESM_SENSOR",
        "WSF_EXCHANGE_PROCESSOR",
        "WSF_EXISTING_PLATFORM_GRID",
        "WSF_EXOATMOSPHERIC_LETHALITY",
        "WSF_EXPLICIT_WEAPON",
        "WSF_EXPLICIT_WEAPON_EFFECT",
        "WSF_EXPLICIT_WEAPON_EFFECTS",
        "WSF_FALSE_TARGET_EFFECT",
        "WSF_FIRES_LAUNCH_COMPUTER",
        "WSF_FIRES_MOVER",
        "WSF_FORMATION_FLYER",
        "WSF_FT_EFFECT",
        "WSF_FUEL",
        "WSF_FUSION_CENTER",
        "WSF_GEOMETRIC_SENSOR",
        "WSF_GRADUATED_LETHALITY",
        "WSF_GROUND_MOVER",
        "WSF_GROUND_TARGET_FUSE",
        "WSF_GUIDANCE_COMPUTER",
        "WSF_GUIDED_MOVER",
        "WSF_HEL_LETHALITY",
        "WSF_HYBRID_MOVER",
        "WSF_IMAGE_PROCESSOR",
        "WSF_IMPLICIT_WEAPON",
        "WSF_INFRARED_SIGNATURE",
        "WSF_INTEGRATING_PROPAGATOR",
        "WSF_INTEGRATING_SPACE_MOVER",
        "WSF_INTERSECT_PROCESSOR",
        "WSF_IRST_SENSOR",
        "WSF_J2_PERTURBATION_PROPAGATOR",
        "WSF_JACCHIA_ROBERTS_ATMOSPHERE",
        "WSF_JAMMER_POWER_EFFECT",
        "WSF_JAMMER_RADIUS_EFFECT",
        "WSF_JTIDS_TERMINAL",
        "WSF_KALMAN_FILTER",
        "WSF_KALMAN_FILTER_2D_RB",
        "WSF_KEPLERIAN_PROPAGATOR",
        "WSF_KINEMATIC_MOVER",
        "WSF_LADAR_SENSOR",
        "WSF_LASER_RCVR",
        "WSF_LASER_TRACKER",
        "WSF_LASER_TRANSCEIVER",
        "WSF_LASER_WEAPON",
        "WSF_LASER_XMTR",
        "WSF_LAT_LON_GRID",
        "WSF_LAUNCH_COMPUTER",
        "WSF_LINK16_COMPUTER",
        "WSF_LINKED_PROCESSOR",
        "WSF_MATH_3D_MOVER",
        "WSF_MESSAGE_PROCESSOR",
        "WSF_MOBILITY_AND_FIREPOWER_LETHALITY",
        "WSF_MULTIRESOLUTION_ACOUSTIC_SIGNATURE",
        "WSF_MULTIRESOLUTION_COMM",
        "WSF_MULTIRESOLUTION_FUEL",
        "WSF_MULTIRESOLUTION_INFRARED_SIGNATURE",
        "WSF_MULTIRESOLUTION_MOVER",
        "WSF_MULTIRESOLUTION_OPTICAL_SIGNATURE",
        "WSF_MULTIRESOLUTION_PROCESSOR",
        "WSF_MULTIRESOLUTION_RADAR_SIGNATURE",
        "WSF_MULTIRESOLUTION_SENSOR",
        "WSF_NEW_UNGUIDED_MOVER",
        "WSF_NORAD_PROPAGATOR",
        "WSF_NORAD_SPACE_MOVER",
        "WSF_NUMBER_OF_ACCESSES_MOE",
        "WSF_NUMBER_OF_GAPS_MOE",
        "WSF_NX_SLB_EFFECT",
        "WSF_N_ASSET_COVERAGE_MOE",
        "WSF_OFFSET_MOVER",
        "WSF_OLD_GUIDANCE_COMPUTER",
        "WSF_OLD_GUIDED_MOVER",
        "WSF_OLD_UNGUIDED_MOVER",
        "WSF_OPTICAL_ATTENUATION",
        "WSF_OPTICAL_REFLECTIVITY",
        "WSF_OPTICAL_SENSOR",
        "WSF_OPTICAL_SIGNATURE",
        "WSF_ORBITAL_CONJUNCTION_PROCESSOR",
        "WSF_ORBITAL_LAUNCH_COMPUTER",
        "WSF_ORBIT_DETERMINATION_FILTER",
        "WSF_OTH_RADAR_SENSOR",
        "WSF_P6DOF_EXPLICIT_WEAPON",
        "WSF_P6DOF_FUEL",
        "WSF_P6DOF_GUIDANCE_COMPUTER",
        "WSF_P6DOF_MOVER",
        "WSF_PARABOLIC_MOVER",
        "WSF_PASSIVE_SENSOR",
        "WSF_PERCEPTION_PROCESSOR",
        "WSF_PERFECT_TRACKER",
        "WSF_PIECEWISE_EXPONENTIAL_ATMOSPHERE",
        "WSF_PLATFORM",
        "WSF_POINT_MASS_SIX_DOF_MOVER",
        "WSF_POL_MOD_EFFECT",
        "WSF_POWER_EFFECT",
        "WSF_PULSE_EFFECT",
        "WSF_PULSE_SUPPRESS_EFFECT",
        "WSF_QUANTUM_TASKER_PROCESSOR",
        "WSF_RADAR_AGILITY_EFFECT",
        "WSF_RADAR_SENSOR",
        "WSF_RADIO_RCVR",
        "WSF_RADIO_TRANSCEIVER",
        "WSF_RADIO_XMTR",
        "WSF_RADIUS_EFFECT",
        "WSF_REPEATER_EFFECT",
        "WSF_REVISIT_TIME_MOE",
        "WSF_RF_JAMMER",
        "WSF_RIGID_BODY_SIX_DOF_MOVER",
        "WSF_RIPR_PROCESSOR",
        "WSF_ROAD_MOVER",
        "WSF_ROTORCRAFT_MOVER",
        "WSF_RPJ_EFFECT",
        "WSF_SAM_LAUNCH_COMPUTER",
        "WSF_SAR_SENSOR",
        "WSF_SA_PROCESSOR",
        "WSF_SCRIPT_LAUNCH_COMPUTER",
        "WSF_SCRIPT_PROCESSOR",
        "WSF_SENSORS_MANAGER",
        "WSF_SENSORS_MANAGER_FOV",
        "WSF_SENSOR_COVERAGE",
        "WSF_SIMPLE_COVERAGE_MOE",
        "WSF_SIMPLE_FT_EFFECT",
        "WSF_SIMPLE_SENSORS_MANAGER",
        "WSF_SIX_DOF_EXPLICIT_WEAPON",
        "WSF_SIX_DOF_FUEL",
        "WSF_SIX_DOF_GUIDANCE_COMPUTER",
        "WSF_SIX_DOF_MOVER",
        "WSF_SLB_EFFECT",
        "WSF_SLC_DEGRADE_EFFECT",
        "WSF_SLC_EFFECT",
        "WSF_SOSM_SENSOR",
        "WSF_SPACE_MOVER",
        "WSF_SPACE_OPTICAL_SIGNATURE",
        "WSF_SPHERICAL_LETHALITY",
        "WSF_STATE_MACHINE",
        "WSF_STRAIGHT_LINE_MOVER",
        "WSF_SUBSURFACE_MOVER",
        "WSF_SUBSURFACE_RADIO_RCVR",
        "WSF_SUBSURFACE_RADIO_TRANSCEIVER",
        "WSF_SUBSURFACE_RADIO_XMTR",
        "WSF_SURFACE_MOVER",
        "WSF_SURFACE_WAVE_RADAR_SENSOR",
        "WSF_TABULAR_ATTENUATION",
        "WSF_TABULAR_RATE_FUEL",
        "WSF_TABULATED_LETHALITY",
        "WSF_TANKED_FUEL",
        "WSF_TASK_PROCESSOR",
        "WSF_TBM_MOVER",
        "WSF_THREAT_PROCESSOR",
        "WSF_TIME_AVERAGE_GAP_MOE",
        "WSF_TOWED_MOVER",
        "WSF_TRACK_EFFECT",
        "WSF_TRACK_MANAGER",
        "WSF_TRACK_PROCESSOR",
        "WSF_TRACK_STATE_CONTROLLER",
        "WSF_TRIMSIM_PROCESSOR",
        "WSF_TSPI_MOVER",
        "WSF_UNCLASS_ASSET_MANAGER",
        "WSF_UNCLASS_BM",
        "WSF_UNCLASS_DISSEMINATE_C2",
        "WSF_UNGUIDED_MOVER",
        "WSF_UPLINK_PROCESSOR",
        "WSF_VARIABLE_RATE_FUEL",
        "WSF_WEAPONS_MANAGER",
        "WSF_WEAPONS_MANAGER_AI",
        "WSF_WEAPONS_MANAGER_SAM",
        "WSF_WEAPON_FUSE",
        "WSF_WEAPON_SERVER_PROCESSOR",
        "WSF_WEAPON_TRACK_PROCESSOR",
        "WSF_ZONE_BASED_GRID",
    }
)

# 命令上下文 → 该类别的内置类型；来自 demos 的真实用法统计
CONTEXT_TYPES: dict[str, frozenset[str]] = {
    "aero": frozenset(
        {
            "WSF_AERO",
        }
    ),
    "comm": frozenset(
        {
            "WSF_COMM_RCVR",
            "WSF_COMM_TRANSCEIVER",
            "WSF_COMM_XMTR",
            "WSF_JTIDS_TERMINAL",
            "WSF_LASER_TRANSCEIVER",
            "WSF_RADIO_RCVR",
            "WSF_RADIO_TRANSCEIVER",
            "WSF_RADIO_XMTR",
        }
    ),
    "filter": frozenset(
        {
            "WSF_ALPHA_BETA_FILTER",
            "WSF_KALMAN_FILTER",
        }
    ),
    "fuel": frozenset(
        {
            "WSF_BRAWLER_FUEL",
            "WSF_FUEL",
            "WSF_TABULAR_RATE_FUEL",
            "WSF_VARIABLE_RATE_FUEL",
        }
    ),
    "launch_computer": frozenset(
        {
            "WSF_AIR_TO_AIR_LAUNCH_COMPUTER",
            "WSF_BALLISTIC_MISSILE_LAUNCH_COMPUTER",
            "WSF_FIRES_LAUNCH_COMPUTER",
            "WSF_ORBITAL_LAUNCH_COMPUTER",
            "WSF_SCRIPT_LAUNCH_COMPUTER",
        }
    ),
    "mover": frozenset(
        {
            "WSF_AIR_MOVER",
            "WSF_BRAWLER_MOVER",
            "WSF_FIRES_MOVER",
            "WSF_GROUND_MOVER",
            "WSF_GUIDED_MOVER",
            "WSF_INTEGRATING_SPACE_MOVER",
            "WSF_KINEMATIC_MOVER",
            "WSF_NEW_UNGUIDED_MOVER",
            "WSF_NORAD_SPACE_MOVER",
            "WSF_OLD_GUIDED_MOVER",
            "WSF_POINT_MASS_SIX_DOF_MOVER",
            "WSF_SPACE_MOVER",
            "WSF_STRAIGHT_LINE_MOVER",
            "WSF_SURFACE_MOVER",
            "WSF_TBM_MOVER",
            "WSF_TSPI_MOVER",
            "WSF_UNGUIDED_MOVER",
        }
    ),
    "platform_type": frozenset(
        {
            "WSF_BRAWLER_PLATFORM",
            "WSF_PLATFORM",
        }
    ),
    "processor": frozenset(
        {
            "WSF_AIR_TARGET_FUSE",
            "WSF_BRAWLER_PROCESSOR",
            "WSF_COHERENT_SENSOR_PROCESSOR",
            "WSF_DIRECTION_FINDER_PROCESSOR",
            "WSF_EXCHANGE_PROCESSOR",
            "WSF_GROUND_TARGET_FUSE",
            "WSF_GUIDANCE_COMPUTER",
            "WSF_IMAGE_PROCESSOR",
            "WSF_INTERSECT_PROCESSOR",
            "WSF_LINK16_COMPUTER",
            "WSF_LINKED_PROCESSOR",
            "WSF_OLD_GUIDANCE_COMPUTER",
            "WSF_ORBITAL_CONJUNCTION_PROCESSOR",
            "WSF_PERCEPTION_PROCESSOR",
            "WSF_PERFECT_TRACKER",
            "WSF_QUANTUM_TASKER_PROCESSOR",
            "WSF_SA_PROCESSOR",
            "WSF_SCRIPT_PROCESSOR",
            "WSF_SIMPLE_SENSORS_MANAGER",
            "WSF_STATE_MACHINE",
            "WSF_TASK_PROCESSOR",
            "WSF_THREAT_PROCESSOR",
            "WSF_TRACK_MANAGER",
            "WSF_TRACK_PROCESSOR",
            "WSF_TRIMSIM_PROCESSOR",
            "WSF_UNCLASS_ASSET_MANAGER",
            "WSF_UNCLASS_BM",
            "WSF_UNCLASS_DISSEMINATE_C2",
            "WSF_UPLINK_PROCESSOR",
            "WSF_WEAPONS_MANAGER_AI",
            "WSF_WEAPONS_MANAGER_SAM",
            "WSF_WEAPON_FUSE",
            "WSF_WEAPON_TRACK_PROCESSOR",
        }
    ),
    "sensor": frozenset(
        {
            "WSF_ACOUSTIC_SENSOR",
            "WSF_BEAM_DIRECTOR",
            "WSF_EOIR_SENSOR",
            "WSF_ESM_SENSOR",
            "WSF_GEOMETRIC_SENSOR",
            "WSF_IRST_SENSOR",
            "WSF_LASER_TRACKER",
            "WSF_OTH_RADAR_SENSOR",
            "WSF_RADAR_SENSOR",
            "WSF_SAR_SENSOR",
            "WSF_SOSM_SENSOR",
        }
    ),
    "weapon": frozenset(
        {
            "WSF_CHAFF_WEAPON",
            "WSF_CUED_LASER_WEAPON",
            "WSF_EXPLICIT_WEAPON",
            "WSF_IMPLICIT_WEAPON",
            "WSF_LASER_WEAPON",
            "WSF_RF_JAMMER",
        }
    ),
    "weapon_effects": frozenset(
        {
            "WSF_GRADUATED_LETHALITY",
            "WSF_HEL_LETHALITY",
            "WSF_MOBILITY_AND_FIREPOWER_LETHALITY",
            "WSF_SPHERICAL_LETHALITY",
        }
    ),
}

# 反向索引：类型 → 它唯一合法的命令上下文
CONTEXT_OF: dict[str, str] = {
    name: context
    for context, names in CONTEXT_TYPES.items()
    for name in names
}


def context_of(name: str) -> str:
    """返回类型对应的命令上下文。

    Args:
        name: 类型名。

    Returns:
        上下文名；未收录或跨上下文时返回空字符串。
    """
    return CONTEXT_OF.get(name.upper(), "")


def is_builtin_type(name: str) -> bool:
    """判断类型名是否为 AFSIM 2.9 官方内置类型。

    Args:
        name: 工程文本里出现的类型名。

    Returns:
        命中官方模型索引时为 True。
    """
    return name.upper() in BUILTIN_TYPES


def context_allows(context: str, name: str) -> bool:
    """判断类型是否可用于指定命令上下文。

    只有 demos 里出现过且类别唯一的类型才做判定；未收录的类型返回 True，
    避免把官方合法写法当成错误。

    Args:
        context: 命令名，如 mover/sensor/weapon。
        name: 类型名。

    Returns:
        允许使用或无法判定时为 True。
    """
    known = {
        item
        for types in CONTEXT_TYPES.values()
        for item in types
    }
    if name.upper() not in known:
        return True
    return name.upper() in CONTEXT_TYPES.get(context, frozenset())
