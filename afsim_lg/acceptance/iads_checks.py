"""IADS 单链的事件因果验收。"""

from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.laydown.build_ir.common import instances_per_wave
from afsim_lg.laydown.render import instance_names


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail}


def _first_time(events: list[dict], predicate) -> float | None:
    times = [event["time"] for event in events if predicate(event)]
    return min(times) if times else None


def evaluate_iads_chain(laydown, evt: EvtSummary | None) -> list[dict]:
    """逐链检查传感、提示、分配、状态、发射与终端。"""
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
        target = chain.target
        target_platform = next(
            (platform for platform in getattr(laydown, "platforms", []) if platform.name == target),
            None,
        )
        targets = (
            set(instance_names(target_platform))
            if target_platform is not None
            else {target}
        )
        side = next(
            (platform.side for platform in laydown.platforms if platform.name == chain.launcher),
            "",
        )
        sensor_time = _first_time(
            evt.sensor_detections,
            lambda row: row["actor"]
            in {chain.early_warning_radar, chain.acquisition_radar, chain.tracking_radar}
            and row["target"] in targets,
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
                and row["target_side"] != side
                and row["assigning_side"] == side
                and row["weapon_type"] == "sam"
                and row["track_id"].split(":", 1)[0] == chain.launcher
            ),
            None,
        )
        assignment_time = assignment["time"] if assignment else None
        wilco = next(
            (
                row
                for row in evt.bm_statuses
                if row["status"] == "Wilco"
                and row["asset"] == chain.launcher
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
                and row["asset"] == chain.launcher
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
                if row["actor"] == chain.launcher and row["target"] in targets
            ),
            None,
        )
        request_time = request["time"] if request else None
        fired = _first_time(
            evt.fires,
            lambda row: row["actor"] == chain.launcher
            and row["target"] in targets
            and (request_time is None or row["time"] >= request_time),
        )
        terminal = None
        if fired is not None:
            terminal = next(
                (
                    row
                    for row in [*evt.hits, *evt.misses]
                    if row["actor"] == chain.launcher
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
                lambda row: row["target"] == neutral
                and row["actor"]
                in {chain.early_warning_radar, chain.acquisition_radar, chain.tracking_radar},
            )
            neutral_assignments = [
                row
                for row in evt.bm_assignments
                if row["target"] == neutral and row["assigning_side"] == side
            ]
            neutral_fires = [
                row
                for row in evt.fires
                if row["actor"] == chain.launcher and row["target"] == neutral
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
                    f"{mission.name}：分配 {chain.launcher} 使用 sam"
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
        if target_platform is not None and target_platform.wave_count > 1:
            ordered_targets = instance_names(target_platform)
            per_wave = instances_per_wave(target_platform)
            waves = [
                ordered_targets[idx : idx + per_wave]
                for idx in range(0, len(ordered_targets), per_wave)
            ]
            radars = {
                chain.early_warning_radar,
                chain.acquisition_radar,
                chain.tracking_radar,
            }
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
                if row["actor"] == chain.launcher and row["target"] in targets
            }
            engaged_waves = {
                idx for idx, names in enumerate(waves) if set(names) & fired_targets
            }
            all_detected = all(t is not None for t in wave_det)
            has_gap = target_platform.wave_interval_sec > 0 or any(
                gap > 0 for gap in (target_platform.wave_intervals or [])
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
