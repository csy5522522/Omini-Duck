"""Local prompt library and its desktop editor."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QLockFile, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QVBoxLayout, QWidget,
)

from assistant_data import READ_ERRORS, read_protected, write_protected


_UNTITLED = "未命名提示词"
_EMPTY_PROMPT = {"title": "", "body": ""}
_AUTOSAVE_DELAY_MS = 650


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
                value = {**value, "title": value["title"] + "（冲突副本）"}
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


class PromptLibraryPage(QWidget):
    def __init__(self, data_dir: Path, parent=None):
        super().__init__(parent)
        self._store = PromptLibraryStore(data_dir)
        self._active_id: str | None = None
        self._baseline: dict | None = None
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
        header_layout.setContentsMargins(22, 15, 22, 15)
        heading = QLabel("提示词工程")
        heading.setObjectName("pageTitle")
        header_layout.addWidget(heading, 1)
        self.add_button = QPushButton("新增提示词")
        self.add_button.setObjectName("primary")
        self.add_button.setEnabled(self._store.writable)
        header_layout.addWidget(self.add_button)
        layout.addWidget(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        list_group = QGroupBox("提示词库")
        list_layout = QVBoxLayout(list_group)
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索提示词")
        self.search.setPlaceholderText("搜索标题或内容")
        self.search.setClearButtonEnabled(True)
        self.search.setEnabled(self._store.writable)
        list_layout.addWidget(self.search)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("muted")
        list_layout.addWidget(self.empty_label)
        self.prompt_list = QListWidget()
        self.prompt_list.setAccessibleName("提示词列表")
        list_layout.addWidget(self.prompt_list, 1)
        splitter.addWidget(list_group)

        editor_group = QGroupBox("编辑提示词")
        editor_layout = QVBoxLayout(editor_group)
        self.filter_notice = QLabel("当前打开的提示词未匹配搜索。可从左侧打开搜索结果。")
        self.filter_notice.setObjectName("muted")
        self.filter_notice.setWordWrap(True)
        editor_layout.addWidget(self.filter_notice)
        self.title = QLineEdit()
        self.title.setAccessibleName("提示词标题")
        self.title.setPlaceholderText("标题")
        editor_layout.addWidget(self.title)
        self.body = QPlainTextEdit()
        self.body.setAccessibleName("提示词内容")
        self.body.setPlaceholderText("在此输入提示词，可分多行。")
        editor_layout.addWidget(self.body, 1)
        actions = QHBoxLayout()
        self.save_button = QPushButton("保存")
        self.save_button.setObjectName("primary")
        self.copy_button = QPushButton("复制内容")
        self.delete_button = QPushButton("删除")
        for button in (self.save_button, self.copy_button, self.delete_button):
            actions.addWidget(button)
        actions.addStretch()
        editor_layout.addLayout(actions)
        splitter.addWidget(editor_group)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([225, 450])
        layout.addWidget(splitter, 1)

        self.status = QLabel(self._store.notice)
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.search.textChanged.connect(self._refresh_list)
        self.search.returnPressed.connect(self._open_first_search_match)
        self.prompt_list.currentItemChanged.connect(self._select_prompt)
        self.title.textChanged.connect(self._editor_changed)
        self.body.textChanged.connect(self._editor_changed)
        self.add_button.clicked.connect(self.new_prompt)
        self.save_button.clicked.connect(self.flush)
        self.copy_button.clicked.connect(self._copy_prompt)
        self.delete_button.clicked.connect(self._delete_prompt)
        save_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Save), self)
        save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_shortcut.activated.connect(self.flush)
        self._open_first_match()

    def _refresh_list(self) -> None:
        query = self.search.text().strip().casefold()
        with QSignalBlocker(self.prompt_list):
            self.prompt_list.clear()
            for prompt_id, value in reversed(self._store.prompts.items()):
                if query and query not in value["title"].casefold() and query not in value["body"].casefold():
                    continue
                item = QListWidgetItem(value["title"], self.prompt_list)
                item.setData(Qt.ItemDataRole.UserRole, prompt_id)
                if prompt_id == self._active_id:
                    self.prompt_list.setCurrentItem(item)
        self.empty_label.setText("没有匹配的提示词。" if query else "尚未添加提示词。")
        self.empty_label.setVisible(self._store.writable and self.prompt_list.count() == 0)
        self.filter_notice.setVisible(bool(query and self._active_id and self.prompt_list.currentItem() is None))

    def _open_first_search_match(self) -> None:
        first = self.prompt_list.item(0)
        if first is not None:
            prompt_id = first.data(Qt.ItemDataRole.UserRole)
            self.prompt_list.setCurrentItem(first)
            if self._active_id == prompt_id:
                self.prompt_list.setFocus()

    def _open_first_match(self) -> None:
        self._refresh_list()
        first = self.prompt_list.item(0)
        self._open_editor(first.data(Qt.ItemDataRole.UserRole) if first is not None else None)

    def _open_editor(self, prompt_id: str | None, *, new=False) -> None:
        self._baseline = self._store.prompts.get(prompt_id)
        self._active_id = prompt_id if new or self._baseline is not None else None
        value = self._baseline or _EMPTY_PROMPT
        with QSignalBlocker(self.title), QSignalBlocker(self.body):
            self.title.setText(value.get("title", ""))
            self.body.setPlainText(value.get("body", ""))
        self._refresh_list()
        self._update_controls()

    def _select_prompt(self, item: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if item is None:
            return
        prompt_id = item.data(Qt.ItemDataRole.UserRole)
        if prompt_id == self._active_id:
            return
        if self.flush():
            self._open_editor(prompt_id)
        else:
            self._refresh_list()

    def new_prompt(self) -> None:
        previous_id = self._active_id
        if self.flush():
            saved_conflict_copy = self._active_id != previous_id
            self.search.clear()
            self._open_editor(uuid4().hex, new=True)
            if not saved_conflict_copy:
                self.status.clear()
            self.title.setFocus()

    def _editor_value(self) -> dict:
        title = self.title.text().strip()
        body = self._body_text()
        if not title and (self._baseline is not None or body):
            title = _UNTITLED
        return {"title": title, "body": body}

    def _body_text(self) -> str:
        # Qt uses paragraph separators internally and normalizes spaces in toPlainText().
        return self.body.document().toRawText().replace("\u2029", "\n")

    def _has_edits(self, value: dict) -> bool:
        saved = self._baseline or _EMPTY_PROMPT
        return self._active_id is not None and any(value[key] != saved[key] for key in _EMPTY_PROMPT)

    def _update_controls(self) -> None:
        has_prompt = self._active_id is not None
        self.title.setEnabled(has_prompt)
        self.title.setPlaceholderText(_UNTITLED if self._baseline is not None else "标题")
        self.body.setEnabled(has_prompt)
        value = self._editor_value()
        self.save_button.setEnabled(self._has_edits(value))
        self.copy_button.setEnabled(has_prompt and bool(value["body"]))
        self.delete_button.setEnabled(has_prompt)

    def _editor_changed(self) -> None:
        self._update_controls()
        if self.save_button.isEnabled():
            self._save_timer.start()
            self.status.setText("有未保存的更改，稍后自动保存。")
        else:
            self._save_timer.stop()
            if self._active_id is not None:
                self.status.clear()

    def flush(self) -> bool:
        """Save pending edits on demand or when the idle timer fires."""
        self._save_timer.stop()
        value = self._editor_value()
        if self._active_id is None or not self._has_edits(value):
            return True
        try:
            self._active_id, conflict = self._store.update(self._active_id, value, expected=self._baseline)
        except READ_ERRORS:
            self.status.setText("提示词保存失败，当前编辑已保留。请重试。")
            return False
        self._baseline = self._store.prompts[self._active_id]
        if conflict:
            with QSignalBlocker(self.title):
                self.title.setText(self._baseline["title"])
        self._refresh_list()
        self._update_controls()
        self.status.setText("原提示词已在其他窗口更新或删除。你的编辑已另存为冲突副本。" if conflict else "已保存提示词。")
        return True

    def _copy_prompt(self) -> None:
        QApplication.clipboard().setText(self._body_text())
        self.status.setText("已复制提示词内容。")

    def _delete_prompt(self) -> None:
        prompt_id = self._active_id
        if prompt_id is None:
            return
        autosave_pending = self._save_timer.isActive()
        self._save_timer.stop()
        title = self._editor_value()["title"] or _UNTITLED
        confirmation = QMessageBox(
            QMessageBox.Icon.Question, "删除提示词", f"确定删除「{title}」吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        confirmed = confirmation.exec() == QMessageBox.StandardButton.Yes
        confirmation.deleteLater()
        if not confirmed:
            if autosave_pending:
                self._save_timer.start()
            return
        try:
            conflict = False
            if self._baseline is not None:
                _, conflict = self._store.update(prompt_id, None, expected=self._baseline)
        except READ_ERRORS:
            self.status.setText("提示词删除失败，请重试。")
            return
        if conflict:
            if self.flush():
                preserved = self._active_id != prompt_id
                self._open_editor(prompt_id)
                self.status.setText("已保留其他窗口更新后的提示词。" + ("你的编辑已另存为冲突副本。" if preserved else ""))
            return
        self._open_first_match()
        self.status.setText("已删除提示词。")
