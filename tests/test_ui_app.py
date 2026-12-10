"""PySide6 想定工作台的离线测试。"""

import json
import os
import threading
import time
from types import SimpleNamespace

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
        "chain": "single",
        "mode": "laydown",
        "format": "single",
        "deliverable": status in {"passed", "degraded", "approximated"},
        "behavior_layer": "none",
        "degradations": [],
        "status": status,
        "requirement": "测试需求",
        "laydown": {
            "platforms": [
                {"side": "red", "domain": "air", "name": "red_fighter"},
                {"side": "blue", "domain": "air", "name": "blue_awacs"},
            ]
        },
        "mission": {"ok": status in {"passed", "degraded", "approximated"}, "errors": []},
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


def test_send_uses_tactic_mode_and_renders_report(qapp, tmp_path, monkeypatch):
    calls = []

    def fake_deploy(
        requirement,
        *,
        mode="laydown",
        output_format="single",
        customer_path=None,
        fallback_to_laydown=True,
    ):
        calls.append((requirement, mode, output_format, customer_path, fallback_to_laydown))
        rep = _report(tmp_path)
        rep["mode"] = mode
        rep["format"] = output_format
        return rep

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    assert window.laydown_radio.isChecked()
    assert window.single_radio.isChecked()
    assert not window.fallback_checkbox.isEnabled()

    window.tactic_radio.setChecked(True)
    assert window.fallback_checkbox.isEnabled()
    assert window.fallback_checkbox.isChecked()
    window.requirement_input.setPlainText("红方战斗机发现目标后发射")

    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [("红方战斗机发现目标后发射", "tactic", "single", None, True)]
    assert window.summary_labels["status"].text() == "passed"
    assert window.summary_labels["deliverable"].text() == "是"
    assert "战术行为" in window.summary_labels["mode_format"].text()
    assert window.summary_labels["platforms"].text() == "2"
    assert window.summary_labels["schema"].text() == "v2 / 编组 1、网络 1、区域 1、任务 0"
    assert window.summary_labels["sides"].text() == "红方、蓝方"
    assert window.checks_tree.topLevelItemCount() == 2
    assert window.open_dir_button.isEnabled()
    assert window.send_button.isEnabled()
    window.close()


def test_send_tactic_blueprint_with_customer_and_strict_fallback(
    qapp, tmp_path, monkeypatch
):
    calls = []

    def fake_deploy(
        requirement,
        *,
        mode="laydown",
        output_format="single",
        customer_path=None,
        fallback_to_laydown=True,
    ):
        calls.append((requirement, mode, output_format, customer_path, fallback_to_laydown))
        rep = _report(tmp_path)
        rep["mode"] = mode
        rep["format"] = output_format
        rep["chain"] = output_format
        return rep

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    window.tactic_radio.setChecked(True)
    window.blueprint_radio.setChecked(True)
    assert window.fallback_checkbox.isEnabled()
    assert window.customer_input.isEnabled()
    assert window.customer_button.isEnabled()

    window.fallback_checkbox.setChecked(False)
    customer_file = tmp_path / "customer.json"
    window.customer_input.setText(str(customer_file))
    window.requirement_input.setPlainText("红方 2 架战斗机掩护巡逻")

    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [
        ("红方 2 架战斗机掩护巡逻", "tactic", "blueprint", str(customer_file), False)
    ]
    window.close()


def test_blueprint_format_enables_customer_file(qapp, tmp_path, monkeypatch):
    calls = []

    def fake_deploy(
        requirement,
        *,
        mode="laydown",
        output_format="single",
        customer_path=None,
        fallback_to_laydown=True,
    ):
        calls.append((requirement, mode, output_format, customer_path, fallback_to_laydown))
        rep = _report(tmp_path)
        rep["mode"] = mode
        rep["format"] = output_format
        rep["chain"] = "blueprint"
        return rep

    monkeypatch.setattr(ui, "deploy", fake_deploy)
    window = ui.MainWindow()
    window.blueprint_radio.setChecked(True)

    assert window.customer_input.isEnabled()
    assert not window.fallback_checkbox.isEnabled()

    window.requirement_input.setPlainText("红方 2 架歼-20 巡逻")
    window.send_button.click()

    assert _wait_for(lambda: window.report is not None and window.send_button.isEnabled())
    assert calls == [("红方 2 架歼-20 巡逻", "laydown", "blueprint", None, True)]
    assert window.summary_labels["status"].text() == "passed"
    window.close()


def test_legacy_report_renders_backward_compatibly(qapp, tmp_path):
    window = ui.MainWindow()
    report = {
        "run_id": "legacy-ui-test",
        "chain": "auto",
        "status": "approximated",
        "requirement": "历史需求",
        "laydown": {
            "platforms": [
                {"side": "red", "domain": "air", "name": "red_fighter"},
            ]
        },
        "mission": {"ok": True, "errors": []},
        "checks": [],
        "evidence": {},
        "attempts": 1,
        "run_dir": str(tmp_path),
        "capabilities": {},
        "purity": {
            "enabled": True,
            "level": "P0",
            "pure": False,
            "violations": [
                {"category": "behavior_tactic", "detail": "low_alt_penetration"}
            ],
        },
    }

    window._render_report(report)

    assert window.summary_labels["deliverable"].text() == "是"
    assert "历史纯净度记录" in window.summary_labels["degradations"].text()
    assert "不通过" in window.summary_labels["degradations"].text()
    assert "历史" in window.summary_labels["mode_format"].text()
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
    window.laydown_radio.setChecked(True)
    window.requirement_input.setPlainText("测试需求")

    window.send_button.click()

    assert _wait_for(
        lambda: "model unavailable" in window.status_label.text()
        and window.send_button.isEnabled()
    )
    assert window.report is None
    assert window.send_button.isEnabled()
    assert window.laydown_radio.isEnabled()
    assert window.tactic_radio.isEnabled()
    assert window.single_radio.isEnabled()
    assert window.blueprint_radio.isEnabled()
    assert window.progress.isHidden()
    window.close()


def test_render_without_run_dir_disables_open_buttons(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path)
    report["run_dir"] = ""

    window._render_report(report)

    assert window.summary_labels["run_dir"].text() == "—"
    assert window.summary_labels["manifest"].text() == "—"
    assert not window.open_dir_button.isEnabled()
    assert not window.open_main_button.isEnabled()
    window.close()


def test_window_stays_responsive_while_worker_runs(qapp, tmp_path, monkeypatch):
    release = threading.Event()

    def blocking_deploy(
        requirement,
        *,
        mode="laydown",
        output_format="single",
        customer_path=None,
        fallback_to_laydown=True,
    ):
        release.wait(5)
        return _report(tmp_path)

    monkeypatch.setattr(ui, "deploy", blocking_deploy)
    window = ui.MainWindow()
    window.laydown_radio.setChecked(True)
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


def test_summary_exposes_chain_warnings_fallbacks_and_issues(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path)
    report["chain"] = "blueprint"
    report["format"] = "blueprint"
    report["warnings"] = [
        {"name": "交战射程", "code": "engagement_out_of_range", "detail": "全程未进射程"}
    ]
    report["default_fallbacks"] = ["fighter 未点名型号，按角色默认机型"]
    report["issues"] = [
        {
            "code": "EVENT_EXPECTATION",
            "path": "events",
            "name": "雷达探测",
            "detail": "探测次数不足",
        }
    ]

    window._render_report(report)

    assert "三层蓝图（blueprint）" in window.summary_labels["mode_format"].text()
    assert "1 条" in window.summary_labels["warnings"].text()
    assert "1 条" in window.summary_labels["fallbacks"].text()
    assert "1 条" in window.summary_labels["issues"].text()
    assert "fighter 未点名型号" in window.fallback_label.text()
    window.close()


def test_capability_tab_lists_sorted_items(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path)
    report["capabilities"] = {
        "items": [
            {"status": "approximated", "category": "low_alt", "text": "低空突防", "reason": "无 DTED"},
            {"status": "unsupported", "category": "space", "text": "交会对接", "reason": "边界外"},
        ],
        "approximated": 1,
        "unsupported": 1,
    }

    window._render_report(report)

    assert window.capability_tree.topLevelItemCount() == 2
    first = window.capability_tree.topLevelItem(0)
    assert first.text(0) == "unsupported"
    assert first.text(1) == "space"
    window.close()


def test_decision_tab_renders_changed_passes(qapp, tmp_path):
    window = ui.MainWindow()
    report = _report(tmp_path)
    report["decisions"] = {
        "version": 1,
        "passes": [
            {
                "name": "apply_models",
                "kind": "IDENTITY",
                "changed_paths": ["platforms[0].model"],
                "notes": ["未点名型号，按类别处理"],
            },
            {"name": "apply_speed", "kind": "FIELD", "changed_paths": [], "notes": []},
        ],
    }

    window._render_report(report)

    header = window.decision_tree.topLevelItem(0)
    assert "共 2 个 Pass" in header.text(2)
    assert window.decision_tree.topLevelItemCount() == 2
    first = window.decision_tree.topLevelItem(1)
    assert first.text(0) == "apply_models"
    assert first.childCount() == 2
    window.close()


def test_asset_tab_populates_catalog_and_run_links(qapp, tmp_path):
    window = ui.MainWindow()
    window._render_report(_report(tmp_path))

    window._ensure_assets_loaded()

    assert window.asset_table.rowCount() > 1000
    assert "平台" in window.asset_summary_label.text()
    keys = [
        window.asset_table.item(row, 0).text()
        for row in range(window.asset_table.rowCount())
    ]
    assert "j20" in keys
    assert window.asset_run_tree.topLevelItemCount() == 2
    window.close()


def test_asset_search_filters_table(qapp):
    window = ui.MainWindow()
    window._ensure_assets_loaded()
    before = window.asset_table.rowCount()

    window.asset_search.setText("j20")

    assert window.asset_table.rowCount() < before
    assert window.asset_table.rowCount() >= 1
    window.close()


def test_asset_selection_returns_unique_keys(qapp):
    window = ui.MainWindow()
    window._ensure_assets_loaded()
    window.asset_table.selectRow(0)

    keys = window._selected_asset_keys()

    assert len(keys) == 1
    assert keys[0] == window.asset_table.item(0, 0).text()
    window.close()


def test_wizard_button_requires_main_txt(qapp, tmp_path):
    window = ui.MainWindow()

    window._render_report(_report(tmp_path))

    assert not window.open_wizard_button.isEnabled()
    window.close()


def test_wizard_button_launches_with_run_dir_as_cwd(qapp, tmp_path, monkeypatch):
    (tmp_path / "main.txt").write_text("end_time 1 sec\n", encoding="utf-8")
    wizard = tmp_path / "wizard.exe"
    wizard.write_text("", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        ui,
        "launch_wizard",
        lambda main_txt, workdir, exe: calls.append((main_txt, workdir, exe)),
    )
    window = ui.MainWindow()
    window._render_report(_report(tmp_path))
    assert window.open_wizard_button.isEnabled()

    monkeypatch.setattr(
        ui,
        "get_settings",
        lambda: SimpleNamespace(afsim_bin=tmp_path),
    )
    window.open_wizard_button.click()

    assert calls == [(tmp_path / "main.txt", tmp_path, wizard)]
    assert "Wizard" in window.status_label.text()
    window.close()


def test_wizard_prefers_3d_view_copy(qapp, tmp_path, monkeypatch):
    (tmp_path / "main.txt").write_text(
        "platform red_fighter T\nend_platform\n", encoding="utf-8"
    )
    wizard_txt = tmp_path / "main.wizard.txt"
    wizard_txt.write_text(
        "platform red_fighter T\n   icon j20\nend_platform\n", encoding="utf-8"
    )
    wizard = tmp_path / "wizard.exe"
    wizard.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        ui,
        "write_wizard_view",
        lambda path: SimpleNamespace(assignments=[1, 2], approximate=1),
    )
    calls = []
    monkeypatch.setattr(
        ui,
        "launch_wizard",
        lambda main_txt, workdir, exe: calls.append((main_txt, workdir, exe)),
    )
    window = ui.MainWindow()
    window._render_report(_report(tmp_path))
    monkeypatch.setattr(
        ui,
        "get_settings",
        lambda: SimpleNamespace(afsim_bin=tmp_path),
    )

    window.open_wizard_button.click()

    assert calls == [(wizard_txt, tmp_path, wizard)]
    assert "3D 模型" in window.status_label.text()
    window.close()


def test_recent_runs_lists_and_loads_manifest(qapp, tmp_path, monkeypatch):
    run_dir = tmp_path / "20261206-test"
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "20261206-test",
                "status": "passed",
                "chain": "laydown",
                "requirement": "历史需求",
                "laydown": {"platforms": [{"side": "red", "domain": "air"}]},
                "mission": {"ok": True, "errors": []},
                "checks": [],
                "evidence": {},
                "attempts": 1,
                "run_dir": str(run_dir),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    settings = SimpleNamespace(
        runs_dir=tmp_path,
        project_root=tmp_path,
        llm_model="test-model",
        rag_backend="fts",
        afsim_home=tmp_path,
    )
    monkeypatch.setattr(ui, "get_settings", lambda: settings)

    window = ui.MainWindow()
    assert window.recent_combo.count() == 1
    window.load_run_button.click()

    assert window.report is not None
    assert window.report["run_id"] == "20261206-test"
    assert "历史运行" in window.status_label.text()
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
            },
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

    assert window.result_tabs.count() == 7
    assert window.result_tabs.tabText(3) == "战术行为"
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
        "动态SEAD",
        "A射B导",
        "Noise_J/N >= 10 dB",
        "WSF_UPLINK_PROCESSOR",
        "带宽=3 MHz（固定默认）",
        "频率来源=esm_track",
        "已准入",
    ):
        assert fragment in text
    window.close()


def test_behavior_tab_tier3_gates_follow_macro_grounding(qapp, tmp_path):
    window = ui.MainWindow()
    window._render_report(_report(tmp_path))

    text = "\n".join(
        part
        for index in range(window.behavior_tree.topLevelItemCount())
        for part in _tree_text(window.behavior_tree.topLevelItem(index))
    )
    assert "第 3 梯队准入门禁" in text
    assert "dynamic_sead_jamming" in text
    assert "cooperative_engagement" in text
    assert "已准入（exact）" in text
    assert "当前未开放" not in text
    window.close()
