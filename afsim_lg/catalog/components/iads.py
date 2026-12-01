"""IADS C2 处理器组件；文本来自官方 basic_iads demo。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, register

_EVIDENCE = ("Doc/历史/阶段47-R9-IADS-P0-探针.md",)


def _build(lines: list[str]) -> ComponentBuild:
    return ComponentBuild(component=None, lines=tuple(lines))


def _asset_manager(values: dict) -> ComponentBuild:
    return _build(
        [
            "   processor asset_manager WSF_UNCLASS_ASSET_MANAGER",
            "      update_interval 1 sec",
            "      status_settings",
            "         subord_yellow_timeout 40 secs",
            "         subord_red_timeout 60 secs",
            "      end_status_settings",
            "      assignment_delay 0 seconds",
            "      log_status off",
            "      filter_dead_tracks on",
            "      max_assignments 10",
            "   end_processor",
        ]
    )


def _battle_manager(values: dict) -> ComponentBuild:
    return _build(
        [
            "   processor battle_manager WSF_UNCLASS_BM",
            "      update_interval 1 sec",
            "      commit_authority true",
            "      project_tracks_by_delays enable",
            "      stale_asset_time 60 secs",
            "      shot_doctrine Shoot-2",
            "      max_firing_time 360 secs",
            "      weapon_table",
            "         speed_attributes",
            "            attrib slow 0 kts < 250 kts",
            "            attrib med 250 kts < 600 kts",
            "            attrib fast 600 kts < 2000 kts",
            "         end_speed_attributes",
            "         altitude_attributes",
            "            attrib low 0 ft < 1000 ft",
            "            attrib med 1000 ft < 30000 ft",
            "            attrib high 30000 ft < 100000 ft",
            "         end_altitude_attributes",
            "         weapon_rows",
            '            target_pref priority 1 "UCAV" "Any" med high 0.7 1 1 0',
            "         end_weapon_rows",
            "      end_weapon_table",
            "      scoring_factors",
            "         weapon_type 1",
            "         weapon_subtype 1",
            "         intercept_range 1",
            "         intercept_time 1",
            "         pk 1",
            "         workload 1",
            "      end_scoring_factors",
            "      engage_iff_permissions",
            "         unknowns false",
            "         neutrals false",
            "         friendlies false",
            "         hostiles true",
            "      end_engage_iff_permissions",
            "   end_processor",
        ]
    )


def _disseminate_c2(values: dict) -> ComponentBuild:
    return _build(
        [
            "   processor dissemination WSF_UNCLASS_DISSEMINATE_C2",
            "      update_interval 0.5 sec",
            "      routing_table",
            "         track_updates none",
            "         assign_track_updates dynamic",
            "         assignments dynamic",
            "         assignment_status dynamic",
            "         assignment_cancel dynamic",
            "         status commander",
            "      end_routing_table",
            "   end_processor",
        ]
    )


def _sensors_manager(values: dict) -> ComponentBuild:
    return _build(
        [
            "   processor sensors_manager WSF_SIMPLE_SENSORS_MANAGER",
            "      update_interval 1 sec",
            "      max_tar_acquisition_time 60 seconds",
            "      max_ttr_acquisition_time 60 seconds",
            "      turn_off_tar_if_no_tracks true",
            "      turn_off_ttr_if_no_tracks true",
            "   end_processor",
        ]
    )


def _weapons_manager_sam(values: dict) -> ComponentBuild:
    return _build(
        [
            "   processor weapons_manager WSF_WEAPONS_MANAGER_SAM",
            "      update_interval 1 sec",
            "      haveco_reporting_strategy on_detonate",
            "      engagement_settings",
            "         ew_targets false",
            "         tar_targets false",
            "         ttr_targets true",
            "         engage_local_ttr_targets_only true",
            "      end_engagement_settings",
            "      delays",
            "         time_between_engagements 0 seconds",
            "         expected_sensor_acquisition 0 seconds",
            "      end_delays",
            "   end_processor",
        ]
    )


for _definition in (
    ComponentDef(
        key="iads_asset_manager",
        family="iads",
        domains=("ground",),
        parameters=(),
        builder=_asset_manager,
        evidence=_EVIDENCE,
        support_level="supported",
        acceptance=("BM_ASSIGNMENT_CREATION", "BM_ASSIGNMENT_STATUS"),
    ),
    ComponentDef(
        key="iads_battle_manager",
        family="iads",
        domains=("ground",),
        parameters=(),
        builder=_battle_manager,
        evidence=_EVIDENCE,
        support_level="supported",
        acceptance=("BM_SENSOR_CUE", "BM_ASSIGNMENT_CREATION"),
    ),
    ComponentDef(
        key="iads_disseminate_c2",
        family="iads",
        domains=("ground",),
        parameters=(),
        builder=_disseminate_c2,
        evidence=_EVIDENCE,
        support_level="supported",
        acceptance=("BM_ASSIGNMENT_CREATION", "BM_ASSIGNMENT_STATUS"),
    ),
    ComponentDef(
        key="iads_sensors_manager",
        family="iads",
        domains=("ground",),
        parameters=(),
        builder=_sensors_manager,
        evidence=_EVIDENCE,
        support_level="supported",
        acceptance=("BM_SENSOR_CUE", "BM_SENSOR_TRACKING"),
    ),
    ComponentDef(
        key="iads_weapons_manager_sam",
        family="iads",
        domains=("ground",),
        parameters=(),
        builder=_weapons_manager_sam,
        evidence=_EVIDENCE,
        support_level="supported",
        acceptance=("WEAPON_FIRE_REQUESTED", "WEAPON_FIRED"),
    ),
):
    register(_definition)
