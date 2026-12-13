"""运行目录隔离，使用临时目录、离线输入和 SQLite。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient

from afsim_lg.application import runs
from afsim_lg.laydown import build
from afsim_lg.web import task_runner
from afsim_lg.web.app import create_app
from afsim_lg.web.schemas import GenerateRequest
from afsim_lg.web.task_runner import TaskRegistry

STAMP = "20261212-010101"


@pytest.fixture
def queued_registry(tmp_path: Path, monkeypatch):
    """冻结时间并阻止消费者启动，确保生产者自己完成目录分配。"""
    monkeypatch.setattr(task_runner, "new_run_id", lambda prefix: f"{prefix}-{STAMP}")
    registries = []

    def create():
        registry = TaskRegistry(db_url="", runs_dir=tmp_path / "runs")
        registries.append(registry)
        monkeypatch.setattr(registry._executor, "submit", lambda *args: None)
        return registry

    yield create
    for registry in registries:
        registry.shutdown(wait=True)


@pytest.mark.parametrize(
    "mode, fmt, prefix",
    [
        ("laydown", "single", "laydown"),
        ("tactic", "single", "tactic"),
        ("laydown", "blueprint", "blueprint"),
        ("tactic", "blueprint", "blueprint"),
    ],
)
def test_same_second_submissions_reserve_distinct_dirs(queued_registry, mode, fmt, prefix):
    """A1 同秒排队，未启动消费者前就有两个独占目录。"""
    registry = queued_registry()
    first, second = [
        registry.submit(GenerateRequest(requirement=text, mode=mode, format=fmt))
        for text in ("A", "B")
    ]
    assert first.task_id != second.task_id
    assert first.run_id != second.run_id
    for state in (first, second):
        assert state.run_id.startswith(f"{prefix}-{STAMP}")
        assert len(state.run_id) <= 64
        assert (registry.runs_dir / state.run_id).is_dir()


def test_independent_registries_share_root_without_aliasing(queued_registry):
    """A2 不同注册表没有共享锁，靠文件系统分配目录。"""
    registries = [queued_registry() for _ in range(8)]
    ready = Barrier(len(registries), timeout=10)

    def submit(registry):
        ready.wait()
        return registry.submit(GenerateRequest(requirement="test"))

    with ThreadPoolExecutor(max_workers=len(registries)) as pool:
        tasks = list(pool.map(submit, registries))
    root = registries[0].runs_dir
    assert len({task.run_id for task in tasks}) == len(tasks)
    for task in tasks:
        with (root / task.run_id / "owner").open("x", encoding="utf-8") as marker:
            marker.write(task.task_id)
    for task in tasks:
        assert (root / task.run_id / "owner").read_text(encoding="utf-8") == task.task_id


def test_existing_report_survives_new_submission(queued_registry):
    """A3 运行记录和没有报告的保留目录都不能重用。"""
    registry = queued_registry()
    previous = registry.runs_dir / f"laydown-{STAMP}"
    previous.mkdir(parents=True)
    original = b'{"title":"archived"}'
    (previous / "manifest.json").write_bytes(original)
    pending = previous.with_name(previous.name + "-2")
    pending.mkdir()

    state = registry.submit(GenerateRequest(requirement="new"))
    allocated = registry.runs_dir / state.run_id
    assert allocated not in (previous, pending)
    assert allocated.is_dir()
    assert (previous / "manifest.json").read_bytes() == original
    assert not list(pending.iterdir())


def test_custom_root_shared_by_writer_watcher_and_import(tmp_path, monkeypatch):
    """A4 空白输入让真实部署入口落盘失败报告，同时验证默认事件源与观察器回退模式。"""
    import afsim_lg.application.generation as gen_mod

    default = tmp_path / "default"
    settings = replace(build.get_settings(), runs_dir=default)
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(gen_mod, "get_settings", lambda: settings)
    watched = []
    start = task_runner._RunWatcher.start

    def capture(watcher):
        watched.append(watcher.run_dir)
        start(watcher)

    monkeypatch.setattr(task_runner._RunWatcher, "start", capture)
    root = tmp_path / "web"
    app = create_app(db_url=f"sqlite:///{(tmp_path / 'web.db').as_posix()}", runs_dir=root)
    with TestClient(app) as client:
        receipt = client.post("/api/scenarios/generate", json={"requirement": " "}).json()
        state = app.state.registry.get(receipt["task_id"])
        assert task_runner.wait_for(state, timeout=10)
        app.state.registry.shutdown(wait=True)
        target = root / receipt["run_id"]
        assert watched == []
        assert not default.exists()
        assert (target / "manifest.json").is_file()
        assert state.db_saved and state.scenario_id
        assert [e["stage"] for e in state.events] == ["queued", "parsing", "done"]
        assert all(e["run_id"] == target.name for e in state.events)
        detail = client.get(f"/api/scenarios/{state.scenario_id}").json()
        assert Path(detail["run_dir"]) == target
        assert detail["manifest"]["error_code"] == "EMPTY_INPUT"
        assert detail["manifest"]["run_id"] == target.name

    legacy_root = tmp_path / "web-legacy"
    app_legacy = create_app(
        db_url=f"sqlite:///{(tmp_path / 'web-legacy.db').as_posix()}",
        runs_dir=legacy_root,
    )
    app_legacy.state.registry._progress_source = "watcher"
    with TestClient(app_legacy) as client:
        receipt = client.post("/api/scenarios/generate", json={"requirement": " "}).json()
        state = app_legacy.state.registry.get(receipt["task_id"])
        assert task_runner.wait_for(state, timeout=10)
        app_legacy.state.registry.shutdown(wait=True)
        legacy_target = legacy_root / receipt["run_id"]
        assert watched == [legacy_target]
        assert not default.exists()
        assert (legacy_target / "manifest.json").is_file()
        assert state.db_saved and state.scenario_id
        detail = client.get(f"/api/scenarios/{state.scenario_id}").json()
        assert Path(detail["run_dir"]) == legacy_target
        assert detail["manifest"]["error_code"] == "EMPTY_INPUT"
        assert detail["manifest"]["run_id"] == legacy_target.name


@pytest.mark.parametrize("reason", ["permission", "exhausted", "executor", "nonempty"])
def test_failed_submission_has_no_orphan_queue(tmp_path, monkeypatch, reason):
    """A5 分配失败或执行器关闭时拒绝提交，只清理本次空目录。"""
    root = tmp_path / "runs"
    root.mkdir()
    app = create_app(db_url="", runs_dir=root)
    registry = app.state.registry
    base = f"laydown-{STAMP}"
    monkeypatch.setattr(task_runner, "new_run_id", lambda prefix: base)
    if reason == "permission":
        mkdir = Path.mkdir

        def denied(path, *args, **kwargs):
            if path.parent == root:
                assert path.name == base
                raise PermissionError("private-path")
            return mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", denied)
    elif reason == "exhausted":
        monkeypatch.setattr(runs, "MAX_RUN_CANDIDATES", 2)
        (root / base).mkdir()
        (root / (base + "-2")).mkdir()
    else:
        def reject(*args):
            if reason == "nonempty":
                (root / base / "diagnostic").write_bytes(b"keep")
            raise RuntimeError("executor closed")

        monkeypatch.setattr(registry._executor, "submit", reject)

    with TestClient(app) as client:
        response = client.post("/api/scenarios/generate", json={"requirement": "test"})
        assert response.status_code == 503
        assert "private-path" not in response.text
        assert all(item["finished"] and item["stage"] == "error" for item in registry.list_tasks())
    if reason == "exhausted":
        assert {item.name for item in root.iterdir()} == {base, base + "-2"}
    elif reason == "nonempty":
        assert (root / base / "diagnostic").read_bytes() == b"keep"
    else:
        assert not list(root.iterdir())


def test_sync_legacy_and_suffixed_run_ids(queued_registry, tmp_path):
    """A6 老目录和冲突后分配的新目录均可重复同步。"""
    registry = queued_registry()
    root = registry.runs_dir
    legacy = root / f"laydown-{STAMP}"
    legacy.mkdir(parents=True)
    state = registry.submit(GenerateRequest(requirement="new"))
    for folder in (legacy, root / state.run_id):
        (folder / "manifest.json").write_text('{"status":"failed"}', encoding="utf-8")
    app = create_app(db_url=f"sqlite:///{(tmp_path / 'sync.db').as_posix()}", runs_dir=root)
    with TestClient(app) as client:
        for _ in range(2):
            stats = client.post("/api/scenarios/sync-workspace").json()
            assert stats["failed"] == 0
            listing = client.get("/api/scenarios").json()
            assert listing["total"] == 2
            assert {row["run_id"] for row in listing["items"]} == {legacy.name, state.run_id}
        assert stats["skipped"] == 2
