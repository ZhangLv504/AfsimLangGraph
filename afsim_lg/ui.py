"""PySide6 桌面界面：输入需求并复用现有部署链路。"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afsim_lg.config import get_settings
from afsim_lg.domain.tactics import TIER3_GATES
from afsim_lg.laydown.build import deploy

_SIDE_LABELS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}
_SELECTOR_LABELS = {
    "side": "阵营",
    "group": "平台组",
    "slot": "实例槽位",
    "trigger_target": "触发目标",
    "nearest_hostile": "最近敌方",
}
_TRIGGER_LABELS = {
    "on_start": "仿真开始",
    "on_time": "到达时刻",
    "on_detect": "建立探测",
    "on_in_range": "进入射程",
    "on_track_received": "收到共享航迹",
}
_ACTION_LABELS = {
    "set_altitude_profile": "设置高度剖面",
    "sensor_off": "关闭传感器",
    "sensor_on": "开启传感器",
    "hold_fire": "保持停火",
    "engage_target": "交战",
    "share_track": "共享航迹",
    "maneuver_intercept": "截击机动",
    "maneuver_escort": "伴随机动",
}


def _format_selector(selector: dict | None) -> str:
    if not isinstance(selector, dict):
        return "—"
    kind = str(selector.get("kind") or "")
    label = _SELECTOR_LABELS.get(kind, kind or "—")
    parts = [label]
    side = selector.get("side")
    if side:
        parts.append(_SIDE_LABELS.get(str(side), str(side)))
    platform = selector.get("platform_name")
    if platform:
        parts.append(str(platform))
    slot = selector.get("slot")
    if slot:
        parts.append(str(slot))
    return " / ".join(parts)


def _format_trigger(trigger: dict | None) -> str:
    if not isinstance(trigger, dict):
        return "—"
    kind = str(trigger.get("type") or "")
    parts = [_TRIGGER_LABELS.get(kind, kind or "—")]
    if trigger.get("time_sec") is not None:
        parts.append(f"{trigger['time_sec']:g}s")
    if trigger.get("range_km") is not None:
        parts.append(f"{trigger['range_km']:g}km")
    if trigger.get("observer"):
        parts.append(f"观察者={_format_selector(trigger['observer'])}")
    if trigger.get("target"):
        parts.append(f"目标={_format_selector(trigger['target'])}")
    return "；".join(parts)


def _format_action(action: dict) -> str:
    op = str(action.get("op") or "")
    parts = [_ACTION_LABELS.get(op, op or "—")]
    for key, label in (
        ("target", "目标"),
        ("protect", "保护对象"),
        ("sensor", "传感器"),
        ("weapon", "武器"),
        ("profile", "剖面"),
    ):
        value = action.get(key)
        if value:
            parts.append(f"{label}={_format_selector(value) if key in {'target', 'protect'} else value}")
    for key, label, unit in (
        ("altitude_m", "高度", "m"),
        ("speed_mps", "速度", "m/s"),
        ("duration_sec", "持续", "s"),
        ("count", "次数", ""),
        ("interval_sec", "间隔", "s"),
        ("frequency_mhz", "频率", "MHz"),
        ("bandwidth_mhz", "带宽", "MHz"),
    ):
        value = action.get(key)
        if value is not None:
            parts.append(f"{label}={value:g}{unit}")
    return "；".join(parts)


class DeployWorker(QThread):
    """后台执行部署链路，避免阻塞界面线程。"""

    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, requirement: str, with_behavior: bool, pure: bool):
        super().__init__()
        self.requirement = requirement
        self.with_behavior = with_behavior
        self.pure = pure

    def run(self) -> None:
        try:
            report = deploy(
                self.requirement,
                with_behavior=self.with_behavior,
                pure=self.pure,
            )
        except Exception as exc:  # noqa: BLE001 - GUI 需要把任意异常反馈给用户
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.succeeded.emit(report)


class MainWindow(QMainWindow):
    """AfsimLangGraph 首片桌面窗口。"""

    def __init__(self):
        super().__init__()
        self.worker: DeployWorker | None = None
        self.report: dict | None = None
        self.setWindowTitle("AfsimLangGraph")
        self.resize(920, 720)

        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        settings = get_settings()
        self.context_label = QLabel(
            f"模型：{settings.llm_model}    RAG：{settings.rag_backend}    "
            f"AFSIM：{settings.afsim_home}",
            central,
        )
        self.context_label.setStyleSheet("color: #64748b;")
        layout.addWidget(self.context_label)

        mode_row = QHBoxLayout()
        self.pure_checkbox = QCheckBox("纯净基础（P0：仅部署，不含行为）", central)
        self.pure_checkbox.setToolTip(
            "只允许纯部署；出现任何行为、近似能力或残差时直接失败。"
        )
        self.legacy_checkbox = QCheckBox("允许自由行为片段", central)
        self.legacy_checkbox.setToolTip(
            "遇到受控词库未覆盖的行为时，允许本地模型生成近似 edit platform 片段。"
        )
        mode_row.addWidget(self.pure_checkbox)
        mode_row.addWidget(self.legacy_checkbox)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        self.requirement_input = QPlainTextEdit(central)
        self.requirement_input.setObjectName("requirementInput")
        self.requirement_input.setPlaceholderText(
            "例如：红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机接近，仿真 120 秒"
        )
        self.requirement_input.setMinimumHeight(150)
        layout.addWidget(self.requirement_input)

        action_row = QHBoxLayout()
        self.send_button = QPushButton("生成", central)
        self.send_button.setObjectName("sendButton")
        self.clear_button = QPushButton("清空", central)
        action_row.addWidget(self.send_button)
        action_row.addWidget(self.clear_button)
        action_row.addStretch()
        layout.addLayout(action_row)

        self.progress = QProgressBar(central)
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.status_label = QLabel("就绪", central)
        self.status_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.status_label)

        self.result_tabs = QTabWidget(central)
        summary_tab = QWidget()
        summary_layout = QFormLayout(summary_tab)
        self.summary_labels: dict[str, QLabel] = {}
        for key, title in (
            ("status", "结论"),
            ("platforms", "平台数量"),
            ("schema", "Schema / 实体"),
            ("sides", "阵营"),
            ("mission", "mission"),
            ("evidence", "事件证据"),
            ("behavior", "战术行为"),
            ("purity", "纯净度"),
            ("residual", "语义残差"),
            ("attempts", "尝试轮数"),
            ("run_dir", "运行目录"),
            ("manifest", "manifest"),
        ):
            value = QLabel("—", summary_tab)
            value.setWordWrap(True)
            self.summary_labels[key] = value
            summary_layout.addRow(title, value)
        self.result_tabs.addTab(summary_tab, "摘要")

        self.checks_tree = QTreeWidget(central)
        self.checks_tree.setObjectName("checksTree")
        self.checks_tree.setHeaderLabels(["检查项", "结果", "详情"])
        self.checks_tree.setRootIsDecorated(False)
        self.checks_tree.header().stretchLastSection()
        self.result_tabs.addTab(self.checks_tree, "检查项")

        self.behavior_tree = QTreeWidget(central)
        self.behavior_tree.setObjectName("behaviorTree")
        self.behavior_tree.setHeaderLabels(["项目", "状态", "说明"])
        self.behavior_tree.setColumnWidth(0, 280)
        self.behavior_tree.setColumnWidth(1, 110)
        self.behavior_tree.header().stretchLastSection()
        self.result_tabs.addTab(self.behavior_tree, "战术行为")
        layout.addWidget(self.result_tabs)

        bottom_row = QHBoxLayout()
        self.open_dir_button = QPushButton("打开产物目录", central)
        self.open_dir_button.setEnabled(False)
        bottom_row.addWidget(self.open_dir_button)
        bottom_row.addStretch()
        layout.addLayout(bottom_row)

        self.send_button.clicked.connect(self._send)
        self.clear_button.clicked.connect(self._clear_input)
        self.open_dir_button.clicked.connect(self._open_run_dir)
        self.pure_checkbox.toggled.connect(self._on_pure_toggled)
        self.legacy_checkbox.toggled.connect(self._on_legacy_toggled)
        self._sync_controls()

    def _clear_input(self) -> None:
        self.requirement_input.clear()
        self.requirement_input.setFocus()
        self._set_status("就绪", "idle")

    def _on_pure_toggled(self, checked: bool) -> None:
        """纯净基础与自由片段互斥：勾选纯净时关闭自由片段。"""
        if checked:
            self.legacy_checkbox.setChecked(False)
        self._sync_controls()

    def _on_legacy_toggled(self, checked: bool) -> None:
        """自由片段与纯净基础互斥：勾选自由片段时关闭纯净基础。"""
        if checked:
            self.pure_checkbox.setChecked(False)
        self._sync_controls()

    def _sync_controls(self, busy: bool | None = None) -> None:
        """根据运行状态与互斥关系更新三个控制入口。"""
        if busy is None:
            busy = self.worker is not None and self.worker.isRunning()
        pure = self.pure_checkbox.isChecked()
        legacy = self.legacy_checkbox.isChecked()
        self.send_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.pure_checkbox.setEnabled(not busy and not legacy)
        self.legacy_checkbox.setEnabled(not busy and not pure)

    def _set_busy(self, busy: bool) -> None:
        self._sync_controls(busy)
        self.requirement_input.setReadOnly(busy)
        self.progress.setVisible(busy)

    def _set_status(self, text: str, level: str) -> None:
        colors = {
            "idle": "#334155",
            "running": "#2563eb",
            "passed": "#15803d",
            "approximated": "#a16207",
            "failed": "#b91c1c",
            "unsupported": "#c2410c",
        }
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"font-weight: bold; color: {colors.get(level, '#334155')};"
        )

    def _clear_result(self) -> None:
        self.report = None
        for label in self.summary_labels.values():
            label.setText("—")
        self.checks_tree.clear()
        self.behavior_tree.clear()
        self.open_dir_button.setEnabled(False)
        self.result_tabs.setCurrentIndex(0)

    def _send(self) -> None:
        requirement = self.requirement_input.toPlainText().strip()
        if not requirement:
            self._set_status("请先输入需求。", "failed")
            self.requirement_input.setFocus()
            return
        if self.worker is not None and self.worker.isRunning():
            return

        self._clear_result()
        self._set_busy(True)
        self._set_status("正在解析、渲染并仿真…", "running")
        self.worker = DeployWorker(
            requirement,
            self.legacy_checkbox.isChecked(),
            self.pure_checkbox.isChecked(),
        )
        self.worker.succeeded.connect(self._on_success)
        self.worker.failed.connect(self._on_failure)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_success(self, report: dict) -> None:
        self.report = report
        self._render_report(report)
        status = str(report.get("status", "failed"))
        level = (
            status
            if status in {"passed", "approximated", "failed", "unsupported"}
            else "failed"
        )
        self._set_status(f"完成：{status}", level)

    def _on_failure(self, message: str) -> None:
        self.report = None
        self.summary_labels["status"].setText("失败")
        self.summary_labels["status"].setStyleSheet("font-weight: bold; color: #b91c1c;")
        self._set_status(f"运行失败：{message}", "failed")

    def _on_finished(self) -> None:
        self._set_busy(False)
        self.worker = None

    def _render_report(self, report: dict) -> None:
        laydown = report.get("laydown") or {}
        platforms = laydown.get("platforms") or []
        sides = sorted({str(item.get("side")) for item in platforms if item.get("side")})
        mission = report.get("mission") or {}
        evidence = report.get("evidence") or {}
        behavior = report.get("behavior") or {}
        purity = report.get("purity") or {}
        laydown_summary = report.get("laydown_summary") or {}
        residual = report.get("behavior_residual") or {}
        run_dir_value = str(report.get("run_dir") or "")
        run_dir = Path(run_dir_value) if run_dir_value else None
        manifest = run_dir / "manifest.json" if run_dir else None
        evidence_parts = [
            f"{label} {evidence.get(key, 0)}"
            for key, label in (
                ("detections", "探测"),
                ("fires", "发射"),
                ("hits", "命中"),
                ("kills", "毁伤"),
                ("jammings", "干扰"),
                ("messages", "通信"),
            )
        ]
        purity_text = "未启用"
        if purity.get("enabled"):
            purity_text = "通过" if purity.get("pure") else "不通过"
            if purity.get("violations"):
                purity_text += f"（{len(purity['violations'])} 项违规）"
        values = {
            "status": str(report.get("status", "failed")),
            "platforms": str(len(platforms)),
            "schema": (
                f"v{laydown_summary.get('schema_version', '—')} / "
                f"编组 {laydown_summary.get('groups', 0)}、"
                f"网络 {laydown_summary.get('networks', 0)}、"
                f"区域 {laydown_summary.get('areas', 0)}、"
                f"任务 {laydown_summary.get('missions', 0)}"
            ),
            "sides": "、".join(sides) or "—",
            "mission": "通过" if mission.get("ok") else "失败",
            "evidence": "，".join(evidence_parts),
            "behavior": f"{behavior.get('mode', '未启用')} / {len(behavior.get('rules') or [])} 条规则",
            "purity": purity_text,
            "residual": f"{residual.get('unmapped', 0)} 条未映射",
            "attempts": str(report.get("attempts", 0)),
            "run_dir": run_dir_value or "—",
            "manifest": str(manifest) if manifest else "—",
        }
        for key, value in values.items():
            self.summary_labels[key].setText(value)
        status = values["status"]
        color = {
            "passed": "#15803d",
            "approximated": "#a16207",
            "failed": "#b91c1c",
            "unsupported": "#c2410c",
        }.get(
            status, "#b91c1c"
        )
        self.summary_labels["status"].setStyleSheet(f"font-weight: bold; color: {color};")

        self.checks_tree.clear()
        for check in report.get("checks") or []:
            ok = bool(check.get("ok"))
            warning = check.get("severity") == "warning"
            item = QTreeWidgetItem(
                [
                    str(check.get("name", "")),
                    "警告" if warning else ("通过" if ok else "失败"),
                    str(check.get("detail", "")),
                ]
            )
            # 警示色只用于“显式告警”：它不阻断通过，但必须让人看见
            color = "#b45309" if warning else ("#15803d" if ok else "#b91c1c")
            item.setForeground(1, QColor(color))
            self.checks_tree.addTopLevelItem(item)
        self._render_behaviors(report)
        self.open_dir_button.setEnabled(run_dir is not None and run_dir.is_dir())

    def _add_behavior_item(
        self,
        parent: QTreeWidgetItem | None,
        name: str,
        status: str,
        detail: str,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem([name, status, detail])
        colors = {
            "passed": "#15803d",
            "exact": "#15803d",
            "通过": "#15803d",
            "approximated": "#a16207",
            "近似": "#a16207",
            "unsupported": "#c2410c",
            "未开放": "#c2410c",
            "failed": "#b91c1c",
            "失败": "#b91c1c",
        }
        color = colors.get(status, "#475569")
        item.setForeground(1, QColor(color))
        if parent is None:
            self.behavior_tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        return item

    def _render_behaviors(self, report: dict) -> None:
        self.behavior_tree.clear()
        behavior = report.get("behavior") or {}
        residual = report.get("behavior_residual") or {}
        mode = str(behavior.get("mode") or "未启用")
        resolution = str(behavior.get("resolution") or "")
        edited = behavior.get("edited_platforms") or []
        channel_status = resolution if mode == "legacy" and resolution else mode
        channel_detail = (
            "编辑平台：" + "、".join(edited) if edited else "没有平台级行为片段"
        )
        if mode == "legacy":
            channel_detail += "；自由片段仅为近似兜底"
        channel = self._add_behavior_item(
            None,
            "行为通道",
            channel_status,
            channel_detail,
        )
        channel.setExpanded(True)

        for rule in behavior.get("rules") or []:
            rule_id = str(rule.get("id") or "未命名规则")
            resolution = str(rule.get("resolution") or "exact")
            rule_item = self._add_behavior_item(
                channel,
                rule_id,
                resolution,
                str(rule.get("source_quote") or ""),
            )
            self._add_behavior_item(
                rule_item, "执行者", "信息", _format_selector(rule.get("actor"))
            )
            self._add_behavior_item(
                rule_item, "触发条件", "信息", _format_trigger(rule.get("trigger"))
            )
            initial = rule.get("initial_state") or []
            if initial:
                self._add_behavior_item(
                    rule_item, "初始状态", "信息", "、".join(initial)
                )
            for action in rule.get("actions") or []:
                self._add_behavior_item(
                    rule_item, "动作", "信息", _format_action(action)
                )
            note = rule.get("approximation_note")
            if resolution == "approximated":
                self._add_behavior_item(
                    rule_item,
                    "近似说明",
                    "approximated",
                    str(note or "该规则未提供近似说明"),
                )

        profiles = behavior.get("altitude_profiles") or []
        if profiles:
            profile_group = self._add_behavior_item(
                channel, "高度剖面", "信息", f"{len(profiles)} 个平台声明"
            )
            for profile in profiles:
                note = (
                    "无 DTED 地形数据，不含真实地形遮蔽"
                    if profile.get("profile") == "low"
                    else "按声明剖面渲染"
                )
                self._add_behavior_item(
                    profile_group,
                    str(profile.get("platform") or ""),
                    "approximated" if profile.get("profile") == "low" else "信息",
                    f"{profile.get('profile')}；{note}",
                )

        expansions = behavior.get("macro_expansions") or []
        if expansions:
            expansion_group = self._add_behavior_item(
                channel, "宏展开", "信息", f"{len(expansions)} 条"
            )
            for expansion in expansions:
                status = str(expansion.get("resolution") or "信息")
                detail = (
                    f"tier={expansion.get('tier')}；"
                    f"actions={' → '.join(_ACTION_LABELS.get(str(op), str(op)) for op in expansion.get('actions') or [])}"
                )
                if expansion.get("approximation_note"):
                    detail += f"；{expansion['approximation_note']}"
                parameters = expansion.get("parameters") or {}
                if parameters.get("bandwidth_mhz") is not None:
                    detail += (
                        f"；带宽={parameters['bandwidth_mhz']:g} MHz"
                        f"（{parameters.get('bandwidth_source') or '来源未知'}）"
                    )
                if parameters.get("frequency_source"):
                    detail += f"；频率来源={parameters['frequency_source']}"
                self._add_behavior_item(
                    expansion_group,
                    str(expansion.get("macro_key") or expansion.get("rule_id") or ""),
                    status,
                    detail,
                )

        unmapped: dict[str, str] = {}
        for item in behavior.get("unmapped") or []:
            quote = str(item.get("source_quote") or "")
            unmapped[quote] = str(item.get("reason") or "未映射行为")
        for clause in residual.get("clauses") or []:
            if clause.get("kind") == "behavior" and not clause.get("consumed"):
                text = str(clause.get("text") or "")
                unmapped.setdefault(text, "子句级残差审计未覆盖")
        residual_group = self._add_behavior_item(
            channel,
            "未映射残差",
            "失败" if unmapped else "通过",
            f"{len(unmapped)} 条",
        )
        for quote, reason in unmapped.items():
            self._add_behavior_item(
                residual_group, quote, "unsupported", reason
            )

        behavior_checks = [
            check
            for check in report.get("checks") or []
            if str(check.get("name") or "").startswith("行为")
        ]
        if behavior_checks:
            evidence_group = self._add_behavior_item(
                channel, "因果验收", "信息", f"{len(behavior_checks)} 项"
            )
            for check in behavior_checks:
                self._add_behavior_item(
                    evidence_group,
                    str(check.get("name") or ""),
                    "通过" if check.get("ok") else "失败",
                    str(check.get("detail") or ""),
                )

        capabilities = report.get("capabilities") or {}
        capability_items = capabilities.get("items") or []
        if capability_items:
            capability_group = self._add_behavior_item(
                channel, "能力边界", "信息", f"{len(capability_items)} 项"
            )
            for item in capability_items:
                self._add_behavior_item(
                    capability_group,
                    str(item.get("category") or ""),
                    str(item.get("status") or "信息"),
                    f"{item.get('text')}：{item.get('reason')}",
                )

        gate_group = self._add_behavior_item(
            None, "第 3 梯队准入门禁", "分级", "仅已过探针且明确准入的能力开放"
        )
        gate_group.setExpanded(True)
        gate_labels = {
            "dynamic_sead_jamming": "动态 SEAD",
            "cooperative_engagement": "A射B导",
        }
        for key, reason in TIER3_GATES.items():
            opened = key == "dynamic_sead_jamming"
            self._add_behavior_item(
                gate_group,
                f"{gate_labels[key]}（{key}）",
                "approximated" if opened else "unsupported",
                reason + ("；已准入" if opened else "；当前未开放"),
            )

    def _open_run_dir(self) -> None:
        if self.report is None:
            return
        run_dir_value = str(self.report.get("run_dir") or "")
        run_dir = Path(run_dir_value) if run_dir_value else None
        if run_dir is not None and run_dir.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(run_dir.resolve())))

    def closeEvent(self, event) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "任务运行中", "请等待当前任务完成后再关闭窗口。")
            event.ignore()
            return
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    """启动桌面界面。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(argv or sys.argv)
    app.setApplicationName("AfsimLangGraph")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
