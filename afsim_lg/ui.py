"""PySide6 桌面界面：需求 → 想定工作台。

界面只做三件事：调度既有链路（自动 / 部署态 / 三层蓝图 / 资产库）、只读展示
报告、把代码里的权威表（角色、资产库、战术门禁）转成可浏览视图。生成与验收
口径仍由 `afsim_lg` 现有模块决定，GUI 不复制任何业务判断。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from afsim_lg import ui_data
from afsim_lg.config import get_settings
from afsim_lg.laydown.build import deploy
from afsim_lg.wizard_view import write_view as write_wizard_view


class DeployWorker(QThread):
    """后台执行生成链路，避免阻塞界面线程。"""

    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        requirement: str,
        mode: str = "laydown",
        output_format: str = "single",
        *,
        fallback_to_laydown: bool = True,
        customer_path: str | None = None,
    ) -> None:
        super().__init__()
        self.requirement = requirement
        self.mode = mode
        self.output_format = output_format
        self.fallback_to_laydown = fallback_to_laydown
        self.customer_path = customer_path

    def run(self) -> None:
        try:
            report = deploy(
                self.requirement,
                mode=self.mode,
                output_format=self.output_format,
                customer_path=(
                    self.customer_path if self.output_format == "blueprint" else None
                ),
                fallback_to_laydown=self.fallback_to_laydown,
            )
        except Exception as exc:  # noqa: BLE001 - GUI 需要把任意异常反馈给用户
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.succeeded.emit(report)


class AssetWorker(QThread):
    """统一资产库 → 部署态基线（不调模型、不跑 mission）。"""

    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, keys: tuple[str, ...], side: str, duration_sec: float) -> None:
        super().__init__()
        self.keys = keys
        self.side = side
        self.duration_sec = duration_sec

    def run(self) -> None:
        try:
            from afsim_lg.assets.catalog import PlatformCatalog
            from afsim_lg.assets.render_bridge import build_asset_scenario, select_profiles

            catalog = PlatformCatalog.load()
            profiles, issues, matches = select_profiles(catalog, ids=self.keys)
            if not profiles:
                detail = "；".join(
                    f"{item.query}（{item.kind}）" for item in issues
                ) or "没有选中资产"
                raise ValueError(f"资产无法唯一解析：{detail}")
            build = build_asset_scenario(
                profiles,
                side=self.side,
                duration_sec=self.duration_sec,
                queries=matches,
            )
            out_dir = get_settings().runs_dir / f"asset-{time.strftime('%Y%m%d-%H%M%S')}"
            written = build.write(out_dir)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.succeeded.emit(
            {
                "out_dir": str(out_dir),
                "files": written,
                "report": build.report,
                "laydown": build.laydown.model_dump(),
                "issues": [item.as_dict() for item in issues],
            }
        )


def launch_wizard(main_txt: Path, workdir: Path, wizard: Path) -> None:
    """在工作目录内启动 AFSIM Wizard 打开想定，不阻塞 GUI。

    官方用法为 `wizard.exe <file>.txt`，并要求先切到想定目录再启动，否则
    `main.txt` 里的相对路径（例如 `output/`）会解析到调用方目录。
    """
    subprocess.Popen(
        [str(wizard), str(main_txt)],
        cwd=str(workdir),
        close_fds=True,
    )


class MainWindow(QMainWindow):
    """想定工作台：链路选择、报告浏览、资产库与历史运行。"""

    def __init__(self) -> None:
        super().__init__()
        self.worker: DeployWorker | None = None
        self.asset_worker: AssetWorker | None = None
        self.report: dict | None = None
        self._asset_rows: list[dict] = []
        self._asset_loaded = False
        self._recent_rows: list[dict] = []
        self._asset_out_dir: str | None = None
        self._started_at: float | None = None
        self.setWindowTitle("AfsimLangGraph 想定工作台")
        self.resize(1180, 860)

        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        settings = get_settings()
        self.context_label = QLabel(
            f"模型：{settings.llm_model}    RAG：{settings.rag_backend}    "
            f"AFSIM：{settings.afsim_home}    角色：{ui_data.role_count()}",
            central,
        )
        self.context_label.setStyleSheet("color: #64748b;")
        layout.addWidget(self.context_label)

        layout.addWidget(self._build_options(central))
        layout.addWidget(self._build_recent_row(central))

        self.requirement_input = QPlainTextEdit(central)
        self.requirement_input.setObjectName("requirementInput")
        self.requirement_input.setPlaceholderText(
            "例如：红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机接近，仿真 120 秒"
        )
        self.requirement_input.setMinimumHeight(120)
        layout.addWidget(self.requirement_input)

        layout.addLayout(self._build_action_row(central))

        self.progress = QProgressBar(central)
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.status_label = QLabel("就绪", central)
        self.status_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.status_label)

        self.result_tabs = QTabWidget(central)
        self.result_tabs.addTab(self._build_summary_tab(), "摘要")
        self.result_tabs.addTab(self._build_checks_tab(), "检查项")
        self.result_tabs.addTab(self._build_capability_tab(), "能力边界")
        self.result_tabs.addTab(self._build_behavior_tab(), "战术行为")
        self.result_tabs.addTab(self._build_decision_tab(), "决策留痕")
        self.result_tabs.addTab(self._build_asset_tab(), "资产与装备")
        self.result_tabs.addTab(self._build_raw_tab(), "原始报告")
        self.result_tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.result_tabs)

        self.send_button.clicked.connect(self._send)
        self.clear_button.clicked.connect(self._clear_input)
        self.open_dir_button.clicked.connect(self._open_run_dir)
        self.open_main_button.clicked.connect(self._open_main)
        self.open_manifest_button.clicked.connect(self._open_manifest)
        self.open_events_button.clicked.connect(self._open_events)
        self.open_wizard_button.clicked.connect(self._open_wizard)
        self.mode_group.buttonToggled.connect(self._on_option_changed)
        self.format_group.buttonToggled.connect(self._on_option_changed)
        self.customer_button.clicked.connect(self._choose_customer)
        self.refresh_runs_button.clicked.connect(self._refresh_recent)
        self.load_run_button.clicked.connect(self._load_recent)
        self.asset_search.textChanged.connect(self._fill_asset_table)
        self.asset_build_button.clicked.connect(self._build_assets)
        self.open_asset_dir_button.clicked.connect(self._open_asset_dir)
        self.copy_report_button.clicked.connect(self._copy_report)

        self._refresh_recent()
        self._sync_controls()

    # ------------------------------------------------------------------ 构建界面

    def _build_options(self, parent: QWidget) -> QGroupBox:
        box = QGroupBox("生成模式与输出格式", parent)
        grid = QGridLayout(box)

        self.laydown_radio = QRadioButton("纯态势必达（laydown）", box)
        self.laydown_radio.setObjectName("modeLaydownRadio")
        self.laydown_radio.setChecked(True)
        self.laydown_radio.setToolTip(
            "必达输出基础态势工程；输入中的战术行为描述按规则略过并在降级说明披露。"
        )
        self.tactic_radio = QRadioButton("战术行为（tactic）", box)
        self.tactic_radio.setObjectName("modeTacticRadio")
        self.tactic_radio.setToolTip(
            "在纯态势底座之上分级生成战术行为脚本（L1 宏 → L2 原子积木 → L3 自由脚本）。"
        )
        self.mode_group = QButtonGroup(box)
        self.mode_group.addButton(self.laydown_radio)
        self.mode_group.addButton(self.tactic_radio)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.addWidget(self.laydown_radio)
        mode_row.addWidget(self.tactic_radio)
        mode_row.addStretch()

        self.single_radio = QRadioButton("单文件（single）", box)
        self.single_radio.setObjectName("formatSingleRadio")
        self.single_radio.setChecked(True)
        self.blueprint_radio = QRadioButton("三层蓝图（blueprint）", box)
        self.blueprint_radio.setObjectName("formatBlueprintRadio")
        self.format_group = QButtonGroup(box)
        self.format_group.addButton(self.single_radio)
        self.format_group.addButton(self.blueprint_radio)

        format_row = QHBoxLayout()
        format_row.setContentsMargins(0, 0, 0, 0)
        format_row.addWidget(self.single_radio)
        format_row.addWidget(self.blueprint_radio)
        format_row.addStretch()

        self.fallback_checkbox = QCheckBox("行为失败时保底纯态势", box)
        self.fallback_checkbox.setObjectName("fallbackCheckbox")
        self.fallback_checkbox.setChecked(True)
        self.fallback_checkbox.setToolTip(
            "战术行为模式失败时从原始纯态势底座重新装配并验证交付；取消勾选为严格模式。"
        )

        self.customer_input = QLineEdit(box)
        self.customer_input.setObjectName("customerInput")
        self.customer_input.setPlaceholderText("客户组件覆盖表 JSON（仅三层蓝图可用，可留空）")
        self.customer_button = QPushButton("选择…", box)
        self.customer_hint = QLabel("三层蓝图可由客户文件接管组件槽位，平台槽位名保持不变", box)
        self.customer_hint.setStyleSheet("color: #94a3b8;")

        grid.addWidget(QLabel("生成模式", box), 0, 0)
        grid.addLayout(mode_row, 0, 1, 1, 2)
        grid.addWidget(self.fallback_checkbox, 0, 3)
        grid.addWidget(QLabel("输出格式", box), 1, 0)
        grid.addLayout(format_row, 1, 1, 1, 3)
        grid.addWidget(QLabel("客户覆盖", box), 2, 0)
        grid.addWidget(self.customer_input, 2, 1, 1, 2)
        grid.addWidget(self.customer_button, 2, 3)
        grid.addWidget(self.customer_hint, 3, 1, 1, 3)
        grid.setColumnStretch(1, 1)
        return box

    def _build_recent_row(self, parent: QWidget) -> QWidget:
        row = QWidget(parent)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("最近运行", row))
        self.recent_combo = QComboBox(row)
        self.recent_combo.setMinimumWidth(420)
        layout.addWidget(self.recent_combo, 1)
        self.refresh_runs_button = QPushButton("刷新", row)
        self.load_run_button = QPushButton("载入", row)
        layout.addWidget(self.refresh_runs_button)
        layout.addWidget(self.load_run_button)
        return row

    def _build_action_row(self, parent: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        self.send_button = QPushButton("生成", parent)
        self.send_button.setObjectName("sendButton")
        self.clear_button = QPushButton("清空", parent)
        self.open_dir_button = QPushButton("打开产物目录", parent)
        self.open_dir_button.setEnabled(False)
        self.open_main_button = QPushButton("main.txt", parent)
        self.open_main_button.setEnabled(False)
        self.open_manifest_button = QPushButton("manifest.json", parent)
        self.open_manifest_button.setEnabled(False)
        self.open_events_button = QPushButton("events.evt", parent)
        self.open_events_button.setEnabled(False)
        self.open_wizard_button = QPushButton("Wizard 打开", parent)
        self.open_wizard_button.setObjectName("openWizardButton")
        self.open_wizard_button.setToolTip(
            "用 AFSIM Wizard 打开本次生成的 main.txt（工作目录设为 run 目录）"
        )
        self.open_wizard_button.setEnabled(False)
        row.addWidget(self.send_button)
        row.addWidget(self.clear_button)
        row.addStretch()
        row.addWidget(self.open_dir_button)
        row.addWidget(self.open_main_button)
        row.addWidget(self.open_manifest_button)
        row.addWidget(self.open_events_button)
        row.addWidget(self.open_wizard_button)
        return row

    def _build_summary_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        self.summary_labels: dict[str, QLabel] = {}
        for key, title in (
            ("status", "结论"),
            ("deliverable", "可交付"),
            ("mode_format", "模式 / 格式"),
            ("platforms", "平台数量"),
            ("schema", "Schema / 实体"),
            ("sides", "阵营"),
            ("mission", "mission"),
            ("evidence", "事件证据"),
            ("behavior", "战术行为"),
            ("degradations", "降级说明"),
            ("residual", "语义残差"),
            ("attempts", "尝试轮数"),
            ("capabilities", "能力边界"),
            ("warnings", "显式告警"),
            ("fallbacks", "默认兜底"),
            ("issues", "问题码"),
            ("run_dir", "运行目录"),
            ("manifest", "manifest"),
        ):
            value = QLabel("—", tab)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.summary_labels[key] = value
            form.addRow(title, value)
        return tab

    def _build_checks_tab(self) -> QWidget:
        self.checks_tree = QTreeWidget()
        self.checks_tree.setObjectName("checksTree")
        self.checks_tree.setHeaderLabels(["检查项", "结果", "详情"])
        self.checks_tree.setRootIsDecorated(False)
        self.checks_tree.header().stretchLastSection()
        return self.checks_tree

    def _build_capability_tab(self) -> QWidget:
        self.capability_tree = QTreeWidget()
        self.capability_tree.setObjectName("capabilityTree")
        self.capability_tree.setHeaderLabels(["状态", "类别", "说明", "阻断"])
        self.capability_tree.setRootIsDecorated(False)
        self.capability_tree.header().stretchLastSection()
        return self.capability_tree

    def _build_behavior_tab(self) -> QWidget:
        self.behavior_tree = QTreeWidget()
        self.behavior_tree.setObjectName("behaviorTree")
        self.behavior_tree.setHeaderLabels(["项目", "状态", "说明"])
        self.behavior_tree.setColumnWidth(0, 300)
        self.behavior_tree.setColumnWidth(1, 120)
        self.behavior_tree.header().stretchLastSection()
        return self.behavior_tree

    def _build_decision_tab(self) -> QWidget:
        self.decision_tree = QTreeWidget()
        self.decision_tree.setObjectName("decisionTree")
        self.decision_tree.setHeaderLabels(["归一化 Pass", "类型", "说明"])
        self.decision_tree.setColumnWidth(0, 220)
        self.decision_tree.setColumnWidth(1, 100)
        self.decision_tree.header().stretchLastSection()
        return self.decision_tree

    def _build_asset_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        header = QHBoxLayout()
        self.asset_summary_label = QLabel("—", tab)
        self.asset_summary_label.setWordWrap(True)
        header.addWidget(self.asset_summary_label, 1)
        layout.addLayout(header)

        search_row = QHBoxLayout()
        self.asset_search = QLineEdit(tab)
        self.asset_search.setPlaceholderText("搜索主键 / 名称 / 角色 / 域 / 装备")
        search_row.addWidget(QLabel("过滤", tab))
        search_row.addWidget(self.asset_search, 1)
        layout.addLayout(search_row)

        splitter = QSplitter(Qt.Vertical, tab)

        self.asset_table = QTableWidget(0, 7, splitter)
        self.asset_table.setObjectName("assetTable")
        self.asset_table.setHorizontalHeaderLabels(
            ["主键", "名称", "等级", "域", "角色", "装备", "传感器"]
        )
        self.asset_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.asset_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.asset_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.asset_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.asset_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        splitter.addWidget(self.asset_table)

        run_panel = QWidget(splitter)
        run_layout = QVBoxLayout(run_panel)
        run_layout.setContentsMargins(0, 0, 0, 0)
        self.asset_run_tree = QTreeWidget(run_panel)
        self.asset_run_tree.setObjectName("assetRunTree")
        self.asset_run_tree.setHeaderLabels(
            ["本次平台", "阵营 / 角色", "型号 / asset_key", "装备 / 航点"]
        )
        self.asset_run_tree.header().stretchLastSection()
        run_layout.addWidget(self.asset_run_tree)

        self.fallback_label = QLabel("默认兜底：—", run_panel)
        self.fallback_label.setWordWrap(True)
        run_layout.addWidget(self.fallback_label)
        splitter.addWidget(run_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        build_row = QHBoxLayout()
        self.asset_side_combo = QComboBox(tab)
        for side in ("blue", "red", "green", "white"):
            self.asset_side_combo.addItem(ui_data.side_label(side), side)
        self.asset_duration = QDoubleSpinBox(tab)
        self.asset_duration.setRange(10.0, 86400.0)
        self.asset_duration.setValue(300.0)
        self.asset_duration.setSuffix(" s")
        self.asset_build_button = QPushButton("用选中资产生成基线", tab)
        self.open_asset_dir_button = QPushButton("打开基线目录", tab)
        self.open_asset_dir_button.setEnabled(False)
        self.asset_result_label = QLabel("选中若干资产后可直达 main.txt（不调模型）", tab)
        self.asset_result_label.setStyleSheet("color: #64748b;")
        build_row.addWidget(QLabel("阵营", tab))
        build_row.addWidget(self.asset_side_combo)
        build_row.addWidget(QLabel("时长", tab))
        build_row.addWidget(self.asset_duration)
        build_row.addWidget(self.asset_build_button)
        build_row.addWidget(self.open_asset_dir_button)
        build_row.addWidget(self.asset_result_label, 1)
        layout.addLayout(build_row)
        return tab

    def _build_raw_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        row = QHBoxLayout()
        self.copy_report_button = QPushButton("复制报告 JSON", tab)
        row.addWidget(self.copy_report_button)
        row.addStretch()
        layout.addLayout(row)
        self.raw_report_view = QPlainTextEdit(tab)
        self.raw_report_view.setObjectName("rawReportView")
        self.raw_report_view.setReadOnly(True)
        layout.addWidget(self.raw_report_view, 1)
        return tab

    # ------------------------------------------------------------------ 控制状态

    def _current_mode(self) -> str:
        return "tactic" if self.tactic_radio.isChecked() else "laydown"

    def _current_format(self) -> str:
        return "blueprint" if self.blueprint_radio.isChecked() else "single"

    def _clear_input(self) -> None:
        self.requirement_input.clear()
        self.requirement_input.setFocus()
        self._set_status("就绪", "idle")

    def _on_option_changed(self, *_args) -> None:
        """模式或格式切换后刷新可用选项，不改变运行忙状态。"""
        self._sync_controls()

    def _sync_controls(self, busy: bool | None = None) -> None:
        if busy is None:
            busy = bool(
                (self.worker is not None and self.worker.isRunning())
                or (self.asset_worker is not None and self.asset_worker.isRunning())
            )
        mode = self._current_mode()
        output_format = self._current_format()
        self.send_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.laydown_radio.setEnabled(not busy)
        self.tactic_radio.setEnabled(not busy)
        self.single_radio.setEnabled(not busy)
        self.blueprint_radio.setEnabled(not busy)
        self.fallback_checkbox.setEnabled(not busy and mode == "tactic")
        blueprint = output_format == "blueprint"
        self.customer_input.setEnabled(not busy and blueprint)
        self.customer_button.setEnabled(not busy and blueprint)
        self.asset_build_button.setEnabled(
            not busy and self.asset_table.selectionModel() is not None
        )

    def _set_busy(self, busy: bool) -> None:
        self._sync_controls(busy)
        self.requirement_input.setReadOnly(busy)
        self.progress.setVisible(busy)

    def _set_status(self, text: str, level: str) -> None:
        colors = {
            "idle": "#334155",
            "running": "#2563eb",
            "passed": ui_data.status_color("passed"),
            "degraded": ui_data.status_color("degraded"),
            "approximated": ui_data.status_color("approximated"),
            "failed": ui_data.status_color("failed"),
            "unsupported": ui_data.status_color("unsupported"),
        }
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"font-weight: bold; color: {colors.get(level, '#334155')};"
        )

    def _choose_customer(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择客户组件覆盖表", str(get_settings().project_root), "JSON (*.json)"
        )
        if path:
            self.customer_input.setText(path)

    def _clear_result(self) -> None:
        self.report = None
        for label in self.summary_labels.values():
            label.setText("—")
        self.checks_tree.clear()
        self.capability_tree.clear()
        self.behavior_tree.clear()
        self.decision_tree.clear()
        self.asset_run_tree.clear()
        self.raw_report_view.clear()
        for button in (
            self.open_dir_button,
            self.open_main_button,
            self.open_manifest_button,
            self.open_events_button,
            self.open_wizard_button,
        ):
            button.setEnabled(False)
        self.result_tabs.setCurrentIndex(0)

    # ------------------------------------------------------------------ 生成链路

    def _send(self) -> None:
        requirement = self.requirement_input.toPlainText().strip()
        if not requirement:
            self._set_status("请先输入需求。", "failed")
            self.requirement_input.setFocus()
            return
        if self.worker is not None and self.worker.isRunning():
            return

        mode = self._current_mode()
        output_format = self._current_format()
        customer_path = (
            self.customer_input.text().strip() or None
            if output_format == "blueprint"
            else None
        )
        if customer_path is not None and not Path(customer_path).is_absolute():
            customer_path = str(get_settings().project_root / customer_path)

        self._clear_result()
        self._set_busy(True)
        self._started_at = time.monotonic()
        mode_text = ui_data.mode_label(mode)
        format_text = ui_data.format_label(output_format)
        self._set_status(f"{mode_text} × {format_text}：正在解析、渲染并仿真…", "running")
        self.worker = DeployWorker(
            requirement,
            mode=mode,
            output_format=output_format,
            fallback_to_laydown=self.fallback_checkbox.isChecked(),
            customer_path=customer_path,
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
            if status in {"passed", "degraded", "approximated", "failed", "unsupported"}
            else "failed"
        )
        elapsed = self._elapsed()
        self._set_status(f"完成：{status}（{elapsed}）", level)
        self._refresh_recent()

    def _on_failure(self, message: str) -> None:
        self.report = None
        self.summary_labels["status"].setText("失败")
        self.summary_labels["status"].setStyleSheet(
            f"font-weight: bold; color: {ui_data.status_color('failed')};"
        )
        self._set_status(f"运行失败：{message}", "failed")

    def _on_finished(self) -> None:
        self._set_busy(False)
        self.worker = None

    def _elapsed(self) -> str:
        if self._started_at is None:
            return ""
        return f"{time.monotonic() - self._started_at:.1f}s"

    # ------------------------------------------------------------------ 报告渲染

    def _render_report(self, report: dict) -> None:
        report = report or {}
        # 渲染与“当前报告”保持同一份：Wizard / 打开产物等按钮依赖它定位 run_dir
        self.report = report
        laydown = report.get("laydown") or {}
        platforms = laydown.get("platforms") or []
        sides = sorted(
            {str(item.get("side")) for item in platforms if item.get("side")},
            key=ui_data.side_sort_key,
        )
        mission = report.get("mission") or {}
        evidence = report.get("evidence") or {}
        behavior = report.get("behavior") or {}
        laydown_summary = report.get("laydown_summary") or {}
        residual = report.get("behavior_residual") or {}
        run_dir_value = str(report.get("run_dir") or "")
        run_dir = Path(run_dir_value) if run_dir_value else None
        manifest = run_dir / "manifest.json" if run_dir else None

        capabilities = report.get("capabilities") or {}
        warnings = ui_data.warning_rows(report)
        fallbacks = ui_data.collect_fallbacks(report)
        issues = ui_data.issue_rows(report)
        degradations = ui_data.degradation_rows(report)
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
        status_text = str(report.get("status", "failed"))
        if "deliverable" in report:
            deliverable = bool(report.get("deliverable"))
        else:
            deliverable = bool(
                mission.get("ok") and status_text in {"passed", "degraded", "approximated"}
            )
        raw_mode = report.get("mode")
        if not raw_mode:
            if report.get("purity"):
                raw_mode = "pure"
            elif behavior.get("mode") == "legacy":
                raw_mode = "legacy"
            elif behavior.get("mode"):
                raw_mode = "tactic"
            else:
                raw_mode = "laydown"
        raw_format = report.get("format") or report.get("chain") or "single"
        mode_format_text = (
            f"{ui_data.mode_label(raw_mode)} × {ui_data.format_label(raw_format)}"
        )
        if report.get("chain") == "asset":
            mode_format_text = ui_data.format_label("asset")
        if degradations:
            degradation_text = f"{len(degradations)} 项（{degradations[0]['detail']}）"
        elif isinstance(report.get("purity"), dict) and report["purity"].get("enabled"):
            legacy_purity = report["purity"]
            degradation_text = "历史纯净度记录：" + (
                "通过" if legacy_purity.get("pure") else "不通过"
            )
        else:
            degradation_text = "无"
        layer_text = str(report.get("behavior_layer") or "")
        behavior_text = (
            f"{layer_text or behavior.get('mode', '未启用')} / "
            f"{len(behavior.get('rules') or [])} 条规则"
        )
        if report.get("chain") == "asset":
            behavior_text = "资产基线（无行为层）"
        values = {
            "status": status_text,
            "deliverable": "是" if deliverable else "否",
            "mode_format": mode_format_text,
            "platforms": str(len(platforms)),
            "schema": (
                f"v{laydown_summary.get('schema_version', '—')} / "
                f"编组 {laydown_summary.get('groups', 0)}、"
                f"网络 {laydown_summary.get('networks', 0)}、"
                f"区域 {laydown_summary.get('areas', 0)}、"
                f"任务 {laydown_summary.get('missions', 0)}"
            ),
            "sides": "、".join(ui_data.side_label(side) for side in sides) or "—",
            "mission": "通过" if mission.get("ok") else "失败",
            "evidence": "，".join(evidence_parts),
            "behavior": behavior_text,
            "degradations": degradation_text,
            "residual": f"{residual.get('unmapped', 0)} 条未映射",
            "attempts": str(report.get("attempts", 0)),
            "capabilities": (
                f"不支持 {capabilities.get('unsupported', 0)} / "
                f"近似 {capabilities.get('approximated', 0)} / "
                f"共 {len(capabilities.get('items') or [])} 项"
            ),
            "warnings": f"{len(warnings)} 条" if warnings else "无",
            "fallbacks": f"{len(fallbacks)} 条" if fallbacks else "无",
            "issues": f"{len(issues)} 条" if issues else "无",
            "run_dir": run_dir_value or "—",
            "manifest": str(manifest) if manifest else "—",
        }
        for key, value in values.items():
            self.summary_labels[key].setText(value)
        self.summary_labels["status"].setStyleSheet(
            f"font-weight: bold; color: {ui_data.status_color(values['status'])};"
        )

        self._render_checks(report)
        self._render_capabilities(report)
        self._render_behaviors(report)
        self._render_decisions(report)
        self._render_assets(report)
        self.raw_report_view.setPlainText(ui_data.report_json(report))

        has_dir = run_dir is not None and run_dir.is_dir()
        has_main = bool(has_dir and (run_dir / "main.txt").is_file())
        self.open_dir_button.setEnabled(has_dir)
        self.open_main_button.setEnabled(has_main)
        self.open_manifest_button.setEnabled(
            bool(has_dir and (run_dir / "manifest.json").is_file())
        )
        self.open_events_button.setEnabled(
            bool(has_dir and (run_dir / "output" / "events.evt").is_file())
        )
        self.open_wizard_button.setEnabled(has_main)

    def _render_checks(self, report: dict) -> None:
        self.checks_tree.clear()
        for check in report.get("checks") or []:
            ok = bool(check.get("ok"))
            warning = check.get("severity") == "warning"
            detail = str(check.get("detail", ""))
            code = str(check.get("code") or "")
            if code:
                detail = f"[{code}] {detail}"
            item = QTreeWidgetItem(
                [
                    str(check.get("name", "")),
                    "警告" if warning else ("通过" if ok else "失败"),
                    detail,
                ]
            )
            color = (
                "#b45309"
                if warning
                else ("#15803d" if ok else "#b91c1c")
            )
            item.setForeground(1, QColor(color))
            self.checks_tree.addTopLevelItem(item)

    def _render_capabilities(self, report: dict) -> None:
        self.capability_tree.clear()
        rows = ui_data.capability_rows(report)
        if not rows:
            self.capability_tree.addTopLevelItem(
                QTreeWidgetItem(["—", "信息", "未扫描到能力项", ""])
            )
            return
        for row in rows:
            item = QTreeWidgetItem(
                [row["status"], row["category"], row["text"], row["blocking"]]
            )
            item.setForeground(0, QColor(ui_data.status_color(row["status"])))
            item.setToolTip(2, row["reason"])
            if row["afsim_side"]:
                item.setToolTip(3, f"AFSIM 侧：{row['afsim_side']}")
            self.capability_tree.addTopLevelItem(item)

    def _render_decisions(self, report: dict) -> None:
        self.decision_tree.clear()
        rows = ui_data.decision_rows(report)
        total = ui_data.decision_total(report)
        header = QTreeWidgetItem(
            ["归一化管线", "信息", f"共 {total} 个 Pass，{len(rows)} 个有变更或说明"]
        )
        self.decision_tree.addTopLevelItem(header)
        header.setExpanded(True)
        if not rows:
            header.addChild(QTreeWidgetItem(["—", "信息", "本次没有归一化变更"]))
            return
        for row in rows:
            item = QTreeWidgetItem(
                [
                    row["name"],
                    row["kind"],
                    f"{len(row['changed_paths'])} 处变更 / {len(row['notes'])} 条说明",
                ]
            )
            for path in row["changed_paths"][:50]:
                item.addChild(QTreeWidgetItem(["路径", "变更", str(path)]))
            for note in row["notes"]:
                item.addChild(QTreeWidgetItem(["说明", "信息", str(note)]))
            self.decision_tree.addTopLevelItem(item)

    def _render_assets(self, report: dict) -> None:
        self.asset_summary_label.setText(ui_data.asset_summary_text())
        self.asset_run_tree.clear()
        laydown = report.get("laydown") or {}
        for row in ui_data.platform_rows(laydown):
            model = row["asset_key"] or row["model"] or "—"
            item = QTreeWidgetItem(
                [
                    row["name"],
                    f"{ui_data.side_label(row['side'])} / {row['role']}",
                    model,
                    f"装备：{row['equipment']}；航点 {row['waypoints']}"
                    f"；数量 {row['count']}",
                ]
            )
            if row["mention"]:
                item.setToolTip(2, f"原文型号：{row['mention']}")
            self.asset_run_tree.addTopLevelItem(item)

        fallbacks = ui_data.collect_fallbacks(report)
        self.fallback_label.setText(
            "默认兜底：" + ("；".join(fallbacks) if fallbacks else "无")
        )

    # ------------------------------------------------------------------ 战术行为

    def _add_behavior_item(
        self,
        parent: QTreeWidgetItem | None,
        name: str,
        status: str,
        detail: str,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem([name, status, detail])
        colors = {
            "exact": ui_data.status_color("passed"),
            "approximated": ui_data.status_color("approximated"),
            "unsupported": ui_data.status_color("unsupported"),
            "passed": ui_data.status_color("passed"),
            "通过": ui_data.status_color("passed"),
            "近似": ui_data.status_color("approximated"),
            "未开放": ui_data.status_color("unsupported"),
            "failed": ui_data.status_color("failed"),
            "失败": ui_data.status_color("failed"),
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
            None, "行为通道", channel_status, channel_detail
        )
        channel.setExpanded(True)

        for rule in behavior.get("rules") or []:
            rule_id = str(rule.get("id") or "未命名规则")
            rule_resolution = str(rule.get("resolution") or "exact")
            rule_item = self._add_behavior_item(
                channel,
                rule_id,
                rule_resolution,
                str(rule.get("source_quote") or ""),
            )
            self._add_behavior_item(
                rule_item, "执行者", "信息", ui_data.format_selector(rule.get("actor"))
            )
            self._add_behavior_item(
                rule_item,
                "触发条件",
                "信息",
                ui_data.format_trigger(rule.get("trigger")),
            )
            for state in rule.get("initial_state") or []:
                self._add_behavior_item(rule_item, "初始状态", "信息", str(state))
            for action in rule.get("actions") or []:
                self._add_behavior_item(
                    rule_item, "动作", "信息", ui_data.format_action(action)
                )
            if rule_resolution == "approximated":
                self._add_behavior_item(
                    rule_item,
                    "近似说明",
                    "approximated",
                    str(rule.get("approximation_note") or "该规则未提供近似说明"),
                )

        profiles = behavior.get("altitude_profiles") or []
        if profiles:
            profile_group = self._add_behavior_item(
                channel, "高度剖面", "信息", f"{len(profiles)} 个平台声明"
            )
            for profile in profiles:
                name = str(profile.get("platform") or "")
                level = str(profile.get("profile") or "")
                note = (
                    "无 DTED 地形数据，不含真实地形遮蔽"
                    if level == "low"
                    else "按声明剖面渲染"
                )
                self._add_behavior_item(
                    profile_group,
                    name,
                    "approximated" if level == "low" else "信息",
                    f"{level}；{note}",
                )

        expansions = behavior.get("macro_expansions") or []
        if expansions:
            expansion_group = self._add_behavior_item(
                channel, "宏展开", "信息", f"{len(expansions)} 条"
            )
            for expansion in expansions:
                status = str(expansion.get("resolution") or "信息")
                actions = " → ".join(
                    ui_data.ACTION_LABELS.get(str(op), str(op))
                    for op in expansion.get("actions") or []
                )
                detail = f"tier={expansion.get('tier')}；actions={actions}"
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
            self._add_behavior_item(residual_group, quote, "unsupported", reason)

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

        rows = ui_data.capability_rows(report)
        if rows:
            capability_group = self._add_behavior_item(
                channel, "能力边界", "信息", f"{len(rows)} 项（明细见“能力边界”页）"
            )
            for row in rows:
                self._add_behavior_item(
                    capability_group,
                    row["category"],
                    row["status"],
                    f"{row['text']}：{row['reason']}",
                )

        gate_group = self._add_behavior_item(
            None,
            "第 3 梯队准入门禁",
            "分级",
            "状态取自战术宏 grounding_level，不在界面硬编码",
        )
        gate_group.setExpanded(True)
        for gate in ui_data.tier3_rows():
            self._add_behavior_item(
                gate_group,
                f"{gate['label']}（{gate['key']}）",
                gate["level"],
                f"tier={gate['tier']}；{gate['status']}；{gate['reason']}",
            )

    # ------------------------------------------------------------------ 资产库

    def _ensure_assets_loaded(self) -> None:
        if self._asset_loaded:
            return
        self._asset_rows = ui_data.asset_rows()
        self._fill_asset_table()
        self._asset_loaded = True

    def _fill_asset_table(self, *_args) -> None:
        needle = self.asset_search.text().strip().lower()
        rows = [
            row
            for row in self._asset_rows
            if not needle
            or needle
            in " ".join(
                str(row[key])
                for key in ("key", "label", "role", "domain", "equipment", "corpus_id")
            ).lower()
        ]
        self.asset_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                row["key"],
                row["label"],
                row["tier"],
                row["domain"],
                row["role"],
                row["equipment"],
                f"{row['sensors']} 路",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.UserRole, row["key"])
                self.asset_table.setItem(index, column, item)

    def _selected_asset_keys(self) -> tuple[str, ...]:
        selection = self.asset_table.selectionModel()
        if selection is None:
            return ()
        keys: list[str] = []
        for index in selection.selectedRows():
            item = self.asset_table.item(index.row(), 0)
            if item is None:
                continue
            key = str(item.data(Qt.UserRole) or item.text())
            if key and key not in keys:
                keys.append(key)
        return tuple(keys)

    def _build_assets(self) -> None:
        keys = self._selected_asset_keys()
        if not keys:
            self._set_status("请先在“资产与装备”页选择资产。", "failed")
            return
        if self.asset_worker is not None and self.asset_worker.isRunning():
            return
        self._set_busy(True)
        self.asset_result_label.setText(f"正在生成 {len(keys)} 个平台的资产基线…")
        self.asset_worker = AssetWorker(
            keys,
            str(self.asset_side_combo.currentData() or "blue"),
            float(self.asset_duration.value()),
        )
        self.asset_worker.succeeded.connect(self._on_asset_built)
        self.asset_worker.failed.connect(self._on_asset_failed)
        self.asset_worker.finished.connect(self._on_asset_finished)
        self.asset_worker.start()

    def _on_asset_built(self, payload: dict) -> None:
        self._asset_out_dir = str(payload.get("out_dir") or "")
        summary = (payload.get("report") or {}).get("summary") or {}
        issues = payload.get("issues") or []
        suffix = f"；{len(issues)} 项查询未命中" if issues else ""
        self.asset_result_label.setText(
            f"已生成 {summary.get('platforms', 0)} 个平台 → {self._asset_out_dir}{suffix}"
        )
        self.open_asset_dir_button.setEnabled(bool(self._asset_out_dir))
        self.report = self._asset_report(payload)
        self._render_report(self.report)
        self._set_status("资产基线已生成（未运行 mission.exe）", "passed")
        self._refresh_recent()

    def _on_asset_failed(self, message: str) -> None:
        self._set_status(f"资产基线失败：{message}", "failed")
        self.asset_result_label.setText(message)

    def _on_asset_finished(self) -> None:
        self.asset_worker = None
        self._set_busy(False)

    def _asset_report(self, payload: dict) -> dict:
        """把资产基线包装成与部署态同构的只读报告。"""
        laydown = payload.get("laydown") or {}
        asset_report = payload.get("report") or {}
        issues = payload.get("issues") or []
        out_dir = str(payload.get("out_dir") or self._asset_out_dir or "")
        return {
            "run_id": Path(out_dir).name,
            "chain": "asset",
            "status": "approximated" if issues else "passed",
            "requirement": "统一资产库基线",
            "laydown": laydown,
            "laydown_summary": {
                "schema_version": laydown.get("schema_version", 2),
                "groups": 0,
                "networks": 0,
                "areas": 0,
                "missions": 0,
            },
            "checks": [],
            "warnings": [],
            "issues": [],
            "evidence": {},
            "mission": {"ok": True, "errors": []},
            "capabilities": {},
            "behavior": {},
            "behavior_residual": {"clauses": [], "unmapped": 0},
            "attempts": 0,
            "run_dir": out_dir,
            "default_fallbacks": [],
            "asset_report": asset_report,
        }

    def _open_asset_dir(self) -> None:
        if self._asset_out_dir:
            directory = Path(self._asset_out_dir)
            if directory.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory.resolve())))

    # ------------------------------------------------------------------ 历史运行

    def _refresh_recent(self) -> None:
        self.recent_combo.clear()
        self._recent_rows = ui_data.recent_runs(get_settings().runs_dir, limit=15)
        for row in self._recent_rows:
            kind = "资产基线" if row["kind"] == "asset" else "想定"
            stamp = time.strftime("%m-%d %H:%M", time.localtime(row["mtime"]))
            self.recent_combo.addItem(
                f"{row['run_id']} · {kind} · {stamp}", row["path"]
            )
        self.recent_combo.setEnabled(bool(self._recent_rows))
        self.load_run_button.setEnabled(bool(self._recent_rows))

    def _load_recent(self) -> None:
        if not self._recent_rows:
            return
        path = Path(str(self.recent_combo.currentData()))
        report = ui_data.load_manifest(path)
        if report is None:
            report = self._report_from_asset_dir(path)
        if report is None:
            self._set_status(f"无法读取运行目录：{path}", "failed")
            return
        self.report = report
        self._render_report(report)
        status = str(report.get("status") or "failed")
        self._set_status(f"已载入历史运行：{path.name}", status)

    def _report_from_asset_dir(self, path: Path) -> dict | None:
        target = path / "asset_report.json"
        if not target.is_file():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        platforms = []
        for row in data.get("platforms") or []:
            equipment = [
                str(item.get("family") or "")
                for item in row.get("equipment") or []
            ]
            platforms.append(
                {
                    "name": row.get("label") or row.get("key"),
                    "side": data.get("side", "blue"),
                    "role": row.get("role_key"),
                    "model": row.get("label"),
                    "asset_key": row.get("key"),
                    "domain": row.get("domain"),
                    "count": 1,
                    "equipment": equipment,
                    "route": [],
                }
            )
        return self._asset_report(
            {
                "out_dir": str(path),
                "report": data,
                "laydown": {"schema_version": 2, "platforms": platforms},
                "issues": [],
            }
        )

    # ------------------------------------------------------------------ 打开产物

    def _run_dir(self) -> Path | None:
        if self.report is None:
            return None
        value = str(self.report.get("run_dir") or "")
        path = Path(value) if value else None
        return path if path is not None and path.is_dir() else None

    def _open_run_dir(self) -> None:
        path = self._run_dir()
        if path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _open_main(self) -> None:
        path = self._run_dir()
        if path is not None:
            target = path / "main.txt"
            if target.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def _open_manifest(self) -> None:
        path = self._run_dir()
        if path is not None:
            target = path / "manifest.json"
            if target.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def _open_events(self) -> None:
        path = self._run_dir()
        if path is not None:
            target = path / "output" / "events.evt"
            if target.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def _open_wizard(self) -> None:
        """用 AFSIM Wizard 打开本次生成的 main.txt（工作目录设为 run 目录）。"""
        path = self._run_dir()
        if path is None:
            return
        main_txt = path / "main.txt"
        if not main_txt.is_file():
            self._set_status("本次没有 main.txt，无法用 Wizard 打开", "failed")
            return
        wizard = get_settings().afsim_bin / "wizard.exe"
        if not wizard.is_file():
            QMessageBox.warning(
                self,
                "找不到 Wizard",
                f"未找到 {wizard}\n请检查 AFSIM 安装或 AFSIM_BIN 配置。",
            )
            return

        # 优先打开注入了 3D 模型 icon 的只读副本；失败时退回原始 main.txt
        target = main_txt
        note = ""
        try:
            view = write_wizard_view(path)
        except Exception:  # noqa: BLE001 - 视图生成失败不能挡住打开想定
            view = None
        if view is not None and view.assignments:
            wizard_txt = path / "main.wizard.txt"
            if wizard_txt.is_file():
                target = wizard_txt
                note = (
                    f"（3D 模型 {len(view.assignments)} 个，"
                    f"其中角色近似 {view.approximate} 个）"
                )
        elif view is not None:
            note = "（未匹配到 3D 模型，按默认类型名显示）"

        try:
            launch_wizard(target, path, wizard)
        except OSError as exc:
            QMessageBox.warning(
                self, "Wizard 启动失败", f"{type(exc).__name__}: {exc}"
            )
            return
        self._set_status(f"已用 Wizard 打开：{target.name}{note}", "passed")

    def _copy_report(self) -> None:
        from PySide6.QtWidgets import QApplication

        text = self.raw_report_view.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
            self._set_status("报告 JSON 已复制到剪贴板", "passed")

    def _on_tab_changed(self, _index: int) -> None:
        if self.result_tabs.tabText(_index) == "资产与装备":
            self._ensure_assets_loaded()

    def closeEvent(self, event) -> None:
        busy = (self.worker is not None and self.worker.isRunning()) or (
            self.asset_worker is not None and self.asset_worker.isRunning()
        )
        if busy:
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
