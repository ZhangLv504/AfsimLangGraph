"""B/S 后端接口测试：FastAPI TestClient + SQLite 替身，不触发真实生成链路。

覆盖三块契约：
1. 元数据与健康检查（不依赖数据库也能响应）；
2. 方案检索、详情、CZML、事件、产物白名单与编辑/删除；
3. 任务流：提交 → 阶段事件 → 入库 → 可加载三维（用假 `_deploy` 替换 LLM）。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pytest

pytest.importorskip("fastapi", reason="未安装 web 依赖（可选组 web）")
pytest.importorskip("sqlalchemy", reason="未安装 sqlalchemy（可选组 web）")

from fastapi.testclient import TestClient  # noqa: E402

from afsim_lg.db import dispose_all  # noqa: E402
from afsim_lg.web.app import create_app  # noqa: E402
from afsim_lg.web.task_runner import TaskRegistry  # noqa: E402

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
            "equipment": ["radar", "aam"],
            "weapon_range_km": 80.0,
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0},
                {"lat": 30.2, "lon": 120.0, "alt_m": 8000.0},
            ],
        },
        {
            "name": "blue_awacs",
            "side": "blue",
            "role": "awacs",
            "domain": "air",
            "route": [{"lat": 31.0, "lon": 123.0, "alt_m": 10000.0, "speed_kts": 350.0}],
            "equipment": ["radar"],
        },
    ],
}

EVT = (
    "0.0 PLATFORM_ADDED red_fighter_1 Type: FIGHTER Side: red\n"
    "1.0 SENSOR_TRACK_INITIATED red_fighter_1 blue_awacs Sensor: radar\n"
    "2.0 WEAPON_FIRED red_fighter_1 blue_awacs AAM Engagement: 1\n"
    "3.0 WEAPON_HIT red_fighter_1 blue_awacs Result: KILLED Engagement: 1\n"
)


def write_run(root: Path, run_id: str, requirement: str = "红方两架战斗机巡逻") -> Path:
    """写一个可被导入的最小运行目录。"""
    run_dir = root / run_id
    (run_dir / "output").mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "requirement": requirement,
        "chain": "laydown",
        "status": "passed",
        "attempts": 1,
        "mission": {"ok": True},
        "laydown": LAYDOWN,
        "checks": [{"name": "平台数量", "ok": True, "detail": "3"}],
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "laydown.json").write_text(
        json.dumps(LAYDOWN, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "main.txt").write_text("platform x WSF_PLATFORM\nend_platform\n", encoding="utf-8")
    (run_dir / "output" / "events.evt").write_text(EVT, encoding="utf-8")
    return run_dir


@pytest.fixture()
def runs_dir(tmp_path: Path) -> Path:
    root = tmp_path / "runs"
    write_run(root, "laydown-api-1")
    write_run(root, "laydown-api-2", requirement="蓝方预警机在东海警戒")
    return root


@pytest.fixture()
def client(tmp_path: Path, runs_dir: Path):
    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'api.db').as_posix()}",
        runs_dir=runs_dir,
        max_workers=1,
    )
    with TestClient(app) as test_client:
        yield test_client
    dispose_all()


def test_static_asset_mimetypes():
    """Windows 注册表把 .js 记成 text/plain，会导致模块脚本被浏览器拒绝执行。"""
    import mimetypes

    from afsim_lg.web.app import _register_mimetypes

    _register_mimetypes()
    assert mimetypes.guess_type("index.js")[0] == "text/javascript"
    assert mimetypes.guess_type("index.mjs")[0] == "text/javascript"
    assert mimetypes.guess_type("widgets.css")[0] == "text/css"
    assert mimetypes.guess_type("fighter.svg")[0] == "image/svg+xml"


def test_health_and_metadata(client: TestClient):
    health = client.get("/api/health").json()
    assert health["status"] in {"ok", "degraded"}
    assert health["checks"]["database"]["ok"] is True
    assert "mission" in health["checks"]

    cesium = client.get("/api/config/cesium").json()
    assert cesium["epoch"] == "2026-01-01T00:00:00Z"
    assert cesium["camera"]["lon"] == 120.0
    assert {item["key"] for item in cesium["layers"]} >= {"platforms", "events"}

    meta = client.get("/api/catalog/meta").json()
    assert {item["key"] for item in meta["formats"]} == {"single", "blueprint"}
    assert set(meta["modes"]) == {"laydown", "tactic"}
    assert "pure" not in meta["modes"]
    assert {item["key"] for item in meta["statuses"]} >= {
        "passed",
        "degraded",
        "unsupported",
        "failed",
        "approximated",
    }
    assert meta["counts"]["roles"] > 0
    assert "fighter" in meta["icon_categories"]
    assert meta["side_colors"]["red"] == "#ef4444"


def test_requirement_preview_is_read_only_and_flags_risks(
    client: TestClient, runs_dir: Path
):
    """S3-2 预览：确定性抽取、歧义/缺失/默认值/冲突标记，不落盘、不新增方案。"""
    before_files = sorted(p.relative_to(runs_dir).as_posix() for p in runs_dir.rglob("*"))
    before_total = client.get("/api/scenarios", params={"limit": 100}).json()["total"]

    def preview(text: str) -> dict:
        response = client.post("/api/scenarios/preview", json={"requirement": text})
        assert response.status_code == 200
        return response.json()

    simple = preview(
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，"
        "蓝方 1 架预警机在 31 度北 123 度东空域警戒；仿真 300 秒"
    )
    assert [
        (u["side_label"], u["role_label"], u["count"]) for u in simple["units"]
    ] == [("红方", "战斗机", 2), ("蓝方", "预警机", 1)]
    assert simple["summary"]["duration_sec"] == 300.0
    assert simple["summary"]["duration_is_default"] is False
    assert simple["summary"]["blocking"] == "none"
    assert simple["markers"] == []

    missing = preview("红方 2 架战斗机巡逻")
    missing_codes = {marker["code"] for marker in missing["markers"]}
    assert {"PREVIEW_DEFAULT_DURATION", "PREVIEW_DEFAULT_POSITION"} <= missing_codes
    assert missing["summary"]["duration_sec"] == 300.0
    assert missing["summary"]["duration_is_default"] is True

    conflict = preview("雷达静默，同时连续开启雷达搜索，仿真 120 秒")
    assert conflict["summary"]["has_conflicts"] is True
    assert conflict["summary"]["blocking"] == "hard"
    assert "REQUIREMENT_CONFLICT" in {m["code"] for m in conflict["markers"]}
    assert "emcon_conflict" not in {c["category"] for c in conflict["capabilities"]}
    assert conflict["summary"]["unsupported"] == 0
    assert conflict["summary"]["approximated"] == sum(
        1 for c in conflict["capabilities"] if c["status"] == "approximated"
    )

    timed = preview(
        "红方 2 架战斗机在 30 度北 120 度东巡逻，第 300 秒开火，仿真 60 秒"
    )
    assert timed["summary"]["has_conflicts"] is True
    assert "TIMED_EVENT_BEYOND_DURATION" in {m["code"] for m in timed["markers"]}
    assert any(
        m["title"] == "时间矛盾" and "300" in m["detail"] and "60" in m["detail"]
        for m in timed["markers"]
    )

    spacing = preview("红方 2 架战斗机编队飞行，间距 5 公里，仿真 300 秒")
    assert "PREVIEW_DEFAULT_POSITION" in {m["code"] for m in spacing["markers"]}

    count_conflict = preview("红方共 2 架战斗机，其中 3 架执行突击，仿真 120 秒")
    assert "REQUIREMENT_COUNT_CONFLICT" in {m["code"] for m in count_conflict["markers"]}

    organization = preview("红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 600 秒")
    assert organization["summary"]["blocking"] == "soft"
    assert any(
        c["status"] == "unsupported" and c["category"] == "organization"
        for c in organization["capabilities"]
    )
    assert organization["summary"]["unsupported"] == sum(
        1 for c in organization["capabilities"] if c["status"] == "unsupported"
    )

    non_scene = preview("今天天气怎么样")
    assert "PREVIEW_NO_UNITS" in {m["code"] for m in non_scene["markers"]}

    assert client.post("/api/scenarios/preview", json={"requirement": ""}).status_code == 422
    assert client.post("/api/scenarios/preview", json={"requirement": "   "}).status_code == 422

    after_files = sorted(p.relative_to(runs_dir).as_posix() for p in runs_dir.rglob("*"))
    after_total = client.get("/api/scenarios", params={"limit": 100}).json()["total"]
    assert after_files == before_files
    assert after_total == before_total


def test_db_startup_error_recovers_without_restart(
    tmp_path: Path, runs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """开机初始化失败写下的 db_error 不能永久锁死接口。

    真实故障：服务启动时 MySQL 未就绪 → db_error 被写进 app.state；
    之后任务入库其实成功（走直连 session_scope），但健康检查与方案详情
    永远拿缓存错误返回 503，前端选不中方案、兵力树为空。
    数据库恢复后首次请求应限流自愈（清掉 db_error 并放行）。
    """
    import afsim_lg.db.engine as engine_mod
    import afsim_lg.web.app as app_mod

    def _boom(url=None):
        raise RuntimeError("仅模拟数据库不可用")

    monkeypatch.setattr(app_mod, "init_schema", _boom)
    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'recover.db').as_posix()}",
        runs_dir=runs_dir,
        max_workers=1,
    )
    assert "仅模拟数据库不可用" in app.state.db_error

    real_init = engine_mod.init_schema
    monkeypatch.setattr(engine_mod, "init_schema", _boom)
    try:
        with TestClient(app) as test_client:
            assert test_client.get("/api/scenarios").status_code == 503
            assert test_client.get("/api/health").json()["checks"]["database"]["ok"] is False

            # 数据库恢复：放行限流窗口，下一次请求应自愈清错
            monkeypatch.setattr(engine_mod, "init_schema", real_init)
            engine_mod._LAST_INIT_FAIL.clear()
            health = test_client.get("/api/health").json()
            assert health["checks"]["database"]["ok"] is True
            assert app.state.db_error == ""
            assert test_client.get("/api/scenarios").status_code == 200
    finally:
        engine_mod._LAST_INIT_FAIL.clear()
        dispose_all()


def test_sync_list_detail_and_czml(client: TestClient):
    synced = client.post("/api/scenarios/sync-workspace", json={"limit": 10}).json()
    assert synced["imported"] == 2 and synced["failed"] == 0

    listing = client.get("/api/scenarios", params={"limit": 10}).json()
    assert listing["total"] == 2
    scenario_id = listing["items"][0]["id"]

    detail = client.get(f"/api/scenarios/{scenario_id}").json()
    assert detail["run_id"].startswith("laydown-api-")
    assert len(detail["platforms"]) == 2
    assert detail["platforms"][0]["icon_key"] == "j10"
    assert detail["event_counts"]["KILL"] == 1
    assert detail["manifest"]["status"] == "passed"

    czml = client.get(f"/api/scenarios/{scenario_id}/czml").json()
    assert czml[0]["id"] == "document"
    assert any(item["id"] == "plat-red_fighter_1" for item in czml)
    assert any(item["id"].startswith("evt-") for item in czml)

    plain = client.get(
        f"/api/scenarios/{scenario_id}/czml", params={"include_events": "false"}
    ).json()
    assert not any(item["id"].startswith("evt-") for item in plain)


def test_detail_devices_parsed_from_run_artifacts(client: TestClient, runs_dir: Path):
    """详情接口把运行产物里的挂载设备与参数解析进 platforms[].devices，
    供兵力树按 实例→设备→参数 逐级展开（数据库只存装备类别不够）。"""
    from afsim_lg.web.devices import parse_run_devices

    run_dir = runs_dir / "laydown-api-1"
    (run_dir / "main.txt").write_text(
        "platform_type RED_AIR_X WSF_PLATFORM\n"
        "   mover WSF_AIR_MOVER\n"
        "   end_mover\n"
        "   sensor radar WSF_RADAR_SENSOR\n"
        "      frame_time 4 sec\n"
        "      maximum_range 150 nm\n"
        "      transmitter\n"
        "         power 200 kw\n"
        "         frequency 9000 mhz\n"
        "      end_transmitter\n"
        "   end_sensor\n"
        "   comm datalink BASIC_COMM\n"
        "      group_join RED_NET\n"
        "   end_comm\n"
        "end_platform_type\n"
        "platform red_fighter_1 RED_AIR_X\n"
        "end_platform\n"
        "platform blue_awacs RED_AIR_X\n"
        "end_platform\n",
        encoding="utf-8",
    )
    (run_dir / "globals.txt").write_text(
        "comm BASIC_COMM WSF_COMM_TRANSCEIVER\nend_comm\n", encoding="utf-8"
    )

    parsed = parse_run_devices(run_dir)
    assert [d["slot"] for d in parsed["red_fighter_1"]] == ["mover", "radar", "datalink"]
    radar_props = {p["name"]: p["value"] for p in parsed["red_fighter_1"][1]["properties"]}
    assert radar_props["transmitter.power"] == "200 kw"
    assert radar_props["maximum_range"] == "150 nm"
    datalink = parsed["red_fighter_1"][2]
    assert datalink["base_type"] == "WSF_COMM_TRANSCEIVER"

    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    listing = client.get("/api/scenarios", params={"keyword": "laydown-api-1"}).json()
    scenario_id = listing["items"][0]["id"]
    detail = client.get(f"/api/scenarios/{scenario_id}").json()
    red = next(p for p in detail["platforms"] if p["name"] == "red_fighter")
    assert [d["slot"] for d in red["devices"]] == ["mover", "radar", "datalink"]
    assert red["devices_by_instance"]["red_fighter_1"][1]["type"] == "WSF_RADAR_SENSOR"
    blue = next(p for p in detail["platforms"] if p["name"] == "blue_awacs")
    assert [d["slot"] for d in blue["devices"]] == ["mover", "radar", "datalink"]


def test_events_pagination_and_filters(client: TestClient):
    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    scenario_id = client.get("/api/scenarios").json()["items"][0]["id"]

    # 事件：DETECTION / FIRE / HIT / KILL 四条
    page = client.get(
        f"/api/scenarios/{scenario_id}/events", params={"limit": 2}
    ).json()
    assert page["total"] == 4 and len(page["items"]) == 2
    assert page["items"][0]["sim_time_sec"] <= page["items"][1]["sim_time_sec"]

    kills = client.get(
        f"/api/scenarios/{scenario_id}/events", params={"event_type": "KILL"}
    ).json()
    assert kills["total"] == 1
    assert kills["items"][0]["target"] == "blue_awacs"


def test_artifacts_whitelist(client: TestClient):
    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    scenario_id = client.get("/api/scenarios").json()["items"][0]["id"]

    listing = client.get(f"/api/scenarios/{scenario_id}/artifacts").json()
    names = {item["name"] for item in listing}
    assert {"main.txt", "laydown.json", "manifest.json"} <= names

    content = client.get(f"/api/scenarios/{scenario_id}/artifacts/main.txt")
    assert content.status_code == 200
    assert "WSF_PLATFORM" in content.text

    blocked = client.get(f"/api/scenarios/{scenario_id}/artifacts/.env")
    assert blocked.status_code == 403
    traversal = client.get(f"/api/scenarios/{scenario_id}/artifacts/..%2Fsecret.txt")
    assert traversal.status_code in {403, 404}


def test_scenario_package_whitelist_readonly_and_errors(
    client: TestClient, runs_dir: Path
):
    """S3-3-2 工程包：只打白名单文本产物，不暴露客户组件/二进制，读取前后运行目录不变。"""
    from afsim_lg.web.packages import content_disposition, package_filename

    assert package_filename("  ") == "scenario.zip"
    assert package_filename("a/b:c.zip") == "a_b_c.zip"
    fallback_header = content_disposition("蓝图-客户雷达.zip")
    fallback_header.encode("ascii")
    assert 'filename="scenario.zip"' in fallback_header

    synced = client.post("/api/scenarios/sync-workspace", json={"limit": 10}).json()
    assert synced["imported"] == 2

    scenario_id = client.get(
        "/api/scenarios", params={"keyword": "laydown-api-1"}
    ).json()["items"][0]["id"]
    run_dir = runs_dir / "laydown-api-1"

    # 白名单外文件：客户组件、派生客户覆盖、蓝图组件、事件/图片二进制、隐藏文件与模型留痕
    (run_dir / "customer").mkdir()
    (run_dir / "customer" / "my_radar.txt").write_text("CUSTOMER SECRET", encoding="utf-8")
    (run_dir / "components").mkdir()
    (run_dir / "components" / "customer_overrides.txt").write_text(
        "derived", encoding="utf-8"
    )
    (run_dir / "components" / "radar_x.txt").write_text("preset", encoding="utf-8")
    (run_dir / "output" / "events.aer").write_bytes(b"\x00\x01binary")
    (run_dir / "wizard-view.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (run_dir / ".env").write_text("SECRET=1", encoding="utf-8")
    (run_dir / "model_calls.json").write_text("{}", encoding="utf-8")
    # 额外白名单文本产物应进入压缩包
    (run_dir / "globals.txt").write_text("globals content", encoding="utf-8")
    (run_dir / "behavior.txt").write_text("behavior content", encoding="utf-8")
    (run_dir / "mission.log").write_text("mission log", encoding="utf-8")
    (run_dir / "decisions.json").write_text("{}", encoding="utf-8")

    def snapshot(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    before = snapshot(run_dir)
    response = client.get(f"/api/scenarios/{scenario_id}/package")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    disposition = response.headers["content-disposition"]
    assert "attachment" in disposition
    assert "laydown-api-1.zip" in disposition

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert names == [
            "main.txt",
            "globals.txt",
            "behavior.txt",
            "laydown.json",
            "manifest.json",
            "decisions.json",
            "mission.log",
        ]
        assert archive.read("main.txt").decode("utf-8") == before["main.txt"].decode(
            "utf-8"
        )
    assert all(
        not name.startswith(("customer/", "components/", "output/")) for name in names
    )
    assert ".env" not in names
    assert "model_calls.json" not in names
    assert "wizard-view.png" not in names
    assert snapshot(run_dir) == before

    # 中文 run_id：响应头仍为 ASCII，文件名通过 RFC 5987 下发
    chinese_dir = write_run(runs_dir, "蓝图-客户雷达")
    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    chinese_id = client.get(
        "/api/scenarios", params={"keyword": "蓝图-客户雷达"}
    ).json()["items"][0]["id"]
    chinese = client.get(f"/api/scenarios/{chinese_id}/package")
    assert chinese.status_code == 200
    chinese_disposition = chinese.headers["content-disposition"]
    assert chinese_disposition.isascii()
    assert "filename*=UTF-8''" in chinese_disposition
    encoded = chinese_disposition.split("filename*=UTF-8''", 1)[1]
    assert unquote(encoded) == "蓝图-客户雷达.zip"

    # 运行目录已移除 -> 404
    shutil.rmtree(chinese_dir)
    missing = client.get(f"/api/scenarios/{chinese_id}/package")
    assert missing.status_code == 404
    assert "运行目录不存在" in missing.json()["detail"]

    # 只剩白名单外文件 -> 404，不拿客户组件/事件文件凑包
    empty_dir = runs_dir / "laydown-api-2"
    for name in ("main.txt", "laydown.json", "manifest.json"):
        (empty_dir / name).unlink()
    (empty_dir / "customer").mkdir()
    (empty_dir / "customer" / "secret.txt").write_text("x", encoding="utf-8")
    empty_id = client.get(
        "/api/scenarios", params={"keyword": "laydown-api-2"}
    ).json()["items"][0]["id"]
    empty = client.get(f"/api/scenarios/{empty_id}/package")
    assert empty.status_code == 404
    assert "白名单" in empty.json()["detail"]

    assert client.get("/api/scenarios/9999/package").status_code == 404


def test_scenario_package_cors_timestamps_symlinks_and_empty_run_dir(
    client: TestClient, runs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """复核回归：CORS 暴露头、pre-1980 时间戳、符号链接全端点拒绝与空 run_dir 404。"""
    from afsim_lg.db.engine import session_scope
    from afsim_lg.db.models import Scenario

    synced = client.post("/api/scenarios/sync-workspace", json={"limit": 10}).json()
    assert synced["imported"] == 2

    scenario_id = client.get(
        "/api/scenarios", params={"keyword": "laydown-api-1"}
    ).json()["items"][0]["id"]
    run_dir = runs_dir / "laydown-api-1"

    # pre-1980 时间戳的白名单文件应正常打入 zip，不触发 500
    log_path = run_dir / "mission.log"
    log_path.write_text("old log", encoding="utf-8")
    os.utime(log_path, (0, 0))

    cors_resp = client.get(
        f"/api/scenarios/{scenario_id}/package",
        headers={"Origin": "http://localhost:5173"},
    )
    assert cors_resp.status_code == 200
    expose = cors_resp.headers.get("access-control-expose-headers", "")
    assert "content-disposition" in expose.lower()
    with zipfile.ZipFile(io.BytesIO(cors_resp.content)) as archive:
        assert "mission.log" in archive.namelist()
        assert archive.read("mission.log").decode("utf-8") == "old log"

    # 符号链接（即使文件名在白名单内）在 /artifacts、/artifacts/{filename} 与 /package 均应被拒绝
    target_norm = os.path.normcase(os.path.abspath(run_dir / "main.txt"))
    orig_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: (
            True
            if os.path.normcase(os.path.abspath(self)) == target_norm
            else orig_is_symlink(self)
        ),
    )
    listed_names = {
        item["name"]
        for item in client.get(f"/api/scenarios/{scenario_id}/artifacts").json()
    }
    assert "main.txt" not in listed_names
    assert (
        client.get(f"/api/scenarios/{scenario_id}/artifacts/main.txt").status_code
        == 404
    )
    pkg_without_symlink = client.get(f"/api/scenarios/{scenario_id}/package")
    assert pkg_without_symlink.status_code == 200
    with zipfile.ZipFile(io.BytesIO(pkg_without_symlink.content)) as archive:
        assert "main.txt" not in archive.namelist()

    # 空 run_dir 记录应明确返回 404
    with session_scope(client.app.state.db_url) as db:
        row = db.get(Scenario, scenario_id)
        assert row is not None
        row.run_dir = ""
    empty_run_dir = client.get(f"/api/scenarios/{scenario_id}/package")
    assert empty_run_dir.status_code == 404
    assert "没有关联运行目录" in empty_run_dir.json()["detail"]


def test_patch_and_delete(client: TestClient):
    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    scenario_id = client.get("/api/scenarios").json()["items"][0]["id"]

    patched = client.patch(
        f"/api/scenarios/{scenario_id}",
        json={"title": "东海巡逻", "is_favorite": True, "tags": "空战,演示"},
    ).json()
    assert patched["title"] == "东海巡逻"
    assert patched["is_favorite"] is True
    assert patched["tags"] == ["空战", "演示"]

    favorites = client.get("/api/scenarios", params={"favorite_only": True}).json()
    assert favorites["total"] == 1

    assert client.delete(f"/api/scenarios/{scenario_id}").json()["deleted"] is True
    assert client.get(f"/api/scenarios/{scenario_id}").status_code == 404


def test_tag_exact_filter_and_tag_cloud(client: TestClient):
    """S3-3-3：tag 参数按完整标签精确匹配，避免子串误命中；标签统计供历史面板筛选。"""
    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    rows = client.get("/api/scenarios").json()["items"]
    assert len(rows) == 2
    first, second = rows[0], rows[1]

    # 写库前统一口径：去空白、去重、空标签丢弃
    normalized = client.patch(
        f"/api/scenarios/{first['id']}",
        json={"tags": "空战, 红方 ,空战,, "},
    ).json()
    assert normalized["tags"] == ["空战", "红方"]
    client.patch(f"/api/scenarios/{second['id']}", json={"tags": "空战演练,蓝方"})

    exact = client.get("/api/scenarios", params={"tag": "空战"}).json()
    assert [item["id"] for item in exact["items"]] == [first["id"]]
    assert exact["total"] == 1
    rehearsal = client.get("/api/scenarios", params={"tag": "空战演练"}).json()
    assert [item["id"] for item in rehearsal["items"]] == [second["id"]]
    assert rehearsal["total"] == 1

    # 首尾/中间标签都能命中，且仅命中一项
    client.patch(f"/api/scenarios/{second['id']}", json={"tags": "蓝方,空战演练,红方演练"})
    mid = client.get("/api/scenarios", params={"tag": "空战演练"}).json()
    assert [item["id"] for item in mid["items"]] == [second["id"]]
    tail = client.get("/api/scenarios", params={"tag": "红方演练"}).json()
    assert [item["id"] for item in tail["items"]] == [second["id"]]
    head = client.get("/api/scenarios", params={"tag": "蓝方"}).json()
    assert [item["id"] for item in head["items"]] == [second["id"]]

    # LIKE 通配符按字面量处理，不能把 '%' 当通配符命中所有标签
    assert client.get("/api/scenarios", params={"tag": "%"}).json()["total"] == 0
    assert client.get("/api/scenarios", params={"tag": "_"}).json()["total"] == 0

    # 与其它筛选组合（tag + status + keyword），且 keyword 仍保持模糊搜索
    combined = client.get(
        "/api/scenarios", params={"tag": "红方", "status": "passed", "keyword": "laydown-api"}
    ).json()
    assert [item["id"] for item in combined["items"]] == [first["id"]]
    assert client.get("/api/scenarios", params={"tag": "红方", "status": "failed"}).json()["total"] == 0
    keyword = client.get("/api/scenarios", params={"keyword": "空战"}).json()
    assert keyword["total"] == 2

    cloud = client.get("/api/scenarios/tags").json()["items"]
    counts = {item["tag"]: item["count"] for item in cloud}
    assert counts == {"空战": 1, "空战演练": 1, "红方": 1, "蓝方": 1, "红方演练": 1}
    # 同数按名称升序（稳定的字典序）
    one_count = [item["tag"] for item in cloud if item["count"] == 1]
    assert one_count == sorted(one_count)

    # 含逗号的 tag 参数不能跨标签误命中
    assert client.get("/api/scenarios", params={"tag": "蓝方,空战演练"}).json()["total"] == 0


def test_legacy_unnormalized_tags_and_normalize_tags_boundary(
    client: TestClient, runs_dir: Path
):
    """复核回归：历史未归一化带空格标签与标签云/筛选同一口径，超长按完整标签截断。"""
    from afsim_lg.db.engine import session_scope
    from afsim_lg.db.models import Scenario
    from afsim_lg.db.repository import normalize_tags, payload_from_run, upsert_scenario

    client.post("/api/scenarios/sync-workspace", json={"limit": 10})
    first_id = client.get("/api/scenarios").json()["items"][0]["id"]

    # 直接写入未归一化历史标签串 "空战, 红方 "，标签云和精确筛选必须同时命中 "红方"
    with session_scope(client.app.state.db_url) as db:
        row = db.get(Scenario, first_id)
        assert row is not None
        row.tags = "空战, 红方 "

    cloud = {
        item["tag"]: item["count"]
        for item in client.get("/api/scenarios/tags").json()["items"]
    }
    assert cloud["红方"] == 1
    hit = client.get("/api/scenarios", params={"tag": "红方"}).json()
    assert [item["id"] for item in hit["items"]] == [first_id]

    # normalize_tags 超 255 字符时保留完整标签，不截断半个标签或留尾逗号
    long_tags = ",".join(f"tag_{i:03d}" for i in range(50))
    normalized = normalize_tags(long_tags)
    assert len(normalized) <= 255
    assert not normalized.endswith(",")
    assert all(len(part) == 7 for part in normalized.split(","))

    # upsert_scenario 新增写入同样对带空格标签做归一化
    payload = payload_from_run(runs_dir / "laydown-api-1")
    assert payload is not None
    payload["run_id"] = "laydown-api-tag-norm"
    payload["tags"] = " 演练 , 蓝方 , 演练 ,, "
    with session_scope(client.app.state.db_url) as db:
        inserted = upsert_scenario(db, payload)
        assert inserted.tags == "演练,蓝方"


def test_scenario_tags_require_database(tmp_path: Path, runs_dir: Path):
    app = create_app(db_url="", runs_dir=runs_dir)
    with TestClient(app) as test_client:
        assert test_client.get("/api/scenarios/tags").status_code == 503
    dispose_all()


def test_generate_rejects_bad_payload(client: TestClient):
    assert client.post("/api/scenarios/generate", json={"requirement": ""}).status_code == 422
    assert (
        client.post(
            "/api/scenarios/generate",
            json={"requirement": "红方一架战斗机", "mode": "pure"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/scenarios/generate",
            json={"requirement": "红方一架战斗机", "chain": "auto"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/scenarios/generate",
            json={
                "requirement": "红方一架战斗机",
                "mode": "laydown",
                "format": "single",
                "customer_override": "customer.json",
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/scenarios/generate",
            json={"requirement": "红方一架战斗机", "unknown": 1},
        ).status_code
        == 422
    )


def test_task_pipeline_with_fake_deploy(client: TestClient, runs_dir: Path, monkeypatch):
    """用假 `_deploy` 走通：提交 → 阶段事件 → 入库 → CZML 可加载。"""

    def fake_deploy(self, request, run_id):  # noqa: ANN001 - 替换实例方法
        run_dir = write_run(self.runs_dir, run_id, requirement=request.requirement)
        report = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        report["mode"] = request.mode
        report["format"] = request.format
        report["deliverable"] = True
        report["behavior_layer"] = "none" if request.mode == "laydown" else "L1_macro"
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False), encoding="utf-8"
        )
        report["run_dir"] = str(run_dir)
        return report

    monkeypatch.setattr(TaskRegistry, "_deploy", fake_deploy)

    created = client.post(
        "/api/scenarios/generate",
        json={
            "requirement": "红方两架战斗机巡逻，蓝方一架预警机警戒",
            "mode": "laydown",
            "format": "single",
        },
    ).json()
    assert created["stage"] == "queued"
    task_id = created["task_id"]
    assert created["run_id"].startswith("laydown-")

    for _ in range(100):
        snapshot = client.get(f"/api/tasks/{task_id}").json()
        if snapshot["finished"]:
            break
    assert snapshot["stage"] == "done", snapshot
    assert snapshot["format"] == "single"
    assert snapshot["progress"] == 100
    assert snapshot["db_saved"] is True
    assert snapshot["scenario_id"] is not None

    detail = client.get(f"/api/scenarios/{snapshot['scenario_id']}").json()
    assert detail["format"] == "single"
    assert detail["mode"] == "laydown"
    assert detail["deliverable"] is True
    assert detail["behavior_layer"] == "none"

    czml = client.get(f"/api/scenarios/{snapshot['scenario_id']}/czml").json()
    assert any(item["id"] == "plat-red_fighter_1" for item in czml)

    # SSE：结束后仍可重放全部事件并关闭连接
    with client.stream("GET", f"/api/tasks/{task_id}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        payloads = [
            line[len("data: "):]
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]
    stages = [json.loads(item)["stage"] for item in payloads]
    assert stages[0] == "queued"
    assert stages[-1] == "done"
    assert "parsing" in stages


def test_scenarios_filter_by_mode_and_format_with_legacy_compat(
    client: TestClient, runs_dir: Path
):
    """新旧记录共存在库时，format/mode/status 筛选和只读投影必须同时成立。"""
    legacy_pure = runs_dir / "legacy-pure-1"
    (legacy_pure / "output").mkdir(parents=True)
    (legacy_pure / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "legacy-pure-1",
                "requirement": "历史纯净记录",
                "chain": "laydown",
                "status": "passed",
                "attempts": 1,
                "mission": {"ok": True},
                "laydown": LAYDOWN,
                "purity": {"enabled": True, "level": "P0", "pure": True, "violations": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_pure / "laydown.json").write_text(json.dumps(LAYDOWN), encoding="utf-8")

    bp_tactic = runs_dir / "blueprint-tactic-1"
    (bp_tactic / "output").mkdir(parents=True)
    (bp_tactic / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "blueprint-tactic-1",
                "requirement": "蓝图战术降级记录",
                "chain": "blueprint",
                "mode": "tactic",
                "format": "blueprint",
                "deliverable": True,
                "behavior_layer": "degraded",
                "status": "degraded",
                "attempts": 1,
                "mission": {"ok": True},
                "laydown": LAYDOWN,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (bp_tactic / "laydown.json").write_text(json.dumps(LAYDOWN), encoding="utf-8")

    synced = client.post("/api/scenarios/sync-workspace", json={"limit": 20}).json()
    assert synced["imported"] == 4

    singles = client.get("/api/scenarios", params={"format": "single"}).json()
    assert singles["total"] == 3  # 2 个初始 laydown + 1 个历史 pure(laydown)
    assert all(item["format"] == "single" for item in singles["items"])

    blueprints = client.get("/api/scenarios", params={"format": "blueprint"}).json()
    assert blueprints["total"] == 1
    assert blueprints["items"][0]["run_id"] == "blueprint-tactic-1"
    assert blueprints["items"][0]["behavior_layer"] == "degraded"
    assert blueprints["items"][0]["deliverable"] is True

    pure_rows = client.get("/api/scenarios", params={"mode": "pure"}).json()
    assert pure_rows["total"] == 1
    assert pure_rows["items"][0]["format"] == "single"
    assert pure_rows["items"][0]["deliverable"] is True

    degraded_rows = client.get("/api/scenarios", params={"status": "degraded"}).json()
    assert degraded_rows["total"] == 1


def test_run_watcher_advances_stages_once(tmp_path: Path):
    """观察线程按产物落地推进阶段，重复轮询不产生重复事件。"""
    from afsim_lg.web.task_runner import TaskState, _RunWatcher

    state = TaskState(
        task_id="watch-1",
        requirement="x",
        chain="single",
        mode="laydown",
        run_id="run-1",
    )
    state.push("parsing", "解析")
    watcher = _RunWatcher(state, tmp_path)
    watcher.start()
    try:
        (tmp_path / "laydown.json").write_text("{}", encoding="utf-8")
        (tmp_path / "main.txt").write_text("x", encoding="utf-8")
        (tmp_path / "output").mkdir()
        (tmp_path / "output" / "events.evt").write_text("x", encoding="utf-8")
        for _ in range(40):
            if state.stage == "evaluating":
                break
            time.sleep(0.05)
    finally:
        watcher.stop()

    assert state.stage == "evaluating"
    stages = [item["stage"] for item in state.events]
    assert stages == ["parsing", "rendering", "simulating", "evaluating"]


def test_unknown_task_and_missing_scenario(client: TestClient):
    assert client.get("/api/tasks/not-exist").status_code == 404
    assert client.get("/api/tasks/not-exist/stream").status_code == 404
    assert client.get("/api/scenarios/9999").status_code == 404


def test_database_unavailable_returns_503(tmp_path: Path, runs_dir: Path):
    app = create_app(db_url="", runs_dir=runs_dir)
    with TestClient(app) as test_client:
        response = test_client.get("/api/scenarios")
        assert response.status_code == 503
        # 元数据与 Cesium 配置不依赖数据库
        assert test_client.get("/api/catalog/meta").status_code == 200
        health = test_client.get("/api/health").json()
        assert health["checks"]["database"]["ok"] is False
    dispose_all()
