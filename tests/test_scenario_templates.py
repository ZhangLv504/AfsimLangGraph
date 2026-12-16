"""S3-3-3 常用模板：本地 JSON 仓库与 `/api/templates` 接口测试。

模板是单机轻量持久化（`workspace/templates.json`），不依赖数据库：
这里同时验证离线可用（db_url 为空时模板接口仍 200、方案接口仍 503）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="未安装 web 依赖（可选组 web）")
pytest.importorskip("sqlalchemy", reason="未安装 sqlalchemy（可选组 web）")

from fastapi.testclient import TestClient  # noqa: E402

from afsim_lg.application import templates as templates_module  # noqa: E402
from afsim_lg.application.templates import (  # noqa: E402
    TemplateError,
    TemplateStore,
    TemplateStoreError,
)
from afsim_lg.db import dispose_all  # noqa: E402
from afsim_lg.web.app import create_app  # noqa: E402


def _store(tmp_path: Path) -> TemplateStore:
    return TemplateStore(tmp_path / "workspace" / "templates.json")


def test_store_missing_file_is_empty_and_save_roundtrip(tmp_path: Path):
    store = _store(tmp_path)
    assert store.list() == []

    saved = store.save("东海巡逻", "红方 2 架战斗机巡逻；仿真 300 秒", "laydown", "single")
    assert saved["id"].startswith("tpl-")
    assert saved["name"] == "东海巡逻"
    assert saved["requirement"] == "红方 2 架战斗机巡逻；仿真 300 秒"
    assert saved["mode"] == "laydown"
    assert saved["format"] == "single"
    assert saved["created_at"] and saved["updated_at"]
    assert store.path.is_file()
    # 新实例重新读盘可见（无进程内缓存依赖）
    assert [item["id"] for item in _store(tmp_path).list()] == [saved["id"]]
    # 原子写入不遗留临时文件
    leftovers = [p.name for p in store.path.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_store_same_name_updates_in_place_and_orders_recent_first(tmp_path: Path):
    store = _store(tmp_path)
    first = store.save("巡逻", "旧需求", "laydown", "single")
    second = store.save("突防", "蓝方 4 架战斗机突防；仿真 600 秒", "tactic", "blueprint")
    assert [item["name"] for item in store.list()] == ["突防", "巡逻"]

    updated = store.save("  巡逻  ", "新需求", "tactic", "blueprint")
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["requirement"] == "新需求"
    assert updated["mode"] == "tactic"
    assert updated["format"] == "blueprint"
    rows = store.list()
    assert [item["name"] for item in rows] == ["巡逻", "突防"]
    assert rows[1]["id"] == second["id"]
    assert len(rows) == 2


def test_store_delete_and_validation(tmp_path: Path):
    store = _store(tmp_path)
    saved = store.save("模板A", "红方 1 架战斗机巡逻", "laydown", "single")
    assert store.delete(saved["id"]) is True
    assert store.delete(saved["id"]) is False
    assert store.list() == []

    with pytest.raises(TemplateError):
        store.save("   ", "红方 1 架战斗机", "laydown", "single")
    with pytest.raises(TemplateError):
        store.save("空需求", "   ", "laydown", "single")
    with pytest.raises(TemplateError):
        store.save("模式错", "红方 1 架战斗机", "standard", "single")
    with pytest.raises(TemplateError):
        store.save("格式错", "红方 1 架战斗机", "laydown", "auto")
    with pytest.raises(TemplateError):
        store.save("超长" * 50, "红方 1 架战斗机", "laydown", "single")
    # 校验失败不落盘
    assert store.list() == []


def test_store_limit_and_corrupt_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(templates_module, "MAX_TEMPLATES", 1)
    store = _store(tmp_path)
    store.save("一", "红方 1 架战斗机", "laydown", "single")
    with pytest.raises(TemplateError) as excinfo:
        store.save("二", "红方 2 架战斗机", "laydown", "single")
    assert "最多保存 1 个" in str(excinfo.value)
    # 同名覆盖不受上限阻挡
    assert store.save("一", "红方 3 架战斗机", "laydown", "single")["requirement"] == "红方 3 架战斗机"

    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{not json", encoding="utf-8")
    with pytest.raises(TemplateStoreError):
        TemplateStore(corrupt).list()
    bad_shape = tmp_path / "shape.json"
    bad_shape.write_text(json.dumps({"schema_version": 1, "items": [{"id": "x"}]}), encoding="utf-8")
    with pytest.raises(TemplateStoreError):
        TemplateStore(bad_shape).list()

    bad_ver = tmp_path / "version.json"
    bad_ver.write_text(json.dumps({"schema_version": 99, "items": []}), encoding="utf-8")
    with pytest.raises(TemplateStoreError):
        TemplateStore(bad_ver).list()

    blank_item = tmp_path / "blank_item.json"
    blank_item.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "items": [
                    {
                        "id": "   ",
                        "name": "x",
                        "requirement": "红方 1 架战斗机",
                        "mode": "laydown",
                        "format": "single",
                        "created_at": "2026-12-16T00:00:00+00:00",
                        "updated_at": "2026-12-16T00:00:00+00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TemplateStoreError):
        TemplateStore(blank_item).list()


@pytest.fixture()
def template_client(tmp_path: Path):
    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'tpl.db').as_posix()}",
        runs_dir=tmp_path / "runs",
        templates_path=tmp_path / "workspace" / "templates.json",
    )
    with TestClient(app) as test_client:
        yield test_client
    dispose_all()


def test_templates_api_crud(template_client: TestClient, tmp_path: Path):
    client = template_client
    assert client.get("/api/templates").json() == []

    created = client.post(
        "/api/templates",
        json={
            "name": " 东海 巡逻 ",
            "requirement": " 红方 2 架战斗机巡逻 ",
            "mode": "laydown",
            "format": "single",
        },
    )
    assert created.status_code == 201
    item = created.json()
    assert item["name"] == "东海 巡逻"
    assert item["requirement"] == "红方 2 架战斗机巡逻"
    assert item["mode"] == "laydown" and item["format"] == "single"

    second = client.post(
        "/api/templates",
        json={
            "name": "协同突防",
            "requirement": "红方预警机引导战斗机拦截",
            "mode": "tactic",
            "format": "blueprint",
        },
    ).json()
    rows = client.get("/api/templates").json()
    assert [row["name"] for row in rows] == ["协同突防", "东海 巡逻"]

    # 同名覆盖：保留 id、更新内容并置顶
    updated = client.post(
        "/api/templates",
        json={
            "name": "东海 巡逻",
            "requirement": "蓝方 1 架预警机警戒；仿真 600 秒",
            "mode": "tactic",
            "format": "blueprint",
        },
    )
    assert updated.status_code == 201
    assert updated.json()["id"] == item["id"]
    assert updated.json()["created_at"] == item["created_at"]
    assert [row["id"] for row in client.get("/api/templates").json()] == [item["id"], second["id"]]

    # 落盘文件可被独立仓库读取，并再次通过同一路径的服务看到
    stored = json.loads((tmp_path / "workspace" / "templates.json").read_text(encoding="utf-8"))
    assert stored["schema_version"] == 1
    assert {row["id"] for row in stored["items"]} == {item["id"], second["id"]}

    deleted = client.delete(f"/api/templates/{second['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": second["id"]}
    assert client.delete(f"/api/templates/{second['id']}").status_code == 404
    assert [row["id"] for row in client.get("/api/templates").json()] == [item["id"]]


def test_templates_api_validation_and_errors(template_client: TestClient, tmp_path: Path):
    client = template_client
    bad_payloads = [
        {"name": "", "requirement": "红方 1 架战斗机", "mode": "laydown", "format": "single"},
        {"name": "   ", "requirement": "红方 1 架战斗机", "mode": "laydown", "format": "single"},
        {"name": "空需求", "requirement": "   ", "mode": "laydown", "format": "single"},
        {"name": "模式", "requirement": "红方 1 架战斗机", "mode": "standard", "format": "single"},
        {"name": "格式", "requirement": "红方 1 架战斗机", "mode": "laydown", "format": "auto"},
        {"name": "多余字段", "requirement": "红方 1 架战斗机", "mode": "laydown", "format": "single", "x": 1},
    ]
    for payload in bad_payloads:
        assert client.post("/api/templates", json=payload).status_code == 422, payload
    assert client.get("/api/templates").json() == []

    path = tmp_path / "workspace" / "templates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    listed = client.get("/api/templates")
    assert listed.status_code == 500
    assert "模板文件" in listed.json()["detail"]
    posted = client.post(
        "/api/templates",
        json={"name": "x", "requirement": "红方 1 架战斗机", "mode": "laydown", "format": "single"},
    )
    assert posted.status_code == 500

    # 未知版本或空白字段条目同样显式报 500
    path.write_text(json.dumps({"schema_version": 99, "items": []}), encoding="utf-8")
    assert client.get("/api/templates").status_code == 500
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "items": [
                    {
                        "id": "tpl-1",
                        "name": "   ",
                        "requirement": "红方 1 架战斗机",
                        "mode": "laydown",
                        "format": "single",
                        "created_at": "2026-12-16T00:00:00+00:00",
                        "updated_at": "2026-12-16T00:00:00+00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.get("/api/templates").status_code == 500


def test_templates_work_without_database(tmp_path: Path):
    app = create_app(
        db_url="",
        runs_dir=tmp_path / "runs",
        templates_path=tmp_path / "templates.json",
    )
    with TestClient(app) as client:
        created = client.post(
            "/api/templates",
            json={
                "name": "离线模板",
                "requirement": "红方 1 架战斗机巡逻；仿真 120 秒",
                "mode": "laydown",
                "format": "single",
            },
        )
        assert created.status_code == 201
        assert [row["name"] for row in client.get("/api/templates").json()] == ["离线模板"]
        # 数据库未配置：模板可用，方案检索照旧 503
        assert client.get("/api/scenarios").status_code == 503
    dispose_all()