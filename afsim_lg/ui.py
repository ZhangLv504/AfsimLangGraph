"""PySide6 桌面界面：输入需求并复用现有部署链路。"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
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
from afsim_lg.laydown.build import deploy


class DeployWorker(QThread):
    """后台执行部署链路，避免阻塞界面线程。"""

    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, requirement: str, with_behavior: bool):
        super().__init__()
        self.requirement = requirement
        self.with_behavior = with_behavior

    def run(self) -> None:
        try:
            report = deploy(self.requirement, with_behavior=self.with_behavior)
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
        self.deploy_button = QPushButton("部署态", central)
        self.behavior_button = QPushButton("部署态 + 行为片段", central)
        self.deploy_button.setCheckable(True)
        self.behavior_button.setCheckable(True)
        self.deploy_button.setChecked(True)
        self.mode_group = QButtonGroup(central)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.deploy_button)
        self.mode_group.addButton(self.behavior_button)
        mode_row.addWidget(self.deploy_button)
        mode_row.addWidget(self.behavior_button)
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
        self.send_button = QPushButton("发送", central)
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
            ("sides", "阵营"),
            ("mission", "mission"),
            ("evidence", "事件证据"),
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

    def _clear_input(self) -> None:
        self.requirement_input.clear()
        self.requirement_input.setFocus()
        self._set_status("就绪", "idle")

    def _set_busy(self, busy: bool) -> None:
        self.send_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.deploy_button.setEnabled(not busy)
        self.behavior_button.setEnabled(not busy)
        self.requirement_input.setReadOnly(busy)
        self.progress.setVisible(busy)

    def _set_status(self, text: str, level: str) -> None:
        colors = {
            "idle": "#334155",
            "running": "#2563eb",
            "passed": "#15803d",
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
        self.worker = DeployWorker(requirement, self.behavior_button.isChecked())
        self.worker.succeeded.connect(self._on_success)
        self.worker.failed.connect(self._on_failure)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_success(self, report: dict) -> None:
        self.report = report
        self._render_report(report)
        status = str(report.get("status", "failed"))
        level = status if status in {"passed", "failed", "unsupported"} else "failed"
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
        values = {
            "status": str(report.get("status", "failed")),
            "platforms": str(len(platforms)),
            "sides": "、".join(sides) or "—",
            "mission": "通过" if mission.get("ok") else "失败",
            "evidence": "，".join(evidence_parts),
            "attempts": str(report.get("attempts", 0)),
            "run_dir": run_dir_value or "—",
            "manifest": str(manifest) if manifest else "—",
        }
        for key, value in values.items():
            self.summary_labels[key].setText(value)
        status = values["status"]
        color = {"passed": "#15803d", "failed": "#b91c1c", "unsupported": "#c2410c"}.get(
            status, "#b91c1c"
        )
        self.summary_labels["status"].setStyleSheet(f"font-weight: bold; color: {color};")

        self.checks_tree.clear()
        for check in report.get("checks") or []:
            ok = bool(check.get("ok"))
            item = QTreeWidgetItem(
                [
                    str(check.get("name", "")),
                    "通过" if ok else "失败",
                    str(check.get("detail", "")),
                ]
            )
            item.setForeground(1, QColor("#15803d" if ok else "#b91c1c"))
            self.checks_tree.addTopLevelItem(item)
        self.open_dir_button.setEnabled(run_dir is not None and run_dir.is_dir())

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
