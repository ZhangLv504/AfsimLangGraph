"""持久层测试：SQLite 作 MySQL 替身，验证入库口径、检索与幂等同步。

这些用例不连真实 MySQL，也不跑 `mission.exe`：运行目录、`manifest.json` 与
`events.evt` 全部由夹具合成，保证离线可重复。MySQL 专属的建库语句只在
`test_mysql_ddl_*` 里做文本级断言，不触网。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from afsim_lg.db import (
    delete_scenario,
    dispose_all,
    event_type_counts,
    get_scenario,
    init_schema,
    list_events,
    list_platforms,
    list_scenarios,
    patch_scenario,
    payload_from_run,
    session_scope,
    sync_runs,
    upsert_scenario,
)
from afsim_lg.db.engine import ensure_database, probe
from afsim_lg.db.sync import _utc_naive

LAYDOWN = {
    "schema_version": 2,
    "scenario": "红方两架战斗机巡逻，蓝方一架预警机警戒",
    "duration_sec": 120.0,
    "platforms": [
        {
            "name": "red_fighter",
            "side": "red",
            "role": "fighter",
            "model": "j10c",
            "domain": "air",
            "count": 2,
            "spacing_km": 2.0,
            "wave_count": 2,
            "wave_interval_sec": 30.0,
            "equipment": ["radar", "aam"],
            "weapon_range_km": 80.0,
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0},
                {"lat": 30.2, "lon": 120.2, "alt_m": 8000.0},
            ],
        },
        {
            "name": "blue_awacs",
            "side": "blue",
            "role": "awacs",
            "domain": "air",
            "model": "e3g",
            "route": [{"lat": 31.0, "lon": 123.0, "alt_m": 10000.0, "speed_kts": 350.0}],
            "equipment": ["radar"],
        },
        {
            "name": "blue_sat",
            "side": "blue",
            "role": "recon_satellite",
            "domain": "space",
            "orbit_alt_km": 550.0,
            "orbit_incl_deg": 60.0,
            "route": [{"lat": 20.0, "lon": 110.0, "alt_m": 0.0}],
        },
    ],
    "networks": [
        {"name": "blue_net", "members": ["blue_awacs"], "kind": "command_chain"}
    ],
}

MANIFEST = {
    "run_id": "laydown-test-1",
    "requirement": "红方两架战斗机巡逻，蓝方一架预警机警戒；仿真 120 秒",
    "chain": "laydown",
    "status": "passed",
    "attempts": 2,
    "mission": {"ok": True, "errors": []},
    "laydown": LAYDOWN,
    "checks": [
        {"name": "平台数量", "ok": True, "detail": "要求 4，实际 4"},
        {"name": "仿真时长", "ok": True, "detail": "120s"},
        {"name": "交战", "ok": False, "severity": "warning", "detail": "未发生交战"},
    ],
}

EVT = """\
0.00000 PLATFORM_ADDED red_fighter_1 Type: FIGHTER Side: red
0.00000 PLATFORM_ADDED blue_awacs Type: AWACS Side: blue
1.50000 SENSOR_TRACK_INITIATED red_fighter_1 blue_awacs Sensor: radar TrackId: 1
2.00000 WEAPON_FIRED red_fighter_1 blue_awacs AAM Engagement: 7
2.50000 WEAPON_HIT red_fighter_1 blue_awacs Result: KILLED Engagement: 7
3.00000 SENSOR_DETECTION_ATTEMPT blue_awacs red_fighter_1 Range: 80.0 km Pd: 0.9 Detected: 1
"""


def make_run(
    root: Path,
    name: str = "laydown-test-1",
    *,
    requirement: str | None = None,
    laydown: dict | None = None,
) -> Path:
    """合成一个运行目录：manifest + laydown + events.evt。"""
    run_dir = root / name
    (run_dir / "output").mkdir(parents=True)
    content = laydown or LAYDOWN
    manifest = dict(MANIFEST)
    manifest["run_id"] = name
    manifest["laydown"] = content
    if requirement is not None:
        manifest["requirement"] = requirement
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "laydown.json").write_text(
        json.dumps(content, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "main.txt").write_text("platform x WSF_PLATFORM\nend_platform\n", encoding="utf-8")
    (run_dir / "output" / "events.evt").write_text(EVT, encoding="utf-8")
    return run_dir


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    url = f"sqlite:///{(tmp_path / 'afsim_bs.db').as_posix()}"
    assert init_schema(url)
    yield url
    dispose_all()


def test_payload_from_run_expands_instances(tmp_path: Path):
    """实例按波次展开，落位复用 render 规则。"""
    run_dir = make_run(tmp_path)
    payload = payload_from_run(run_dir)

    assert payload is not None
    assert payload["run_id"] == "laydown-test-1"
    assert payload["status"] == "passed"
    assert payload["attempts"] == 2
    # count=2 + wave_count=2 → 每批 1 架 × 2 批 = 2 实例；另有预警机与卫星
    assert len(payload["platforms"]) == 3
    assert payload["platform_count"] == 4
    fighter = payload["platforms"][0]
    assert fighter["count"] == 2
    assert fighter["icon_key"] == "j10"
    assert fighter["lat"] == pytest.approx(30.0)
    assert fighter["route_json"]["wave_count"] == 2
    assert payload["platforms"][2]["orbit_json"]["orbit_alt_km"] == 550.0


def test_events_are_normalized_with_positions(tmp_path: Path):
    """事件按类型归一化，位置取发起方/被命中方的实例坐标。"""
    payload = payload_from_run(make_run(tmp_path))
    assert payload is not None
    types = [item["event_type"] for item in payload["events"]]
    assert types[0] == "DETECTION"
    assert "FIRE" in types and "KILL" in types
    kill = next(item for item in payload["events"] if item["event_type"] == "KILL")
    # 毁伤事件取受害者坐标（预警机在 31N/123E）
    assert kill["target"] == "blue_awacs"
    assert kill["lat"] == pytest.approx(31.0)
    assert kill["lon"] == pytest.approx(123.0)
    fire = next(item for item in payload["events"] if item["event_type"] == "FIRE")
    assert fire["payload_json"]["weapon"] == "AAM"
    assert fire["side"] == "red"


def test_upsert_is_idempotent_and_filters_work(db_url: str, tmp_path: Path):
    run_dir = make_run(tmp_path)
    with session_scope(db_url) as session:
        first = upsert_scenario(session, payload_from_run(run_dir))
        first_id = first.id
    with session_scope(db_url) as session:
        second = upsert_scenario(session, payload_from_run(run_dir))
        assert second.id == first_id
        rows, total = list_scenarios(session)
        assert (len(rows), total) == (1, 1)
        # 明细整体替换，不产生重复行
        assert len(list_platforms(session, first_id)) == 3
        events, event_total = list_events(session, first_id)
        assert event_total == len(events) == 4
        assert event_type_counts(session, first_id)["KILL"] == 1


def test_platform_row_exposes_model_label(db_url: str, tmp_path: Path):
    """序列化行带机型中文标签（前端显示名用）；无机型的行该字段为 None。"""
    from afsim_lg.db.repository import platform_row

    run_dir = make_run(tmp_path)
    with session_scope(db_url) as session:
        scenario = upsert_scenario(session, payload_from_run(run_dir))
        rows = {row.name: platform_row(row) for row in list_platforms(session, scenario.id)}
    assert rows["red_fighter"]["model_label"] == "歼-10C"
    assert rows["blue_awacs"]["model_label"] == "E-3G望楼预警机"
    assert rows["blue_sat"]["model_label"] is None


def test_query_filters(db_url: str, tmp_path: Path):
    blue_only = {
        "schema_version": 2,
        "scenario": "蓝方一艘驱逐舰在东海巡逻",
        "duration_sec": 60.0,
        "platforms": [
            {
                "name": "blue_destroyer",
                "side": "blue",
                "role": "destroyer",
                "domain": "surface",
                "route": [{"lat": 29.0, "lon": 123.0, "alt_m": 0.0, "speed_kts": 28.0}],
                "equipment": ["radar"],
            }
        ],
    }
    make_run(tmp_path, "laydown-a")
    make_run(tmp_path, "laydown-b", requirement="蓝方一艘驱逐舰在东海巡逻", laydown=blue_only)
    with session_scope(db_url) as session:
        upsert_scenario(session, payload_from_run(tmp_path / "laydown-a"))
        upsert_scenario(session, payload_from_run(tmp_path / "laydown-b"))

    with session_scope(db_url) as session:
        _rows, total = list_scenarios(session, side="blue")
        assert total == 2  # 两个方案都有蓝方平台
        rows, total = list_scenarios(session, side="red")
        assert total == 1  # 只有第一个方案有红方平台
        assert rows[0].run_id == "laydown-a"
        _rows, total = list_scenarios(session, side="green")
        assert total == 0

    with session_scope(db_url) as session:
        rows, total = list_scenarios(session, keyword="驱逐舰")
        assert total == 1 and rows[0].run_id == "laydown-b"
        _rows, total = list_scenarios(session, status="failed")
        assert total == 0


def test_patch_and_delete_cascade(db_url: str, tmp_path: Path):
    with session_scope(db_url) as session:
        scenario = upsert_scenario(session, payload_from_run(make_run(tmp_path)))
        scenario_id = scenario.id
    with session_scope(db_url) as session:
        patched = patch_scenario(session, scenario_id, title="东海巡逻", is_favorite=True)
        assert patched is not None and patched.title == "东海巡逻"
        _rows, total = list_scenarios(session, favorite_only=True)
        assert total == 1
    with session_scope(db_url) as session:
        assert delete_scenario(session, scenario_id) is not None
    with session_scope(db_url) as session:
        assert get_scenario(session, scenario_id) is None
        assert list_platforms(session, scenario_id) == []
        assert list_events(session, scenario_id)[1] == 0


def test_resync_preserves_user_metadata_while_refreshing_report(db_url, tmp_path):
    """重新导入目录只刷新运行信息，保留用户在工作台保存的元数据。"""
    root = tmp_path / "runs"
    folder = make_run(root, "review")
    with session_scope(db_url) as session:
        assert sync_runs(session, root)["imported"] == 1
        scenario_id = get_scenario(session, run_id="review").id
        patch_scenario(session, scenario_id, title="自定义标题", tags="草稿,复核", is_favorite=True)
    path = folder / "manifest.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report.update(schema_version=2, status="failed", deliverable=False, attempts=3)
    path.write_text(json.dumps(report), encoding="utf-8")
    with session_scope(db_url) as session:
        assert sync_runs(session, root, force=True)["imported"] == 1
        row = get_scenario(session, scenario_id)
        assert (row.title, row.tags, row.is_favorite) == ("自定义标题", "草稿,复核", True)
        assert row.status == "failed" and row.attempts == 3
        assert row.manifest_json == report


def test_unknown_manifest_version_does_not_replace_existing_index(db_url, tmp_path):
    """不支持的版本显式报告失败，不能覆盖已入库的历史记录。"""
    root = tmp_path / "runs"
    folder = make_run(root, "legacy")
    path = folder / "manifest.json"
    original = path.read_bytes()
    with session_scope(db_url) as session:
        assert sync_runs(session, root)["imported"] == 1
    assert path.read_bytes() == original
    future = json.loads(original)
    future.update(schema_version=999, status="failed")
    path.write_text(json.dumps(future), encoding="utf-8")
    make_run(root, "other")
    with session_scope(db_url) as session:
        stats = sync_runs(session, root, force=True)
        assert stats["failed"] == 1 and stats["imported"] == 1
        assert "schema_version" in stats["errors"][0]
        assert get_scenario(session, run_id="legacy").manifest_json == json.loads(original)


def test_manifest_mtime_truncates_submicroseconds_without_hiding_next_microsecond():
    second = 1_704_067_200_000_000_000
    assert _utc_naive(second + 900) == datetime(2024, 1, 1)
    assert _utc_naive(second + 1000) == datetime(2024, 1, 1, microsecond=1)


def test_sync_runs_is_idempotent_and_force_reimports(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    make_run(runs_dir, "laydown-sync-1")
    make_run(runs_dir, "laydown-sync-2")
    (runs_dir / "not-a-run").mkdir()
    url = f"sqlite:///{(tmp_path / 'sync.db').as_posix()}"
    init_schema(url)
    try:
        with session_scope(url) as session:
            stats = sync_runs(session, runs_dir, limit=10)
            assert stats == {
                "scanned": 2,
                "imported": 2,
                "skipped": 0,
                "failed": 0,
                "errors": [],
            }
        with session_scope(url) as session:
            stats = sync_runs(session, runs_dir, limit=10)
            assert stats["imported"] == 0 and stats["skipped"] == 2
        with session_scope(url) as session:
            stats = sync_runs(session, runs_dir, limit=10, force=True)
            assert stats["imported"] == 2
            _rows, total = list_scenarios(session)
            assert total == 2
    finally:
        dispose_all()


def test_unconfigured_database_degrades_quietly(tmp_path: Path):
    assert init_schema("") is False
    assert ensure_database("") is False
    ok, detail = probe("")
    assert ok is False and "未配置" in detail


def test_configured_url_distinguishes_none_from_empty(monkeypatch):
    """`None` 才回落配置层；显式空串表示「本次不用数据库」。"""
    from afsim_lg.db import engine

    monkeypatch.setattr(
        engine, "db_url", lambda: "mysql+pymysql://u:p@localhost:3306/afsim_bs_db"
    )
    assert engine.configured_url(None).startswith("mysql+pymysql")
    assert engine.configured_url("") == ""
    assert engine.configured_url(" sqlite:// ") == "sqlite://"


def test_mysql_ddl_matches_plan():
    """不连服务器也能校验方言：类型、字符集、索引与级联删除必须与规划一致。"""
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateIndex, CreateTable

    from afsim_lg.db.models import Scenario, ScenarioEvent, ScenarioPlatform

    dialect = mysql.dialect()
    scenario_ddl = str(CreateTable(Scenario.__table__).compile(dialect=dialect))
    assert "BIGINT UNSIGNED NOT NULL AUTO_INCREMENT" in scenario_ddl
    assert "DATETIME(3)" in scenario_ddl
    assert "JSON" in scenario_ddl
    assert "ENGINE=InnoDB" in scenario_ddl
    assert "CHARSET=utf8mb4" in scenario_ddl
    assert "COLLATE utf8mb4_0900_ai_ci" in scenario_ddl
    assert "uk_run_id UNIQUE (run_id)" in scenario_ddl

    platform_ddl = str(CreateTable(ScenarioPlatform.__table__).compile(dialect=dialect))
    assert "ON DELETE CASCADE" in platform_ddl
    event_ddl = str(CreateTable(ScenarioEvent.__table__).compile(dialect=dialect))
    assert "ON DELETE CASCADE" in event_ddl

    index_names = {index.name for index in Scenario.__table__.indexes}
    assert {"idx_status_created", "idx_favorite"} <= index_names
    status_index = next(
        index for index in Scenario.__table__.indexes if index.name == "idx_status_created"
    )
    index_ddl = str(CreateIndex(status_index).compile(dialect=dialect))
    assert "CREATE INDEX idx_status_created" in index_ddl
    assert "status" in index_ddl and "created_at" in index_ddl


def test_sqlite_schema_is_created(db_url: str):
    """建表可重复执行（幂等），表名与文档一致。"""
    from sqlalchemy import inspect

    from afsim_lg.db.engine import get_engine

    assert init_schema(db_url)
    engine = get_engine(db_url)
    assert engine is not None
    tables = set(inspect(engine).get_table_names())
    assert {
        "scenarios",
        "scenario_platforms",
        "scenario_checks",
        "scenario_events",
        "scenario_tasks",
    } <= tables


def test_db_coexists_legacy_and_dual_mode_manifests(db_url: str, tmp_path: Path):
    """新旧 manifest 共存入库时支持按 output_format 与 mode 检索并正确投影摘要。"""
    from afsim_lg.db.repository import scenario_summary

    legacy_dir = make_run(tmp_path, "legacy-run-1")
    new_dir = make_run(tmp_path, "blueprint-run-1")
    new_manifest = json.loads((new_dir / "manifest.json").read_text(encoding="utf-8"))
    new_manifest.update(
        {
            "chain": "blueprint",
            "mode": "tactic",
            "format": "blueprint",
            "deliverable": True,
            "behavior_layer": "L1_macro",
            "status": "degraded",
        }
    )
    (new_dir / "manifest.json").write_text(
        json.dumps(new_manifest, ensure_ascii=False), encoding="utf-8"
    )

    with session_scope(db_url) as session:
        upsert_scenario(session, payload_from_run(legacy_dir))
        upsert_scenario(session, payload_from_run(new_dir))

        singles, single_total = list_scenarios(session, output_format="single")
        assert single_total == 1
        legacy_summary = scenario_summary(singles[0])
        assert legacy_summary["format"] == "single"
        assert legacy_summary["mode"] == "standard"
        assert legacy_summary["deliverable"] is True

        bps, bp_total = list_scenarios(session, mode="tactic", output_format="blueprint")
        assert bp_total == 1
        bp_summary = scenario_summary(bps[0])
        assert bp_summary["format"] == "blueprint"
        assert bp_summary["behavior_layer"] == "L1_macro"
        assert bp_summary["status"] == "degraded"


def test_mismatched_manifest_run_id_cannot_overwrite_existing_scenario(
    db_url: str, tmp_path: Path
):
    """运行目录与报告 run_id 不一致或 run_id 非法时拒绝入库，防止覆盖历史方案。"""
    root = tmp_path / "runs"
    run_a = make_run(root, "run-a")
    manifest_a = json.loads((run_a / "manifest.json").read_text(encoding="utf-8"))
    manifest_a["status"] = "failed"
    (run_a / "manifest.json").write_text(
        json.dumps(manifest_a, ensure_ascii=False), encoding="utf-8"
    )
    with session_scope(db_url) as session:
        assert sync_runs(session, root)["imported"] == 1
        row_a = get_scenario(session, run_id="run-a")
        assert row_a is not None
        assert row_a.status == "failed"
        assert Path(row_a.run_dir) == run_a

    # 运行 B 的扩展元数据把 run_id 覆写为 run-a，状态写成 passed
    run_b = make_run(root, "run-b")
    manifest_b = json.loads((run_b / "manifest.json").read_text(encoding="utf-8"))
    manifest_b["run_id"] = "run-a"
    manifest_b["status"] = "passed"
    (run_b / "manifest.json").write_text(
        json.dumps(manifest_b, ensure_ascii=False), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="run_id"):
        payload_from_run(run_b)

    with session_scope(db_url) as session:
        stats = sync_runs(session, root)
        assert stats["failed"] == 1
        assert stats["imported"] == 0
        assert any("run-b" in msg and "run_id" in msg for msg in stats["errors"])
        kept_a = get_scenario(session, run_id="run-a")
        assert kept_a is not None
        assert kept_a.status == "failed"
        assert Path(kept_a.run_dir) == run_a
        assert get_scenario(session, run_id="run-b") is None

    # 显式写出非法 run_id（None / 空串 / 非字符串）同样拒绝
    for bad_val in (None, "", 123):
        bad_dir = make_run(tmp_path / "bad-cases", f"bad-{type(bad_val).__name__}")
        bad_manifest = json.loads((bad_dir / "manifest.json").read_text(encoding="utf-8"))
        bad_manifest["run_id"] = bad_val
        (bad_dir / "manifest.json").write_text(
            json.dumps(bad_manifest, ensure_ascii=False), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="run_id"):
            payload_from_run(bad_dir)

    # 极简历史 manifest 缺少 run_id 键时仍沿用目录名兼容导入
    legacy_dir = tmp_path / "legacy-runs" / "legacy-no-id"
    (legacy_dir / "output").mkdir(parents=True)
    (legacy_dir / "manifest.json").write_text('{"status":"failed"}', encoding="utf-8")
    legacy_payload = payload_from_run(legacy_dir)
    assert legacy_payload is not None
    assert legacy_payload["run_id"] == "legacy-no-id"
