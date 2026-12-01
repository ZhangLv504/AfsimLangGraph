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


def _tree_text(item):
    parts = [item.text(0), item.text(1), item.text(2)]
    for index in range(item.childCount()):
        parts.extend(_tree_text(item.child(index)))
    return parts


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
        "laydown_summary": {
            "schema_version": 2, "groups": 1, "networks": 1,
            "areas": 1, "missions": 0,
        },
    }


def test_send_uses_behavior_mode_and_renders_report(qapp, tmp_path, monkeypatch):
    calls = []

    def fake_deploy(requirement, *, with_behavior=False, pure=False):
        calls.append((requirement, with_behavior, pure))
        return _report(tmp_path)

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    window.requirement_input.setPlainText("红方战斗机发现目标后发射")
    window.legacy_checkbox.setChecked(True)

    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [("红方战斗机发现目标后发射", True, False)]
    assert window.summary_labels["status"].text() == "passed"
    assert window.summary_labels["platforms"].text() == "2"
    assert window.summary_labels["schema"].text() == "v2 / 编组 1、网络 1、区域 1、任务 0"
    assert window.summary_labels["sides"].text() == "blue、red"
    assert window.checks_tree.topLevelItemCount() == 2
    assert window.open_dir_button.isEnabled()
    assert window.send_button.isEnabled()
    window.close()


def test_send_pure_mode_passes_flag_and_disables_legacy(qapp, tmp_path, monkeypatch):
    calls = []

    def fake_deploy(requirement, *, with_behavior=False, pure=False):
        calls.append((requirement, with_behavior, pure))
        return _report(tmp_path)

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    window.requirement_input.setPlainText("红方 2 架战斗机巡逻，仿真 120 秒")
    window.pure_checkbox.setChecked(True)

    assert not window.legacy_checkbox.isChecked()
    assert not window.legacy_checkbox.isEnabled()

    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [("红方 2 架战斗机巡逻，仿真 120 秒", False, True)]
    window.close()


def test_pure_and_legacy_are_mutually_exclusive(qapp):
    window = ui.MainWindow()

    window.pure_checkbox.setChecked(True)
    assert window.pure_checkbox.isChecked()
    assert not window.legacy_checkbox.isChecked()
    assert not window.legacy_checkbox.isEnabled()

    window.pure_checkbox.setChecked(False)
    assert window.legacy_checkbox.isEnabled()

    window.legacy_checkbox.setChecked(True)
    assert not window.pure_checkbox.isChecked()
    assert not window.pure_checkbox.isEnabled()

    window.legacy_checkbox.setChecked(False)
    assert window.pure_checkbox.isEnabled()
    window.close()


def test_purity_summary_shows_violations(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path, status="failed")
    report["purity"] = {
        "enabled": True,
        "level": "P0",
        "pure": False,
        "violations": [
            {"category": "behavior_tactic", "detail": "low_alt_penetration"}
        ],
    }

    window._render_report(report)

    assert "不通过" in window.summary_labels["purity"].text()
    assert "1 项违规" in window.summary_labels["purity"].text()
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
    assert window.legacy_checkbox.isEnabled()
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

    def blocking_deploy(requirement, *, with_behavior=False, pure=False):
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


def test_behavior_tab_exposes_rules_expansion_residual_and_evidence(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path, status="failed")
    report["behavior"] = {
        "mode": "controlled",
        "edited_platforms": ["red_fighter_2"],
        "rules": [
            {
                "id": "wingman_cover_1",
                "source_quote": "由僚机掩护并反击",
                "actor": {
                    "kind": "slot",
                    "platform_name": "red_fighter",
                    "slot": "wingman",
                },
                "initial_state": ["hold_fire"],
                "trigger": {
                    "type": "on_track_received",
                    "target": {"kind": "nearest_hostile", "side": "blue"},
                },
                "actions": [
                    {"op": "share_track"},
                    {"op": "maneuver_escort"},
                    {"op": "engage_target", "target": {"kind": "trigger_target"}},
                ],
                "resolution": "approximated",
                "approximation_note": "简单伴随占位，不建模复杂队形",
            }
        ],
        "altitude_profiles": [{"platform": "blue_fighter", "profile": "low"}],
        "macro_expansions": [
            {
                "rule_id": "wingman_cover_1",
                "macro_key": "wingman_cover",
                "tier": 2,
                "actions": ["share_track", "maneuver_escort", "engage_target"],
                "resolution": "approximated",
                "approximation_note": "共享航迹后伴随占位",
            },
            {
                "rule_id": "dynamic_sead_1",
                "macro_key": "dynamic_sead_jamming",
                "tier": 3,
                "actions": ["jam_on"],
                "resolution": "approximated",
                "approximation_note": "带宽不是从航迹读取",
                "parameters": {
                    "frequency_source": "esm_track",
                    "bandwidth_mhz": 3.0,
                    "bandwidth_source": "固定默认",
                },
            }
        ],
        "unmapped": [
            {"source_quote": "实施复杂协同", "reason": "词库未覆盖"}
        ],
    }
    report["behavior_residual"] = {
        "clauses": [
            {
                "text": "保留未解析条件",
                "span": [0, 7],
                "kind": "behavior",
                "consumed": False,
                "source": "",
            }
        ],
        "unmapped": 1,
    }
    report["checks"].append(
        {"name": "行为协同", "ok": True, "detail": "长机航迹共享先于僚机发射"}
    )
    report["capabilities"] = {
        "items": [
            {
                "status": "approximated",
                "category": "low_alt_penetration",
                "text": "低空突防",
                "reason": "无 DTED",
            }
        ],
        "approximated": 1,
        "unsupported": 0,
    }

    window._render_report(report)

    assert window.result_tabs.count() == 3
    assert window.result_tabs.tabText(2) == "战术行为"
    assert "1 条规则" in window.summary_labels["behavior"].text()
    text = "\n".join(
        part
        for index in range(window.behavior_tree.topLevelItemCount())
        for part in _tree_text(window.behavior_tree.topLevelItem(index))
    )
    for fragment in (
        "wingman_cover_1",
        "由僚机掩护并反击",
        "收到共享航迹",
        "伴随机动",
        "共享航迹 → 伴随机动 → 交战",
        "简单伴随占位，不建模复杂队形",
        "实施复杂协同",
        "保留未解析条件",
        "长机航迹共享先于僚机发射",
        "low_alt_penetration",
        "动态 SEAD",
        "A射B导",
        "Noise_J/N >= 10 dB",
        "WSF_UPLINK_PROCESSOR",
        "带宽=3 MHz（固定默认）",
        "频率来源=esm_track",
        "已准入",
    ):
        assert fragment in text
    window.close()


def test_behavior_tab_always_shows_tier3_gates_without_controlled_rules(qapp, tmp_path):
    window = ui.MainWindow()
    window._render_report(_report(tmp_path))

    text = "\n".join(
        part
        for index in range(window.behavior_tree.topLevelItemCount())
        for part in _tree_text(window.behavior_tree.topLevelItem(index))
    )
    assert "第 3 梯队准入门禁" in text
    assert "当前未开放" in text
    assert "dynamic_sead_jamming" in text
    assert "cooperative_engagement" in text
    window.close()
