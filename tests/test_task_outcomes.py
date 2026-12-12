"""Web 任务终态契约。使用离线报告和临时 SQLite 数据库。"""

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient
from sqlalchemy import event

from afsim_lg.web import task_runner
from afsim_lg.web.app import create_app
from afsim_lg.web.schemas import TaskEvent
from afsim_lg.web.task_runner import TaskRegistry, TaskState, wait_for


def test_unsaved_finish_never_claims_success():
    """兼容旧调用，终态发布后观察器和重复收尾都不能改写结论。"""
    state = TaskState("t", "test", "single", "laydown", "r")
    state.finish(None, False)
    assert "已入库" not in state.message
    assert "未入库" in state.message
    before = state.as_dict()
    state.push("evaluating", "late", force=True)
    state.finish(7, True)
    assert state.as_dict() == before
    assert len(state.events) == 1


@pytest.mark.parametrize(
    "status, deliverable, storage, save_status, expected",
    [
        ("passed", True, "ok", "saved", "已交付"),
        ("degraded", True, "offline", "disabled", "降级交付"),
        ("unsupported", False, "ok", "saved", "超出支持范围"),
        ("failed", False, "ok", "saved", "未交付"),
        ("failed", False, "offline", "disabled", "未交付"),
        ("passed", True, "rollback", "failed", "已交付"),
        ("passed", True, "missing", "failed", "已交付"),
        (None, None, "exception", None, "中断"),
        (None, None, "invalid", None, "中断"),
    ],
)
def test_terminal_views_agree(
    tmp_path: Path, monkeypatch, status, deliverable, storage, save_status, expected
):
    """报告失败、事务回滚和执行异常须在列表、快照和 SSE 中一致。"""
    def fake_deploy(self, request, run_id):
        if storage == "exception":
            raise RuntimeError("test interruption")
        if storage == "invalid":
            return None
        report = {"run_id": run_id, "status": status, "deliverable": deliverable}
        if storage != "missing":
            (self.runs_dir / run_id / "manifest.json").write_text(
                json.dumps(report), encoding="utf-8"
            )
        return report

    monkeypatch.setattr(TaskRegistry, "_deploy", fake_deploy)
    if storage == "rollback":
        upsert = task_runner.upsert_scenario

        def fail_commit(session):
            raise RuntimeError("private-dsn")

        def rollback_after_flush(session, payload):
            scenario = upsert(session, payload)
            event.listen(session, "before_commit", fail_commit)
            return scenario

        monkeypatch.setattr(task_runner, "upsert_scenario", rollback_after_flush)

    url = "" if storage == "offline" else f"sqlite:///{(tmp_path / 'db.sqlite').as_posix()}"
    app = create_app(db_url=url, runs_dir=tmp_path / "runs")
    with TestClient(app) as client:
        task_id = client.post("/api/scenarios/generate", json={"requirement": "test"}).json()["task_id"]
        state = app.state.registry.get(task_id)
        assert wait_for(state, timeout=5)
        app.state.registry.shutdown(wait=True)
        path = f"/api/tasks/{task_id}"
        snapshot = client.get(path).json()
        assert client.get("/api/tasks").json() == [snapshot]
        events = [
            json.loads(line[6:]) for line in client.get(path + "/stream").iter_lines()
            if line.startswith("data: ")
        ]
        assert events[0]["stage"] == "queued"
        assert events[0]["deliverable"] is None and events[0]["save_status"] is None
        assert sum(e["stage"] in {"done", "error"} for e in events) == 1
        last = events[-1]
        assert TaskEvent(**last).model_dump() == last
        assert all(snapshot[k] == v for k, v in last.items() if k != "timestamp")
        assert snapshot["finished"] and snapshot["progress"] == 100
        assert last["stage"] == ("error" if status is None else "done")
        assert last["result_status"] == status
        assert last["deliverable"] is deliverable
        assert last["save_status"] == save_status
        assert last["db_saved"] is (storage == "ok")
        assert expected in last["message"]
        if storage == "ok":
            detail = client.get(f"/api/scenarios/{last['scenario_id']}").json()
            assert detail["status"] == status and detail["deliverable"] is deliverable
        else:
            assert last["scenario_id"] is None
            assert "已入库" not in last["message"]
        if storage == "rollback":
            assert client.get("/api/scenarios").json()["total"] == 0
            assert "同步本地库" in last["message"]
            assert "private-dsn" not in str(events)
        elif storage in {"missing", "offline"}:
            assert "同步本地库" not in last["message"]
