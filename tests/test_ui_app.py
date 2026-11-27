"""PySide6 首片界面的离线测试。"""

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from afsim_lg import ui


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(10)
    return True


def _report(tmp_path, status="passed"):
    return {
        "run_id": "ui-test",
        "status": status,
        "requirement": "测试需求",
        "laydown": {
            "platforms": [
                {"side": "red", "domain": "air"},
                {"side": "blue", "domain": "air"},
            ]
        },
        "mission": {"ok": status == "passed", "errors": []},
        "checks": [
            {"name": "需求数量", "ok": True, "detail": "数量一致"},
            {"name": "雷达探测", "ok": status == "passed", "detail": "探测 3 次"},
        ],
        "evidence": {
            "detections": 3,
            "fires": 1,
            "hits": 1,
            "kills": 1,
            "jammings": 0,
            "messages": 2,
        },
        "attempts": 1,
        "run_dir": str(tmp_path),
        "capabilities": {},
    }


def test_send_uses_behavior_mode_and_renders_report(qapp, tmp_path, monkeypatch):
    calls = []

    def fake_deploy(requirement, *, with_behavior=False):
        calls.append((requirement, with_behavior))
        return _report(tmp_path)

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    window.requirement_input.setPlainText("红方战斗机发现目标后发射")
    window.behavior_button.setChecked(True)

    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [("红方战斗机发现目标后发射", True)]
    assert window.summary_labels["status"].text() == "passed"
    assert window.summary_labels["platforms"].text() == "2"
    assert window.summary_labels["sides"].text() == "blue、red"
    assert window.checks_tree.topLevelItemCount() == 2
    assert window.open_dir_button.isEnabled()
    assert window.send_button.isEnabled()
    window.close()


def test_empty_requirement_does_not_start_worker(qapp, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "deploy", lambda *args, **kwargs: calls.append(args))
    window = ui.MainWindow()

    window.send_button.click()

    assert calls == []
    assert window.worker is None
    assert "请先输入需求" in window.status_label.text()
    window.close()


def test_worker_failure_restores_controls(qapp, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(ui, "deploy", fail)
    window = ui.MainWindow()
    window.requirement_input.setPlainText("测试需求")

    window.send_button.click()

    assert _wait_for(
        lambda: "model unavailable" in window.status_label.text()
        and window.send_button.isEnabled()
    )
    assert window.report is None
    assert window.send_button.isEnabled()
    assert window.behavior_button.isEnabled()
    assert window.progress.isHidden()
    window.close()


def test_render_without_run_dir_disables_open_button(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path)
    report["run_dir"] = ""

    window._render_report(report)

    assert window.summary_labels["run_dir"].text() == "—"
    assert window.summary_labels["manifest"].text() == "—"
    assert not window.open_dir_button.isEnabled()
    window.close()


def test_window_stays_responsive_while_worker_runs(qapp, tmp_path, monkeypatch):
    release = threading.Event()

    def blocking_deploy(requirement, *, with_behavior=False):
        release.wait(5)
        return _report(tmp_path)

    monkeypatch.setattr(ui, "deploy", blocking_deploy)
    window = ui.MainWindow()
    window.requirement_input.setPlainText("测试需求")
    window.send_button.click()
    try:
        QTest.qWait(50)
        assert window.worker is not None
        assert window.worker.isRunning()
        assert not window.send_button.isEnabled()
        assert not window.progress.isHidden()
    finally:
        release.set()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert window.send_button.isEnabled()
    window.close()
