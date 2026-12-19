"""Reusable Token usage statistics dashboard with customizable 5-level activity heatmap."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from antigravity_plugin import HEATMAP_PALETTES, active_heatmap_colors
from extra_token_stats import (
    ExtraUsageImportPreview,
    import_extra_usage,
    preview_extra_usage,
    scan_extra_usage,
)
from token_stats import (
    PERIOD_OPTIONS,
    export_usage_csv,
    export_usage_json,
    format_currency,
    format_tokens,
    scan_antigravity_usage,
    scan_codex_usage,
)
from ui_layout import FlowLayout, wheel_to_scroll_area

_CLIENT_EXPORT_NAMES = {
    "codex": "Codex",
    "antigravity": "Antigravity",
    "claude_desktop": "Claude-Desktop",
    "deepseek": "DeepSeek-Harness",
}
_IMPORTED_USAGE_CLIENTS = {"claude_desktop", "deepseek"}
_HEATMAP_HINT = "悬停查看单日用量，点击保留明细。"
_EMPTY_CELL_EDGE = QColor(133, 151, 172, 85)


def _wheel_to_scroll(widget: QWidget, event) -> None:
    wheel_to_scroll_area(widget, event)


class _StatsComboBox(QComboBox):
    def wheelEvent(self, event) -> None:
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            _wheel_to_scroll(self, event)


class _StatsScanWorker(QThread):
    def __init__(self, loader: Callable[[], Any], on_result: Callable[[Any], None], parent=None):
        super().__init__(parent)
        self._loader = loader
        self.on_result = on_result
        self.result = None
        self.error = None

    def run(self) -> None:
        try:
            self.result = self._loader()
        except Exception as error:
            self.error = str(error)


class ActivityHeatmapWidget(QWidget):
    """GitHub-style 5-level daily Token activity heatmap with hover details."""

    date_clicked = Signal(str, object)
    _TOP = 24
    _ROW = 19
    _GAP = 4

    def __init__(self, parent=None, *, weeks: int = 20):
        super().__init__(parent)
        self._weeks = weeks
        self._daily: dict[str, dict[str, Any]] = {}
        self._colors: tuple[str, str, str, str, str] = HEATMAP_PALETTES["gold"][1]
        self._cells: list[tuple[QRect, str, dict[str, Any], int]] = []
        self._hover_date = ""
        self._selected_date = ""
        self.setAccessibleName(f"近 {weeks} 周每日 Token 用量")
        self.setMouseTracking(True)
        self.setFixedHeight(self._TOP + 7 * self._ROW)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_colors(self, colors: tuple[str, str, str, str, str]) -> None:
        self._colors = colors
        self.update()

    def set_data(self, daily_map: dict[str, dict[str, Any]]) -> None:
        self._daily = daily_map or {}
        self._hover_date = self._selected_date = ""
        self._rebuild_cells()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rebuild_cells()

    def _level_for(self, total: int, max_total: int) -> int:
        if total <= 0 or max_total <= 0:
            return 0
        ratio = total / max_total
        if ratio < 0.15:
            return 1
        if ratio < 0.40:
            return 2
        if ratio < 0.72:
            return 3
        return 4

    def _rebuild_cells(self) -> None:
        self._cells = []
        left_pad = 35
        gap = self._GAP if self.width() >= 360 else 3
        span = max(self._weeks, self.width() - left_pad + gap - 2)
        today = datetime.now().astimezone().date()
        # Each column starts on Monday. The last column ends at today.
        end_sunday = today + timedelta(days=(6 - today.weekday()))
        start_day = end_sunday - timedelta(days=self._weeks * 7 - 1)
        start, end = start_day.isoformat(), today.isoformat()
        max_total = max((int(v.get("total", 0)) for k, v in self._daily.items() if start <= k <= end), default=0)

        for col in range(self._weeks):
            x = left_pad + col * span // self._weeks
            width = max(1, left_pad + (col + 1) * span // self._weeks - x - gap)
            for row in range(7):
                day = start_day + timedelta(days=col * 7 + row)
                if day > today:
                    continue
                key = day.isoformat()
                entry = self._daily.get(key, {"date": key, "total": 0, "input": 0, "cache": 0, "output": 0, "calls": 0})
                level = self._level_for(int(entry.get("total", 0)), max_total)
                rect = QRect(x, self._TOP + row * self._ROW, width, self._ROW - self._GAP)
                self._cells.append((rect, key, entry, level))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._cells:
            self._rebuild_cells()

        muted = self.palette().color(self.palette().ColorRole.PlaceholderText)
        painter.setPen(muted)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)

        for row, day in ((0, "周一"), (2, "周三"), (4, "周五"), (6, "周日")):
            painter.drawText(QRect(0, self._TOP + row * self._ROW - 2, 28, self._ROW),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, day)
        # Draw the latest month first so its label always fits at the right edge.
        last_x = self.width()
        for rect, key, _, _ in reversed(self._cells[::7]):
            if int(key[-2:]) <= 7 or key == self._cells[0][1]:
                label = f"{int(key[5:7])}月"
                width = painter.fontMetrics().horizontalAdvance(label)
                x = min(self.width() - width - 1, rect.x())
                if x + width <= last_x:
                    painter.drawText(x, 15, label)
                    last_x = x - 5

        empty_edge = QPen(_EMPTY_CELL_EDGE, 1)
        focus = QPen(self.palette().color(self.palette().ColorRole.Link), 1.8)
        for rect, key, _entry, level in self._cells:
            path = QPainterPath()
            path.addRoundedRect(rect.toRectF(), 3.0, 3.0)
            painter.fillPath(path, QColor(self._colors[level]))
            selected = key in (self._hover_date, self._selected_date)
            if selected or not level:
                painter.setPen(focus if selected else empty_edge)
                painter.drawPath(path)

    def _hit_cell(self, pos: QPoint):
        for rect, key, entry, level in self._cells:
            if rect.contains(pos):
                return key, entry, level
        return None

    def mouseMoveEvent(self, event) -> None:
        hit = self._hit_cell(event.position().toPoint())
        if hit:
            key, entry, _ = hit
            if key != self._hover_date:
                self._hover_date = key
                self.update()
            tip = (
                f"{key}\n"
                f"总 Token：{format_tokens(entry.get('total', 0))}\n"
                f"输入：{format_tokens(entry.get('input', 0))} · 缓存：{format_tokens(entry.get('cache', 0))} · 输出：{format_tokens(entry.get('output', 0))}\n"
                f"调用次数：{entry.get('calls', 0)}"
            )
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            if self._hover_date:
                self._hover_date = ""
                self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_date:
            self._hover_date = ""
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        hit = self._hit_cell(event.position().toPoint())
        if hit and event.button() == Qt.MouseButton.LeftButton:
            self._selected_date = hit[0]
            self.update()
            self.date_clicked.emit(hit[0], hit[1])
        super().mousePressEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(420, self.minimumHeight())


class _MetricCard(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("metricCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(3)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("muted")
        self.value_label = QLabel("—")
        self.value_label.setObjectName("metricValue")
        self.value_label.setWordWrap(True)
        self.detail_label = QLabel("")
        self.detail_label.setObjectName("muted")
        self.detail_label.setWordWrap(True)
        self.detail_label.hide()
        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.detail_label)

    def set_metric(self, value: str, detail: str = "") -> None:
        self.value_label.setText(value)
        self.detail_label.setText(detail)
        self.detail_label.setVisible(bool(detail))


class _MetricGrid(QWidget):
    """Keep equal-width cards without forcing a minimum width on the scroll area."""

    def __init__(self, *cards: _MetricCard):
        super().__init__()
        self.cards = cards
        self.columns = 0
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._arrange()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        columns = 4 if self.width() >= 880 else 2 if self.width() >= 390 else 1
        if self.columns == columns:
            return
        self.columns = columns
        for index, card in enumerate(self.cards):
            self.grid.removeWidget(card)
            self.grid.addWidget(card, *divmod(index, columns))
            self.grid.setColumnStretch(index, int(index < columns))


class _StatsTable(QTableWidget):
    """Reserve space for the row label and scroll the table independently."""

    def __init__(self, headers: list[str]):
        super().__init__(0, len(headers))
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setHorizontalHeaderLabels(headers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(34)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.sectionResized.connect(self._fit_first_column)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_first_column()

    def _fit_first_column(self, changed: int = -1) -> None:
        if changed == 0:
            return
        other_width = sum(self.columnWidth(column) for column in range(1, self.columnCount()))
        self.setColumnWidth(0, max(152, self.viewport().width() - other_width))

    def set_row(self, index: int, values: tuple, detail: str = "") -> None:
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setToolTip(f"{value}\n{detail}" if not column and detail else str(value))
            if column:
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setItem(index, column, item)


class TokenStatsPanel(QWidget):
    """Display one client's Token usage with its own sources and exports."""

    def __init__(
        self,
        mode: str,
        *,
        workspace_root: Path,
        settings_provider: Callable[[], dict[str, Any]] | None = None,
        report_callback: Callable[[str, str], None] | None = None,
        ag_dir: Path | None = None,
        codex_homes: list[tuple[str, Path]] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.mode = mode
        self._compact = mode == "antigravity"
        self._export_name = _CLIENT_EXPORT_NAMES[mode]
        self._supports_import = mode in _IMPORTED_USAGE_CLIENTS
        self.workspace_root = Path(workspace_root)
        self._settings_provider = settings_provider
        self._report = report_callback
        self._ag_dir = ag_dir
        self._codex_homes = codex_homes
        self._worker: _StatsScanWorker | None = None
        self._stopping = False
        self._loaded_once = False
        self.last_report: dict[str, Any] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 16, 0, 16)
        layout.setSpacing(12)

        bar_layout = QVBoxLayout()
        bar_layout.setSpacing(8)
        controls = FlowLayout(spacing=8)

        self.period_combo = _StatsComboBox()
        self.period_combo.setAccessibleName("统计时段")
        for key, label in PERIOD_OPTIONS:
            self.period_combo.addItem(label, key)
        self.period_combo.setCurrentIndex(self.period_combo.findData("30d"))
        controls.addWidget(self.period_combo)

        self.scope_combo = _StatsComboBox()
        self.scope_combo.setAccessibleName("用量来源")
        if mode == "antigravity":
            for key, label in (("desktop", "Antigravity 桌面端"), ("cli", "Antigravity CLI"), ("all", "全部 Antigravity 来源")):
                self.scope_combo.addItem(label, key)
        elif mode == "codex":
            for key, label in (("all", "全部 Codex 环境"), ("native", "官方原生 ~/.codex"), ("isolated", "Omini 隔离环境")):
                self.scope_combo.addItem(label, key)
        if self.scope_combo.count():
            controls.addWidget(self.scope_combo)
        else:
            self.scope_combo.hide()

        self.refresh_button = QPushButton("立即刷新")
        self.refresh_button.setObjectName("primary")
        self.refresh_button.clicked.connect(self.refresh)
        controls.addWidget(self.refresh_button)

        self.import_button = None
        if self._supports_import:
            self.import_button = QPushButton("导入用量 JSON")
            self.import_button.setToolTip("先预览用量，再选择追加或替换。")
            self.import_button.clicked.connect(self.import_data)
            template_button = QPushButton("保存导入模板")
            template_button.clicked.connect(self.save_import_template)
            controls.addWidget(self._actions(self.import_button, template_button))

        self.export_csv_button = QPushButton("导出 CSV")
        self.export_csv_button.clicked.connect(lambda: self.export_data("csv"))
        self.export_json_button = QPushButton("导出 JSON")
        self.export_json_button.clicked.connect(lambda: self.export_data("json"))
        exports = self._actions(self.export_csv_button, self.export_json_button)
        if not self._compact:
            controls.addWidget(exports)
        bar_layout.addLayout(controls)

        self.status_label = QLabel("点击「立即刷新」扫描本机 Token 使用记录。")
        self.status_label.setObjectName("muted")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        bar_layout.addWidget(self.status_label)
        layout.addLayout(bar_layout)

        self.card_total = _MetricCard("总 Token 用量")
        if self._compact:
            layout.addWidget(self.card_total)
        else:
            self.card_input = _MetricCard("未命中输入 Token")
            self.card_output = _MetricCard("输出 Token")
            self.card_cost = _MetricCard("参考 API 费用")
            layout.addWidget(_MetricGrid(self.card_total, self.card_input, self.card_output, self.card_cost))

        # Activity Heatmap
        heat_box = QFrame()
        heat_box.setObjectName("metricCard")
        heat_layout = QVBoxLayout(heat_box)
        heat_layout.setContentsMargins(14, 10, 14, 12)
        heat_layout.setSpacing(8)
        heat_title = QLabel("近 20 周活跃热力图")
        heat_title.setObjectName("sectionTitle")
        heat_title.setWordWrap(True)
        heading = QHBoxLayout()
        heading.addWidget(heat_title, 1)
        self.palette_combo = None
        if not self._compact:
            self.palette_combo = _StatsComboBox()
            self.palette_combo.setAccessibleName("热力图配色")
            self.palette_combo.setToolTip("热力图配色")
            for key, (label, _) in HEATMAP_PALETTES.items():
                self.palette_combo.addItem(label, key)
            self.palette_combo.addItem("自定义", "custom")
            self.palette_combo.currentIndexChanged.connect(self._palette_changed)
            heading.addWidget(self.palette_combo)
        heat_layout.addLayout(heading)
        self.heatmap = ActivityHeatmapWidget(self, weeks=20)
        self.heatmap.date_clicked.connect(self._on_heatmap_clicked)
        heat_layout.addWidget(self.heatmap)
        legend_row = QHBoxLayout()
        legend_row.setSpacing(5)
        self.heatmap_detail = QLabel(_HEATMAP_HINT)
        self.heatmap_detail.setObjectName("muted")
        self.heatmap_detail.setWordWrap(True)
        legend_row.addWidget(self.heatmap_detail, 1)
        legend_row.addSpacing(6)
        less = QLabel("少")
        less.setObjectName("muted")
        legend_row.addWidget(less)
        self._legend_swatches: list[QFrame] = []
        for _ in range(5):
            swatch = QFrame()
            swatch.setFixedSize(12, 12)
            legend_row.addWidget(swatch)
            self._legend_swatches.append(swatch)
        more = QLabel("多")
        more.setObjectName("muted")
        legend_row.addWidget(more)
        heat_layout.addLayout(legend_row)
        layout.addWidget(heat_box)

        # Detail Tables
        self.detail_tabs = QTabWidget()
        self.detail_tabs.setUsesScrollButtons(True)
        self.models_table = _StatsTable(
            ["模型", "调用数", "总 Token"] if self._compact
            else ["模型", "调用数", "输入", "缓存读取", "缓存命中", "输出", "推理", "总 Token", "预估费用"],
        )
        self.detail_tabs.addTab(self.models_table, "按模型统计")

        self.sessions_table = _StatsTable(
            ["会话 / 项目", "来源", "总 Token", "最后活跃时间"] if self._compact
            else ["会话 / 项目", "模型", "来源", "总 Token", "最新上下文占比", "最后活跃时间"],
        )
        self.detail_tabs.addTab(self.sessions_table, "最近会话")

        self.daily_table = _StatsTable(
            ["日期", "调用数", "总 Token"] if self._compact
            else ["日期", "调用数", "输入", "缓存读取", "输出", "总 Token", "预估费用"],
        )
        self.detail_tabs.addTab(self.daily_table, "按日期汇总")

        if mode == "codex":
            self.workspaces_table = _StatsTable(["工作区目录", "会话数", "调用数", "总 Token", "预估费用"])
            self.detail_tabs.addTab(self.workspaces_table, "按工作区统计")
        else:
            self.workspaces_table = None

        self.detail_tabs.setMinimumHeight(250)
        if self._compact:
            self.details_button = QPushButton("明细和导出")
            self.details_button.setCheckable(True)
            details = QWidget()
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(0, 0, 0, 0)
            details_layout.addWidget(self.detail_tabs)
            details_layout.addWidget(exports, alignment=Qt.AlignmentFlag.AlignLeft)
            details.hide()
            self.details_button.toggled.connect(details.setVisible)
            layout.addWidget(self.details_button, alignment=Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(details)
            layout.addStretch()
        else:
            layout.addWidget(self.detail_tabs, 1)
            note = QLabel(
                "用量导入支持追加和替换。请从导入模板查看字段。"
                if self._supports_import else "费用按参考单价估算，实际金额请以服务商账单为准。"
            )
            note.setObjectName("muted")
            note.setWordWrap(True)
            layout.addWidget(note)

        scroll = QScrollArea()
        scroll.setObjectName("assistantFormScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.period_combo.currentIndexChanged.connect(self.refresh)
        self.scope_combo.currentIndexChanged.connect(self.refresh)
        self._set_scanning(False)
        self.sync_appearance()

    @staticmethod
    def _actions(*buttons: QPushButton) -> QWidget:
        """Keep related buttons together when the toolbar wraps."""
        group = QWidget()
        actions = QHBoxLayout(group)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        for button in buttons:
            actions.addWidget(button)
        return group

    def _current_settings(self) -> dict[str, Any]:
        return self._settings_provider() if self._settings_provider else {}

    def sync_appearance(self, *, dark: bool = True) -> None:
        if self.palette_combo is None:
            self._apply_palette_colors(active_heatmap_colors({}, dark=dark))
            return
        settings = self._current_settings()
        theme_key = settings.get("heatmap_theme", "gold")
        idx = self.palette_combo.findData(theme_key)
        if idx >= 0 and self.palette_combo.currentIndex() != idx:
            prev = self.palette_combo.blockSignals(True)
            self.palette_combo.setCurrentIndex(idx)
            self.palette_combo.blockSignals(prev)
        self._apply_palette_colors(active_heatmap_colors(settings, dark=dark))

    def _palette_changed(self) -> None:
        key = self.palette_combo.currentData()
        settings = dict(self._current_settings())
        settings["heatmap_theme"] = key
        dark = self.palette().color(self.palette().ColorRole.Window).lightness() < 128
        self._apply_palette_colors(active_heatmap_colors(settings, dark=dark))

    def _apply_palette_colors(self, colors: tuple[str, str, str, str, str]) -> None:
        self.heatmap.set_colors(colors)
        for index, (swatch, color) in enumerate(zip(self._legend_swatches, colors)):
            edge = "" if index else f"border: 1px solid {_EMPTY_CELL_EDGE.name(QColor.NameFormat.HexArgb)};"
            swatch.setStyleSheet(f"background: {color}; border-radius: 3px; {edge}")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._loaded_once and not self._stopping:
            self.refresh()

    def refresh(self) -> None:
        self._start_scan()

    def _selected_filters(self) -> tuple[str, str]:
        return self.period_combo.currentData() or "30d", self.scope_combo.currentData() or "all"

    def _report_matches_filters(self) -> bool:
        period, scope = self._selected_filters()
        report = self.last_report
        return report is not None and report.get("period") == period and (
            self._supports_import or report.get("source_filter") == scope
        )

    def _start_scan(self, selection: tuple[Path, str, ExtraUsageImportPreview] | None = None) -> None:
        if self._stopping or self._worker is not None:
            return
        self._loaded_once = True
        period, scope = self._selected_filters()
        settings = self._current_settings()

        def load() -> dict[str, Any]:
            if self._supports_import:
                if selection is not None:
                    path, action, preview = selection
                    import_extra_usage(self.mode, path, workspace_root=self.workspace_root,
                                       action=action, preview=preview)
                return scan_extra_usage(self.mode, workspace_root=self.workspace_root, period=period)
            if self._compact:
                return scan_antigravity_usage(
                    ag_dir=self._ag_dir,
                    period=period,
                    source_filter=scope,
                    custom_pricing=settings.get("custom_pricing"),
                    custom_context_limits=settings.get("model_context_limits"),
                )
            return scan_codex_usage(
                codex_homes=self._codex_homes,
                workspace_root=self.workspace_root,
                period=period,
                scope_filter=scope,
                custom_pricing=settings.get("custom_pricing"),
            )

        status = "正在导入用量…" if selection else "正在读取本机 Token 用量…"
        self._start_work(load, status, self._on_report)

    def _start_work(self, loader, status: str, on_result) -> None:
        if self._stopping or self._worker is not None:
            return
        self._set_scanning(True)
        self.status_label.setText(status)
        worker = _StatsScanWorker(loader, on_result, self)
        self._worker = worker
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _set_scanning(self, scanning: bool) -> None:
        for control in (self.refresh_button, self.period_combo, self.scope_combo, self.import_button):
            if control is not None:
                control.setEnabled(not scanning)
        can_export = not scanning and self._report_matches_filters()
        self.export_csv_button.setEnabled(can_export)
        self.export_json_button.setEnabled(can_export)

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is not self._worker or worker is None:
            return
        self._worker = None
        worker.deleteLater()
        if self._stopping:
            return
        try:
            if worker.error is not None:
                message = "Token 数据处理失败：" + worker.error
                if self.last_report is not None:
                    message += "。下方保留上次成功的统计。"
                self.status_label.setText(message)
            else:
                worker.on_result(worker.result)
        finally:
            if self._worker is None and not self._stopping:
                self._set_scanning(False)

    def _on_report(self, report: dict[str, Any]) -> None:
        if self._stopping:
            return
        self.last_report = report
        summary = report.get("summary", {})
        settings = self._current_settings()
        sub = settings.get("subscription", {}) if isinstance(settings.get("subscription"), dict) else {}
        currency = sub.get("currency", "USD")
        rate = float(sub.get("usd_to_cny", 7.2))
        total = summary.get("total_tokens", 0)
        calls = summary.get("calls", 0)
        sessions = summary.get("sessions", 0)
        active_days = summary.get("active_days", 0)
        self.card_total.set_metric(
            format_tokens(total),
            f"{sessions:,} 会话 · {calls:,} 调用 · 活跃{active_days}天",
        )

        if not self._compact:
            inp = summary.get("input_tokens", 0)
            cache = summary.get("cache_tokens", 0)
            hit = summary.get("cache_hit_rate", 0.0)
            self.card_input.set_metric(
                format_tokens(inp),
                f"缓存读取 {format_tokens(cache)} · 命中 {hit:.1f}%",
            )
            out = summary.get("output_tokens", 0)
            reasoning = summary.get("reasoning_tokens", 0)
            self.card_output.set_metric(format_tokens(out), f"含推理 Token {format_tokens(reasoning)}")

            cost_usd = float(summary.get("cost_usd") or 0.0)
            priced_calls = summary.get("priced_calls", 0)
            cost_text = format_currency(cost_usd, currency, rate) if priced_calls else "—"
            self.card_cost.set_metric(cost_text, f"已计价调用 {priced_calls:,} / {calls:,}")

        self.heatmap.set_data(report.get("heatmap", {}))
        self.heatmap_detail.setText(_HEATMAP_HINT)
        self._populate_models(report.get("models", []), currency, rate)
        self._populate_sessions(report.get("sessions", []))
        self._populate_daily(report.get("daily", []), currency, rate)
        if self.workspaces_table is not None:
            self._populate_workspaces(report.get("workspaces", []), currency, rate)

        source_hint = ""
        if self.mode == "codex":
            homes = report.get("homes_scanned", [])
            source_hint = f" · 已扫描 {len(homes)} 个 Codex 目录"
        self.status_label.setText(
            report.get("source_message") or f"统计更新于 {report.get('generated_at', '')}{source_hint}。"
        )

    def _populate_models(self, rows: list[dict[str, Any]], currency: str, rate: float) -> None:
        table = self.models_table
        table.setRowCount(len(rows))
        for idx, row in enumerate(rows):
            model = row.get("model", "unknown")
            calls = f"{row.get('calls', 0):,}"
            total = format_tokens(row.get("total", 0))
            values = (model, calls, total) if self._compact else (
                model,
                calls,
                format_tokens(row.get("input", 0)),
                format_tokens(row.get("cache", 0)),
                f"{row.get('cache_hit_rate', 0.0):.1f}%",
                format_tokens(row.get("output", 0)),
                format_tokens(row.get("reasoning", 0)),
                total,
                format_currency(row["cost_usd"], currency, rate) if row.get("cost_usd") is not None else "—",
            )
            table.set_row(idx, values)

    def _populate_sessions(self, rows: list[dict[str, Any]]) -> None:
        table = self.sessions_table
        table.setRowCount(len(rows))
        source_labels = {
            "desktop": "桌面端", "cli": "CLI", "native": "官方原生",
            "isolated": "Omini 隔离", "imported": "手动导入", "unknown": "来源未标记",
        }
        for idx, row in enumerate(rows):
            limit = row.get("context_limit", 0)
            ctx_text = (
                f"{format_tokens(row.get('context_tokens', 0))} / {format_tokens(limit)} "
                f"({row.get('context_percent', 0):.1f}%)" if limit else "—"
            )
            title = row.get("title") or row.get("id", "")[:12]
            source = row.get("source", "")
            source = source_labels.get(source, source)
            total = format_tokens(row.get("total_tokens", 0))
            last_active = row.get("last_active", "")
            values = (title, source, total, last_active) if self._compact else (
                title, row.get("model", "unknown"), source, total, ctx_text, last_active,
            )
            table.set_row(idx, values, row.get("workspace") or row.get("id", ""))

    def _populate_daily(self, rows: list[dict[str, Any]], currency: str, rate: float) -> None:
        table = self.daily_table
        table.setRowCount(len(rows))
        for idx, row in enumerate(rows):
            date = row.get("date", "")
            calls = f"{row.get('calls', 0):,}"
            total = format_tokens(row.get("total", 0))
            values = (date, calls, total) if self._compact else (
                date, calls,
                format_tokens(row.get("input", 0)),
                format_tokens(row.get("cache", 0)),
                format_tokens(row.get("output", 0)),
                total,
                format_currency(row["cost_usd"], currency, rate) if row.get("cost_usd") is not None else "—",
            )
            table.set_row(idx, values)

    def _populate_workspaces(self, rows: list[dict[str, Any]], currency: str, rate: float) -> None:
        table = self.workspaces_table
        if table is None:
            return
        table.setRowCount(len(rows))
        for idx, row in enumerate(rows):
            values = (
                row.get("workspace", ""),
                str(row.get("sessions", 0)),
                f"{row.get('calls', 0):,}",
                format_tokens(row.get("total", 0)),
                format_currency(row["cost_usd"], currency, rate) if row.get("cost_usd") is not None else "—",
            )
            table.set_row(idx, values)

    def _on_heatmap_clicked(self, date_str: str, entry: dict[str, Any]) -> None:
        self.heatmap_detail.setText(
            f"{date_str}：总计 {format_tokens(entry.get('total', 0))} · "
            f"输入 {format_tokens(entry.get('input', 0))} · 缓存 {format_tokens(entry.get('cache', 0))} · "
            f"输出 {format_tokens(entry.get('output', 0))} · 调用 {entry.get('calls', 0)} 次"
        )

    def import_data(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入此客户端的用量记录", "", "JSON 文件 (*.json)")
        if path:
            source = Path(path)
            self._start_work(
                lambda: preview_extra_usage(self.mode, source, workspace_root=self.workspace_root),
                "正在检查用量文件…",
                lambda preview: self._confirm_import(source, preview),
            )

    def _confirm_import(self, source: Path, preview: ExtraUsageImportPreview) -> None:
        label = "Claude 桌面端" if self.mode == "claude_desktop" else "DeepSeek Harness"
        date_range = preview.first_date
        if preview.last_date != preview.first_date:
            date_range += " 至 " + preview.last_date
        dialog = QMessageBox(self)
        dialog.setWindowTitle("预览用量导入")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"{label} · {preview.record_count:,} 条用量记录\n日期 {date_range}")
        description = (
            f"当前有 {preview.existing_count:,} 条记录。追加将新增 {preview.append_count:,} 条，"
            f"跳过 {preview.duplicate_count:,} 条重复记录。替换将用本文件覆盖该客户端的已有记录。"
        )
        if preview.snapshot_damaged:
            description = "本机用量记录已损坏。选择替换会先将原文件备份到 token-usage/recovery，再导入本次记录。"
        elif preview.append_conflict_count:
            description += f" 有 {preview.append_conflict_count:,} 条调用编号冲突，请检查源文件或选择替换。"
        dialog.setInformativeText(description)
        append = dialog.addButton("追加记录", QMessageBox.ButtonRole.AcceptRole)
        replace = dialog.addButton("替换全部记录", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        append.setEnabled(not preview.snapshot_damaged and preview.append_conflict_count == 0)
        dialog.setDefaultButton(append if append.isEnabled() else cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        chosen = dialog.clickedButton()
        dialog.deleteLater()
        if chosen is append:
            self._start_scan((source, "append", preview))
        elif chosen is replace:
            self._start_scan((source, "replace", preview))
        elif not self._stopping:
            self.status_label.setText("已取消导入，原记录已保留。")

    def save_import_template(self) -> None:
        name = f"Omini-{self._export_name}-Usage-Template.json"
        path, _ = QFileDialog.getSaveFileName(self, "保存用量导入模板", name, "JSON 文件 (*.json)")
        if not path:
            return
        template = {
            "client": self.mode,
            "records": [],
            "example_record": {
                "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
                "model": "model-id",
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "reasoning_tokens": 0,
                "session_id": "session-id",
                "call_id": "unique-call-id",
            },
        }
        try:
            export_usage_json(template, Path(path))
            self.status_label.setText("已保存模板。打开文件后，将该客户端的实际用量记录填入 records。")
        except OSError as error:
            self.status_label.setText("模板保存失败：" + str(error))

    def export_data(self, fmt: str) -> None:
        if self._worker is not None:
            return
        if not self._report_matches_filters():
            self.status_label.setText("当前筛选暂无可导出的统计，请先刷新。")
            return
        prefix = f"Omini-{self._export_name}-Token"
        if fmt == "csv":
            path, _ = QFileDialog.getSaveFileName(self, "导出 Token 统计 CSV", f"{prefix}.csv", "CSV 文件 (*.csv)")
        else:
            path, _ = QFileDialog.getSaveFileName(self, "导出 Token 统计 JSON", f"{prefix}.json", "JSON 文件 (*.json)")
        if not path:
            return
        try:
            if fmt == "csv":
                export_usage_csv(self.last_report, Path(path))
            else:
                export_usage_json(self.last_report, Path(path))
            self.status_label.setText(f"已导出统计文件：{Path(path).name}")
            if self._report:
                self._report(f"{prefix} 统计已导出至 {Path(path).name}。", "tokens.export")
        except OSError as error:
            self.status_label.setText("导出失败：" + str(error))

    def stop(self) -> None:
        self._stopping = True
        worker = self._worker
        if worker is not None:
            worker.requestInterruption()
            if not worker.isRunning() or worker.wait(15000):
                self._worker = None
                worker.deleteLater()
