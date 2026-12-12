"""运行目录隔离。所有任务仅在临时目录中排队。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from afsim_lg.web import task_runner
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
