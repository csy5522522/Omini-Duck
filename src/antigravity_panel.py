"""Antigravity Context Viewer tab, Plugin & Enhancement Settings tab, and Floating HUD overlay."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from antigravity_plugin import (
    DEFAULT_PLUGIN_REPO_URL, HEATMAP_PALETTES, PANEL_LANGUAGES,
    AntigravityPluginStore, default_plugin_settings, detect_agy_cli,
    launch_agy_cli, summarize_plugin_environment,
)
from token_stats import (
    CONTEXT_LIMIT_PRESETS, analyze_antigravity_session_attachments,
    default_context_window, format_currency, format_tokens,
    scan_antigravity_usage,
)
from ui_layout import FlowLayout


_I18N: dict[str, dict[str, str]] = {
    "zh-CN": {
        "session_box": "实时会话上下文监控",
        "scan_now": "立即扫描",
        "auto_monitor": "实时自动监控",
        "toggle_hud_show": "显示悬浮胶囊",
        "toggle_hud_hide": "隐藏悬浮胶囊",
        "launch_cli": "启动 agy CLI",
        "speed_box": "生成速度与会话构成明细",
        "attach_box": "当前会话附件与产物估算",
        "budget_box": "按模型上下文预算与套餐状态",
        "apply_budget": "保存模型预算",
        "reset_budget": "恢复默认",
        "hud_open": "打开看板",
        "hud_close": "收起",
        "warn_high": "上下文占用已超过预警阈值，建议适时新开会话或压缩整理。",
    },
    "zh-TW": {
        "session_box": "即時會話上下文監控",
        "scan_now": "立即掃描",
        "auto_monitor": "即時自動監控",
        "toggle_hud_show": "顯示懸浮膠囊",
        "toggle_hud_hide": "隱藏懸浮膠囊",
        "launch_cli": "啟動 agy CLI",
        "speed_box": "生成速度與會話構成明細",
        "attach_box": "目前會話附件與產物估算",
        "budget_box": "依模型上下文預算與方案狀態",
        "apply_budget": "儲存模型預算",
        "reset_budget": "恢復預設",
        "hud_open": "開啟看板",
        "hud_close": "收合",
        "warn_high": "上下文佔用已超過預警閾值，建議適時新開會話或壓縮整理。",
    },
    "en": {
        "session_box": "Live Session Context Monitor",
        "scan_now": "Scan Now",
        "auto_monitor": "Auto Monitor",
        "toggle_hud_show": "Show Floating Pill",
        "toggle_hud_hide": "Hide Floating Pill",
        "launch_cli": "Launch agy CLI",
        "speed_box": "Generation Speed & Composition",
        "attach_box": "Session Artifacts & Attachments",
        "budget_box": "Per-Model Context Budgets & Plan",
        "apply_budget": "Save Budget",
        "reset_budget": "Reset Default",
        "hud_open": "Dashboard",
        "hud_close": "Hide",
        "warn_high": "Context usage exceeds warning threshold. Consider compacting or starting a fresh session.",
    },
}


def _tr(lang: str, key: str) -> str:
    return _I18N.get(lang, _I18N["zh-CN"]).get(key, _I18N["zh-CN"][key])


def _wheel_to_scroll(widget: QWidget, event) -> None:
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            parent.wheelEvent(event)
            return
        parent = parent.parentWidget()
    event.ignore()


class _FormCombo(QComboBox):
    def wheelEvent(self, event) -> None:
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            _wheel_to_scroll(self, event)


class _FormSpin(QSpinBox):
    def wheelEvent(self, event) -> None:
        _wheel_to_scroll(self, event)


class _FormDoubleSpin(QDoubleSpinBox):
    def wheelEvent(self, event) -> None:
        _wheel_to_scroll(self, event)


class _ContextWorker(QThread):
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, loader: Callable[[], dict[str, Any]], parent=None):
        super().__init__(parent)
        self._loader = loader

    def run(self) -> None:
        try:
            self.loaded.emit(self._loader())
        except Exception as error:
            self.failed.emit(str(error))


class AntigravityHudOverlay(QWidget):
    """Non-invasive floating always-on-top context & speed capsule for plugin-mode launches."""

    open_dashboard_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setObjectName("antigravityHud")
        self._drag_offset: QPoint | None = None
        self._expanded = False
        self._dark = True

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        self.card = QFrame()
        self.card.setObjectName("hudCard")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(12, 8, 12, 8)
        card_layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.dot = QLabel("●")
        self.dot.setStyleSheet("color: #39D353; font-size: 11px;")
        top.addWidget(self.dot)
        self.summary_label = QLabel("Antigravity 插件 · 等待会话数据")
        self.summary_label.setStyleSheet("font-weight: 700;")
        top.addWidget(self.summary_label, 1)

        self.expand_button = QPushButton("详情")
        self.expand_button.setFixedHeight(24)
        self.expand_button.clicked.connect(self._toggle_expand)
        top.addWidget(self.expand_button)

        self.open_button = QPushButton("看板")
        self.open_button.setFixedHeight(24)
        self.open_button.clicked.connect(self.open_dashboard_requested.emit)
        top.addWidget(self.open_button)

        self.close_button = QPushButton("×")
        self.close_button.setFixedSize(24, 24)
        self.close_button.clicked.connect(self.hide)
        top.addWidget(self.close_button)
        card_layout.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        card_layout.addWidget(self.progress)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.hide()
        card_layout.addWidget(self.detail_label)

        outer.addWidget(self.card)
        self.setMinimumWidth(360)
        self.apply_theme(True)

    def apply_theme(self, dark: bool) -> None:
        self._dark = dark
        bg = "#101B26" if dark else "#FFFDFA"
        fg = "#F4F1E9" if dark else "#281F18"
        border = "#F5B655" if dark else "#C58930"
        btn_bg = "#192838" if dark else "#F2E9DC"
        self.card.setStyleSheet(
            f"QFrame#hudCard {{ background: {bg}; color: {fg}; border: 1px solid {border}; border-radius: 12px; }}"
            f"QLabel {{ color: {fg}; font-family: 'Microsoft YaHei UI'; font-size: 12px; }}"
            f"QPushButton {{ background: {btn_bg}; color: {fg}; border: 1px solid {border}; border-radius: 6px; padding: 2px 7px; font-size: 11px; }}"
            f"QProgressBar {{ background: {btn_bg}; border: 0; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {border}; border-radius: 3px; }}"
        )

    def _toggle_expand(self) -> None:
        self._expanded = not self._expanded
        self.detail_label.setVisible(self._expanded)
        self.adjustSize()

    def update_snapshot(self, session: dict[str, Any] | None, *, warn_percent: int = 80, lang: str = "zh-CN") -> None:
        self.open_button.setText(_tr(lang, "hud_open"))
        if not session:
            self.summary_label.setText("Antigravity 插件 · 暂无活跃会话")
            self.progress.setValue(0)
            self.detail_label.setText("在 Antigravity 中发送消息后将自动刷新上下文与速度。")
            return
        pct = float(session.get("context_percent", 0.0))
        used = format_tokens(session.get("context_tokens", 0))
        limit = format_tokens(session.get("context_limit", 256_000))
        model = str(session.get("model", "unknown"))
        tps = float(session.get("avg_tps", 0.0))
        speed_part = f" · {tps:.1f} tok/s" if tps > 0 else ""
        self.summary_label.setText(f"{model} · {used}/{limit} ({pct:.1f}%){speed_part}")
        self.progress.setValue(min(100, int(round(pct))))
        color = "#EF4444" if pct >= 92 else "#F5B655" if pct >= warn_percent else "#39D353"
        self.dot.setStyleSheet(f"color: {color}; font-size: 11px;")
        self.detail_label.setText(
            f"会话：{session.get('title', '')}\n"
            f"累计 Token：{format_tokens(session.get('total_tokens', 0))} "
            f"（输入 {format_tokens(session.get('input_tokens', 0))} / 缓存 {format_tokens(session.get('cache_tokens', 0))} / 输出 {format_tokens(session.get('output_tokens', 0))}）\n"
            f"轮次：{session.get('model_steps', 0)} · 工具调用：{session.get('tool_calls_count', 0)} · 压缩点：{session.get('checkpoints', 0)}"
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class AntigravityContextTab(QWidget):
    """Live Antigravity Context Monitor, Speed, Composition, Attachments & Model Budget Manager."""

    settings_changed = Signal()

    def __init__(
        self,
        plugin_store: AntigravityPluginStore,
        *,
        profile_provider: Callable[[], dict[str, Any]],
        report_callback: Callable[[str, str], None],
        open_dashboard_callback: Callable[[], None],
        ag_dir: Path | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.plugin_store = plugin_store
        self._profile_provider = profile_provider
        self._report = report_callback
        self._ag_dir = ag_dir
        self._worker: _ContextWorker | None = None
        self._stopping = False
        self._loaded_once = False
        self._sessions: list[dict[str, Any]] = []
        self._models: list[dict[str, Any]] = []
        self._plan_status: dict[str, Any] = {}
        self.plugin_session_active = False

        self.hud = AntigravityHudOverlay()
        self.hud.open_dashboard_requested.connect(open_dashboard_callback)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.refresh)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 6, 12, 16)
        layout.setSpacing(14)

        # 1. Session Context Monitor
        self.session_box = QGroupBox("实时会话上下文监控")
        sess_layout = QVBoxLayout(self.session_box)
        sess_layout.setSpacing(10)

        top_row = FlowLayout(spacing=8)
        self.session_combo = _FormCombo()
        self.session_combo.setMinimumWidth(260)
        self.session_combo.setPlaceholderText("扫描后选择 Antigravity 会话")
        self.session_combo.currentIndexChanged.connect(self._on_session_selected)
        top_row.addWidget(self.session_combo)

        self.scan_button = QPushButton("立即扫描")
        self.scan_button.setObjectName("primary")
        self.scan_button.clicked.connect(self.refresh)
        top_row.addWidget(self.scan_button)

        self.auto_monitor_check = QCheckBox("实时自动监控")
        self.auto_monitor_check.toggled.connect(self._toggle_auto_monitor)
        top_row.addWidget(self.auto_monitor_check)

        self.hud_button = QPushButton("显示悬浮胶囊")
        self.hud_button.clicked.connect(self.toggle_hud)
        top_row.addWidget(self.hud_button)

        self.cli_button = QPushButton("启动 agy CLI")
        self.cli_button.clicked.connect(self.launch_cli)
        top_row.addWidget(self.cli_button)
        sess_layout.addLayout(top_row)

        self.plugin_state_label = QLabel("当前状态：待机（通过「带插件启动」可自动开启实时监控与悬浮胶囊）。")
        self.plugin_state_label.setObjectName("muted")
        self.plugin_state_label.setWordWrap(True)
        sess_layout.addWidget(self.plugin_state_label)

        self.context_bar = QProgressBar()
        self.context_bar.setRange(0, 100)
        self.context_bar.setFixedHeight(16)
        sess_layout.addWidget(self.context_bar)

        self.context_summary = QLabel("已用上下文：— / — · 剩余空间：—")
        self.context_summary.setWordWrap(True)
        sess_layout.addWidget(self.context_summary)

        self.context_warning = QLabel("")
        self.context_warning.setWordWrap(True)
        self.context_warning.setStyleSheet("color: #F5B655; font-weight: 600;")
        self.context_warning.hide()
        sess_layout.addWidget(self.context_warning)
        layout.addWidget(self.session_box)

        # 2. Speed & Session Composition
        self.speed_box = QGroupBox("生成速度与会话构成明细")
        speed_grid = QGridLayout(self.speed_box)
        speed_grid.setSpacing(10)
        self.speed_label = QLabel("输出速度：— · 末轮耗时：— · 末轮输出：—")
        self.speed_label.setWordWrap(True)
        self.comp_label = QLabel("会话构成：提示词 — · 回复 — · 思考 — · 工具调用 —")
        self.comp_label.setWordWrap(True)
        self.comp_label.setObjectName("muted")
        speed_grid.addWidget(self.speed_label, 0, 0)
        speed_grid.addWidget(self.comp_label, 1, 0)
        layout.addWidget(self.speed_box)

        # 3. Attachments & Artifacts Audit
        self.attach_box = QGroupBox("当前会话附件与产物估算")
        attach_layout = QVBoxLayout(self.attach_box)
        self.attach_summary = QLabel("选择会话后自动扫描该会话目录下的可读附件与 Artifact 产物。")
        self.attach_summary.setObjectName("muted")
        attach_layout.addWidget(self.attach_summary)
        self.attach_table = QTableWidget(0, 4)
        self.attach_table.setAlternatingRowColors(True)
        self.attach_table.setShowGrid(False)
        self.attach_table.setHorizontalHeaderLabels(["文件 / 产物路径", "类型", "大小", "估算 Token"])
        self.attach_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.attach_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.attach_table.verticalHeader().hide()
        ah = self.attach_table.horizontalHeader()
        ah.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            ah.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.attach_table.setMinimumHeight(130)
        attach_layout.addWidget(self.attach_table)
        layout.addWidget(self.attach_box)

        # 4. Per-model context budget & plan reference
        self.budget_box = QGroupBox("按模型上下文预算与套餐状态")
        budget_layout = QVBoxLayout(self.budget_box)
        budget_layout.setSpacing(10)
        self.plan_label = QLabel("本地套餐参考：未识别 · 历史额度请以客户端实际配额为准。")
        self.plan_label.setObjectName("muted")
        self.plan_label.setWordWrap(True)
        budget_layout.addWidget(self.plan_label)

        budget_controls = FlowLayout(spacing=8)
        self.model_budget_combo = _FormCombo()
        self.model_budget_combo.setEditable(True)
        self.model_budget_combo.setMinimumWidth(210)
        self.model_budget_combo.setPlaceholderText("选择或输入模型 ID")
        self.model_budget_combo.currentTextChanged.connect(self._sync_budget_spin)
        budget_controls.addWidget(self.model_budget_combo)

        self.budget_spin = _FormSpin()
        self.budget_spin.setRange(16_384, 2_097_152)
        self.budget_spin.setSingleStep(16_384)
        self.budget_spin.setSuffix(" tokens")
        self.budget_spin.setValue(256_000)
        budget_controls.addWidget(self.budget_spin)

        for preset in CONTEXT_LIMIT_PRESETS:
            label = f"{preset // 1000}K" if preset < 1_000_000 else "1M"
            btn = QPushButton(label)
            btn.clicked.connect(lambda _c=False, v=preset: self.budget_spin.setValue(v))
            budget_controls.addWidget(btn)

        self.save_budget_button = QPushButton("保存模型预算")
        self.save_budget_button.setObjectName("primary")
        self.save_budget_button.clicked.connect(self._save_model_budget)
        budget_controls.addWidget(self.save_budget_button)

        self.reset_budget_button = QPushButton("恢复默认")
        self.reset_budget_button.clicked.connect(self._reset_model_budget)
        budget_controls.addWidget(self.reset_budget_button)
        budget_layout.addLayout(budget_controls)

        self.model_table = QTableWidget(0, 6)
        self.model_table.setAlternatingRowColors(True)
        self.model_table.setShowGrid(False)
        self.model_table.setHorizontalHeaderLabels(["模型", "历史调用", "累计 Token", "均速 (tok/s)", "已保存上下文预算", "预算来源"])
        self.model_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.model_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.model_table.verticalHeader().hide()
        mh = self.model_table.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.model_table.setMinimumHeight(150)
        budget_layout.addWidget(self.model_table)
        layout.addWidget(self.budget_box)

        scroll = QScrollArea()
        scroll.setObjectName("assistantFormScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.apply_language()

    def apply_language(self) -> None:
        lang = self.plugin_store.data.get("panel_language", "zh-CN")
        self.session_box.setTitle(_tr(lang, "session_box"))
        self.scan_button.setText(_tr(lang, "scan_now"))
        self.auto_monitor_check.setText(_tr(lang, "auto_monitor"))
        self.hud_button.setText(_tr(lang, "toggle_hud_hide" if self.hud.isVisible() else "toggle_hud_show"))
        self.cli_button.setText(_tr(lang, "launch_cli"))
        self.speed_box.setTitle(_tr(lang, "speed_box"))
        self.attach_box.setTitle(_tr(lang, "attach_box"))
        self.budget_box.setTitle(_tr(lang, "budget_box"))
        self.save_budget_button.setText(_tr(lang, "apply_budget"))
        self.reset_budget_button.setText(_tr(lang, "reset_budget"))

    def apply_theme(self, dark: bool) -> None:
        self.hud.apply_theme(dark)

    def activate_plugin_session(self) -> None:
        """Called ONLY when user clicks '带插件启动' on Antigravity launch tab."""
        self.plugin_session_active = True
        cfg = self.plugin_store.data
        interval_ms = max(1000, int(cfg.get("poll_interval_sec", 3)) * 1000)
        self.poll_timer.setInterval(interval_ms)
        if cfg.get("auto_monitor", True):
            self.auto_monitor_check.setChecked(True)
            if not self.poll_timer.isActive():
                self.poll_timer.start()
        if cfg.get("floating_hud", True):
            self.hud.show()
            self.hud.raise_()
        self.apply_language()
        self.plugin_state_label.setText(
            f"插件模式已激活（每 {interval_ms // 1000} 秒刷新上下文"
            + (" · 悬浮胶囊已开启" if self.hud.isVisible() else "")
            + "）。"
        )
        self.refresh()

    def deactivate_plugin_session(self) -> None:
        """Called when user clicks clean '启动应用' to guarantee plugin overlay stays unloaded."""
        self.plugin_session_active = False
        self.poll_timer.stop()
        if self.auto_monitor_check.isChecked():
            prev = self.auto_monitor_check.blockSignals(True)
            self.auto_monitor_check.setChecked(False)
            self.auto_monitor_check.blockSignals(prev)
        if self.hud.isVisible():
            self.hud.hide()
        self.apply_language()
        self.plugin_state_label.setText("当前为纯净启动模式（未加载插件与悬浮胶囊）。")

    def toggle_hud(self) -> None:
        if self.hud.isVisible():
            self.hud.hide()
        else:
            self.hud.show()
            self.hud.raise_()
            if not self._loaded_once:
                self.refresh()
        self.apply_language()

    def _toggle_auto_monitor(self, enabled: bool) -> None:
        if enabled:
            interval_ms = max(1000, int(self.plugin_store.data.get("poll_interval_sec", 3)) * 1000)
            self.poll_timer.start(interval_ms)
            self.refresh()
        else:
            self.poll_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._loaded_once and not self._stopping:
            self.refresh()

    def refresh(self) -> None:
        if self._stopping:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        self._loaded_once = True
        cfg = copy.deepcopy(self.plugin_store.data)

        def load() -> dict[str, Any]:
            return scan_antigravity_usage(
                ag_dir=self._ag_dir,
                period="all",
                source_filter="all",
                custom_pricing=cfg.get("custom_pricing"),
                custom_context_limits=cfg.get("model_context_limits"),
            )

        self.scan_button.setEnabled(False)
        worker = _ContextWorker(load, self)
        self._worker = worker
        worker.loaded.connect(self._on_loaded)
        worker.failed.connect(lambda err: self._report("Antigravity 上下文扫描失败：" + err, "antigravity.context"))
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
        if worker is not None:
            worker.deleteLater()
        self.scan_button.setEnabled(True)

    def _on_loaded(self, report: dict[str, Any]) -> None:
        if self._stopping:
            return
        self._sessions = report.get("sessions", [])
        self._models = report.get("models", [])
        self._plan_status = report.get("plan_status", {})

        previous_id = self.session_combo.currentData()
        prev_block = self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for sess in self._sessions:
            label = f"{sess['title']} · {sess['model']} ({sess['context_percent']:.1f}%)"
            self.session_combo.addItem(label, sess["id"])
        idx = self.session_combo.findData(previous_id) if previous_id else 0
        if self.session_combo.count() > 0:
            self.session_combo.setCurrentIndex(max(0, idx))
        self.session_combo.blockSignals(prev_block)

        self._render_selected_session()
        self._render_models_table()
        tier = self._plan_status.get("tier") or self.plugin_store.data["subscription"]["plan_name"]
        status = self._plan_status.get("status") or "本地归档参考"
        summary = report.get("summary", {})
        sub = self.plugin_store.data["subscription"]
        self.plan_label.setText(
            f"方案参考：{tier}（{status}） · 历史累计 {format_tokens(summary.get('total_tokens', 0))} "
            f"· 参考 API 费用 {format_currency(summary.get('cost_usd', 0.0), sub['currency'], sub['usd_to_cny'])}。"
        )

    def _on_session_selected(self) -> None:
        self._render_selected_session()

    def _render_selected_session(self) -> None:
        cid = self.session_combo.currentData()
        session = next((s for s in self._sessions if s["id"] == cid), self._sessions[0] if self._sessions else None)
        cfg = self.plugin_store.data
        warn_pct = int(cfg.get("context_warn_percent", 80))
        lang = cfg.get("panel_language", "zh-CN")
        self.hud.update_snapshot(session, warn_percent=warn_pct, lang=lang)

        if not session:
            self.context_bar.setValue(0)
            self.context_summary.setText("未发现本地 Antigravity 会话日志（~/.gemini/antigravity/brain）。")
            self.context_warning.hide()
            self.speed_label.setText("输出速度：—")
            self.comp_label.setText("会话构成：—")
            self.attach_table.setRowCount(0)
            return

        used = int(session.get("context_tokens", 0))
        limit = int(session.get("context_limit", 256_000))
        remain = max(0, limit - used)
        pct = float(session.get("context_percent", 0.0))
        self.context_bar.setValue(min(100, int(round(pct))))
        self.context_bar.setFormat(f"{pct:.1f}%")
        self.context_summary.setText(
            f"模型：{session['model']} · 已用上下文：{format_tokens(used)} / 预算 {format_tokens(limit)}（{pct:.1f}%） · "
            f"剩余空间：{format_tokens(remain)} · 最近活跃：{session['last_active']}"
        )
        if cfg.get("low_quota_alert", True) and pct >= warn_pct:
            self.context_warning.setText(f"⚠ {_tr(lang, 'warn_high')}（当前 {pct:.1f}% ≥ 阈值 {warn_pct}%）")
            self.context_warning.show()
        else:
            self.context_warning.hide()

        last_speed = session.get("last_speed") or {}
        last_tps = f"{last_speed.get('tps', 0):.1f} tok/s" if last_speed.get("tps") else "—"
        avg_tps = f"{session.get('avg_tps', 0):.1f} tok/s" if session.get("avg_tps") else "—"
        ttft = f"{last_speed.get('ttft_sec', 0):.2f}s" if last_speed.get("ttft_sec") else "—"
        dur = f"{last_speed.get('duration_sec', 0):.2f}s" if last_speed.get("duration_sec") else "—"
        last_out = format_tokens(last_speed.get("output_tokens", 0)) if last_speed.get("output_tokens") else "—"
        self.speed_label.setText(
            f"末轮速度：{last_tps} · 会话均速：{avg_tps} · 首字延迟 (TTFT)：{ttft} · 耗时：{dur} · 末轮输出：{last_out}"
        )

        comp = session.get("composition", {})
        self.comp_label.setText(
            f"用户输入 {session.get('user_steps', 0)} 次（约 {format_tokens(comp.get('user_est_tokens', 0))}） · "
            f"模型回复 {session.get('model_steps', 0)} 步（约 {format_tokens(comp.get('reply_est_tokens', 0))}） · "
            f"思考块约 {format_tokens(comp.get('thinking_est_tokens', 0))} · "
            f"工具调用 {session.get('tool_calls_count', 0)} 次（约 {format_tokens(comp.get('tool_est_tokens', 0))}） · "
            f"压缩点 {session.get('checkpoints', 0)} 次"
        )

        attachments = analyze_antigravity_session_attachments(self._ag_dir, session["id"])
        self.attach_table.setRowCount(len(attachments))
        est_total = sum(item["estimated_tokens"] for item in attachments)
        self.attach_summary.setText(
            f"共扫描到 {len(attachments)} 个可读产物/附件，估算合计 {format_tokens(est_total)} tokens。"
            if attachments else "当前会话目录下暂无附件或 Artifact 产物。"
        )
        for idx, item in enumerate(attachments):
            size_kb = f"{item['size_bytes'] / 1024:.1f} KB" if item["size_bytes"] >= 1024 else f"{item['size_bytes']} B"
            for col, text in enumerate((item["name"], item["kind"], size_kb, format_tokens(item["estimated_tokens"]))):
                cell = QTableWidgetItem(str(text))
                cell.setToolTip(str(text))
                self.attach_table.setItem(idx, col, cell)
            self.attach_table.setRowHeight(idx, 30)

    def _render_models_table(self) -> None:
        limits = self.plugin_store.data.get("model_context_limits", {})
        current_text = self.model_budget_combo.currentText()
        model_names = list(dict.fromkeys([row["model"] for row in self._models] + list(limits.keys())))
        prev = self.model_budget_combo.blockSignals(True)
        self.model_budget_combo.clear()
        for name in model_names:
            self.model_budget_combo.addItem(name, name)
        if current_text:
            self.model_budget_combo.setCurrentText(current_text)
        elif model_names:
            self.model_budget_combo.setCurrentIndex(0)
        self.model_budget_combo.blockSignals(prev)
        self._sync_budget_spin()

        self.model_table.setRowCount(len(model_names))
        by_name = {row["model"]: row for row in self._models}
        for idx, name in enumerate(model_names):
            row = by_name.get(name, {})
            is_custom = name in limits
            budget = default_context_window(name, limits)
            values = (
                name,
                f"{row.get('calls', 0):,}",
                format_tokens(row.get("total", 0)),
                f"{row.get('avg_tps', 0):.1f}" if row.get("avg_tps", 0) > 0 else "—",
                format_tokens(budget),
                "自定义预算" if is_custom else "默认参考",
            )
            for col, text in enumerate(values):
                self.model_table.setItem(idx, col, QTableWidgetItem(str(text)))
            self.model_table.setRowHeight(idx, 32)

    def _sync_budget_spin(self) -> None:
        name = self.model_budget_combo.currentText().strip()
        if not name:
            return
        self.budget_spin.setValue(default_context_window(name, self.plugin_store.data.get("model_context_limits")))

    def _save_model_budget(self) -> None:
        name = self.model_budget_combo.currentText().strip()
        if not name:
            self._report("请先选择或输入模型 ID。", "antigravity.budget")
            return
        data = copy.deepcopy(self.plugin_store.data)
        data["model_context_limits"][name] = int(self.budget_spin.value())
        try:
            self.plugin_store.save(data)
            self.settings_changed.emit()
            self._report(f"已保存模型 {name} 的上下文预算为 {format_tokens(self.budget_spin.value())}。", "antigravity.budget")
            self.refresh()
        except (OSError, ValueError, RuntimeError) as error:
            self._report("保存模型预算失败：" + str(error), "antigravity.budget")

    def _reset_model_budget(self) -> None:
        name = self.model_budget_combo.currentText().strip()
        data = copy.deepcopy(self.plugin_store.data)
        if name and name in data["model_context_limits"]:
            data["model_context_limits"].pop(name, None)
            msg = f"已恢复模型 {name} 为默认上下文预算。"
        else:
            data["model_context_limits"] = {}
            msg = "已恢复所有模型为默认上下文预算。"
        try:
            self.plugin_store.save(data)
            self.settings_changed.emit()
            self._report(msg, "antigravity.budget")
            self.refresh()
        except (OSError, ValueError, RuntimeError) as error:
            self._report("恢复默认预算失败：" + str(error), "antigravity.budget")

    def launch_cli(self) -> None:
        cli_path = detect_agy_cli()
        if not cli_path:
            self._report("未检测到 agy CLI，请先安装 Antigravity CLI。", "antigravity.cli")
            return
        try:
            profile = self._profile_provider()
            pid = launch_agy_cli(cli_path, profile.get("cwd", ""), profile)
            self._report(f"已启动 Antigravity CLI（PID {pid}）。", "antigravity.cli")
        except (OSError, ValueError, RuntimeError) as error:
            self._report("启动 agy CLI 失败：" + str(error), "antigravity.cli")

    def stop(self) -> None:
        self._stopping = True
        self.poll_timer.stop()
        if self.hud is not None:
            self.hud.hide()
            self.hud.close()
            self.hud.deleteLater()
            self.hud = None
        worker = self._worker
        if worker is not None:
            worker.blockSignals(True)
            worker.requestInterruption()
            if worker.isRunning():
                worker.wait(15000)
            self._worker = None
            worker.deleteLater()


class AntigravityPluginSettingsTab(QWidget):
    """Configuration center for Antigravity plugin installation, launch behavior, appearance, and pricing."""

    settings_saved = Signal()

    def __init__(
        self,
        plugin_store: AntigravityPluginStore,
        *,
        root_dir: Path,
        program_provider: Callable[[], str],
        install_plugin_callback: Callable[[], None],
        restore_plugin_callback: Callable[[], None],
        launch_cli_callback: Callable[[], None],
        report_callback: Callable[[str, str], None],
        parent=None,
    ):
        super().__init__(parent)
        self.plugin_store = plugin_store
        self.root_dir = Path(root_dir)
        self._program_provider = program_provider
        self._install_plugin = install_plugin_callback
        self._restore_plugin = restore_plugin_callback
        self._launch_cli = launch_cli_callback
        self._report = report_callback
        self._custom_colors = list(self.plugin_store.data["custom_heatmap_colors"])

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 6, 12, 16)
        layout.setSpacing(14)

        cfg = self.plugin_store.data

        # 1. Real Plugin Installation & Restore Manager (antigravity-context-viewer)
        pkg_box = QGroupBox("Antigravity 插件安装与管理（antigravity-context-viewer）")
        pkg_form = QFormLayout(pkg_box)
        pkg_form.setSpacing(10)

        self.install_on_plugin_launch_check = QCheckBox(
            "点击「带插件启动」时自动下载并安装 antigravity-context-viewer 插件（node cli.js install）"
        )
        self.install_on_plugin_launch_check.setChecked(bool(cfg["install_viewer_on_plugin_launch"]))
        self.restore_on_plain_launch_check = QCheckBox(
            "点击「启动应用」时若检测到已装插件，自动还原为官方纯净版（node cli.js restore）"
        )
        self.restore_on_plain_launch_check.setChecked(bool(cfg["restore_clean_on_plain_launch"]))

        self.repo_url_edit = QLineEdit(cfg.get("plugin_repo_url", DEFAULT_PLUGIN_REPO_URL))
        self.repo_url_edit.setPlaceholderText(DEFAULT_PLUGIN_REPO_URL)

        self.local_dir_edit = QLineEdit(cfg.get("plugin_local_dir", ""))
        self.local_dir_edit.setPlaceholderText("可选：留空则自动从上方 GitHub 仓库下载并缓存")
        local_row = QHBoxLayout()
        local_row.setSpacing(8)
        local_row.addWidget(self.local_dir_edit, 1)
        self.choose_local_dir_btn = QPushButton("选择目录")
        self.choose_local_dir_btn.clicked.connect(self._choose_local_plugin_dir)
        local_row.addWidget(self.choose_local_dir_btn)

        pkg_btns = FlowLayout(spacing=8)
        self.install_plugin_btn = QPushButton("安装 / 更新插件")
        self.install_plugin_btn.setObjectName("primary")
        self.install_plugin_btn.clicked.connect(self._install_plugin)
        pkg_btns.addWidget(self.install_plugin_btn)

        self.restore_plugin_btn = QPushButton("卸载并还原纯净版")
        self.restore_plugin_btn.clicked.connect(self._restore_plugin)
        pkg_btns.addWidget(self.restore_plugin_btn)

        self.integrity_btn = QPushButton("刷新插件状态")
        self.integrity_btn.clicked.connect(self.check_host_integrity)
        pkg_btns.addWidget(self.integrity_btn)

        self.cli_launch_btn = QPushButton("启动 agy CLI")
        self.cli_launch_btn.clicked.connect(self._launch_cli)
        pkg_btns.addWidget(self.cli_launch_btn)

        self.integrity_label = QLabel("点击「刷新插件状态」可查看 Antigravity 客户端与 Node.js 环境状态。")
        self.integrity_label.setObjectName("muted")
        self.integrity_label.setWordWrap(True)

        pkg_form.addRow(self.install_on_plugin_launch_check)
        pkg_form.addRow(self.restore_on_plain_launch_check)
        pkg_form.addRow("插件仓库地址", self.repo_url_edit)
        pkg_form.addRow("本地插件目录", local_row)
        pkg_form.addRow(pkg_btns)
        pkg_form.addRow(self.integrity_label)
        layout.addWidget(pkg_box)

        # 2. Companion Launch Behavior (HUD / Auto Monitor)
        launch_box = QGroupBox("Omini 伴随看板与预警设置")
        launch_form = QFormLayout(launch_box)
        launch_form.setSpacing(10)
        self.hud_check = QCheckBox("「带插件启动」时同时弹出 Omini 置顶悬浮胶囊（可选）")
        self.hud_check.setChecked(bool(cfg["floating_hud"]))
        self.monitor_check = QCheckBox("「带插件启动」时自动开启 Omini 上下文看板轮询")
        self.monitor_check.setChecked(bool(cfg["auto_monitor"]))
        self.switch_tab_check = QCheckBox("点击「带插件启动」后自动切换到「上下文看板」")
        self.switch_tab_check.setChecked(bool(cfg["auto_open_context_tab"]))
        self.alert_check = QCheckBox("启用上下文高占用预警提示")
        self.alert_check.setChecked(bool(cfg["low_quota_alert"]))
        self.warn_spin = _FormSpin()
        self.warn_spin.setRange(50, 98)
        self.warn_spin.setSuffix("%")
        self.warn_spin.setValue(int(cfg["context_warn_percent"]))
        self.poll_spin = _FormSpin()
        self.poll_spin.setRange(1, 30)
        self.poll_spin.setSuffix(" 秒")
        self.poll_spin.setValue(int(cfg["poll_interval_sec"]))

        launch_form.addRow(self.hud_check)
        launch_form.addRow(self.monitor_check)
        launch_form.addRow(self.switch_tab_check)
        launch_form.addRow(self.alert_check)
        launch_form.addRow("高占用预警阈值", self.warn_spin)
        launch_form.addRow("监控刷新间隔", self.poll_spin)
        layout.addWidget(launch_box)

        # 2. Language & Heatmap Appearance
        ui_box = QGroupBox("面板语言与热力图配色")
        ui_form = QFormLayout(ui_box)
        ui_form.setSpacing(10)
        self.lang_combo = _FormCombo()
        for code, label in PANEL_LANGUAGES:
            self.lang_combo.addItem(label, code)
        self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(cfg["panel_language"])))
        ui_form.addRow("插件面板语言", self.lang_combo)

        self.theme_combo = _FormCombo()
        for key, (label, _) in HEATMAP_PALETTES.items():
            self.theme_combo.addItem(label, key)
        self.theme_combo.addItem("自定义 5 档色板", "custom")
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(cfg["heatmap_theme"])))
        self.theme_combo.currentIndexChanged.connect(self._update_color_buttons)
        ui_form.addRow("热力图配色", self.theme_combo)

        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(8)
        self._color_buttons: list[QPushButton] = []
        for idx in range(5):
            btn = QPushButton(f"档位 {idx}")
            btn.clicked.connect(lambda _c=False, i=idx: self._pick_color(i))
            swatch_row.addWidget(btn)
            self._color_buttons.append(btn)
        swatch_row.addStretch()
        ui_form.addRow("5 档逐格调色", swatch_row)
        layout.addWidget(ui_box)

        # 3. Subscription & Cost Reference
        cost_box = QGroupBox("费用估算与订阅对比配置")
        cost_form = QFormLayout(cost_box)
        cost_form.setSpacing(10)
        sub = cfg["subscription"]
        self.plan_name = QLineEdit(sub["plan_name"])
        self.monthly_usd = _FormDoubleSpin()
        self.monthly_usd.setRange(0.0, 10000.0)
        self.monthly_usd.setPrefix("$ ")
        self.monthly_usd.setValue(float(sub["monthly_usd"]))
        self.currency_combo = _FormCombo()
        self.currency_combo.addItem("美元 (USD)", "USD")
        self.currency_combo.addItem("人民币 (CNY)", "CNY")
        self.currency_combo.setCurrentIndex(max(0, self.currency_combo.findData(sub["currency"])))
        self.rate_spin = _FormDoubleSpin()
        self.rate_spin.setRange(1.0, 50.0)
        self.rate_spin.setDecimals(2)
        self.rate_spin.setValue(float(sub["usd_to_cny"]))
        self.custom_pricing_edit = QPlainTextEdit(
            json.dumps(cfg.get("custom_pricing", {}), ensure_ascii=False, indent=2)
        )
        self.custom_pricing_edit.setFixedHeight(86)
        self.custom_pricing_edit.setPlaceholderText('可选 JSON，单位 USD/百万Token，如 {"gemini-4-neon": {"input": 2.5, "cached": 0.25, "output": 15}}')

        cost_form.addRow("订阅套餐名称", self.plan_name)
        cost_form.addRow("月费参考 (USD)", self.monthly_usd)
        cost_form.addRow("费用显示货币", self.currency_combo)
        cost_form.addRow("USD/CNY 汇率", self.rate_spin)
        cost_form.addRow("自定义模型单价", self.custom_pricing_edit)
        layout.addWidget(cost_box)

        # Save Row
        save_row = FlowLayout(spacing=10)
        self.save_button = QPushButton("保存插件设置")
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self.save_settings)
        save_row.addWidget(self.save_button)
        self.reset_button = QPushButton("恢复默认设置")
        self.reset_button.clicked.connect(self.reset_defaults)
        save_row.addWidget(self.reset_button)
        layout.addLayout(save_row)
        layout.addStretch()

        scroll = QScrollArea()
        scroll.setObjectName("assistantFormScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self._update_color_buttons()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_plugin_status(quiet=True)

    def _choose_local_plugin_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 antigravity-context-viewer 目录", self.local_dir_edit.text() or str(Path.home()))
        if folder:
            self.local_dir_edit.setText(folder)

    def _update_color_buttons(self) -> None:
        key = self.theme_combo.currentData()
        colors = self._custom_colors if key == "custom" else list(HEATMAP_PALETTES.get(key, HEATMAP_PALETTES["gold"])[1])
        is_custom = key == "custom"
        for idx, (btn, hex_color) in enumerate(zip(self._color_buttons, colors)):
            btn.setEnabled(is_custom)
            text_color = "#111111" if QColor(hex_color).lightness() > 140 else "#F4F1E9"
            btn.setText(f"L{idx} {hex_color}")
            btn.setStyleSheet(f"background: {hex_color}; color: {text_color}; border-radius: 6px; padding: 4px 8px;")

    def _pick_color(self, index: int) -> None:
        chosen = QColorDialog.getColor(QColor(self._custom_colors[index]), self, f"选择热力图档位 {index} 颜色")
        if chosen.isValid():
            self._custom_colors[index] = chosen.name().upper()
            self._update_color_buttons()

    def refresh_plugin_status(self, *, quiet: bool = False) -> dict[str, Any]:
        env = summarize_plugin_environment(self.root_dir, self._program_provider(), self.plugin_store.data)
        integrity = env["integrity"]
        node_text = f"Node.js {env['node_version']}" if env["node_path"] else "未检测到 Node.js（需要 >= 22.4）"
        cache_text = (
            f"已缓存 v{env['plugin_version']}" if env["cached"] and env["plugin_version"]
            else ("已缓存本地 cli.js" if env["cached"] else "未缓存（点击「带插件启动」将自动从 GitHub 下载）")
        )
        lines = [
            f"客户端状态：{integrity['message']}",
            f"运行环境：{node_text} · 插件包：{cache_text}",
        ]
        if integrity.get("asar_path"):
            lines.append(f"目标路径：{integrity['asar_path']}")
        self.integrity_label.setText("\n".join(lines))
        if not quiet:
            self._report("Antigravity 插件状态：" + integrity["message"], "antigravity.integrity")
        return env

    def check_host_integrity(self) -> None:
        self.refresh_plugin_status(quiet=False)

    def save_settings(self) -> None:
        try:
            raw_pricing = json.loads(self.custom_pricing_edit.toPlainText().strip() or "{}")
            if not isinstance(raw_pricing, dict):
                raise ValueError("自定义模型单价请填写 JSON 对象。")
        except ValueError as error:
            self._report("保存插件设置失败：" + str(error), "antigravity.plugin.save")
            return

        updated = copy.deepcopy(self.plugin_store.data)
        updated.update({
            "install_viewer_on_plugin_launch": self.install_on_plugin_launch_check.isChecked(),
            "restore_clean_on_plain_launch": self.restore_on_plain_launch_check.isChecked(),
            "plugin_repo_url": self.repo_url_edit.text().strip() or DEFAULT_PLUGIN_REPO_URL,
            "plugin_local_dir": self.local_dir_edit.text().strip(),
            "floating_hud": self.hud_check.isChecked(),
            "auto_monitor": self.monitor_check.isChecked(),
            "auto_open_context_tab": self.switch_tab_check.isChecked(),
            "low_quota_alert": self.alert_check.isChecked(),
            "context_warn_percent": int(self.warn_spin.value()),
            "poll_interval_sec": int(self.poll_spin.value()),
            "panel_language": self.lang_combo.currentData(),
            "heatmap_theme": self.theme_combo.currentData(),
            "custom_heatmap_colors": list(self._custom_colors),
            "subscription": {
                "plan_name": self.plan_name.text().strip() or "Pro",
                "monthly_usd": float(self.monthly_usd.value()),
                "currency": self.currency_combo.currentData(),
                "usd_to_cny": float(self.rate_spin.value()),
            },
            "custom_pricing": raw_pricing,
        })
        try:
            self.plugin_store.save(updated)
            self.repo_url_edit.setText(self.plugin_store.data["plugin_repo_url"])
            self.refresh_plugin_status(quiet=True)
            self.settings_saved.emit()
            self._report("Antigravity 插件设置已保存。", "antigravity.plugin.save")
        except (OSError, ValueError, RuntimeError) as error:
            self._report("保存插件设置失败：" + str(error), "antigravity.plugin.save")

    def reset_defaults(self) -> None:
        defaults = default_plugin_settings()
        try:
            self.plugin_store.save(defaults)
        except (OSError, ValueError, RuntimeError) as error:
            self._report("恢复默认设置失败：" + str(error), "antigravity.plugin.reset")
            return
        self.install_on_plugin_launch_check.setChecked(defaults["install_viewer_on_plugin_launch"])
        self.restore_on_plain_launch_check.setChecked(defaults["restore_clean_on_plain_launch"])
        self.repo_url_edit.setText(defaults["plugin_repo_url"])
        self.local_dir_edit.setText(defaults["plugin_local_dir"])
        self.hud_check.setChecked(defaults["floating_hud"])
        self.monitor_check.setChecked(defaults["auto_monitor"])
        self.switch_tab_check.setChecked(defaults["auto_open_context_tab"])
        self.alert_check.setChecked(defaults["low_quota_alert"])
        self.warn_spin.setValue(defaults["context_warn_percent"])
        self.poll_spin.setValue(defaults["poll_interval_sec"])
        self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(defaults["panel_language"])))
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(defaults["heatmap_theme"])))
        self._custom_colors = list(defaults["custom_heatmap_colors"])
        self.plan_name.setText(defaults["subscription"]["plan_name"])
        self.monthly_usd.setValue(defaults["subscription"]["monthly_usd"])
        self.currency_combo.setCurrentIndex(max(0, self.currency_combo.findData(defaults["subscription"]["currency"])))
        self.rate_spin.setValue(defaults["subscription"]["usd_to_cny"])
        self.custom_pricing_edit.setPlainText("{}")
        self._update_color_buttons()
        self.refresh_plugin_status(quiet=True)
        self.settings_saved.emit()
        self._report("Antigravity 插件设置已恢复默认。", "antigravity.plugin.reset")
