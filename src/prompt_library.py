"""Local prompt library and its desktop editor."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import (
    QLockFile,
    QPoint,
    QPointF,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QShortcut,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from assistant_data import READ_ERRORS, read_protected, write_protected

_UNTITLED = "未命名提示词"
_CONFLICT_SUFFIX = "（冲突副本）"
_AUTOSAVE_DELAY_MS = 650
CARD_NAME_ROLE = Qt.ItemDataRole.UserRole + 1
_CARD_PREVIEW_ROLE = Qt.ItemDataRole.UserRole + 2


def _valid_library(data: dict) -> bool:
    prompts = data.get("prompts")
    return isinstance(prompts, dict) and all(
        prompt_id and isinstance(value, dict)
        and isinstance(value.get("title"), str) and value["title"].strip()
        and isinstance(value.get("body"), str)
        for prompt_id, value in prompts.items()
    )


class PromptLibraryStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "prompt-library.json"
        self.writable = True
        try:
            data, self.notice = self._read()
            self.prompts = data["prompts"]
        except READ_ERRORS:
            self.prompts = {}
            self.writable = False
            self.notice = "读取提示词失败，原文件和备份已保留。"

    def _read(self) -> tuple[dict, str]:
        return read_protected(self.path, {"prompts": {}}, _valid_library)

    def update(self, prompt_id: str, value: dict | None, *, expected: dict | None) -> tuple[str, bool]:
        """Return the resulting prompt ID and whether the loaded version had changed."""
        if not self.writable:
            raise ValueError(self.notice)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        if not lock.tryLock(0):
            raise OSError("提示词库正在使用。")
        try:
            data, recovered = self._read()
            prompts = data["prompts"]
            previous = prompts.get(prompt_id)
            conflict = previous != expected and previous != value
            if conflict and value is None:
                self.prompts = prompts
                return prompt_id, True
            if conflict:
                prompt_id = uuid4().hex
                value = {**value, "conflict_copy": True}
            if value is None:
                prompts.pop(prompt_id, None)
            else:
                prompts[prompt_id] = value
            if conflict or previous != value or recovered:
                write_protected(self.path, data, recovered=bool(recovered))
            self.prompts = prompts
            return prompt_id, conflict
        finally:
            lock.unlock()


def _document_body(prompt: dict | None) -> str:
    if prompt is None:
        return ""
    if prompt["body"] or prompt.get("body_only"):
        return prompt["body"]
    # Early versions could save a prompt whose only content was its title.
    return "" if prompt["title"] == _UNTITLED else prompt["title"]


def _preview_text(body: str, limit: int = 140) -> str:
    snippet = body.lstrip()
    text = " ".join(snippet[:limit].split())
    return (text + "…" if len(snippet) > limit else text) or "空白提示词"


def _saved_card_name(prompt: dict) -> str:
    if "card_name" in prompt:
        name = prompt["card_name"]
        return name.strip() if isinstance(name, str) else ""
    legacy_title = prompt["title"].strip()
    return "" if legacy_title in (_UNTITLED, _UNTITLED + _CONFLICT_SUFFIX) else legacy_title


def _card_contents(prompt: dict, body: str) -> tuple[str, str]:
    name = _saved_card_name(prompt)
    first_line, _, remaining = body.lstrip().partition("\n")
    first_line = " ".join(first_line.split())
    preview = remaining if not name or first_line == name else body
    name = name or first_line or "空白提示词"
    legacy_conflict = prompt["title"] == _UNTITLED + _CONFLICT_SUFFIX
    if (prompt.get("conflict_copy") or legacy_conflict) and not name.endswith(_CONFLICT_SUFFIX):
        name += _CONFLICT_SUFFIX
    return name, _preview_text(preview) if preview.strip() else ""


_CARD_GAP = 12
_MIN_CELL = 160
_MAX_CELL = 226


def _draw_document(painter: QPainter, rect: QRect, palette: QPalette) -> None:
    """Render the same prompt symbol at card and empty-state sizes."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / 28, rect.height() / 28)
    accent = palette.color(QPalette.ColorRole.Highlight)
    fill = palette.color(QPalette.ColorRole.Highlight)
    fill.setAlpha(42)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawRoundedRect(0, 0, 28, 28, 8, 8)
    ink = accent if palette.color(QPalette.ColorRole.ToolTipBase).lightness() < 128 else accent.darker(205)
    painter.setPen(QPen(ink, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(8, 6, 12, 16, 2, 2)
    for y, end in ((11, 17), (14, 17), (17, 15)):
        painter.drawLine(11, y, end, y)
    painter.restore()


class _EmptyPromptIcon(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(56, 56)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        _draw_document(painter, self.rect(), self.palette())
        painter.end()


class _PromptList(QListWidget):
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Reserve a scrollbar gutter even when Qt has not shown the bar yet.
        # Otherwise the last column can repeatedly move into and out of view.
        columns = max(1, self.width() // _MIN_CELL)
        available = self.width() - self.verticalScrollBar().sizeHint().width()
        pitch = min(_MAX_CELL, available // columns)
        if pitch > _CARD_GAP and pitch != self.gridSize().width():
            self.setGridSize(QSize(pitch, pitch))


class _PromptCardDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        side = self.parent().gridSize().width() - _CARD_GAP
        return QSize(side, side)

    def paint(self, painter, option, index) -> None:
        painter.save()
        rect = option.rect.adjusted(1, 1, -1, -1)
        role = QPalette.ColorRole
        selected = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus))
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        palette = option.palette
        ink = palette.color(role.Text)
        border = palette.color(role.Highlight) if selected else palette.color(role.Text)
        if not selected:
            border.setAlpha(60 if hovered else 38)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(border))
        painter.setBrush(palette.color(role.AlternateBase if hovered else role.ToolTipBase))
        painter.drawRoundedRect(rect, 12, 12)
        _draw_document(painter, QRect(rect.left() + 14, rect.top() + 12, 28, 28), palette)
        title_font = QFont(option.font)
        title_font.setPixelSize(max(14, title_font.pixelSize()))
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(ink)
        title_metrics = QFontMetrics(title_font)
        title_rect = QRect(rect.left() + 14, rect.top() + 48, rect.width() - 28, title_metrics.height())
        name = index.data(CARD_NAME_ROLE)
        visible_name = title_metrics.elidedText(name, Qt.TextElideMode.ElideRight, title_rect.width())
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, visible_name)
        preview_text = index.data(_CARD_PREVIEW_ROLE)
        if not preview_text and visible_name != name:
            # A single-line prompt should still be readable when it exceeds the heading width.
            preview_text = index.data(Qt.ItemDataRole.DisplayRole)
        preview = rect.adjusted(14, title_rect.bottom() - rect.top() + 8, -14, -12)
        painter.setClipRect(preview)
        painter.setFont(option.font)
        ink.setAlpha(195)
        painter.setPen(ink)
        self._draw_preview(painter, preview, preview_text)
        painter.restore()

    @staticmethod
    def _draw_preview(painter, rect: QRect, text: str) -> None:
        layout = QTextLayout(text, painter.font())
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(options)
        layout.beginLayout()
        lines = []
        height = 0.0
        for _ in range(4):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(rect.width())
            if height + line.height() > rect.height():
                break
            line.setPosition(QPointF(0, height))
            lines.append(line)
            height += line.height() + 2
        layout.endLayout()
        if not lines:
            return

        origin = QPointF(rect.topLeft())
        for line in lines[:-1]:
            line.draw(painter, origin)
        last = lines[-1]
        # QTextLine offsets refer to UTF-16 code units, including emoji.
        utf16 = text.encode("utf-16-le", errors="replace")
        if last.textStart() + last.textLength() >= len(utf16) // 2:
            last.draw(painter, origin)
            return
        tail = utf16[last.textStart() * 2:].decode("utf-16-le", errors="replace")
        elided = QFontMetrics(painter.font()).elidedText(tail, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(origin + QPointF(0, last.y() + last.ascent()), elided)


class PromptLibraryPage(QWidget):
    def __init__(self, data_dir: Path, parent=None):
        super().__init__(parent)
        self._store = PromptLibraryStore(data_dir)
        self._active_id: str | None = None
        self._baseline: dict | None = None
        self._pending_card_name: str | None = None
        self._library_scroll = 0
        self._last_card_id: str | None = None
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(_AUTOSAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.flush)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        header = QFrame()
        header.setObjectName("pageHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("提示词工程")
        heading.setObjectName("pageTitle")
        header_layout.addWidget(heading, 1)
        self.back_button = QPushButton("返回提示词库")
        self.back_button.hide()
        header_layout.addWidget(self.back_button)
        self.add_button = QPushButton("新增提示词")
        self.add_button.setObjectName("primary")
        self.add_button.setEnabled(self._store.writable)
        header_layout.addWidget(self.add_button)
        layout.addWidget(header)

        self._pages = QStackedWidget()
        self.library_view = QWidget()
        library_layout = QVBoxLayout(self.library_view)
        library_layout.setContentsMargins(0, 0, 0, 0)
        library_layout.setSpacing(12)
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索提示词")
        self.search.setPlaceholderText("搜索名称或正文")
        self.search.setClearButtonEnabled(True)
        self.search.setEnabled(self._store.writable)
        search_row = QHBoxLayout()
        search_row.setSpacing(14)
        search_row.addWidget(self.search, 1)
        self.result_count = QLabel()
        self.result_count.setObjectName("muted")
        search_row.addWidget(self.result_count)
        library_layout.addLayout(search_row)

        self.empty_state = QWidget()
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.setSpacing(10)
        empty_layout.addStretch(3)
        empty_layout.addWidget(_EmptyPromptIcon(), alignment=Qt.AlignmentFlag.AlignHCenter)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("sectionTitle")
        self.empty_hint = QLabel()
        self.empty_hint.setObjectName("muted")
        for label in (self.empty_label, self.empty_hint):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            empty_layout.addWidget(label)
        empty_layout.addStretch(5)
        library_layout.addWidget(self.empty_state, 1)

        self.prompt_list = _PromptList()
        self.prompt_list.setAccessibleName("提示词卡片")
        self.prompt_list.setViewMode(QListView.ViewMode.IconMode)
        self.prompt_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.prompt_list.setMovement(QListView.Movement.Static)
        self.prompt_list.setGridSize(QSize(_MIN_CELL, _MIN_CELL))
        self.prompt_list.setUniformItemSizes(True)
        self.prompt_list.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.prompt_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.prompt_list.setFrameShape(QFrame.Shape.NoFrame)
        self.prompt_list.setMouseTracking(True)
        self.prompt_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prompt_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.prompt_list.setStyleSheet("QListWidget { background: transparent; }")
        self.prompt_list.setItemDelegate(_PromptCardDelegate(self.prompt_list))
        library_layout.addWidget(self.prompt_list, 1)
        self._pages.addWidget(self.library_view)

        self.editor_view = QWidget()
        editor_layout = QVBoxLayout(self.editor_view)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        self.body = QPlainTextEdit()
        self.body.setAccessibleName("提示词正文")
        self.body.setPlaceholderText("在这里输入提示词，停笔后自动保存。")
        self.body.document().setDocumentMargin(9)
        self.body.setStyleSheet("QPlainTextEdit { font-size: 15px; }")
        editor_layout.addWidget(self.body, 1)
        self._pages.addWidget(self.editor_view)
        layout.addWidget(self._pages, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.status = QLabel(self._store.notice)
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.editor_actions = QWidget()
        actions = QHBoxLayout(self.editor_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.save_retry_button = QPushButton("重试保存")
        self.save_retry_button.hide()
        self.rename_button = QPushButton("重命名")
        self.copy_button = QPushButton("复制内容")
        self.copy_button.setObjectName("primary")
        self.delete_button = QPushButton("删除")
        actions.addWidget(self.save_retry_button)
        actions.addWidget(self.rename_button)
        actions.addWidget(self.copy_button)
        actions.addWidget(self.delete_button)
        self.editor_actions.hide()
        footer.addWidget(self.editor_actions)
        layout.addLayout(footer)
        self._pages.currentChanged.connect(
            lambda _: self.editor_actions.setVisible(self._pages.currentWidget() is self.editor_view)
        )

        self.search.textChanged.connect(self._refresh_list)
        self.search.returnPressed.connect(self._open_first_match)
        self.prompt_list.itemClicked.connect(self._open_card)
        self.prompt_list.itemActivated.connect(self._open_card)
        self.prompt_list.customContextMenuRequested.connect(self._show_card_menu)
        self.body.textChanged.connect(self._editor_changed)
        self.add_button.clicked.connect(self.new_prompt)
        self.back_button.clicked.connect(self._return_to_library)
        self.save_retry_button.clicked.connect(self.flush)
        self.rename_button.clicked.connect(self._rename_prompt)
        self.copy_button.clicked.connect(self._copy_prompt)
        self.delete_button.clicked.connect(self._delete_prompt)
        save_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Save), self)
        save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_shortcut.activated.connect(self.flush)
        self._refresh_list()

    def _refresh_list(self) -> None:
        query = self.search.text().strip().casefold()
        with QSignalBlocker(self.prompt_list):
            self.prompt_list.clear()
            for prompt_id, value in reversed(self._store.prompts.items()):
                body = _document_body(value)
                name, preview = _card_contents(value, body)
                if query and query not in name.casefold() and query not in body.casefold():
                    continue
                item = QListWidgetItem(_preview_text(body), self.prompt_list)
                item.setData(Qt.ItemDataRole.UserRole, prompt_id)
                item.setData(CARD_NAME_ROLE, name)
                item.setData(_CARD_PREVIEW_ROLE, preview)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, name)
                item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, preview)
                if prompt_id == self._last_card_id:
                    self.prompt_list.setCurrentItem(item)
        count = self.prompt_list.count()
        self.result_count.setText(f"匹配 {count} 条" if query else f"共 {count} 条")
        self.result_count.setVisible(bool(self._store.prompts))
        if not self._store.writable:
            self.empty_label.setText("提示词库暂时不可用")
            self.empty_hint.setText(self._store.notice)
            self.status.hide()
        elif query:
            self.empty_label.setText("没有匹配的提示词")
            self.empty_hint.setText("换个关键词，或清空搜索框查看全部提示词。")
        else:
            self.empty_label.setText("还没有提示词")
            self.empty_hint.setText("点击右上角的「新增提示词」，写下常用的指令。")
        self.empty_state.setVisible(not count)
        self.prompt_list.setVisible(bool(count))

    def _open_first_match(self) -> None:
        item = self.prompt_list.item(0)
        if item is not None:
            self._open_card(item)

    def _open_card(self, item: QListWidgetItem) -> None:
        if self._pages.currentWidget() is self.library_view:
            self._open_editor(item.data(Qt.ItemDataRole.UserRole))

    def _show_card_menu(self, position: QPoint) -> None:
        item = self.prompt_list.itemAt(position)
        if item is None or not self._store.writable:
            return
        prompt_id = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self.prompt_list)
        menu.addAction("编辑")
        rename = menu.addAction("重命名")
        delete = menu.addAction("删除")
        action = menu.exec(self.prompt_list.viewport().mapToGlobal(position))
        menu.deleteLater()
        if action is None or self._pages.currentWidget() is not self.library_view:
            return
        self._open_editor(prompt_id)
        if self._active_id != prompt_id:
            return
        if action is rename and self._rename_prompt():
            self._show_library()
        elif action is delete and self._delete_prompt() and self._pages.currentWidget() is self.editor_view:
            self._show_library()

    def new_prompt(self) -> None:
        if self._store.writable and self._pages.currentWidget() is self.library_view:
            self._open_editor(uuid4().hex, new=True)

    def _open_editor(self, prompt_id: str, *, new: bool = False) -> None:
        baseline = self._store.prompts.get(prompt_id)
        if baseline is None and not new:
            return
        if self._pages.currentWidget() is self.library_view:
            self._library_scroll = self.prompt_list.verticalScrollBar().value()
        self._active_id = prompt_id
        self._baseline = baseline
        self._pending_card_name = None
        self._last_card_id = prompt_id
        with QSignalBlocker(self.body):
            self.body.setPlainText(_document_body(baseline))
        self._pages.setCurrentWidget(self.editor_view)
        self.add_button.hide()
        self.back_button.show()
        self.save_retry_button.hide()
        self.status.setText("" if new else "已保存")
        self._update_controls()
        self.body.setFocus()

    def _return_to_library(self) -> None:
        if self.flush():
            self._show_library()

    def _show_library(self) -> None:
        self._active_id = None
        self._baseline = None
        self._pending_card_name = None
        self._pages.setCurrentWidget(self.library_view)
        self.back_button.hide()
        self.add_button.show()
        self._refresh_list()
        self.prompt_list.doItemsLayout()
        self.prompt_list.verticalScrollBar().setValue(self._library_scroll)
        self.prompt_list.setFocus()

    def _body_text(self) -> str:
        # Qt uses paragraph separators internally and normalizes spaces in toPlainText().
        return self.body.document().toRawText().replace("\u2029", "\n")

    def _update_controls(self) -> None:
        has_body = bool(self._body_text())
        self.copy_button.setEnabled(has_body)
        self.rename_button.setEnabled(has_body or self._baseline is not None)

    def _editor_changed(self) -> None:
        self._update_controls()
        self.save_retry_button.hide()
        if self._body_text() != _document_body(self._baseline) or self._pending_card_name is not None:
            self._save_timer.start()
            self.status.setText("等待自动保存")
        else:
            self._save_timer.stop()
            self.status.setText("已保存" if self._baseline is not None else "")

    def flush(self) -> bool:
        """Save pending edits on demand or when the idle timer fires."""
        self._save_timer.stop()
        if self._active_id is None:
            return True
        body = self._body_text()
        body_changed = body != _document_body(self._baseline)
        if not body_changed and self._pending_card_name is None:
            return True
        value = dict(self._baseline or {"title": _UNTITLED})
        if body_changed:
            value.update(body=body, body_only=True)
        if self._pending_card_name is not None:
            value["card_name"] = self._pending_card_name
        try:
            self._active_id, conflict = self._store.update(self._active_id, value, expected=self._baseline)
        except READ_ERRORS:
            self.status.setText("保存失败，编辑已保留。")
            self.save_retry_button.show()
            return False
        self._baseline = self._store.prompts[self._active_id]
        self._pending_card_name = None
        self._last_card_id = self._active_id
        self.save_retry_button.hide()
        self.status.setText("原提示词已在其他窗口更新或删除。你的编辑已另存为冲突副本。" if conflict else "已保存")
        return True

    def _rename_prompt(self) -> bool:
        if not self.flush() or self._baseline is None:
            return False
        current_name = _saved_card_name(self._baseline)
        name, accepted = QInputDialog.getText(
            self, "重命名卡片", "名称（留空时使用正文首行）", text=current_name,
        )
        name = name.strip()
        if accepted and name != current_name:
            self._pending_card_name = name
            return self.flush()
        return True

    def _copy_prompt(self) -> None:
        QApplication.clipboard().setText(self._body_text())
        self.status.setText("已复制提示词内容。")

    def _delete_prompt(self) -> bool:
        prompt_id = self._active_id
        if prompt_id is None:
            return False
        autosave_pending = self._save_timer.isActive()
        self._save_timer.stop()
        confirmation = QMessageBox(
            QMessageBox.Icon.Question, "删除提示词", "确定删除这篇提示词吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setInformativeText(_preview_text(self._body_text(), limit=72))
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        confirmed = confirmation.exec() == QMessageBox.StandardButton.Yes
        confirmation.deleteLater()
        if not confirmed:
            if autosave_pending:
                self._save_timer.start()
            return True
        try:
            conflict = False
            if self._baseline is not None:
                _, conflict = self._store.update(prompt_id, None, expected=self._baseline)
        except READ_ERRORS:
            self.status.setText("删除失败，请重试。")
            if autosave_pending:
                self._save_timer.start()
            return False
        if conflict:
            if not self.flush():
                return False
            preserved = self._active_id != prompt_id
            self._open_editor(prompt_id)
            self.status.setText("已保留其他窗口更新后的提示词。" + ("你的编辑已另存为冲突副本。" if preserved else ""))
            return True
        self._show_library()
        self.status.setText("已删除提示词。")
        return True
