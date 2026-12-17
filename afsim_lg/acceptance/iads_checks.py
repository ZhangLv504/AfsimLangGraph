"""IADS 单链/双防空营的事件因果验收。"""

import math

from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.laydown.build_ir.common import instances_per_wave
from afsim_lg.laydown.render import instance_names

_EARTH_RADIUS_KM = 6371.0088


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail}


def _first_time(events: list[dict], predicate) -> float | None:
    times = [event["time"] for event in events if predicate(event)]
    return min(times) if times else None


def _assigned_platform(row: dict) -> str:
    """被分配平台取 TrackId 前缀 `<platform>:<n>`（P0 探针证实的插件口径）。"""
    assigned = row.get("assigned_platform")
    if assigned:
        return str(assigned)
    return str(row.get("track_id", "")).split(":", 1)[0]


def _start_time_sec(row: dict) -> float | None:
    """解析 BM_ASSIGNMENT_CREATION 的 Start_Time 字段（秒）。"""
    value = row.get("start_time")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_concurrent_duplicate(
    prev: dict, curr: dict, evt: EvtSummary, launcher: str, target: str
) -> bool:
    """相邻两条发射器级分配是否属于同轮重复/并发重叠。

    同一 BM 周期重复下发（Start_Time 相同），或前轮尚未出现该发射器对该目标的
    Havco 结算/终端事件（HIT/MISSED）就出现下一条分配，判为重复；前轮已结算后
    的二轮补射重分配合法。
    """
    prev_start, curr_start = _start_time_sec(prev), _start_time_sec(curr)
    if (
        prev_start is not None
        and curr_start is not None
        and abs(prev_start - curr_start) <= 1e-6
    ):
        return True
    lower, upper = prev["time"], curr["time"]
    for row in evt.bm_statuses:
        if (
            row.get("asset") == launcher
            and row.get("target") == target
            and str(row.get("status", "")).lower().startswith("havco")
            and lower <= row["time"] <= upper
        ):
            return False
    for row in [*evt.hits, *evt.misses]:
        if (
            row.get("actor") == launcher
            and row.get("target") == target
            and lower <= row["time"] <= upper
        ):
            return False
    return True


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """两点大圆初始方位角（0 正北顺时针）。"""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_lon = math.radians(lon2 - lon1)
    y = math.sin(delta_lon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(delta_lon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _route_parameter_check(
    mission,
    battalion,
    laydown,
    target_platform,
    launcher_name: str | None = None,
    label: str = "",
) -> dict | None:
    """显式目标参数存在时，校验目标首点方位/距离/高度/速度与需求一致。"""
    has_parameters = any(
        value is not None
        for value in (
            battalion.target_bearing_deg,
            battalion.target_distance_km,
            battalion.target_alt_m,
            battalion.target_speed_kts,
        )
    )
    if not has_parameters:
        return None
    launcher = next(
        (
            platform
            for platform in getattr(laydown, "platforms", [])
            if platform.name == (launcher_name or mission.iads.launcher)
        ),
        None,
    )
    prefix = f"{mission.name}{'/' + label if label else ''}"
    if (
        target_platform is None
        or not getattr(target_platform, "route", None)
        or launcher is None
        or not getattr(launcher, "route", None)
    ):
        return _check(
            "IADS 目标航路",
            False,
            f"{prefix}：缺少目标或阵地航路，无法校验参数化目标航路",
        )
    origin = launcher.route[0]
    first = target_platform.route[0]
    issues: list[str] = []
    details: list[str] = []
    if battalion.target_bearing_deg is not None:
        actual = _bearing_deg(origin.lat, origin.lon, first.lat, first.lon)
        diff = abs((actual - battalion.target_bearing_deg + 180.0) % 360.0 - 180.0)
        details.append(f"方位 {actual:.1f}°（需求 {battalion.target_bearing_deg:g}°）")
        if diff > 1.0:
            issues.append(f"方位偏差 {diff:.1f}°")
    if battalion.target_distance_km is not None:
        actual = _distance_km(origin.lat, origin.lon, first.lat, first.lon)
        details.append(
            f"距离 {actual:.1f} km（需求 {battalion.target_distance_km:g} km）"
        )
        if abs(actual - battalion.target_distance_km) > 1.5:
            issues.append(
                f"距离偏差 {abs(actual - battalion.target_distance_km):.1f} km"
            )
    if battalion.target_alt_m is not None:
        details.append(f"高度 {first.alt_m:g} m（需求 {battalion.target_alt_m:g} m）")
        if abs(first.alt_m - battalion.target_alt_m) > 1.0:
            issues.append(f"高度偏差 {first.alt_m - battalion.target_alt_m:g} m")
    if battalion.target_speed_kts is not None:
        speed = first.speed_kts
        details.append(
            f"速度 {speed if speed is not None else '缺失'} kts"
            f"（需求 {battalion.target_speed_kts:g} kts）"
        )
        if speed is None or abs(speed - battalion.target_speed_kts) > 1.0:
            issues.append("速度不一致")
    return _check(
        "IADS 目标航路",
        not issues,
        f"{prefix}：目标首点 " + "，".join(details)
        if not issues
        else f"{prefix}：" + "；".join(issues),
    )


def _is_delegate_row(row: dict, commander: str) -> bool:
    if row.get("assigning") != commander:
        return False
    assign_type = str(row.get("assign_type") or "").upper()
    return assign_type in {"", "DELEGATE"}


def _is_commanded_row(row: dict, battalion: str, launcher: str) -> bool:
    if row.get("assigning") != battalion:
        return False
    if _assigned_platform(row) != launcher:
        return False
    assign_type = str(row.get("assign_type") or "").upper()
    return assign_type in {"", "COMMANDED"}


def evaluate_iads_chain(laydown, evt: EvtSummary | None) -> list[dict]:
    """逐链检查传感、提示、分配、状态、发射与终端；双营增加逐营与拓扑检查。"""
    chains = [
        (mission, mission.iads)
        for mission in getattr(laydown, "missions", [])
        if getattr(mission, "iads", None) is not None
    ]
    if not chains:
        return []
    if evt is None:
        return [
            _check("IADS 事件链", False, "缺少 events.evt，无法验证 IADS 因果链")
        ]
    checks: list[dict] = []
    for mission, chain in chains:
        dual = bool(chain.battalions)
        battalions = chain.effective_battalions()
        side = next(
            (platform.side for platform in laydown.platforms if platform.name == chain.launcher),
            "",
        )
        battalion_infos: list[dict] = []
        all_ordered_targets: list[str] = []
        all_targets: set[str] = set()
        radars: set[str] = {chain.early_warning_radar}
        launchers: list[str] = []
        for battalion in battalions:
            target_platform = next(
                (
                    platform
                    for platform in getattr(laydown, "platforms", [])
                    if platform.name == battalion.target
                ),
                None,
            )
            ordered_targets = (
                instance_names(target_platform)
                if target_platform is not None
                else [battalion.target]
            )
            all_ordered_targets.extend(ordered_targets)
            all_targets.update(ordered_targets)
            sensors = {battalion.acquisition_radar, battalion.tracking_radar}
            radars |= sensors
            launchers.append(battalion.launcher)
            battalion_infos.append(
                {
                    "spec": battalion,
                    "platform": target_platform,
                    "ordered_targets": ordered_targets,
                    "targets": set(ordered_targets),
                    "sensors": sensors,
                }
            )
        targets = all_targets
        primary_target_platform = battalion_infos[0]["platform"]
        sensor_time = _first_time(
            evt.sensor_detections,
            lambda row: row["actor"] in radars and row["target"] in targets,
        )
        cue = next(
            (
                row
                for row in evt.bm_cues
                if row["target"] in targets
                and row["actor_side"] == side
                and row["sensor_type"] in {"EW", "TAR", "TTR"}
            ),
            None,
        )
        assignment = next(
            (
                row
                for row in evt.bm_assignments
                if row["target"] in targets
                and row.get("target_side") != side
                and row["assigning_side"] == side
                and row.get("weapon_type") == "sam"
                and _assigned_platform(row) in launchers
            ),
            None,
        )
        assignment_time = assignment["time"] if assignment else None
        wilco = next(
            (
                row
                for row in evt.bm_statuses
                if row["status"] == "Wilco"
                and row["asset"] in launchers
                and row["target"] in targets
                and assignment_time is not None
                and row["time"] >= assignment_time
            ),
            None,
        )
        firing = next(
            (
                row
                for row in evt.bm_statuses
                if row["status"] == "Firing"
                and row["asset"] in launchers
                and row["target"] in targets
                and assignment_time is not None
                and row["time"] >= assignment_time
            ),
            None,
        )
        request = next(
            (
                row
                for row in evt.fire_requests
                if row["actor"] in launchers and row["target"] in targets
            ),
            None,
        )
        request_time = request["time"] if request else None
        fired = _first_time(
            evt.fires,
            lambda row: row["actor"] in launchers
            and row["target"] in targets
            and (request_time is None or row["time"] >= request_time),
        )
        terminal = None
        if fired is not None:
            terminal = next(
                (
                    row
                    for row in [*evt.hits, *evt.misses]
                    if row["actor"] in launchers
                    and row["target"] in targets
                    and row["time"] >= fired
                ),
                None,
            )
        timeline = [
            ("传感器航迹", sensor_time),
            ("BM 提示", cue["time"] if cue else None),
            ("BM 分配", assignment_time),
            ("Wilco", wilco["time"] if wilco else None),
            ("Firing", firing["time"] if firing else None),
            ("开火请求", request_time),
            ("实际发射", fired),
            ("终端事件", terminal["time"] if terminal else None),
        ]
        times = [time for _, time in timeline if time is not None]
        ordered = times == sorted(times) and len(times) == len(timeline)
        if chain.iff and chain.neutral_target is not None:
            neutral = chain.neutral_target
            neutral_tracked = _first_time(
                evt.sensor_detections,
                lambda row: row["target"] == neutral and row["actor"] in radars,
            )
            neutral_assignments = [
                row
                for row in evt.bm_assignments
                if row["target"] == neutral and row["assigning_side"] == side
            ]
            neutral_fires = [
                row
                for row in evt.fires
                if row["actor"] in launchers and row["target"] == neutral
            ]
            # 中立目标必须先被雷达看见，负向结论才有意义；否则“没分配”可能只是没发现
            checks.extend(
                [
                    _check(
                        "IADS IFF 中立目标可见",
                        neutral_tracked is not None,
                        f"{mission.name}：中立目标 {neutral} 已被 IADS 雷达跟踪"
                        if neutral_tracked is not None
                        else f"{mission.name}：中立目标 {neutral} 未被跟踪，IFF 负向判定无效",
                    ),
                    _check(
                        "IADS IFF 中立目标不交战",
                        not neutral_assignments and not neutral_fires,
                        f"{mission.name}：中立目标未被分配、未被发射"
                        if not neutral_assignments and not neutral_fires
                        else (
                            f"{mission.name}：中立目标出现分配 "
                            f"{len(neutral_assignments)} 次、发射 {len(neutral_fires)} 次"
                        ),
                    ),
                ]
            )
        checks.extend(
            [
                _check(
                    "IADS 传感",
                    sensor_time is not None,
                    f"{mission.name}：预警/搜索/跟踪雷达建立目标航迹"
                    if sensor_time is not None
                    else f"{mission.name}：未观察到 IADS 雷达航迹",
                ),
                _check(
                    "IADS 提示",
                    cue is not None
                    and (sensor_time is None or cue["time"] >= sensor_time),
                    f"{mission.name}：{cue['sensor_type']} 提示目标"
                    if cue
                    else f"{mission.name}：未观察到 BM_SENSOR_CUE",
                ),
                _check(
                    "IADS 分配",
                    assignment is not None,
                    f"{mission.name}：分配 {_assigned_platform(assignment)} 使用 sam"
                    if assignment
                    else f"{mission.name}：未观察到指向发射器的 SAM 分配",
                ),
                _check(
                    "IADS 状态",
                    wilco is not None and firing is not None,
                    f"{mission.name}：发射器确认 Wilco 并进入 Firing"
                    if wilco and firing
                    else f"{mission.name}：缺少 Wilco/Firing 状态",
                ),
                _check(
                    "IADS 开火",
                    request is not None,
                    f"{mission.name}：发射器发出开火请求"
                    if request
                    else f"{mission.name}：未观察到 WEAPON_FIRE_REQUESTED",
                ),
                _check(
                    "IADS 发射",
                    fired is not None,
                    f"{mission.name}：已实际发射 SAM"
                    if fired is not None
                    else f"{mission.name}：未观察到 WEAPON_FIRED",
                ),
                _check(
                    "IADS 终端",
                    terminal is not None,
                    (
                        f"{mission.name}：终端事件 {terminal['result']}"
                        if terminal
                        else f"{mission.name}：未观察到 HIT/MISSED"
                    ),
                ),
                _check(
                    "IADS 时序",
                    ordered,
                    f"{mission.name}：传感→提示→分配→状态→开火→终端顺序正确"
                    if ordered
                    else f"{mission.name}：事件链不完整或顺序错误",
                ),
            ]
        )
        if dual:
            route_checks = [
                check
                for info in battalion_infos
                if (
                    check := _route_parameter_check(
                        mission,
                        info["spec"],
                        laydown,
                        info["platform"],
                        info["spec"].launcher,
                        label=info["spec"].battalion,
                    )
                )
                is not None
            ]
            if route_checks:
                checks.append(
                    _check(
                        "IADS 目标航路",
                        all(check["ok"] for check in route_checks),
                        "；".join(check["detail"] for check in route_checks),
                    )
                )
        else:
            route_check = _route_parameter_check(
                mission,
                battalions[0],
                laydown,
                primary_target_platform,
                chain.launcher,
            )
            if route_check is not None:
                checks.append(route_check)
        launcher_assignments: dict[str, list[dict]] = {}
        duplicated: list[str] = []
        for info in battalion_infos:
            battalion = info["spec"]
            launcher = battalion.launcher
            for inst in info["ordered_targets"]:
                sensor = _first_time(
                    evt.sensor_detections,
                    lambda row, name=inst: row["target"] == name and row["actor"] in radars,
                )
                rows = [
                    row
                    for row in evt.bm_assignments
                    if row["target"] == inst
                    and row.get("target_side") != side
                    and row["assigning_side"] == side
                    and row.get("weapon_type") == "sam"
                    and _assigned_platform(row) == launcher
                ]
                rows.sort(key=lambda row: row["time"])
                launcher_assignments[inst] = rows
                if any(
                    _is_concurrent_duplicate(prev, curr, evt, launcher, inst)
                    for prev, curr in zip(rows, rows[1:])
                ):
                    duplicated.append(inst)
                assignment_row = rows[0] if rows else None
                assign_time = assignment_row["time"] if assignment_row else None
                fired_time = _first_time(
                    evt.fires,
                    lambda row, name=inst: row["actor"] == launcher
                    and row["target"] == name
                    and (assign_time is None or row["time"] >= assign_time),
                )
                terminal_row = None
                if fired_time is not None:
                    terminal_row = next(
                        (
                            row
                            for row in [*evt.hits, *evt.misses]
                            if row["actor"] == launcher
                            and row["target"] == inst
                            and row["time"] >= fired_time
                        ),
                        None,
                    )
                terminal_time = terminal_row["time"] if terminal_row else None
                stages = [
                    ("建迹", sensor),
                    ("BM 分配", assign_time),
                    ("发射", fired_time),
                    ("终端", terminal_time),
                ]
                missing = [label for label, value in stages if value is None]
                stage_times = [value for _, value in stages if value is not None]
                stage_ordered = stage_times == sorted(stage_times)
                ok = not missing and stage_ordered
                if ok:
                    detail = (
                        f"{mission.name}/{inst}："
                        + " → ".join(f"{label} {value:g}s" for label, value in stages)
                    )
                else:
                    detail = (
                        f"{mission.name}/{inst}：缺少 {'、'.join(missing) or '事件顺序'}"
                    )
                checks.append(_check(f"IADS 目标链 {inst}", ok, detail))
        checks.append(
            _check(
                "IADS 分配去重",
                not duplicated,
                f"{mission.name}：每个目标无同轮重复发射器级分配"
                if not duplicated
                else f"{mission.name}：目标重复分配 {', '.join(dict.fromkeys(duplicated))}",
            )
        )

        kill_times: dict[str, float] = {}
        for hit in evt.hits:
            if str(hit.get("result", "")).upper() in {"KILLED", "DESTROYED"}:
                name = hit.get("target")
                if name in targets:
                    previous = kill_times.get(name)
                    kill_times[name] = hit["time"] if previous is None else min(previous, hit["time"])
        for kill in evt.kills:
            name = kill.get("victim")
            if name in targets:
                previous = kill_times.get(name)
                kill_times[name] = kill["time"] if previous is None else min(previous, kill["time"])
        cantco_violations = []
        for row in getattr(evt, "bm_cantcos", []) or []:
            name = row.get("target")
            if name not in targets:
                # 击杀后 target=unknown 的 No Master Track 清理不计失败
                continue
            kill_time = kill_times.get(name)
            if kill_time is None or row.get("time", 0.0) <= kill_time:
                cantco_violations.append(
                    f"{name}@{row.get('time')}s({row.get('reason') or 'CANTCO'})"
                )
        checks.append(
            _check(
                "IADS 击杀前 CANTCO",
                not cantco_violations,
                f"{mission.name}：击杀前具名目标无 BM_CANTCO_ASSIGNMENT"
                if not cantco_violations
                else f"{mission.name}：击杀前具名目标 CANTCO {'；'.join(cantco_violations)}",
            )
        )
        if dual:
            all_launcher_set = set(launchers)
            for info in battalion_infos:
                battalion = info["spec"]
                bat_targets = info["targets"]
                launcher = battalion.launcher
                sensors = info["sensors"]
                bat_track = _first_time(
                    evt.sensor_detections,
                    lambda row, names=bat_targets, acts=sensors: row["target"] in names
                    and row["actor"] in acts,
                )
                bat_cue = next(
                    (
                        row
                        for row in evt.bm_cues
                        if row["target"] in bat_targets
                        and row["actor_side"] == side
                        and row["sensor_type"] in {"TAR", "TTR"}
                        and (
                            row.get("assigning") == battalion.battalion
                            or row["actor"] in sensors
                        )
                    ),
                    None,
                )
                bat_assignment = next(
                    (
                        row
                        for row in evt.bm_assignments
                        if row["target"] in bat_targets
                        and row.get("target_side") != side
                        and row["assigning_side"] == side
                        and row.get("weapon_type") == "sam"
                        and _assigned_platform(row) == launcher
                    ),
                    None,
                )
                bat_assign_time = bat_assignment["time"] if bat_assignment else None
                bat_wilco = next(
                    (
                        row
                        for row in evt.bm_statuses
                        if row["status"] == "Wilco"
                        and row["asset"] == launcher
                        and row["target"] in bat_targets
                        and bat_assign_time is not None
                        and row["time"] >= bat_assign_time
                    ),
                    None,
                )
                bat_firing = next(
                    (
                        row
                        for row in evt.bm_statuses
                        if row["status"] == "Firing"
                        and row["asset"] == launcher
                        and row["target"] in bat_targets
                        and bat_assign_time is not None
                        and row["time"] >= bat_assign_time
                    ),
                    None,
                )
                bat_request = next(
                    (
                        row
                        for row in evt.fire_requests
                        if row["actor"] == launcher and row["target"] in bat_targets
                    ),
                    None,
                )
                bat_request_time = bat_request["time"] if bat_request else None
                bat_fired = _first_time(
                    evt.fires,
                    lambda row, names=bat_targets, act=launcher: row["actor"] == act
                    and row["target"] in names
                    and (
                        bat_request_time is None or row["time"] >= bat_request_time
                    ),
                )
                bat_terminal = None
                if bat_fired is not None:
                    bat_terminal = next(
                        (
                            row
                            for row in [*evt.hits, *evt.misses]
                            if row["actor"] == launcher
                            and row["target"] in bat_targets
                            and row["time"] >= bat_fired
                        ),
                        None,
                    )
                stages = [
                    ("TAR/TTR 建迹", bat_track),
                    ("BM 提示", bat_cue["time"] if bat_cue else None),
                    ("BM 分配", bat_assign_time),
                    ("Wilco", bat_wilco["time"] if bat_wilco else None),
                    ("Firing", bat_firing["time"] if bat_firing else None),
                    ("开火请求", bat_request_time),
                    ("实际发射", bat_fired),
                    ("终端事件", bat_terminal["time"] if bat_terminal else None),
                ]
                missing = [label for label, value in stages if value is None]
                ok = not missing
                if ok:
                    detail = (
                        f"{mission.name}/{battalion.battalion}："
                        + "，".join(f"{label} {value:g}s" for label, value in stages)
                    )
                else:
                    detail = (
                        f"{mission.name}/{battalion.battalion}：缺少 {'、'.join(missing)}"
                    )
                checks.append(_check(f"IADS 营链 {battalion.battalion}", ok, detail))

                for inst in info["ordered_targets"]:
                    target_rows = [
                        row for row in evt.bm_assignments if row["target"] == inst
                    ]
                    others = all_launcher_set - {launcher}
                    cross = [
                        row
                        for row in target_rows
                        if _assigned_platform(row) in others
                    ]
                    issues: list[str] = []
                    if cross:
                        issues.append(
                            "跨营发射器分配 "
                            + "、".join(sorted({_assigned_platform(row) for row in cross}))
                        )
                    if not any(
                        _assigned_platform(row) == launcher for row in target_rows
                    ):
                        issues.append(f"缺少指向本营发射器 {launcher} 的分配")
                    if any(row.get("assigning") for row in target_rows):
                        if not any(
                            _is_delegate_row(row, chain.commander) for row in target_rows
                        ):
                            issues.append(f"缺少上级 {chain.commander} DELEGATE")
                        if not any(
                            _is_commanded_row(row, battalion.battalion, launcher)
                            for row in target_rows
                        ):
                            issues.append(
                                f"缺少营级 {battalion.battalion}→{launcher} COMMANDED"
                            )
                    if issues:
                        topology_issues = issues
                        checks.append(
                            _check(
                                f"IADS 分配拓扑 {inst}",
                                False,
                                f"{mission.name}/{inst}：" + "；".join(topology_issues),
                            )
                        )
                    else:
                        checks.append(
                            _check(
                                f"IADS 分配拓扑 {inst}",
                                True,
                                f"{mission.name}/{inst}：上级 {chain.commander} DELEGATE → "
                                f"{battalion.battalion} COMMANDED → {launcher}",
                            )
                        )
        if not dual and primary_target_platform is not None and primary_target_platform.wave_count > 1:
            ordered_wave_targets = instance_names(primary_target_platform)
            per_wave = instances_per_wave(primary_target_platform)
            waves = [
                ordered_wave_targets[idx : idx + per_wave]
                for idx in range(0, len(ordered_wave_targets), per_wave)
            ]
            wave_det = [
                _first_time(
                    evt.sensor_detections,
                    lambda row, names=set(wave_names): row["actor"] in radars
                    and row["target"] in names,
                )
                for wave_names in waves
            ]
            fired_targets = {
                row["target"]
                for row in evt.fires
                if row["actor"] in launchers and row["target"] in targets
            }
            engaged_waves = {
                idx for idx, names in enumerate(waves) if set(names) & fired_targets
            }
            all_detected = all(t is not None for t in wave_det)
            has_gap = primary_target_platform.wave_interval_sec > 0 or any(
                gap > 0 for gap in (primary_target_platform.wave_intervals or [])
            )
            staggered = all_detected and (
                not has_gap or all(wave_det[idx] > wave_det[0] for idx in range(1, len(wave_det)))
            )
            multi_ok = (
                all_detected
                and staggered
                and len(fired_targets) >= 2
                and len(engaged_waves) >= 2
            )
            wave_times_text = " / ".join(
                f"第{idx + 1}批 {t:g}s" if t is not None else f"第{idx + 1}批 未探测"
                for idx, t in enumerate(wave_det)
            )
            checks.append(
                _check(
                    "IADS 分批拦截",
                    multi_ok,
                    f"{mission.name}：探测 {wave_times_text}，实际对 {len(fired_targets)} 个目标（{len(engaged_waves)}/{len(waves)} 批）开火",
                )
            )
    return checks
