"""方案仓储：把一次运行目录解析成结构化记录，并提供检索/更新/删除。

数据来源固定为文件系统（`manifest.json` + `laydown.json` + `output/*.evt`），
数据库只是它的索引视图。因此：

- 同一个 `run_id` 反复导入结果一致（幂等 upsert，明细整段替换）；
- 先确认报告版本可读，未知版本拒绝导入。可选明细解析失败时留空；
- 事件条数受 `MAX_EVENTS` 限制，与 `evt.MAX_DETAILS` 的口径一致，避免长时长
  想定把数据库单次写入撑爆。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from afsim_lg.afsim.evt import EvtSummary, find_evt, parse_evt
from afsim_lg.contract import manifest_schema_version
from afsim_lg.db.models import (
    RevisionRun,
    Scenario,
    ScenarioCheck,
    ScenarioEvent,
    ScenarioPlatform,
    ScenarioTask,
    utcnow,
)
from afsim_lg.laydown.platforms import MODEL_BY_KEY
from afsim_lg.laydown.schema import Laydown
from afsim_lg.viz.czml import InstancePlacement, instance_layout
from afsim_lg.viz.icons import icon_key

# 单方案入库的关键事件上限：与 evt 明细上限同量级，超过按时间截断
MAX_EVENTS = 5000
# 通信事件只保留抽样：数据链每帧一条，全量入库既撑库也没有三维价值
MAX_MESSAGES = 60
TITLE_LEN = 60


# --------------------------------------------------------------------------- #
# 运行目录 → 记录
# --------------------------------------------------------------------------- #
def _read_json(path: Path) -> dict | None:
    """读 JSON 对象；缺失或损坏返回 None。"""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _title_of(requirement: str) -> str:
    """方案标题：需求首个分句，超长截断，保持确定性。"""
    text = " ".join(requirement.split())
    if not text:
        return ""
    head = text.split("；")[0]
    return head[:TITLE_LEN]


def _attempt_count(value: Any) -> int:
    """`attempts` 在旧报告里是明细列表，新报告里是整数，两种都要兼容。"""
    if isinstance(value, list):
        return len(value)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _mode_of(manifest: dict) -> str:
    """模式推断：优先读取新版 mode 字段，旧报告回退到 purity / behavior 标记。"""
    explicit = str(manifest.get("mode") or "").strip()
    if explicit:
        return explicit
    if manifest.get("purity"):
        return "pure"
    behavior = manifest.get("behavior") or {}
    if isinstance(behavior, dict) and (
        behavior.get("legacy") or behavior.get("mode") == "legacy"
    ):
        return "legacy"
    return "standard"


def _format_of(manifest: dict | None, chain: str | None = None) -> str:
    """格式投影：新报告优先取 format，旧记录从 chain 投影为 single / blueprint。"""
    if isinstance(manifest, dict):
        explicit = str(manifest.get("format") or "").strip()
        if explicit in {"single", "blueprint"}:
            return explicit
        manifest_chain = str(manifest.get("chain") or "").strip()
        if manifest_chain == "blueprint":
            return "blueprint"
        if manifest_chain == "asset":
            return "asset"
    if chain == "blueprint":
        return "blueprint"
    if chain == "asset":
        return "asset"
    return "single"


def _behavior_layer_of(manifest: dict | None) -> str:
    """实际生效的行为层级：优先读取新字段，旧报告由 behavior.mode 推导。"""
    if isinstance(manifest, dict):
        explicit = str(manifest.get("behavior_layer") or "").strip()
        if explicit:
            return explicit
        behavior = manifest.get("behavior") or {}
        if isinstance(behavior, dict):
            bmode = str(behavior.get("mode") or "")
            if bmode == "controlled":
                return "L1_macro"
            if bmode == "atomic":
                return "L2_atomic"
            if bmode == "legacy":
                return "L3_free"
    return "none"


def _duration_of(manifest: dict, laydown: dict | None) -> float:
    """仿真时长：优先部署态，其次契约，最后 0。"""
    if isinstance(laydown, dict) and isinstance(laydown.get("duration_sec"), (int, float)):
        return float(laydown["duration_sec"])
    contract = manifest.get("contract")
    if isinstance(contract, dict) and isinstance(contract.get("duration_sec"), (int, float)):
        return float(contract["duration_sec"])
    return 0.0


def _platform_rows(
    laydown: Laydown,
) -> tuple[list[dict], dict[str, dict]]:
    """把部署态展开成平台明细行与「实例名 → 位置」索引。

    多实例偏移规则直接复用 `viz.czml.instance_layout`（其内部再复用
    `build_ir.common`）：三维展示、数据库索引与 `main.txt` 里的实际位置
    必须是同一份事实，任何一层都不允许自行猜测偏移。

    Returns:
        (平台行列表, 实例名到 {side, lat, lon, alt_m, platform} 的索引)。
    """
    rows: list[dict] = []
    index: dict[str, dict] = {}
    by_platform: dict[str, list[InstancePlacement]] = {}
    for placement in instance_layout(laydown).values():
        by_platform.setdefault(placement.platform, []).append(placement)
        index[placement.name] = {
            "platform": placement.platform,
            "side": placement.side,
            "lat": placement.lat,
            "lon": placement.lon,
            "alt_m": placement.alt_m,
        }
    for platform in laydown.platforms:
        placements = by_platform.get(platform.name) or []
        route = list(placements[0].route) if placements else list(platform.route)
        dumped = platform.model_dump()
        rows.append(
            {
                "name": platform.name,
                "side": platform.side,
                "domain": platform.domain,
                "role": platform.role or "",
                "model": platform.model or "",
                "asset_key": platform.asset_key or "",
                "icon_key": icon_key(dumped),
                "count": len(placements),
                "lat": placements[0].lat if placements else None,
                "lon": placements[0].lon if placements else None,
                "alt_m": placements[0].alt_m if placements else None,
                "heading_deg": platform.heading_deg,
                "equipment_json": dumped.get("equipment") or [],
                "route_json": {
                    "waypoints": [
                        {
                            "lat": point.lat,
                            "lon": point.lon,
                            "alt_m": point.alt_m,
                            "speed_kts": point.speed_kts,
                        }
                        for point in route
                    ],
                    "wave_count": platform.wave_count,
                    "wave_start_sec": platform.wave_start_sec,
                    "wave_interval_sec": platform.wave_interval_sec,
                    "spacing_km": platform.spacing_km,
                    "spacing_bearing_deg": platform.spacing_bearing_deg,
                },
                "orbit_json": (
                    {
                        "orbit_alt_km": platform.orbit_alt_km,
                        "orbit_incl_deg": platform.orbit_incl_deg,
                        "orbit_ecc": platform.orbit_ecc,
                        "orbit_apo_alt_km": platform.orbit_apo_alt_km,
                        "orbit_tle": list(platform.orbit_tle),
                        "orbit_burn_sec": platform.orbit_burn_sec,
                        "orbit_burn_dv_mps": platform.orbit_burn_dv_mps,
                    }
                    if platform.domain == "space"
                    else None
                ),
            }
        )
    return rows, index


def _event_rows(
    summary: EvtSummary,
    index: dict[str, dict],
) -> list[dict]:
    """把 evt 摘要压成关键态势事件。

    只保留对三维回放有意义的事件类型：探测、发射、命中、脱靶、毁伤、干扰、
    通信与 BM 分配。位置取发起方（命中/毁伤取被命中方）的实例坐标；实例
    不存在时留空，不按平台名猜坐标。
    """
    rows: list[dict] = []

    def side_of(name: str) -> str:
        entry = index.get(name)
        if entry:
            return str(entry.get("side") or "")
        return str(summary.platform_sides.get(name) or "").lower()

    def place(name: str) -> dict:
        entry = index.get(name) or {}
        return {
            "lat": entry.get("lat"),
            "lon": entry.get("lon"),
            "alt_m": entry.get("alt_m"),
        }

    def add(
        time_sec: float,
        event_type: str,
        actor: str,
        target: str,
        *,
        at: str | None = None,
        payload: dict | None = None,
    ) -> None:
        location = place(at or actor)
        rows.append(
            {
                "sim_time_sec": float(time_sec),
                "event_type": event_type,
                "actor": actor or "",
                "target": target or "",
                "side": side_of(actor),
                "lat": location["lat"],
                "lon": location["lon"],
                "alt_m": location["alt_m"],
                "payload_json": payload or {},
            }
        )

    for item in summary.detections:
        add(item["time"], "DETECTION", item.get("actor", ""), item.get("target", ""),
            payload={"sensor": item.get("sensor", "")})
    for item in summary.fires:
        add(item["time"], "FIRE", item.get("actor", ""), item.get("target", ""),
            payload={"weapon": item.get("weapon", ""),
                     "engagement": item.get("engagement")})
    for item in summary.hits:
        add(item["time"], "HIT", item.get("actor", ""), item.get("target", ""),
            at=item.get("target", ""),
            payload={"result": item.get("result", ""),
                     "miss_distance_m": item.get("miss_distance_m")})
    for item in summary.misses:
        add(item["time"], "MISS", item.get("actor", ""), item.get("target", ""),
            at=item.get("target", ""),
            payload={"result": item.get("result", ""),
                     "miss_distance_m": item.get("miss_distance_m")})
    for item in summary.kills:
        add(item["time"], "KILL", item.get("killer", ""), item.get("victim", ""),
            at=item.get("victim", ""))
    for item in summary.jammings:
        add(item["time"], "JAMMING", item.get("jammer", ""), item.get("victim", ""),
            payload={"js_db": item.get("js_db"), "range_km": item.get("range_km")})
    messages = [item for item in summary.messages if item.get("direction") == "tx"]
    for item in messages[:MAX_MESSAGES]:
        # 收发两端各一条记录会把事件量翻倍，只留发射端；条数另有上限
        add(item["time"], "MESSAGE", item.get("actor", ""), "",
            payload={"system": item.get("system", ""), "type": item.get("type", ""),
                     "track_id": item.get("track_id", "")})
    for item in summary.bm_assignments:
        add(item["time"], "BM_ASSIGNMENT", item.get("assigning", ""),
            item.get("target", ""),
            payload={"assigned": item.get("assigned", ""),
                     "weapon_type": item.get("weapon_type", ""),
                     "track_id": item.get("track_id", "")})

    rows.sort(key=lambda row: row["sim_time_sec"])
    return rows[:MAX_EVENTS]


def _manifest_run_id(manifest: dict, root: Path) -> str:
    """校验报告中的 run_id 与运行目录名一致；缺失该字段时沿用目录名兼容极简旧报告。"""
    expected = root.name or root.resolve().name
    if "run_id" not in manifest:
        return expected
    raw = manifest["run_id"]
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"manifest.run_id 必须是非空字符串：{raw!r}")
    if raw != expected:
        raise ValueError(
            f"manifest.run_id（{raw!r}）与运行目录名（{expected!r}）不一致"
        )
    return raw


def payload_from_run(
    run_dir: str | Path,
    *,
    mode: str | None = None,
    output_format: str | None = None,
    tags: str = "",
) -> dict | None:
    """把一次运行目录解析为可入库的记录。

    Args:
        run_dir: `workspace/runs/<run_id>/` 目录。
        mode: 覆盖模式推断（任务提交时已知是 laydown/tactic）。
        output_format: 覆盖输出格式（single/blueprint）。
        tags: 初始标签。

    Returns:
        记录字典；缺少或无法解析 `manifest.json` 时返回 None。

    Raises:
        ValueError: 报告版本未知、类型错误或 `manifest.run_id` 与目录名不一致，
            不能用当前字段规则重建索引。
    """
    root = Path(run_dir)
    manifest = _read_json(root / "manifest.json")
    if manifest is None:
        return None
    manifest_schema_version(manifest)
    run_id = _manifest_run_id(manifest, root)
    laydown_payload = _read_json(root / "laydown.json") or manifest.get("laydown")
    laydown: Laydown | None = None
    if isinstance(laydown_payload, dict):
        try:
            laydown = Laydown.model_validate(laydown_payload)
        except ValueError:
            laydown = None

    platforms: list[dict] = []
    index: dict[str, dict] = {}
    if laydown is not None:
        platforms, index = _platform_rows(laydown)

    raw_checks = manifest.get("checks")
    if raw_checks is not None:
        if not isinstance(raw_checks, list) or any(
            not isinstance(item, dict) for item in raw_checks
        ):
            raise ValueError("manifest.checks 必须是 JSON 对象列表")
        if any("ok" in item and not isinstance(item["ok"], bool) for item in raw_checks):
            raise ValueError("manifest.checks[].ok 必须是布尔值")
    checks = [
        {
            "name": str(item.get("name") or ""),
            "ok": item.get("ok") is True,
            "severity": str(item.get("severity") or "error"),
            "detail": str(item.get("detail") or ""),
        }
        for item in (raw_checks or [])
    ]

    events: list[dict] = []
    evt_path = find_evt(root)
    if evt_path is not None:
        try:
            events = _event_rows(parse_evt(evt_path), index)
        except OSError:
            events = []

    requirement = str(manifest.get("requirement") or "")
    raw_mission = manifest.get("mission")
    if raw_mission is not None:
        if not isinstance(raw_mission, dict):
            raise ValueError("manifest.mission 必须是 JSON 对象")
        if "ok" in raw_mission and not isinstance(raw_mission["ok"], bool):
            raise ValueError("manifest.mission.ok 必须是布尔值")
    mission = raw_mission or {}
    explicit_format = output_format or (
        manifest.get("format")
        if manifest.get("format") in {"single", "blueprint"}
        else None
    )
    chain_value = str(explicit_format or manifest.get("chain") or "laydown")
    return {
        "run_id": run_id,
        "title": _title_of(requirement) or root.name,
        "requirement_text": requirement,
        "chain": chain_value,
        "mode": mode or _mode_of(manifest),
        "status": str(manifest.get("status") or "running"),
        "duration_sec": _duration_of(manifest, laydown_payload),
        "attempts": _attempt_count(manifest.get("attempts")),
        "mission_ok": mission.get("ok") is True,
        "platform_count": sum(item["count"] for item in platforms),
        "run_dir": str(root),
        "laydown_json": laydown_payload if isinstance(laydown_payload, dict) else None,
        "manifest_json": manifest,
        "tags": tags,
        "platforms": platforms,
        "checks": checks,
        "events": events,
    }


# --------------------------------------------------------------------------- #
# 写入
# --------------------------------------------------------------------------- #
def _replace_children(session: Session, scenario: Scenario, payload: dict) -> None:
    """整体替换明细表：幂等重导不需要做逐行 diff。"""
    for model in (ScenarioPlatform, ScenarioCheck, ScenarioEvent):
        session.execute(delete(model).where(model.scenario_id == scenario.id))
    session.add_all(
        ScenarioPlatform(scenario_id=scenario.id, **item)
        for item in payload.get("platforms") or []
    )
    session.add_all(
        ScenarioCheck(scenario_id=scenario.id, **item)
        for item in payload.get("checks") or []
    )
    session.add_all(
        ScenarioEvent(scenario_id=scenario.id, **item)
        for item in payload.get("events") or []
    )


_SCENARIO_SYNC_FIELDS = (
    "requirement_text",
    "chain",
    "mode",
    "status",
    "duration_sec",
    "attempts",
    "mission_ok",
    "platform_count",
    "run_dir",
    "laydown_json",
    "manifest_json",
)


def _apply_scenario_fields(scenario: Scenario, payload: dict) -> None:
    for field in _SCENARIO_SYNC_FIELDS:
        if field in payload and payload[field] is not None:
            setattr(scenario, field, payload[field])


def insert_scenario(session: Session, payload: dict) -> Scenario:
    """按 `run_id` 仅插入新方案记录；已存在时由唯一约束触发 `IntegrityError`，绝不覆写。"""
    run_id = str(payload["run_id"])
    scenario = Scenario(
        run_id=run_id,
        title=payload.get("title") or "",
        tags=normalize_tags(payload.get("tags")),
    )
    _apply_scenario_fields(scenario, payload)
    session.add(scenario)
    session.flush()
    _replace_children(session, scenario, payload)
    session.flush()
    return scenario


def upsert_scenario(
    session: Session,
    payload: dict,
    *,
    touch_updated_at: bool = True,
) -> Scenario:
    """按 `run_id` 幂等写入方案与其明细。

    Args:
        session: 数据库会话（由调用方负责提交）。
        payload: `payload_from_run` 的结果，允许额外字段被忽略。
        touch_updated_at: 是否刷新 `updated_at`；同步时用于判断「是否已导入」。

    Returns:
        已持久化的方案对象。
    """
    run_id = str(payload["run_id"])
    scenario = session.execute(
        select(Scenario).where(Scenario.run_id == run_id)
    ).scalar_one_or_none()
    if scenario is None:
        # 只在首次导入时初始化可编辑字段。重建运行索引不能撤销用户的编辑。
        scenario = Scenario(
            run_id=run_id,
            title=payload.get("title") or "",
            tags=normalize_tags(payload.get("tags")),
        )
        session.add(scenario)
        session.flush()
    _apply_scenario_fields(scenario, payload)
    if touch_updated_at:
        scenario.updated_at = utcnow()
    session.flush()
    _replace_children(session, scenario, payload)
    session.flush()
    return scenario


def import_run(
    session: Session,
    run_dir: str | Path,
    *,
    mode: str | None = None,
    tags: str = "",
) -> Scenario | None:
    """解析并导入单个运行目录；不可解析时返回 None。"""
    payload = payload_from_run(run_dir, mode=mode, tags=tags)
    if payload is None:
        return None
    return upsert_scenario(session, payload)


def save_task(
    session: Session,
    task_id: str,
    *,
    stage: str = "queued",
    progress: int = 0,
    message: str = "",
    scenario_id: int | None = None,
    error_message: str | None = None,
    run_id: str | None = None,
    parent_task_id: str | None = None,
    worker_id: str | None = None,
    last_heartbeat_at: Any | None = None,
    request_json: dict | None = None,
    result_status: str | None = None,
    deliverable: bool | None = None,
    save_status: str | None = None,
    result_summary_json: dict | None = None,
    recovery_status: str | None = None,
    touch_heartbeat: bool = False,
    started_at: Any | None = None,
    exec_finished_at: Any | None = None,
) -> ScenarioTask:
    """写入或更新异步任务行（按 `task_id` 幂等，维护心跳与状态版本号）。"""
    now = utcnow()
    task = session.execute(
        select(ScenarioTask).where(ScenarioTask.task_id == task_id)
    ).scalar_one_or_none()
    if task is None:
        task = ScenarioTask(
            task_id=task_id,
            stage=stage,
            progress=progress,
            state_version=1,
            created_at=now,
            updated_at=now,
        )
        if started_at is not None:
            task.started_at = started_at
        elif stage not in {"queued", "done", "error"}:
            task.started_at = now
        else:
            task.started_at = None
        if exec_finished_at is not None:
            task.exec_finished_at = exec_finished_at
        session.add(task)
    else:
        if task.started_at is None:
            if started_at is not None:
                task.started_at = started_at
            elif stage not in {"queued", "done", "error"}:
                task.started_at = now
        if exec_finished_at is not None and task.exec_finished_at is None:
            task.exec_finished_at = exec_finished_at
        task.state_version = int(task.state_version or 0) + 1
        task.updated_at = now
    task.stage = stage
    task.progress = max(0, min(100, int(progress)))
    task.message = message[:512]
    if scenario_id is not None:
        task.scenario_id = scenario_id
    if error_message is not None:
        task.error_message = error_message[:4000]
    if run_id is not None:
        task.run_id = run_id[:64]
    if parent_task_id is not None:
        task.parent_task_id = parent_task_id[:64]
    if worker_id is not None:
        task.worker_id = worker_id[:128]
    if last_heartbeat_at is not None:
        task.last_heartbeat_at = last_heartbeat_at
    elif touch_heartbeat:
        task.last_heartbeat_at = now
    if request_json is not None:
        task.request_json = request_json
    if result_status is not None:
        task.result_status = result_status[:32]
    if deliverable is not None:
        task.deliverable = deliverable
    if save_status is not None:
        task.save_status = save_status[:32]
    if result_summary_json is not None:
        task.result_summary_json = result_summary_json
    if recovery_status is not None:
        task.recovery_status = recovery_status[:32]
    if stage in {"done", "error"} and task.finished_at is None:
        task.finished_at = now
    session.flush()
    return task


def get_task(session: Session, task_id: str) -> ScenarioTask | None:
    """按 `task_id` 查询持久化任务行。"""
    return session.execute(
        select(ScenarioTask).where(ScenarioTask.task_id == task_id)
    ).scalar_one_or_none()


def list_tasks(session: Session, *, limit: int = 50) -> list[ScenarioTask]:
    """按创建时间倒序分页获取历史任务行。"""
    capped = max(1, min(1000, int(limit)))
    return list(
        session.execute(
            select(ScenarioTask)
            .order_by(ScenarioTask.created_at.desc(), ScenarioTask.id.desc())
            .limit(capped)
        )
        .scalars()
        .all()
    )


def find_tasks_by_run_id(session: Session, run_id: str) -> list[ScenarioTask]:
    """按 `run_id` 精确查询关联的任务行（按创建时间倒序）。"""
    if not run_id:
        return []
    return list(
        session.execute(
            select(ScenarioTask)
            .where(ScenarioTask.run_id == run_id)
            .order_by(ScenarioTask.created_at.desc(), ScenarioTask.id.desc())
        )
        .scalars()
        .all()
    )


def find_tasks_by_scenario_id(session: Session, scenario_id: int) -> list[ScenarioTask]:
    """按 `scenario_id` 精确查询关联的任务行（按创建时间倒序）。"""
    return list(
        session.execute(
            select(ScenarioTask)
            .where(ScenarioTask.scenario_id == scenario_id)
            .order_by(ScenarioTask.created_at.desc(), ScenarioTask.id.desc())
        )
        .scalars()
        .all()
    )


def find_tasks_by_run_ids(
    session: Session, run_ids: Sequence[str]
) -> list[ScenarioTask]:
    """按 `run_id` 列表批量查询关联的任务行（分批查询，避免空 IN 与参数上限）。"""
    unique_ids = list(dict.fromkeys(rid for rid in run_ids if isinstance(rid, str) and rid))
    if not unique_ids:
        return []
    rows: list[ScenarioTask] = []
    for idx in range(0, len(unique_ids), 500):
        chunk = unique_ids[idx : idx + 500]
        rows.extend(
            session.execute(
                select(ScenarioTask)
                .where(ScenarioTask.run_id.in_(chunk))
                .order_by(ScenarioTask.created_at.desc(), ScenarioTask.id.desc())
            )
            .scalars()
            .all()
        )
    return rows


def find_tasks_by_scenario_ids(
    session: Session, scenario_ids: Sequence[int]
) -> list[ScenarioTask]:
    """按 `scenario_id` 列表批量查询关联的任务行（分批查询）。"""
    unique_ids = list(
        dict.fromkeys(
            int(sid)
            for sid in scenario_ids
            if not isinstance(sid, bool) and isinstance(sid, int)
        )
    )
    if not unique_ids:
        return []
    rows: list[ScenarioTask] = []
    for idx in range(0, len(unique_ids), 500):
        chunk = unique_ids[idx : idx + 500]
        rows.extend(
            session.execute(
                select(ScenarioTask)
                .where(ScenarioTask.scenario_id.in_(chunk))
                .order_by(ScenarioTask.created_at.desc(), ScenarioTask.id.desc())
            )
            .scalars()
            .all()
        )
    return rows


def list_scenarios_by_run_ids(
    session: Session, run_ids: Sequence[str]
) -> list[Scenario]:
    """按 `run_id` 列表批量查询方案主表（分批查询，避免空 IN 与参数上限）。"""
    unique_ids = list(dict.fromkeys(rid for rid in run_ids if isinstance(rid, str) and rid))
    if not unique_ids:
        return []
    rows: list[Scenario] = []
    for idx in range(0, len(unique_ids), 500):
        chunk = unique_ids[idx : idx + 500]
        rows.extend(
            session.execute(
                select(Scenario).where(Scenario.run_id.in_(chunk))
            )
            .scalars()
            .all()
        )
    return rows


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def split_tags(text: str | None) -> list[str]:
    """逗号分隔标签串 → 去空白、去重后的标签列表（兼容历史带空格写法）。"""
    items: list[str] = []
    for raw in str(text or "").split(","):
        tag = raw.strip()
        if tag and tag not in items:
            items.append(tag)
    return items


def normalize_tags(text: str | None, *, max_len: int = 255) -> str:
    """写库前统一口径：去首尾空格、去空项、去重、固定英文逗号连接且不截断半个标签。"""
    selected: list[str] = []
    used = 0
    for tag in split_tags(text):
        if not selected:
            if len(tag) > max_len:
                return tag[:max_len]
            selected.append(tag)
            used = len(tag)
            continue
        if used + 1 + len(tag) > max_len:
            break
        selected.append(tag)
        used += 1 + len(tag)
    return ",".join(selected)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _matching_tag_ids(session: Session, tag: str) -> list[int]:
    """单个标签精确匹配：先 SQL 子串预过滤，再按 split_tags 口径精确比对。"""
    rows = session.execute(
        select(Scenario.id, Scenario.tags).where(
            Scenario.tags != "",
            Scenario.tags.like(f"%{_escape_like(tag)}%", escape="\\"),
        )
    ).all()
    return [scenario_id for scenario_id, raw_tags in rows if tag in split_tags(raw_tags)]


def _filters(
    *,
    status: str | None,
    chain: str | None,
    mode: str | None = None,
    output_format: str | None = None,
    side: str | None,
    keyword: str | None,
    favorite_only: bool,
) -> list:
    conditions = []
    if status:
        conditions.append(Scenario.status == status)
    if chain:
        conditions.append(Scenario.chain == chain)
    if mode:
        conditions.append(Scenario.mode == mode)
    if output_format:
        if output_format == "single":
            conditions.append(Scenario.chain.in_(("single", "laydown", "auto")))
        elif output_format == "blueprint":
            conditions.append(Scenario.chain == "blueprint")
        else:
            conditions.append(Scenario.chain == output_format)
    if favorite_only:
        conditions.append(Scenario.is_favorite.is_(True))
    if keyword:
        pattern = f"%{keyword.strip()}%"
        conditions.append(
            Scenario.title.like(pattern)
            | Scenario.requirement_text.like(pattern)
            | Scenario.run_id.like(pattern)
            | Scenario.tags.like(pattern)
        )
    if side:
        # 阵营是平台级属性：存在该阵营平台的方案才算命中
        conditions.append(
            select(ScenarioPlatform.id)
            .where(
                ScenarioPlatform.scenario_id == Scenario.id,
                ScenarioPlatform.side == side,
            )
            .exists()
        )
    return conditions


def list_scenarios(
    session: Session,
    *,
    status: str | None = None,
    chain: str | None = None,
    mode: str | None = None,
    output_format: str | None = None,
    side: str | None = None,
    keyword: str | None = None,
    favorite_only: bool = False,
    tag: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[Sequence[Scenario], int]:
    """分页检索方案，按创建时间倒序。

    Returns:
        (当前页方案列表, 符合条件的总数)。
    """
    clean_tag = tag.strip() if tag else ""
    tag_ids: list[int] | None = None
    if clean_tag:
        tag_ids = _matching_tag_ids(session, clean_tag)
        if not tag_ids:
            return [], 0
    conditions = _filters(
        status=status,
        chain=chain,
        mode=mode,
        output_format=output_format,
        side=side,
        keyword=keyword,
        favorite_only=favorite_only,
    )
    if tag_ids is not None:
        conditions.append(Scenario.id.in_(tag_ids))
    total = session.execute(
        select(func.count(Scenario.id)).where(*conditions)
    ).scalar_one()
    rows = (
        session.execute(
            select(Scenario)
            .where(*conditions)
            .order_by(Scenario.created_at.desc(), Scenario.id.desc())
            .limit(max(1, min(200, limit)))
            .offset(max(0, offset))
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def list_protected_run_ids(session: Session) -> set[str]:
    """归档清理保护集：收藏方案、未结束任务与文档关联运行引用的 run_id。

    其他历史运行目录可按空间策略归档；这些标识对应的目录绝不能被清理。
    """
    protected: set[str] = set()
    favorite_ids = session.execute(
        select(Scenario.run_id).where(Scenario.is_favorite.is_(True))
    ).scalars()
    protected.update(str(rid) for rid in favorite_ids if rid)
    active_task_ids = session.execute(
        select(ScenarioTask.run_id).where(
            ScenarioTask.run_id.is_not(None),
            ScenarioTask.run_id != "",
            ScenarioTask.stage.notin_(("done", "error")),
        )
    ).scalars()
    protected.update(str(rid) for rid in active_task_ids if rid)
    revision_run_ids = session.execute(select(RevisionRun.run_id)).scalars()
    protected.update(str(rid) for rid in revision_run_ids if rid)
    return protected


def list_tags(session: Session) -> list[dict]:
    """统计全部方案的标签频次：按方案数倒序、同数按名称升序，供独立标签筛选。"""
    rows = session.execute(
        select(Scenario.tags).where(Scenario.tags != "")
    ).scalars()
    counts: dict[str, int] = {}
    for text in rows:
        for tag in split_tags(text):
            counts[tag] = counts.get(tag, 0) + 1
    ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    return [{"tag": tag, "count": count} for tag, count in ordered]


def get_scenario(
    session: Session,
    scenario_id: int | None = None,
    *,
    run_id: str | None = None,
) -> Scenario | None:
    """按主键或 `run_id` 取方案。"""
    if scenario_id is not None:
        return session.get(Scenario, scenario_id)
    if run_id:
        return session.execute(
            select(Scenario).where(Scenario.run_id == run_id)
        ).scalar_one_or_none()
    return None


def patch_scenario(
    session: Session,
    scenario_id: int,
    *,
    title: str | None = None,
    is_favorite: bool | None = None,
    tags: str | None = None,
) -> Scenario | None:
    """更新标题、收藏与标签；未提供的字段保持原值。"""
    scenario = session.get(Scenario, scenario_id)
    if scenario is None:
        return None
    if title is not None:
        scenario.title = title[:200]
    if is_favorite is not None:
        scenario.is_favorite = bool(is_favorite)
    if tags is not None:
        scenario.tags = normalize_tags(tags)
    scenario.updated_at = utcnow()
    session.flush()
    return scenario


def delete_scenario(session: Session, scenario_id: int) -> Scenario | None:
    """删除方案记录（明细随外键级联删除）；磁盘产物由调用方决定是否清理。"""
    scenario = session.get(Scenario, scenario_id)
    if scenario is None:
        return None
    session.delete(scenario)
    session.flush()
    return scenario


def list_platforms(session: Session, scenario_id: int) -> list[ScenarioPlatform]:
    """方案的平台明细，按声明顺序（插入主键）返回。"""
    return list(
        session.execute(
            select(ScenarioPlatform)
            .where(ScenarioPlatform.scenario_id == scenario_id)
            .order_by(ScenarioPlatform.id)
        )
        .scalars()
        .all()
    )


def list_checks(session: Session, scenario_id: int) -> list[ScenarioCheck]:
    """方案的检查项，按插入顺序返回。"""
    return list(
        session.execute(
            select(ScenarioCheck)
            .where(ScenarioCheck.scenario_id == scenario_id)
            .order_by(ScenarioCheck.id)
        )
        .scalars()
        .all()
    )


def list_events(
    session: Session,
    scenario_id: int,
    *,
    event_type: str | None = None,
    min_time: float | None = None,
    max_time: float | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[ScenarioEvent], int]:
    """按类型与时间窗分页取事件。"""
    conditions = [ScenarioEvent.scenario_id == scenario_id]
    if event_type:
        conditions.append(ScenarioEvent.event_type == event_type)
    if min_time is not None:
        conditions.append(ScenarioEvent.sim_time_sec >= min_time)
    if max_time is not None:
        conditions.append(ScenarioEvent.sim_time_sec <= max_time)
    total = session.execute(
        select(func.count(ScenarioEvent.id)).where(*conditions)
    ).scalar_one()
    rows = list(
        session.execute(
            select(ScenarioEvent)
            .where(*conditions)
            .order_by(ScenarioEvent.sim_time_sec, ScenarioEvent.id)
            .limit(max(1, min(2000, limit)))
            .offset(max(0, offset))
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def event_type_counts(session: Session, scenario_id: int) -> dict[str, int]:
    """事件类型分布，供时间轴图例统计。"""
    rows = session.execute(
        select(ScenarioEvent.event_type, func.count(ScenarioEvent.id))
        .where(ScenarioEvent.scenario_id == scenario_id)
        .group_by(ScenarioEvent.event_type)
    ).all()
    return {str(name): int(count) for name, count in rows}


# --------------------------------------------------------------------------- #
# 序列化
# --------------------------------------------------------------------------- #
def _iso(value) -> str | None:
    return value.isoformat(timespec="seconds") if value is not None else None


def scenario_summary(scenario: Scenario) -> dict:
    """列表行：不展开 JSON 快照，避免响应体膨胀；兼容新旧状态与格式字段。"""
    manifest = scenario.manifest_json if isinstance(scenario.manifest_json, dict) else None
    if manifest is not None and "deliverable" in manifest:
        deliverable = bool(manifest.get("deliverable"))
    else:
        deliverable = bool(
            scenario.mission_ok
            and scenario.status in {"passed", "degraded", "approximated"}
        )
    return {
        "id": scenario.id,
        "run_id": scenario.run_id,
        "title": scenario.title,
        "chain": scenario.chain,
        "format": _format_of(manifest, scenario.chain),
        "mode": scenario.mode,
        "status": scenario.status,
        "deliverable": deliverable,
        "behavior_layer": _behavior_layer_of(manifest),
        "duration_sec": scenario.duration_sec,
        "platform_count": scenario.platform_count,
        "mission_ok": scenario.mission_ok,
        "is_favorite": scenario.is_favorite,
        "tags": split_tags(scenario.tags),
        "created_at": _iso(scenario.created_at),
        "updated_at": _iso(scenario.updated_at),
    }


def scenario_detail(
    scenario: Scenario,
    platforms: Iterable[ScenarioPlatform] = (),
    checks: Iterable[ScenarioCheck] = (),
    event_counts: dict[str, int] | None = None,
) -> dict:
    """详情：摘要 + 平台 + 检查项 + 完整 manifest 快照（供右侧面板复用 GUI 口径）。"""
    data = scenario_summary(scenario)
    data.update(
        {
            "requirement_text": scenario.requirement_text,
            "run_dir": scenario.run_dir,
            "attempts": scenario.attempts,
            "laydown": scenario.laydown_json,
            "manifest": scenario.manifest_json,
            "platforms": [platform_row(item) for item in platforms],
            "checks": [check_row(item) for item in checks],
            "event_counts": event_counts or {},
        }
    )
    return data


def platform_row(item: ScenarioPlatform) -> dict:
    # model_label 是序列化时按机型目录派生的显示名（中文优先在前端判断），
    # 不落库：存量行无需迁移，机型目录更新后自动新口径
    model_entry = MODEL_BY_KEY.get((item.model or "").strip().lower())
    return {
        "name": item.name,
        "side": item.side,
        "domain": item.domain,
        "role": item.role,
        "model": item.model,
        "model_label": model_entry.label if model_entry else None,
        "asset_key": item.asset_key,
        "icon_key": item.icon_key,
        "count": item.count,
        "lat": item.lat,
        "lon": item.lon,
        "alt_m": item.alt_m,
        "heading_deg": item.heading_deg,
        "equipment": item.equipment_json or [],
        "route": item.route_json or {},
        "orbit": item.orbit_json,
    }


def check_row(item: ScenarioCheck) -> dict:
    return {
        "name": item.name,
        "ok": item.ok,
        "severity": item.severity,
        "detail": item.detail or "",
    }


def event_row(item: ScenarioEvent) -> dict:
    return {
        "id": item.id,
        "sim_time_sec": item.sim_time_sec,
        "event_type": item.event_type,
        "actor": item.actor,
        "target": item.target,
        "side": item.side,
        "lat": item.lat,
        "lon": item.lon,
        "alt_m": item.alt_m,
        "payload": item.payload_json or {},
    }
