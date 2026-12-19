"""Desktop proxy launchers and Codex member pool controls."""
from __future__ import annotations

import copy
import json
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from PySide6.QtCore import QLockFile, QProcess, QProcessEnvironment, QSignalBlocker, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QMessageBox,
    QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget, QSizePolicy,
)
from ui_layout import FlowLayout, wheel_to_scroll_area

from ai_assistants import (
    DESKTOP_ASSISTANTS, DESKTOP_DOWNLOAD_URLS, SCHEDULING,
    AssistantStore, PoolClient, atomic_json, available_port, check_engine_update, codex_desktop_program, detect_program,
    engine_path, engine_version, install_engine_update,
    is_shell_program, launch_assistant,
    pool_config, powershell_environment, proxy_environment, redact, test_connection,
    member_rule, remember_member_rules, valid_desktop_program, validate_profile, validate_proxy,
)
from codex_quota import quota_cell
from codex_environments import (
    DEFAULT_OFFICIAL_ID, CodexEnvironmentStore, discover_codex_models, launch_codex, launch_primary_codex, probe_codex_api,
    validate_codex_api,
)
from assistant_data import (
    AssistantState, OperationHistory, backup_credentials, history_cutoff, history_line, local_members,
    settings_fingerprint,
)
from api_members import (API_PROTOCOLS, api_member_rows, api_providers, models_text, parse_models,
                         probe_api_member, validate_api_member, validate_api_members)
from antigravity_manager import AntigravityManagerPanel
from antigravity_panel import AntigravityContextStatus, AntigravityPluginControls
from antigravity_plugin import (
    AntigravityPluginStore, inspect_antigravity_host_integrity,
    install_antigravity_plugin, restore_antigravity_plugin,
)
from token_stats_panel import TokenStatsPanel


# Persist the original tab indices so older versions can still read the saved layout.
_LEGACY_SECTIONS = ("codex", "gemini", "antigravity", "claude", "codex", "history", "help")
_LEGACY_MEMBERS_TAB = 4
_CODEX_ENVIRONMENTS = {"official": "官方登录", "api": "API 登录", "pool": "本地账号池"}
_NATIVE_CODEX_ROUTE = f"codex/official/{DEFAULT_OFFICIAL_ID}"
_CODEX_SECTIONS = ("launch", "api", "tokens", "advanced")
_ANTIGRAVITY_SECTIONS = ("manager", "launch", "tokens")
_MAX_ENGINE_LINE = 65_536


def _action_button(text, callback):
    button = QPushButton(text)
    button.clicked.connect(callback)
    return button


def _settings_form(parent=None):
    form = QFormLayout(parent)
    if parent is not None:
        form.setContentsMargins(10, 4, 10, 6)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(12)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    return form


def _form_scroll(content):
    scroll = QScrollArea()
    scroll.setObjectName("assistantFormScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setWidget(content)
    return scroll


def _scroll_form(widget, event):
    wheel_to_scroll_area(widget, event)


class FormComboBox(QComboBox):
    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            _scroll_form(self, event)


class FormSpinBox(QSpinBox):
    def wheelEvent(self, event):
        _scroll_form(self, event)


class RunLogView(QPlainTextEdit):
    shown = Signal()

    def showEvent(self, event):
        super().showEvent(event)
        self.shown.emit()


class CodexPresetDialog(QDialog):
    def __init__(self, parent, *, reuse_native):
        super().__init__(parent)
        self.setWindowTitle("添加配置")
        self.setMinimumWidth(340)
        form = _settings_form(self)
        form.setContentsMargins(18, 18, 18, 18)
        self.kind = QComboBox()
        self.kind.addItem("API 登录", "api")
        self.kind.addItem("官方登录", "official")
        self.name = QLineEdit()
        self.name.setMaxLength(64)
        self.name.setPlaceholderText("输入便于识别的名称")
        self.reuse_login = QCheckBox("沿用 Codex 现有登录")
        self.reuse_login.setChecked(reuse_native)
        self.reuse_login.hide()
        self.kind.currentIndexChanged.connect(
            lambda: self.reuse_login.setVisible(reuse_native and self.kind.currentData() == "official"),
        )
        form.addRow("登录方式", self.kind)
        form.addRow("配置名称", self.name)
        form.addRow(self.reuse_login)
        self.notice = QLabel()
        self.notice.setObjectName("muted")
        self.notice.setWordWrap(True)
        self.notice.hide()
        form.addRow(self.notice)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
        accept.setText("添加配置")
        accept.setObjectName("primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept_nonempty)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def accept_nonempty(self):
        if self.name.text().strip():
            self.accept()
        else:
            self.notice.setText("请填写配置名称。")
            self.notice.show()
            self.name.setFocus()


def _desktop_profile(name, value):
    if name == "codex":
        if not value.get("desktop"):
            return {**value, "desktop": True, "mode": "direct", "program": "", "args": []}
        return {**value, "program": codex_desktop_program(value.get("program", ""))}
    return value


class AssistantWorker(QThread):
    result = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, action, parent=None):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.result.emit(self.action(self))
        except Exception as error:
            self.failed.emit(str(error))


def _launch_note(text=""):
    note = QLabel(text)
    note.setObjectName("muted")
    note.setTextFormat(Qt.TextFormat.PlainText)
    note.setWordWrap(True)
    return note


def _launch_card(layout, title):
    card = QFrame()
    card.setObjectName("metricCard")
    body = QVBoxLayout(card)
    body.setContentsMargins(18, 16, 18, 16)
    body.setSpacing(14)
    heading = QHBoxLayout()
    heading.setSpacing(8)
    label = QLabel(title)
    label.setObjectName("sectionTitle")
    heading.addWidget(label, 1)
    body.addLayout(heading)
    layout.addWidget(card)
    return body, heading


def _launch_field(form, label, editor, *actions):
    caption = QLabel(label)
    caption.setBuddy(editor)
    editor.setAccessibleName(label)
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(editor, 1)
    for action in actions:
        row.addWidget(action)
    form.addRow(caption, row)


class AssistantProfile(QWidget):
    def __init__(self, name, profile, owner, *, launch_environment=None, launch_preset=None, plugin_launch_callback=None):
        super().__init__()
        self.name = name
        self.owner = owner
        self.program_revision = 0
        self._icons = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 16)
        layout.setSpacing(12)
        is_codex = name == "codex"
        has_plugin = plugin_launch_callback is not None
        self.configured_launch_button = None
        if is_codex:
            primary, heading = _launch_card(layout, "快速启动")
            self.launch_button = self._button("打开 Codex 主程序", owner.launch_primary_codex, "play")
            self.launch_button.setObjectName("primary")
            heading.addWidget(self.launch_button)
            primary.addWidget(_launch_note("保留现有登录和历史记录，沿用 Windows 和 Codex 的网络设置。"))
            self.primary_launch_status = _launch_note()
            self.primary_launch_status.hide()
            primary.addWidget(self.primary_launch_status)

        body, heading = _launch_card(layout, "按配置启动" if is_codex else "应用与网络")
        self.favorite_button = None
        if not has_plugin:
            self.favorite_button = self._button("收藏启动", lambda: owner.toggle_launch_favorite(name), "star")
            self.favorite_button.setCheckable(True)
            self.favorite_button.setToolTip("在系统托盘里快速启动这项配置")
            heading.addWidget(self.favorite_button)
        if is_codex:
            self.configured_launch_button = self._button("启动所选配置", lambda: owner.launch_profile(name), "codex")
            heading.addWidget(self.configured_launch_button)
        if install_url := DESKTOP_DOWNLOAD_URLS.get(name):
            download = self._button("官网下载", lambda: QDesktopServices.openUrl(QUrl(install_url)), "external_link")
            download.setToolTip(install_url)
            heading.addWidget(download)

        form = _settings_form()
        body.addLayout(form)
        if launch_environment is not None:
            form.addRow("启动环境", launch_environment)
            form.addRow("启动配置", launch_preset)
            form.addRow(_launch_note("API、账号池和独立登录各自保存数据。切换配置前，请先退出 Codex。"))

        self.program = QLineEdit(profile.get("program", ""))
        self.program.setPlaceholderText("检测或选择 .exe")
        self.detect_button = self._button("检测程序", self.detect, "refresh")
        self.choose_button = self._button("选择文件", self.choose_program, "folder")
        _launch_field(form, "程序位置", self.program, self.detect_button, self.choose_button)

        self.mode = FormComboBox()
        for title, key in (("使用指定代理", "custom"), ("直接连接", "direct"), ("继承工具箱启动环境", "inherit")):
            self.mode.addItem(title, key)
        self.mode.setCurrentIndex(max(0, self.mode.findData(profile["mode"])))
        form.addRow("连接方式", self.mode)
        self.proxy = QLineEdit(profile["proxy"])
        self.proxy.setPlaceholderText("http://127.0.0.1:7890")
        self.proxy_port = None
        if has_plugin:
            self.proxy_port = FormSpinBox()
            self.proxy_port.setRange(0, 65535)
            self.proxy_port.setSpecialValueText("未设置")
            self.proxy_port.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            self.proxy_port.setKeyboardTracking(False)
            self.proxy_port.setFixedWidth(96)
            self.proxy_port.setAccessibleName("代理端口")
            self.proxy_port.setToolTip("修改端口会同步更新代理地址。")
            self.proxy_port.valueChanged.connect(self._set_proxy_port)
            self.proxy.textChanged.connect(self._sync_proxy_port)
            port_label = QLabel("端口")
            port_label.setBuddy(self.proxy_port)
            _launch_field(form, "代理地址", self.proxy, port_label, self.proxy_port)
        else:
            form.addRow("代理地址", self.proxy)
        self.shell_note = _launch_note("从开始菜单启动时，由系统或应用决定网络、工作目录和启动参数。")
        form.addRow(self.shell_note)

        if not is_codex:
            self.launch_button = self._button("启动应用", lambda: owner.launch_profile(name), "play")
            self.launch_button.setObjectName("primary")
        self.test_button = self._button("测试线路", lambda: owner.test_profile(name), "network")
        self.save_button = self._button("保存配置", lambda: owner.save_profile(name), "save")
        self.advanced_toggle = QPushButton("高级设置")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolTip("直连地址、工作目录、附加参数和 PowerShell 环境" +
                                        ("，以及 Antigravity 插件" if has_plugin else ""))
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        actions = FlowLayout(spacing=8)
        if not is_codex:
            actions.addWidget(self.launch_button)
        for button in (self.test_button, self.save_button, self.advanced_toggle):
            actions.addWidget(button)
        body.addLayout(actions)
        self.status = _launch_note()
        self._program_status()
        body.addWidget(self.status)
        if has_plugin:
            self.context_status = AntigravityContextStatus(owner.antigravity_plugin_store)
            body.addWidget(self.context_status)

        self.advanced_options = QWidget()
        options_layout = QVBoxLayout(self.advanced_options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.setSpacing(12)
        more, heading = _launch_card(options_layout, "高级设置")
        self.copy_button = self._button("复制 PowerShell 环境", self.copy_environment, "copy")
        heading.addWidget(self.copy_button)
        extra_form = _settings_form()
        more.addLayout(extra_form)
        self.no_proxy = QLineEdit(profile["no_proxy"])
        self.no_proxy.setPlaceholderText("多个地址用英文逗号分隔")
        extra_form.addRow("直连地址", self.no_proxy)
        self.cwd = QLineEdit(profile.get("cwd", str(Path.home())))
        self.browse_cwd = self._button("选择目录", self.choose_cwd, "folder")
        _launch_field(extra_form, "工作目录", self.cwd, self.browse_cwd)
        self.args = QPlainTextEdit("\n".join(profile.get("args", [])))
        self.args.setPlaceholderText("每行一个参数。路径含空格时无需加引号。")
        self.args.setFixedHeight(78)
        extra_form.addRow("附加参数", self.args)
        self.restart_note = _launch_note("更换代理后，请先退出已打开的客户端，再重新启动。")
        more.addWidget(self.restart_note)

        self.plugin_launch_button = None
        if has_plugin:
            self.launch_button.setToolTip("在高级设置中管理插件和启动选项。")
            self.plugin_launch_button = self._button("带插件启动", plugin_launch_callback, "antigravity")
            self.plugin_controls = AntigravityPluginControls(
                owner.antigravity_plugin_store,
                program_provider=lambda: self.program.text().strip(),
                launch_button=self.plugin_launch_button,
                install_callback=owner.install_antigravity_plugin_manual,
                restore_callback=owner.restore_antigravity_plugin_manual,
            )
            self.program.textChanged.connect(self._refresh_plugin_controls)
            options_layout.addWidget(self.plugin_controls)
        self.advanced_options.hide()
        layout.addWidget(self.advanced_options)
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.program.textChanged.connect(self.bump_program_revision)
        self.program.textChanged.connect(self.update_mode)
        self.program.textChanged.connect(self._program_status)
        self.update_mode()
        self.sync_theme(False)

    def _button(self, text, callback, icon):
        button = _action_button(text, callback)
        self._icons[button] = icon
        return button

    def sync_theme(self, dark):
        from desktop_theme import navigation_icon

        self._dark = dark
        for button, icon in self._icons.items():
            button.setIcon(navigation_icon(icon, dark))
        self._sync_advanced_icon()

    def _sync_advanced_icon(self):
        from desktop_theme import navigation_icon

        direction = "chevron_up" if self.advanced_toggle.isChecked() else "chevron_down"
        self.advanced_toggle.setIcon(navigation_icon(direction, self._dark))

    def _program_status(self):
        self.status.setText("程序位置已填写。" if self.program.text().strip() else "请先检测程序或选择应用文件。")

    @staticmethod
    def _proxy_endpoint(address: str) -> SplitResult | None:
        try:
            endpoint = urlsplit(address.strip())
            if endpoint.scheme and endpoint.hostname:
                return endpoint
        except ValueError:
            pass
        return None

    def _sync_proxy_port(self, address: str) -> None:
        endpoint = self._proxy_endpoint(address)
        try:
            port = endpoint.port if endpoint else None
        except ValueError:
            port = None
        with QSignalBlocker(self.proxy_port):
            self.proxy_port.setValue(port or 0)
        self.proxy_port.setEnabled(endpoint is not None and self.proxy.isEnabled())

    def _set_proxy_port(self, port: int) -> None:
        endpoint = self._proxy_endpoint(self.proxy.text())
        if endpoint is None:
            return
        userinfo, separator, host_and_port = endpoint.netloc.rpartition("@")
        if host_and_port.startswith("["):
            host = host_and_port.partition("]")[0] + "]"
        else:
            host = host_and_port.partition(":")[0]
        port_suffix = f":{port}" if port else ""
        self.proxy.setText(endpoint._replace(netloc=f"{userinfo}{separator}{host}{port_suffix}").geturl())

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced_options.setVisible(expanded)
        self.advanced_toggle.setText("收起设置" if expanded else "高级设置")
        self._sync_advanced_icon()
        if expanded:
            QTimer.singleShot(0, self, self._reveal_advanced)

    def _reveal_advanced(self):
        if not self.advanced_options.isVisible():
            return
        parent = self.parentWidget()
        while parent and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent:
            # ensureWidgetVisible on a line edit only reveals its text cursor.
            point = self.cwd.mapTo(self, self.cwd.rect().bottomLeft())
            parent.ensureVisible(point.x(), point.y(), 0, 16)

    def _refresh_plugin_controls(self) -> None:
        if self.plugin_controls.isVisible():
            self.plugin_controls.refresh_status()

    def bump_program_revision(self):
        self.program_revision += 1

    def update_mode(self):
        shell = is_shell_program(self.name, self.program.text().strip())
        self.mode.setEnabled(not shell)
        self.proxy.setEnabled(not shell and self.mode.currentData() == "custom")
        if self.proxy_port is not None:
            self._sync_proxy_port(self.proxy.text())
        self.no_proxy.setEnabled(not shell and self.mode.currentData() != "inherit")
        for field in (self.cwd, self.browse_cwd, self.args, self.copy_button):
            field.setEnabled(not shell)
        busy = self.proxy_port is not None and (self.owner.worker is not None or self.owner.stopping)
        self.test_button.setEnabled(not shell and not busy)
        if self.name != "codex":
            self.launch_button.setText("从开始菜单启动" if shell else "启动应用")
        self.shell_note.setVisible(shell)
        self.restart_note.setVisible(not shell)

    def value(self):
        return validate_profile(self.name, self.raw_value())

    def raw_value(self):
        return {
            "mode": self.mode.currentData(), "proxy": self.proxy.text().strip(),
            "no_proxy": self.no_proxy.text().strip(), "program": self.program.text().strip(),
            "cwd": self.cwd.text().strip(), "args": self.args.toPlainText().splitlines(),
            "desktop": self.name == "codex",
        }

    def detect(self):
        revision = self.program_revision

        def found(value):
            if self.program_revision != revision:
                return
            if value:
                self.program.setText(value)
                self.status.setText("已找到开始菜单应用。" if is_shell_program(self.name, value) else "已找到程序，可以启动应用。")
                self.owner.report(DESKTOP_ASSISTANTS[self.name][0] + "：程序检测成功。", "profile.detect")
            else:
                self.status.setText("未检测到程序，请安装该助手或手动选择程序文件。")
                self.owner.report(DESKTOP_ASSISTANTS[self.name][0] + "：未检测到程序。", "profile.detect")
        self.owner.run_action(lambda _: detect_program(self.name, desktop=True), found)

    def choose_program(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择助手程序", "", "应用程序 (*.exe)")
        if path:
            self.program.setText(path)

    def choose_cwd(self):
        path = QFileDialog.getExistingDirectory(self, "选择工作目录", self.cwd.text())
        if path:
            self.cwd.setText(path)

    def copy_environment(self):
        try:
            QApplication.clipboard().setText(powershell_environment(self.value()))
            self.status.setText("已复制代理环境，可在 PowerShell 中粘贴。")
            self.owner.report(DESKTOP_ASSISTANTS[self.name][0] + "：已复制代理环境。", "profile.copy_environment")
        except ValueError as error:
            self.owner.report(str(error))


class ApiMemberDialog(QDialog):
    def __init__(self, owner, member=None):
        super().__init__(owner)
        self.owner = owner
        self.value = None
        self._probe_worker = None
        member = member or {}
        self.setWindowTitle("编辑 API 线路" if member else "添加 API 线路")
        self.resize(660, 640)
        layout = QFormLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setVerticalSpacing(8)
        layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.label = QLineEdit(member.get("label", ""))
        self.label.setPlaceholderText("例如：主线路 / 备用线路")
        self.protocol = QComboBox()
        for key, spec in API_PROTOCOLS.items(): self.protocol.addItem(spec[0], key)
        self.protocol.setCurrentIndex(max(0, self.protocol.findData(member.get("protocol", "openai"))))
        self.base_url = QLineEdit(member.get("base_url", API_PROTOCOLS[self.protocol.currentData()][2]))
        self.api_key = QLineEdit(member.get("api_key", ""))
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("API Key，加密保存")
        self.proxy = QLineEdit(member.get("proxy", ""))
        self.proxy.setPlaceholderText("留空继承账号池；direct 直连；或 http://127.0.0.1:7890")
        self.models = QPlainTextEdit(models_text(member.get("models", [])))
        self.models.setPlaceholderText("每行一个模型 ID；可用 上游ID => 对外模型ID 设置别名\n不同线路使用相同的对外 ID 时可共同参与分配")
        self.models.setMinimumHeight(120)
        self.headers = QPlainTextEdit(json.dumps(member.get("headers", {}), ensure_ascii=False, indent=2))
        self.headers.setPlaceholderText('可选 JSON，例如 {"X-Custom-Header": "value"}')
        self.headers.setMaximumHeight(75)
        self.disabled = QCheckBox("停用此线路")
        self.disabled.setChecked(member.get("disabled", False))
        self.fields = (self.label, self.protocol, self.base_url, self.api_key, self.proxy, self.models, self.headers, self.disabled)
        for label, field in (("线路名称", self.label), ("API 协议", self.protocol), ("API 基础地址", self.base_url),
                             ("API Key", self.api_key), ("出口代理", self.proxy), ("模型 ID / 别名", self.models), ("附加请求头", self.headers)):
            layout.addRow(label, field)
        layout.addRow(self.disabled)
        self.note = QLabel("读取模型检查鉴权和线路；验证模型会向上游发送一次小请求，消耗少量用量。验证使用第一行的上游模型 ID。")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow(self.note)
        actions = QHBoxLayout()
        self.discover = _action_button("读取模型 / 检查线路", lambda: self.probe(False))
        self.verify = _action_button("验证模型（少量用量）", lambda: self.probe(True))
        actions.addWidget(self.discover); actions.addWidget(self.verify)
        layout.addRow(actions)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addRow(self.buttons)
        self.protocol.currentIndexChanged.connect(self.protocol_changed)

    def protocol_changed(self):
        if not self.base_url.text().strip() or self.base_url.text() in {s[2] for s in API_PROTOCOLS.values()}:
            self.base_url.setText(API_PROTOCOLS[self.protocol.currentData()][2])

    def member_value(self, *, require_models=True):
        try:
            headers = json.loads(self.headers.toPlainText().strip() or "{}")
        except ValueError:
            raise ValueError("附加请求头请填写 JSON 对象。") from None
        return validate_api_member({"label": self.label.text(), "protocol": self.protocol.currentData(),
            "base_url": self.base_url.text(), "api_key": self.api_key.text(), "proxy": self.proxy.text(),
            "models": parse_models(self.models.toPlainText()), "headers": headers,
            "disabled": self.disabled.isChecked()}, require_models=require_models)

    def save(self):
        try:
            self.value = self.member_value()
            self.accept()
        except ValueError as error:
            self.note.setText(str(error))

    def probe(self, generate):
        try:
            member = self.member_value(require_models=generate)
            proxy = validate_proxy(self.owner.pool_proxy.text(), allow_empty=True)
        except ValueError as error:
            self.note.setText(str(error)); return
        def success(result):
            self.note.setText(result["message"])
            if result["ok"] and not generate and result["models"]:
                existing = parse_models(self.models.toPlainText())
                names = {m["name"] for m in existing}
                existing.extend({"name": name, "alias": name} for name in result["models"] if name not in names)
                self.models.setPlainText(models_text(existing[:500]))
        if self.owner.run_action(lambda _: probe_api_member(member, proxy, generate=generate), success,
                                 lambda message: self.note.setText(message)):
            self._probe_worker = self.owner.worker
            self.note.setText("正在验证模型…" if generate else "正在检查线路并读取模型…")
            self.buttons.setEnabled(False); self.discover.setEnabled(False); self.verify.setEnabled(False)
            for field in self.fields: field.setEnabled(False)
            self._probe_worker.finished.connect(self.probe_finished)

    def probe_finished(self):
        self._probe_worker = None
        self.buttons.setEnabled(True); self.discover.setEnabled(True); self.verify.setEnabled(True)
        for field in self.fields: field.setEnabled(True)

    def reject(self):
        if self._probe_worker is None:
            super().reject()


class AiAssistantsPage(QWidget):
    tray_options_changed = Signal()

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.store = AssistantStore(root)
        self.root = self.store.root
        self.state_store = AssistantState(self.root)
        self.codex_store = CodexEnvironmentStore(self.root)
        self.antigravity_plugin_store = AntigravityPluginStore(self.root)
        self.history = OperationHistory(self.root)
        self._oldest_history_time = None
        self.load_warning = (
            self.store.error or self.state_store.error
            or self.codex_store.error or self.antigravity_plugin_store.error
        )
        fingerprint = settings_fingerprint(self.store.data)
        self.saved_draft = (self.state_store.data.get("draft", {})
                            if self.state_store.data.get("settings_fingerprint", fingerprint) == fingerprint else {})
        self._restoring = True
        self._pending_changes = set()
        self.service_wanted = bool(self.state_store.data.get("service_wanted", False))
        self._stop_requested = False
        self.worker = None
        self.stopping = False
        self.ready = False
        self.active_pool = None
        self.api_routes_confirmed = False
        self.pending_api_removals = {}
        self.unconfirmed_accounts = set()
        self._available_engine = None
        self._running_engine_version = ""
        self.runtime = None
        self.lock = None
        self.login_state = ""
        self.login_started = 0.0
        self.started_at = 0.0
        self.accounts = []
        self._engine_output = b""
        self._engine_skip_line = False
        self._codex_api_revision = 0
        self._codex_form_selection = {}
        self._codex_drafts = {"official": {}, "api": {}}
        self._codex_editor_selection = None
        self._auto_detection_attempted = set()
        self._initial_resume_pending = True
        self.quotas = copy.deepcopy(self.state_store.data.get("quotas", {}))
        self.api_checks = copy.deepcopy(self.state_store.data.get("api_checks", {}))
        for snapshot in self.quotas.values():
            snapshot["cached"] = True
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(700)
        self.save_timer.timeout.connect(self.save_session)
        self.history_timer = QTimer(self)
        self.history_timer.setInterval(60_000)
        self.history_timer.timeout.connect(lambda: self.maintain_history(prune_disk=True))
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.start_timer = QTimer(self)
        self.start_timer.setInterval(750)
        self.start_timer.timeout.connect(self.check_ready)
        self.login_timer = QTimer(self)
        self.login_timer.setInterval(2000)
        self.login_timer.timeout.connect(self.poll_login)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        header = QFrame()
        self.page_header = header
        header.setObjectName("pageHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(5)
        self.heading = QLabel()
        self.heading.setObjectName("pageTitle")
        header_layout.addWidget(self.heading)
        self.subtitle = QLabel()
        self.subtitle.setWordWrap(True)
        self.subtitle.setObjectName("pageSubtitle")
        header_layout.addWidget(self.subtitle)
        layout.addWidget(header)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("aiConfigTabs")
        self.tabs.setAccessibleName("AI 配置中心")
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.codex_tabs = QTabWidget()
        self.codex_tabs.setObjectName("codexConfigTabs")
        self.codex_tabs.setAccessibleName("Codex 设置")
        self.antigravity_tabs = QTabWidget()
        self.antigravity_tabs.setObjectName("antigravityConfigTabs")
        self.antigravity_tabs.setAccessibleName("Antigravity 设置")
        self.antigravity_manager = AntigravityManagerPanel(self.root)
        self.antigravity_tabs.addTab(self.antigravity_manager, "账号与代理")
        self.antigravity_tabs.setCornerWidget(self.antigravity_manager.detach_button)
        self.codex_environment = FormComboBox()
        for key, label in _CODEX_ENVIRONMENTS.items():
            self.codex_environment.addItem(label, key)
        selected = self.codex_environment.findData(self.codex_store.data["selected"])
        self.codex_environment.setCurrentIndex(max(0, selected))
        self.codex_launch_preset = FormComboBox()
        self.codex_launch_preset.setAccessibleName("Codex 启动配置")
        self.codex_launch_preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.codex_launch_preset.setMinimumContentsLength(14)
        self.profiles = {}
        self.extra_stats_tabs = {}
        self.token_stats = {}
        draft = self.saved_draft
        for name, (title, _) in DESKTOP_ASSISTANTS.items():
            value = copy.deepcopy(self.store.data["profiles"][name])
            value.update(draft.get("profiles", {}).get(name, {}))
            profile = AssistantProfile(
                name,
                _desktop_profile(name, value),
                self,
                launch_environment=self.codex_environment if name == "codex" else None,
                launch_preset=self.codex_launch_preset if name == "codex" else None,
                plugin_launch_callback=self.launch_antigravity_with_plugin if name == "antigravity" else None,
            )
            scroll = _form_scroll(profile)
            self.profiles[name] = profile
            if name == "codex":
                self.codex_tabs.addTab(scroll, "程序启动")
                tab = self.tabs.addTab(self.codex_tabs, title)
            elif name == "antigravity":
                self.antigravity_context = profile.context_status
                self.antigravity_plugin_controls = profile.plugin_controls
                self.antigravity_tabs.addTab(scroll, "程序启动")
                tab = self.tabs.addTab(self.antigravity_tabs, title)
            else:
                subtabs = QTabWidget()
                subtabs.setAccessibleName(f"{title} 设置")
                subtabs.addTab(scroll, "程序启动")
                stats = TokenStatsPanel(name, workspace_root=self.root, report_callback=self.report, parent=self)
                subtabs.addTab(stats, "Token 统计")
                self.extra_stats_tabs[name] = subtabs
                self.token_stats[name] = stats
                tab = self.tabs.addTab(subtabs, title)
            self.tabs.tabBar().setTabData(tab, name)
        self.codex_api_scroll = self.build_codex_api_tab()
        self.codex_tabs.addTab(self.codex_api_scroll, "API 配置")
        self.codex_token_stats = TokenStatsPanel(
            "codex",
            workspace_root=self.root,
            report_callback=self.report,
            parent=self,
        )
        self.token_stats["codex"] = self.codex_token_stats
        self.codex_tabs.addTab(self.codex_token_stats, "Token 统计")
        self.codex_tabs.addTab(self.build_pool(), "账号池")

        self.antigravity_token_stats = TokenStatsPanel(
            "antigravity",
            workspace_root=self.root,
            settings_provider=lambda: self.antigravity_plugin_store.data,
            report_callback=self.report,
            parent=self,
        )
        self.token_stats["antigravity"] = self.antigravity_token_stats
        self.antigravity_tabs.addTab(self.antigravity_token_stats, "Token 统计")
        self.antigravity_manager.launch_requested.connect(lambda: self.antigravity_tabs.setCurrentIndex(1))
        self.antigravity_manager.stats_requested.connect(
            lambda: self.antigravity_tabs.setCurrentWidget(self.antigravity_token_stats)
        )

        self.build_history()
        layout.addWidget(self.tabs, 1)
        self.status = QLabel(self.load_warning or "就绪。配置、成员与运行日志保存在用户数据目录。")
        self.status.setObjectName("aiPageStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.restore_session()
        self.tabs.currentChanged.connect(self.update_heading)
        self.tabs.currentChanged.connect(self.detect_visible_desktop_program)
        self.codex_tabs.currentChanged.connect(self.update_heading)
        self.antigravity_tabs.currentChanged.connect(self.update_heading)
        self.antigravity_manager.embedded_changed.connect(self.update_heading)
        for subtabs in self.extra_stats_tabs.values():
            subtabs.currentChanged.connect(self.update_heading)
        self.update_heading()
        self.refresh_named_codex_profiles()
        self.connect_persistence()
        self._restoring = False
        try:
            backup_credentials(self.root)
        except (OSError, ValueError, RuntimeError) as error:
            self.report("成员备份失败：" + str(error), "backup.error")
        self.report(f"已加载 {len(self.accounts)} 个本地成员；" +
                    (f"已恢复 {len(self.quotas)} 个额度快照。" if self.quotas else "可启动服务查询额度。"), "app.open")
        if self.load_warning:
            self.report(self.load_warning, "storage.warning")
        self.update_controls()
        self.refresh_launch_presets()
        self.history_timer.start()
        QTimer.singleShot(500, self.resume_pool)

    def sync_theme(self, dark: bool):
        self.antigravity_manager.sync_theme(dark)
        for profile in self.profiles.values():
            profile.sync_theme(dark)
        for stats in self.token_stats.values():
            stats.sync_appearance(dark=dark)

    def update_heading(self):
        index = self.tabs.currentIndex()
        section = self.tabs.tabBar().tabData(index)
        embedded = (section == "antigravity" and self.antigravity_manager.embedded
                    and self.antigravity_tabs.currentWidget() is self.antigravity_manager)
        self.page_header.setVisible(not embedded)
        self.antigravity_manager.detach_button.setVisible(embedded)
        self.layout().setContentsMargins(*((8, 8, 8, 8) if embedded else (28, 22, 28, 20)))
        self.heading.setText(self.tabs.tabText(index))
        subtitle = {
            "history": "查看应用操作和账号池引擎日志。",
        }.get(section, "设置代理、工作目录和启动参数。")
        if section == "codex":
            subtitle = {
                self.codex_api_scroll: "管理 Codex 的官方登录和 API 登录配置。",
                self.codex_token_stats: "统计 Codex 本机与隔离环境的 Token 消耗、热力图与参考费用。",
                self.pool_scroll: "启动本地服务、添加成员和查询账号额度。",
            }.get(self.codex_tabs.currentWidget(), "打开现有 Codex 主程序，或使用所选启动配置。")
        elif section == "antigravity":
            subtitle = {
                self.antigravity_manager: "管理账号与代理，启动桌面客户端或查看本地用量。",
                self.antigravity_token_stats: "查看所选来源的 Token 用量与活跃趋势。",
            }.get(self.antigravity_tabs.currentWidget(), "配置网络连接、检测程序并启动 Antigravity。")
        elif section in self.extra_stats_tabs and self.extra_stats_tabs[section].currentWidget() is self.token_stats[section]:
            subtitle = "查看此客户端的 Token 用量记录和按日汇总。"
        self.subtitle.setText(subtitle)
        self.status.setVisible(section != "antigravity")

    def build_codex_api_tab(self):
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 16, 0, 16)
        layout.setSpacing(16)

        configs = QGroupBox("登录配置")
        overview = _settings_form(configs)
        self.codex_add_button = _action_button("添加配置", self.add_named_codex_profile)
        self.codex_add_button.setObjectName("primary")
        actions = FlowLayout()
        actions.addWidget(self.codex_add_button)
        overview.addRow(actions)
        self.codex_profile_flow = FlowLayout()
        overview.addRow(self.codex_profile_flow)
        self.codex_empty_label = QLabel("暂无登录配置。添加配置后，可选择官方登录或 API 登录。")
        self.codex_empty_label.setObjectName("muted")
        self.codex_empty_label.setWordWrap(True)
        overview.addRow(self.codex_empty_label)
        layout.addWidget(configs)

        self.codex_official_editor = QGroupBox("官方登录")
        official_form = _settings_form(self.codex_official_editor)
        self.codex_official_login_button = _action_button("打开官方登录", self.open_codex_official_login)
        self.codex_official_name = QLineEdit()
        self.codex_official_name.setMaxLength(64)
        official_form.addRow("配置名称", self.codex_official_name)
        self.codex_official_save_button = _action_button("保存名称", self.save_codex_official_name)
        self.codex_official_remove_button = _action_button("移除配置", lambda: self.remove_named_codex_profile("official"))
        official_edit = FlowLayout()
        for button in (self.codex_official_login_button, self.codex_official_save_button, self.codex_official_remove_button):
            official_edit.addWidget(button)
        official_form.addRow(official_edit)
        official_note = QLabel("在 Codex 桌面版中完成官方登录。")
        official_note.setObjectName("muted")
        official_note.setWordWrap(True)
        official_form.addRow(official_note)
        layout.addWidget(self.codex_official_editor)

        self.codex_api_editor = QGroupBox("API 登录")
        form = _settings_form(self.codex_api_editor)
        self.codex_api_name = QLineEdit()
        self.codex_api_name.setMaxLength(64)
        form.addRow("配置名称", self.codex_api_name)
        api = self.codex_store.data["api"]
        self.codex_api_url = QLineEdit(api["base_url"])
        self.codex_api_url.setMaxLength(2048)
        self.codex_api_url.setPlaceholderText("例如 https://api.example.com/v1")
        self.codex_api_model = QLineEdit(api["model"])
        self.codex_api_model.setMaxLength(256)
        self.codex_api_model.setPlaceholderText("服务商提供的模型 ID")
        self.codex_api_key = QLineEdit(api["api_key"])
        self.codex_api_key.setMaxLength(8192)
        self.codex_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.codex_api_key.setPlaceholderText("API Key，加密保存在此电脑")
        form.addRow("API URL", self.codex_api_url)
        form.addRow("API Key", self.codex_api_key)
        form.addRow("Model ID", self.codex_api_model)

        self.codex_api_test_button = _action_button("发送 Hi 测试", self.check_codex_api)
        self.codex_api_detect_button = _action_button("检测模型", lambda: self.check_codex_api(discover=True))
        self.codex_api_login_button = _action_button("保存 API 配置", self.save_codex_api)
        self.codex_api_login_button.setObjectName("primary")
        self.codex_api_remove_button = _action_button("移除配置", lambda: self.remove_named_codex_profile("api"))
        api_actions = FlowLayout()
        for button in (self.codex_api_test_button, self.codex_api_detect_button, self.codex_api_login_button,
                       self.codex_api_remove_button):
            api_actions.addWidget(button)
        form.addRow(api_actions)

        self.codex_api_models = FormComboBox()
        self.codex_api_models.setAccessibleName("检测到的模型")
        self.codex_api_models.setPlaceholderText("检测模型后从结果中选择")
        self.codex_api_models.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.codex_api_models.setMinimumContentsLength(12)
        self.codex_api_fill_button = _action_button("填入模型", self.fill_codex_model)
        models_row = QHBoxLayout()
        models_row.addWidget(self.codex_api_models, 1)
        models_row.addWidget(self.codex_api_fill_button)
        form.addRow("模型列表", models_row)
        self.codex_api_models.currentIndexChanged.connect(self.update_codex_api_controls)

        self.codex_api_status = QLabel("测试和检测模型使用「程序启动」中的网络设置。")
        self.codex_api_status.setWordWrap(True)
        self.codex_api_status.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.codex_api_status)
        api_note = QLabel("Model ID 也可手动填写。发送 Hi 会调用该模型，可能消耗额度。"
                          "首次启动如出现登录提示，请按客户端指引操作。")
        api_note.setObjectName("muted")
        api_note.setWordWrap(True)
        form.addRow(api_note)
        layout.addWidget(self.codex_api_editor)
        layout.addStretch()
        self.codex_official_editor.hide()
        self.codex_api_editor.hide()
        return _form_scroll(content)

    def build_pool(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setSpacing(16)
        layout.setContentsMargins(0, 16, 0, 12)
        box = QGroupBox("本地服务")
        service = _settings_form(box)
        self.engine_status = QLabel()
        self.engine_status.setObjectName("muted")
        self.engine_status.setWordWrap(True)
        service.addRow(self.engine_status)
        controls = FlowLayout(spacing=8)
        self.start_button = _action_button("启动账号池", self.start_pool)
        self.start_button.setObjectName("primary")
        self.stop_button = _action_button("停止账号池", lambda: self.stop_pool())
        self.install_button = _action_button("安装代理引擎", self.install)
        self.pool_settings_toggle = QPushButton("连接与调度设置")
        self.pool_settings_toggle.setCheckable(True)
        for button in (self.start_button, self.stop_button, self.install_button, self.pool_settings_toggle):
            controls.addWidget(button)
        service.addRow(controls)

        self.pool_settings = QWidget()
        self.pool_settings.hide()
        form = _settings_form(self.pool_settings)
        service.addRow(self.pool_settings)
        self.pool_settings_toggle.toggled.connect(self._toggle_pool_settings)

        pool = copy.deepcopy(self.store.data["pool"])
        pool.update(self.saved_draft.get("pool", {}))
        self.port = FormSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(int(pool["port"]))
        self.pool_proxy = QLineEdit(pool["proxy"])
        self.pool_proxy.setPlaceholderText("http://127.0.0.1:7890；留空直接连接")
        pool_model = self.codex_store.data["pool_model"]
        if not self.codex_store.path.exists() and not self.codex_store.error:
            pool_model = str(pool.get("model", ""))
            self.codex_store.data["pool_model"] = pool_model
        self.codex_pool_model = QLineEdit(pool_model)
        self.codex_pool_model.setMaxLength(256)
        self.codex_pool_model.setPlaceholderText("填写本地账号池对外提供的模型 ID")
        self.strategy = FormComboBox()
        for key, (label, _) in SCHEDULING.items(): self.strategy.addItem(label, key)
        self.strategy.setCurrentIndex(max(0, self.strategy.findData(pool["strategy"])))
        self.affinity = QCheckBox("同一会话保持账号，新增会话按策略分配")
        self.affinity.setChecked(bool(pool.get("session_affinity", True)))
        self.background = QCheckBox("关闭窗口后在托盘继续运行账号池")
        self.background.setChecked(bool(pool.get("background", True)))
        self.resume = QCheckBox("启动工具箱时恢复上次运行的账号池")
        self.resume.setChecked(bool(pool.get("resume_on_launch", True)))
        endpoint_row = QHBoxLayout()
        endpoint_row.setSpacing(10)
        endpoint_row.addWidget(self.port)
        endpoint_row.addWidget(QLabel("调度"))
        endpoint_row.addWidget(self.strategy, 1)
        form.addRow("端口", endpoint_row)
        self.strategy_hint = QLabel()
        self.strategy_hint.setWordWrap(True); self.strategy_hint.setObjectName("muted")
        form.addRow(self.strategy_hint)
        form.addRow(self.affinity)
        form.addRow("出口代理", self.pool_proxy)
        self.endpoint = QLineEdit()
        self.endpoint.setReadOnly(True)
        self.port.valueChanged.connect(self.update_endpoint)
        self.update_endpoint()
        endpoint_bar = QHBoxLayout()
        endpoint_bar.addWidget(self.endpoint, 1)
        key = _action_button("复制本地 API Key", lambda: self.copy_key())
        endpoint_bar.addWidget(key)
        form.addRow("本地接口", endpoint_bar)
        form.addRow("Model ID", self.codex_pool_model)
        runtime_options = FlowLayout(spacing=14)
        runtime_options.addWidget(self.background)
        runtime_options.addWidget(self.resume)
        form.addRow(runtime_options)
        self.save_pool_button = _action_button("保存并应用调度", self.apply_schedule)
        settings_actions = FlowLayout(spacing=8)
        settings_actions.addWidget(self.save_pool_button)
        form.addRow(settings_actions)
        layout.addWidget(box)

        members_box = QGroupBox("成员与 API 线路")
        members_layout = QVBoxLayout(members_box)
        members_layout.setSpacing(10)
        members = FlowLayout(spacing=8)
        self.login_button = _action_button("登录添加账号", self.begin_login)
        self.add_api_button = _action_button("添加 API 线路", lambda: self.edit_api_member(False))
        self.refresh_button = _action_button("刷新成员", self.refresh_accounts)
        self.quota_button = _action_button("查询所选额度", lambda: self.query_quotas(False))
        self.all_quotas_button = _action_button("查询全部额度", lambda: self.query_quotas(True))
        self.pool_member_tools_toggle = QPushButton("更多成员操作")
        self.pool_member_tools_toggle.setCheckable(True)
        for button in (self.login_button, self.add_api_button, self.refresh_button, self.quota_button,
                       self.all_quotas_button, self.pool_member_tools_toggle):
            members.addWidget(button)
        members_layout.addLayout(members)

        self.pool_login_controls = QWidget()
        self.pool_login_controls.hide()
        login_layout = QVBoxLayout(self.pool_login_controls)
        login_layout.setContentsMargins(0, 0, 0, 0)
        login_layout.setSpacing(6)
        login_hint = QLabel("请在浏览器登录，完成后将自动刷新成员。")
        login_hint.setObjectName("muted")
        login_hint.setWordWrap(True)
        login_layout.addWidget(login_hint)
        self.login_url = QLineEdit()
        self.login_url.setReadOnly(True)
        self.login_url.setAccessibleName("当前账号的登录地址")
        login_layout.addWidget(self.login_url)
        login_actions = FlowLayout(spacing=8)
        self.reopen_login = _action_button("打开登录页", self.open_login_url)
        self.cancel_button = _action_button("取消登录", self.cancel_login)
        login_actions.addWidget(self.reopen_login)
        login_actions.addWidget(self.cancel_button)
        login_layout.addLayout(login_actions)
        members_layout.addWidget(self.pool_login_controls)

        self.pool_member_tools = QWidget()
        self.pool_member_tools.hide()
        more_layout = QVBoxLayout(self.pool_member_tools)
        more_layout.setContentsMargins(0, 0, 0, 0)
        more_layout.setSpacing(8)
        more_actions = FlowLayout(spacing=8)
        self.import_button = _action_button("导入账号 JSON", self.import_accounts)
        self.toggle_button = _action_button("启用 / 停用", self.toggle_account)
        self.remove_button = _action_button("移出账号池", self.remove_account)
        self.edit_api_button = _action_button("编辑 API 线路", lambda: self.edit_api_member(True))
        self.check_api_button = _action_button("检查所选线路", lambda: self.check_api_member(False))
        self.verify_api_button = _action_button("验证模型（少量用量）", lambda: self.check_api_member(True))
        self.member_rule_button = _action_button("成员优先级 / 权重", self.edit_member_rule)
        self.prefer_button = _action_button("设为优先账号", self.prefer_account)
        for button in (self.import_button, self.toggle_button, self.remove_button, self.edit_api_button,
                       self.check_api_button, self.verify_api_button, self.member_rule_button, self.prefer_button):
            more_actions.addWidget(button)
        more_layout.addLayout(more_actions)
        self.pool_note = QLabel("相同对外模型 ID 的成员可参与同一调度。线路检查读取模型列表，验证模型会消耗少量用量。")
        self.pool_note.setWordWrap(True)
        self.pool_note.setObjectName("muted")
        more_layout.addWidget(self.pool_note)
        members_layout.addWidget(self.pool_member_tools)

        self.table = QTableWidget(0, 10)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setHorizontalHeaderLabels(["成员账号 / API 线路", "状态", "5 小时剩余", "周剩余", "优先级", "权重", "参与分配", "API 协议", "模型 ID", "线路检查"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 226)
        header.setStretchLastSection(True)
        for column, width in ((1, 104), (2, 132), (3, 132), (4, 65), (5, 60), (6, 75)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(152)
        self.table.setMinimumWidth(0)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.table.itemSelectionChanged.connect(self.update_controls)
        members_layout.addWidget(self.table, 1)
        self.quota_note = QLabel("额度显示上次查询的结果和重置时间。")
        self.quota_note.setWordWrap(True)
        self.quota_note.setObjectName("muted")
        members_layout.addWidget(self.quota_note)
        layout.addWidget(members_box, 1)
        for field in (self.port, self.pool_proxy, self.strategy, self.endpoint, self.login_url):
            field.setMinimumWidth(0)
        self.pool_scroll = _form_scroll(widget)
        self._pool_column_widths = [self.table.columnWidth(column) for column in range(self.table.columnCount())]
        self.pool_member_tools_toggle.toggled.connect(self._toggle_pool_member_tools)
        self._toggle_pool_member_tools(False)
        self.strategy.currentIndexChanged.connect(self.schedule_changed)
        self.schedule_changed()
        return self.pool_scroll

    def _toggle_pool_settings(self, expanded: bool):
        self.pool_settings.setVisible(expanded)
        self.pool_settings_toggle.setText("收起连接与调度设置" if expanded else "连接与调度设置")

    def _toggle_pool_member_tools(self, expanded: bool):
        self.pool_member_tools.setVisible(expanded)
        self.pool_member_tools_toggle.setText("收起成员操作" if expanded else "更多成员操作")
        for column in range(4, self.table.columnCount()):
            if expanded:
                self.table.showColumn(column)
                self.table.setColumnWidth(column, self._pool_column_widths[column])
            elif not self.table.isColumnHidden(column):
                self._pool_column_widths[column] = self.table.columnWidth(column)
                self.table.hideColumn(column)

    def build_history(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        buttons = FlowLayout(spacing=8)
        export = _action_button("导出最近 24 小时 TXT", self.export_history)
        directory = _action_button("打开数据与备份目录", self.open_data_directory)
        buttons.addWidget(export)
        buttons.addWidget(directory)
        layout.addLayout(buttons)
        self.history_view = RunLogView()
        self.history_view.setObjectName("runLog")
        self.history_view.setReadOnly(True)
        self.history_view.setMaximumBlockCount(1500)
        self.history_view.shown.connect(self.open_history_view)
        layout.addWidget(self.history_view, 1)
        note = QLabel("仅保留最近 24 小时的运行日志，记录加密保存在本机。导出包含保留期间的全部记录。")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        self.tabs.tabBar().setTabData(self.tabs.addTab(widget, "运行日志"), "history")

    def restore_session(self):
        state = self.state_store.data
        try:
            self.load_history()
        except (OSError, ValueError, RuntimeError):
            self.status.setText("运行日志读取异常，请检查用户数据目录权限。")
        rows, errors = local_members(self.root)
        self.set_accounts(rows, persist=False)
        ui = state.get("ui", {})
        name = ui.get("member", "")
        for index, row in enumerate(rows):
            if row.get("name") == name:
                self.table.selectRow(index)
                break
        tab = ui.get("tab", _LEGACY_MEMBERS_TAB if rows else 0)
        if not isinstance(tab, int):
            tab = 0
        legacy_section = _LEGACY_SECTIONS[max(0, min(tab, len(_LEGACY_SECTIONS) - 1))]
        section = ui.get("section")
        if not isinstance(section, str):
            section = legacy_section
        if section == "help":
            section = "history"
        sections = {self.tabs.tabBar().tabData(index): index for index in range(self.tabs.count())}
        self.tabs.setCurrentIndex(sections.get(section, sections["codex"]))
        codex_members = section in sections and (tab == _LEGACY_MEMBERS_TAB or ui.get("codex_members") is True)
        codex_section = ui.get("codex_section")
        if section not in sections or codex_section not in _CODEX_SECTIONS:
            codex_section = "advanced" if codex_members else "launch"
        self.codex_tabs.setCurrentIndex(_CODEX_SECTIONS.index(codex_section))
        ag_section = ui.get("antigravity_section", "manager")
        if ag_section not in _ANTIGRAVITY_SECTIONS:
            ag_section = "launch"
        self.antigravity_tabs.setCurrentIndex(_ANTIGRAVITY_SECTIONS.index(ag_section))
        for column, width in enumerate(ui.get("columns", [])[:self.table.columnCount()]):
            if isinstance(width, int) and 40 <= width <= 1200:
                if self.table.isColumnHidden(column):
                    self._pool_column_widths[column] = width
                else:
                    self.table.setColumnWidth(column, width)
        position = ui.get("pool_scroll", 0)
        if isinstance(position, int):
            QTimer.singleShot(0, lambda: self.pool_scroll.verticalScrollBar().setValue(position))
        if errors:
            self.report(f"{errors} 个本地凭据文件读取异常，原文件已保留。", "storage.warning")

    def apply_cloud(self):
        self._restoring = True
        try:
            local_drafts = {name for name, profile in self.profiles.items()
                            if profile.raw_value() != _desktop_profile(name, self.store.data["profiles"][name])}
            self.store = AssistantStore(self.root)
            self.state_store = AssistantState(self.root)
            for name, profile in self.profiles.items():
                if name in local_drafts: continue
                value = _desktop_profile(name, self.store.data["profiles"][name])
                profile.mode.setCurrentIndex(max(0, profile.mode.findData(value["mode"])))
                for key in ("proxy", "no_proxy"):
                    if getattr(profile, key).text() != value[key]: getattr(profile, key).setText(value[key])
                profile.args.setPlainText("\n".join(value.get("args", [])))
            pool = self.store.data["pool"]
            self.strategy.setCurrentIndex(max(0, self.strategy.findData(pool["strategy"])))
            self.affinity.setChecked(pool["session_affinity"])
            self.quotas = copy.deepcopy(self.state_store.data.get("quotas", {}))
            self.set_accounts(local_members(self.root)[0], persist=False)
            self.load_history(preserve_scroll=True)
            self.status.setText("账号配置、登录成员与 API 线路已同步。运行中的服务配置可通过「保存并应用调度」生效。")
        finally:
            self._restoring = False
        if self.ready and not self.worker: self.refresh_accounts()

    def connect_persistence(self):
        for name, profile in self.profiles.items():
            label = DESKTOP_ASSISTANTS[name][0] + " 配置"
            for field in (profile.proxy, profile.no_proxy, profile.program, profile.cwd):
                field.textChanged.connect(lambda _value, label=label: self.queue_save(label))
            profile.args.textChanged.connect(lambda label=label: self.queue_save(label))
            profile.mode.currentIndexChanged.connect(lambda _value, label=label: self.queue_save(label))
        self.codex_environment.currentIndexChanged.connect(self.save_codex_environment)
        self.codex_environment.currentIndexChanged.connect(self.refresh_named_codex_profiles)
        self.codex_launch_preset.currentIndexChanged.connect(self.select_launch_preset)
        codex = self.profiles["codex"]
        for field in (self.codex_api_url, self.codex_api_key, codex.proxy, codex.no_proxy):
            field.textChanged.connect(self.invalidate_codex_model_list)
        codex.mode.currentIndexChanged.connect(self.invalidate_codex_model_list)
        self.codex_pool_model.editingFinished.connect(self.save_codex_pool_model)
        self.pool_proxy.textChanged.connect(lambda: self.queue_save("账号池配置"))
        self.port.valueChanged.connect(lambda: self.queue_save("账号池配置"))
        self.strategy.currentIndexChanged.connect(lambda: self.queue_save("调度选择"))
        for field in (self.affinity, self.background, self.resume):
            field.toggled.connect(lambda: self.queue_save("账号池配置"))
        self.tabs.currentChanged.connect(lambda: self.queue_save("助手标签"))
        self.codex_tabs.currentChanged.connect(lambda: self.queue_save("助手标签"))
        self.antigravity_tabs.currentChanged.connect(lambda: self.queue_save("助手标签"))
        self.table.itemSelectionChanged.connect(lambda: self.queue_save("所选成员"))
        self.table.horizontalHeader().sectionResized.connect(lambda: self.queue_save())
        self.pool_scroll.verticalScrollBar().valueChanged.connect(lambda: self.queue_save())

    def queue_save(self, label=""):
        if self._restoring or self.stopping:
            return
        if label:
            self._pending_changes.add(label)
        self.save_timer.start()

    def persist_state(self):
        data = copy.deepcopy(self.state_store.data)
        selected = self.selected_account()
        section = self.tabs.tabBar().tabData(self.tabs.currentIndex())
        codex_members = self.codex_tabs.currentWidget() is self.pool_scroll
        tab = _LEGACY_SECTIONS.index(section) if section in _LEGACY_SECTIONS else 0
        if section == "codex" and codex_members:
            tab = _LEGACY_MEMBERS_TAB
        draft_profiles = data.get("draft", {}).get("profiles", {}).copy()
        old_codex = draft_profiles.get("codex", {})
        if old_codex and not old_codex.get("desktop"):
            draft_profiles.setdefault("codex_cli", old_codex)
        draft_profiles.update({name: profile.raw_value() for name, profile in self.profiles.items()})
        data.update(quotas=self.quotas, api_checks=self.api_checks, service_wanted=self.service_wanted,
                    settings_fingerprint=settings_fingerprint(self.store.data),
                    ui={"tab": tab, "section": section, "codex_members": codex_members,
                        "codex_section": _CODEX_SECTIONS[self.codex_tabs.currentIndex()],
                        "antigravity_section": _ANTIGRAVITY_SECTIONS[self.antigravity_tabs.currentIndex()],
                        "member": selected.get("name", "") if selected else "",
                        "pool_scroll": self.pool_scroll.verticalScrollBar().value(),
                        "columns": [self._pool_column_widths[i] if self.table.isColumnHidden(i) else self.table.columnWidth(i)
                                    for i in range(self.table.columnCount())]},
                    draft={"profiles": draft_profiles,
                           "pool": {"port": self.port.value(), "proxy": self.pool_proxy.text(),
                                    "strategy": self.strategy.currentData(), "session_affinity": self.affinity.isChecked(),
                                    "background": self.background.isChecked(), "resume_on_launch": self.resume.isChecked()}})
        try:
            self.state_store.save(data)
            return True
        except (OSError, ValueError, RuntimeError) as error:
            self.report("操作状态保存失败：" + str(error), "storage.error")
            return False

    def save_session(self):
        self.save_timer.stop()
        saved = False
        data = copy.deepcopy(self.store.data)
        for name, profile in self.profiles.items():
            try:
                data["profiles"][name] = profile.value()
            except ValueError:
                pass  # Preserve incomplete edits in the encrypted draft, without applying them.
        try:
            data["pool"] = self.pool_value()
        except ValueError:
            pass
        try:
            if data != self.store.data or not self.store.path.exists() or self.store.error:
                self.store.save(data)
            saved = self.persist_state()
            if saved and self._pending_changes:
                details = []
                for label in sorted(self._pending_changes):
                    if label == "调度选择":
                        label += "：" + self.strategy.currentText()
                    elif label == "助手标签":
                        label += "：" + self.tabs.tabText(self.tabs.currentIndex())
                        if self.tabs.currentWidget() is self.codex_tabs:
                            label += " / " + self.codex_tabs.tabText(self.codex_tabs.currentIndex())
                        elif self.tabs.currentWidget() is self.antigravity_tabs:
                            label += " / " + self.antigravity_tabs.tabText(self.antigravity_tabs.currentIndex())
                    elif label == "所选成员":
                        row = self.selected_account()
                        label += "：" + str(row.get("email") or row["name"]) if row else "：未选择"
                    details.append(label)
                self.report("已记住：" + "；".join(details) + "。", "settings.autosave")
        except (OSError, ValueError, RuntimeError) as error:
            self.report("配置保存失败：" + str(error), "storage.error")
        self._pending_changes.clear()
        return saved

    def resume_pool(self):
        if self.stopping or not self._initial_resume_pending or self.worker is not None:
            return
        self._initial_resume_pending = False
        if self.service_wanted and self.resume.isChecked() and not self.is_running:
            self.report("正在恢复上次运行的账号池。", "service.resume")
            self.start_pool()
        self.detect_visible_desktop_program()

    def open_data_directory(self):
        self.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root.resolve())))
        self.report("已打开数据与备份目录。", "data.open")

    def export_history(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出运行日志", "Omini-运行日志.txt", "文本文件 (*.txt)")
        if path:
            try:
                Path(path).write_text(self.history_text(limit=None) + "\n", encoding="utf-8-sig")
                self.report("运行日志已导出。", "history.export")
            except OSError as error:
                self.report("运行日志导出失败：" + str(error), "history.error")

    def history_text(self, limit=1000):
        records = self.history.records(limit=limit, include_engine=True)
        return self.redacted_text("\n".join(history_line(record) for record in records))

    def load_history(self, *, preserve_scroll=False):
        records = self.history.records(include_engine=True)
        text = self.redacted_text("\n".join(history_line(record) for record in records))
        view = self.history_view
        scrollbar = view.verticalScrollBar()
        position = scrollbar.value()
        follow = not preserve_scroll or position == scrollbar.maximum()
        old_blocks = view.blockCount()
        view.setPlainText(text)
        self._oldest_history_time = min(
            (datetime.fromisoformat(record["time"]).astimezone(timezone.utc) for record in records), default=None,
        )
        if follow:
            self.scroll_history_to_bottom()
        else:
            scrollbar.setValue(max(0, position - max(0, old_blocks - view.blockCount())))

    def scroll_history_to_bottom(self):
        scrollbar = self.history_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def open_history_view(self):
        self.maintain_history()
        self.scroll_history_to_bottom()
        QTimer.singleShot(0, self.history_view, self.scroll_history_to_bottom)

    def maintain_history(self, *, prune_disk=False):
        expired = self._oldest_history_time is not None and self._oldest_history_time < history_cutoff()
        try:
            if expired:
                self.load_history(preserve_scroll=True)
            elif prune_disk:
                self.history.prune()
        except (OSError, ValueError, RuntimeError):
            if expired:
                self.history_view.clear()
                self._oldest_history_time = None
            self.status.setText("运行日志维护失败，请检查用户数据目录权限。")

    def append_history_line(self, line):
        view = self.history_view
        scrollbar = view.verticalScrollBar()
        previous = scrollbar.value()
        follow = previous == scrollbar.maximum()
        old_blocks = view.blockCount()
        view.appendPlainText(line)
        if follow:
            self.scroll_history_to_bottom()
        else:
            discarded = max(0, old_blocks + line.count("\n") + 1 - view.blockCount())
            scrollbar.setValue(max(0, previous - discarded))

    @property
    def is_running(self):
        return self.process.state() != QProcess.ProcessState.NotRunning

    @property
    def wants_background(self):
        return self.is_running and self.background.isChecked()

    def update_endpoint(self):
        self.endpoint.setText(f"http://127.0.0.1:{self.port.value()}/v1")

    def redacted_text(self, text):
        secrets = [self.codex_store.data["api"]["api_key"], self.codex_api_key.text().strip()]
        secrets.extend(value.get("api_key", "") for value in self.codex_store.data["api_profiles"].values())
        secrets.extend(value.get("api_key", "") for value in self._codex_drafts["api"].values())
        for pool in (self.store.data["pool"], self.active_pool or {}):
            secrets.extend((pool.get("api_key"), pool.get("management_key"), pool.get("proxy")))
            for member in pool.get("api_members", {}).values():
                secrets.extend((member.get("api_key"), member.get("proxy"), *member.get("headers", {}).values()))
        secrets += [value.get("proxy", "") for value in self.store.data["profiles"].values()]
        return redact(str(text), secrets)

    def report(self, text, event="action"):
        self.maintain_history()
        text = self.redacted_text(text)
        if event == "engine":
            text = text[:1000]
        elif event != "app.open":
            self.status.setText(text)
        try:
            record = self.history.append(text, event)
            line = history_line(record)
            stamp = datetime.fromisoformat(record["time"]).astimezone(timezone.utc)
        except (OSError, ValueError, RuntimeError):
            line = text + "（运行日志写入失败，请检查数据目录。）"
            stamp = datetime.now(timezone.utc)
            if event != "engine":
                self.status.setText(line)
        if self._oldest_history_time is None or stamp < self._oldest_history_time:
            self._oldest_history_time = stamp
        self.append_history_line(line)

    def run_action(self, action, success=None, failure=None, *, quiet=False):
        if self.worker is not None and self.worker.isRunning():
            if not quiet:
                self.report("正在处理上一项操作，请稍后重试。")
            return False
        if self.stopping:
            return False
        worker = AssistantWorker(action, self)
        self.worker = worker
        def result(value):
            if not self.stopping and success:
                try:
                    success(value)
                except (ValueError, OSError, RuntimeError) as error:
                    self.report(str(error))
        def failed(message):
            if not self.stopping:
                (failure or self.report)(message)
        worker.result.connect(result)
        worker.failed.connect(failed)
        worker.progress.connect(self.report)
        worker.finished.connect(self.worker_finished)
        worker.start()
        self.update_controls()
        return True

    def worker_finished(self):
        worker = self.sender()
        if self.worker is worker:
            self.worker = None
        worker.deleteLater()
        self.update_controls()
        if self._initial_resume_pending:
            self.resume_pool()
        else:
            self.detect_visible_desktop_program()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.detect_visible_desktop_program)

    def detect_visible_desktop_program(self):
        if self.isVisible():
            name = self.tabs.tabBar().tabData(self.tabs.currentIndex())
            self.maybe_detect_desktop_program(name)

    def maybe_detect_desktop_program(self, name):
        if (name not in ("codex", "claude_desktop", "antigravity") or name in self._auto_detection_attempted or self.stopping
                or self._initial_resume_pending or self.worker is not None or (self.is_running and not self.ready)):
            return
        profile = self.profiles[name]
        self._auto_detection_attempted.add(name)
        revision = profile.program_revision
        if revision:
            return
        program = profile.program.text().strip()
        shell = is_shell_program(name, program)
        if not shell and valid_desktop_program(name, program):
            return

        def detect(worker):
            if shell and valid_desktop_program(name, program, registered=True):
                return None
            if not worker.isInterruptionRequested():
                return detect_program(name, desktop=True)
            return None

        def detected(value):
            if value is None or profile.program_revision != revision:
                return
            if not value:
                profile.status.setText("未检测到桌面程序，请点击「检测程序」或选择文件。")
                return
            # Save only the detected path so a tray launch never commits unrelated form edits.
            config = copy.deepcopy(self.store.data)
            stored_profile = _desktop_profile(name, config["profiles"][name])
            config["profiles"][name] = {**stored_profile, "program": value}
            self.store.save(config)
            profile.program.setText(value)
            profile.status.setText("已自动找到桌面程序，可以启动应用。")
            self.report(f"已检测到 {DESKTOP_ASSISTANTS[name][0]}。", "profile.detect")

        self.run_action(detect, detected, quiet=True)

    def save_profile(self, name):
        try:
            profile = self.profiles[name].value()
            data = copy.deepcopy(self.store.data)
            data["profiles"][name] = profile
            self.store.save(data)
            self.profiles[name].status.setText("配置已保存，下次从本页启动时生效。")
            self.persist_state()
            self.report(DESKTOP_ASSISTANTS[name][0] + "：启动配置已保存。", "profile.save")
            return profile
        except (ValueError, OSError, RuntimeError) as error:
            self.profiles[name].status.setText(self.redacted_text(error))
            self.report(str(error))
            return None

    def test_profile(self, name):
        profile = self.save_profile(name)
        if profile:
            def success(value):
                self.profiles[name].status.setText(self.redacted_text(value["message"]))
                self.report(DESKTOP_ASSISTANTS[name][0] + " 网络测试：" + value["message"], "profile.test")
            def failed(message):
                self.profiles[name].status.setText(self.redacted_text(message))
                self.report(DESKTOP_ASSISTANTS[name][0] + " 网络测试：" + message, "profile.test")

            self.run_action(lambda _: test_connection(name, profile), success, failed)

    def open_codex_official_login(self):
        profile = self.profiles["codex"]
        preset_id = self.codex_store.data["selected_official"]
        if not preset_id:
            self.report("请先添加官方登录配置。", "codex.official")
            return
        if preset_id == DEFAULT_OFFICIAL_ID:
            self.launch_primary_codex(route=_NATIVE_CODEX_ROUTE)
            return
        if profile.program.text().strip():
            self.launch_profile("codex", environment="official", preset_id=preset_id)
            return
        revision = profile.program_revision

        def detected(program):
            if profile.program_revision != revision:
                self.report("程序位置已更改，请再次打开官方登录。", "codex.official")
                return
            if not program:
                self.report("未检测到 Codex 桌面版。请在「程序启动」检测或选择 Codex 程序。", "codex.official")
                return
            profile.program.setText(program)
            self.launch_profile("codex", environment="official", preset_id=preset_id)

        self.run_action(lambda _: detect_program("codex", desktop=True), detected)

    def save_codex_environment(self):
        selected = self.codex_environment.currentData()
        try:
            self.codex_store.save({**self.codex_store.data, "selected": selected})
        except (OSError, ValueError, RuntimeError) as error:
            self.report("启动环境保存失败：" + str(error), "codex.environment")

    def choose_codex_environment(self, mode):
        self.codex_environment.setCurrentIndex(self.codex_environment.findData(mode))

    def refresh_named_codex_profiles(self):
        selected_by_mode = {
            mode: self.codex_store.data[f"selected_{mode}"] for mode in ("official", "api")
        }
        editor_mode = self.codex_environment.currentData()
        if not selected_by_mode.get(editor_mode):
            previous = self._codex_editor_selection[0] if self._codex_editor_selection else None
            if previous and selected_by_mode.get(previous):
                editor_mode = previous
            else:
                editor_mode = next((mode for mode, preset_id in selected_by_mode.items() if preset_id), None)
        editor_selection = (editor_mode, selected_by_mode[editor_mode]) if editor_mode else None

        flow = self.codex_profile_flow
        while flow.count():
            widget = flow.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        for mode, name_field in (("official", self.codex_official_name), ("api", self.codex_api_name)):
            presets = self.codex_store.data[f"{mode}_profiles"]
            selected = selected_by_mode[mode]
            previous = self._codex_form_selection.get(mode)
            if mode not in self._codex_form_selection or selected != previous:
                if previous in presets:
                    draft = {"name": name_field.text()}
                    if mode == "api":
                        draft.update(self.codex_api_values())
                    self._codex_drafts[mode][previous] = draft
                value = self._codex_drafts[mode].get(selected, presets.get(selected, {}))
                self._codex_form_selection[mode] = selected
                name_field.setText(value.get("name", ""))
                if mode == "api":
                    self.codex_api_url.setText(value.get("base_url", ""))
                    self.codex_api_model.setText(value.get("model", ""))
                    self.codex_api_key.setText(value.get("api_key", ""))
            for preset_id, preset in presets.items():
                name = _CODEX_ENVIRONMENTS[mode] + " · " + self.redacted_text(preset["name"])
                button = _action_button("", lambda _checked=False, mode=mode, key=preset_id:
                                        self.select_named_codex_profile(mode, key))
                label = button.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 190)
                button.setText(label.replace("&", "&&"))
                button.setMaximumWidth(218)
                button.setToolTip(f"<qt>{escape(name)}</qt>")
                button.setAccessibleName(name)
                button.setCheckable(True)
                active = (mode, preset_id) == editor_selection
                button.setChecked(active)
                if active:
                    button.setObjectName("primary")
                flow.addWidget(button)
        flow.invalidate()
        self.codex_empty_label.setVisible(editor_selection is None)
        self.codex_official_editor.setVisible(editor_mode == "official")
        self.codex_api_editor.setVisible(editor_mode == "api")
        self.codex_official_remove_button.setEnabled(bool(selected_by_mode["official"]))
        self.codex_api_remove_button.setEnabled(bool(selected_by_mode["api"]))
        if self._codex_editor_selection != editor_selection:
            self._codex_editor_selection = editor_selection
            self.invalidate_codex_model_list()
            self.set_codex_api_status("测试和检测模型使用「程序启动」中的网络设置。")
        self.refresh_launch_presets()

    def refresh_launch_presets(self):
        mode = self.codex_environment.currentData()
        selector = self.codex_launch_preset
        previous = selector.blockSignals(True)
        try:
            selector.clear()
            if mode == "pool":
                selector.addItem("本地账号池")
                selector.setEnabled(False)
            else:
                presets = self.codex_store.data[f"{mode}_profiles"]
                for key, preset in presets.items():
                    selector.addItem(self.redacted_text(preset["name"]), key)
                selector.setCurrentIndex(selector.findData(self.codex_store.data[f"selected_{mode}"]))
                selector.setPlaceholderText("在「API 配置」中添加")
                selector.setEnabled(bool(presets))
        finally:
            selector.blockSignals(previous)
        self.refresh_favorite_buttons()

    def select_launch_preset(self):
        if preset_id := self.codex_launch_preset.currentData():
            self.select_named_codex_profile(self.codex_environment.currentData(), preset_id)

    def select_named_codex_profile(self, mode, preset_id):
        previous_mode = self.codex_environment.currentData()
        try:
            if mode == "official":
                self.codex_store.select_official_profile(preset_id)
            else:
                self.codex_store.select_api_profile(preset_id)
            self.choose_codex_environment(mode)
        except (OSError, ValueError, RuntimeError) as error:
            self.report("选择配置失败：" + str(error), "codex.preset.select")
        if self.codex_environment.currentData() == previous_mode:
            self.refresh_named_codex_profiles()

    def add_named_codex_profile(self):
        reuse_native = not any(preset["native"] for preset in self.codex_store.data["official_profiles"].values())
        dialog = CodexPresetDialog(self, reuse_native=reuse_native)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            mode = dialog.kind.currentData()
            self.create_named_codex_profile(mode, dialog.name.text(), native=mode == "official" and dialog.reuse_login.isChecked())

    def create_named_codex_profile(self, mode, name, *, native=False):
        try:
            if mode == "official":
                preset_id = self.codex_store.add_official_profile(name, native=native)
            else:
                preset_id = self.codex_store.add_api_profile(name)
            self.select_named_codex_profile(mode, preset_id)
            self.report("启动配置已添加。", "codex.preset.add")
            self.tray_options_changed.emit()
            return preset_id
        except (OSError, ValueError, RuntimeError) as error:
            self.report("添加配置失败：" + str(error), "codex.preset.add")
            return None

    def save_codex_official_name(self):
        try:
            preset_id = self.codex_store.data["selected_official"]
            self.codex_store.rename_official_profile(preset_id, self.codex_official_name.text())
            self.codex_official_name.setText(self.codex_store.data["official_profiles"][preset_id]["name"])
            self.refresh_named_codex_profiles()
            self.tray_options_changed.emit()
            self.report("官方配置名称已保存。", "codex.official.save")
        except (OSError, ValueError, RuntimeError) as error:
            self.report("配置名称保存失败：" + str(error), "codex.official.save")

    def remove_named_codex_profile(self, mode):
        preset_id = self.codex_store.data[f"selected_{mode}"]
        preset = self.codex_store.data[f"{mode}_profiles"].get(preset_id)
        if not preset:
            return
        name = self.redacted_text(preset["name"])
        if QMessageBox.question(self, "移除启动配置", f"确定移除工具箱中的「{name}」启动配置？") != QMessageBox.StandardButton.Yes:
            return
        try:
            if mode == "official":
                self.codex_store.delete_official_profile(preset_id)
            else:
                self.codex_store.delete_api_profile(preset_id)
            self._codex_drafts[mode].pop(preset_id, None)
            self.refresh_named_codex_profiles()
            self.tray_options_changed.emit()
            self.report("已移除启动配置。", "codex.preset.remove")
        except (OSError, ValueError, RuntimeError) as error:
            self.report("移除配置失败：" + str(error), "codex.preset.remove")

    def codex_api_values(self):
        return {"base_url": self.codex_api_url.text().strip(),
                "model": self.codex_api_model.text().strip(),
                "api_key": self.codex_api_key.text().strip()}

    def set_codex_api_status(self, message, event=None):
        message = self.redacted_text(message)
        self.codex_api_status.setText(message)
        if event:
            self.report(message, event)

    def update_codex_api_controls(self):
        available = self.worker is None and not self.stopping and bool(self.codex_store.data["selected_api"])
        self.codex_api_test_button.setEnabled(available)
        self.codex_api_detect_button.setEnabled(available)
        self.codex_api_models.setEnabled(available and self.codex_api_models.count() > 0)
        self.codex_api_fill_button.setEnabled(available and bool(self.codex_api_models.currentData()))

    def invalidate_codex_model_list(self):
        self._codex_api_revision += 1
        self.codex_api_models.clear()
        self.update_codex_api_controls()
        self.set_codex_api_status("线路设置已更改。可重新发送 Hi 或检测模型。")

    def check_codex_api(self, *, discover=False):
        if self.worker is not None or self.stopping:
            return
        settings = self.codex_api_values()
        profile = self.profiles["codex"].raw_value()
        revision = self._codex_api_revision
        event = "codex.api.discover" if discover else "codex.api.test"
        action = discover_codex_models if discover else probe_codex_api

        def finished(message):
            if revision == self._codex_api_revision:
                if not discover and settings["model"] != self.codex_api_model.text().strip():
                    self.set_codex_api_status("模型已更改。可重新发送 Hi 测试。")
                    return
                message = redact(message, (settings["api_key"], profile["proxy"]))
                self.set_codex_api_status(message, event)

        def success(result):
            if revision != self._codex_api_revision:
                return
            if discover and result["ok"]:
                for model in result["models"]:
                    if not settings["api_key"] or settings["api_key"] not in model:
                        self.codex_api_models.addItem(model, model)
                if self.codex_api_models.count():
                    self.codex_api_models.setCurrentIndex(0)
            finished(result["message"])

        if discover:
            self.codex_api_models.clear()
        if self.run_action(lambda _: action(settings, profile), success, finished):
            self.set_codex_api_status("正在检测可用模型…" if discover else "正在发送 Hi 测试模型…")

    def fill_codex_model(self):
        if model := self.codex_api_models.currentData():
            self.codex_api_model.setText(model)
            self.set_codex_api_status("已填入所选模型。保存 API 配置后，启动 Codex 即可使用。")

    def save_codex_api(self):
        preset_id = self.codex_store.data["selected_api"]
        if not preset_id:
            self.report("请先添加 API 登录配置。", "codex.api.save")
            return
        try:
            api = validate_codex_api(self.codex_api_values())
            self.codex_store.update_api_profile(preset_id, self.codex_api_name.text(), api)
            self._codex_drafts["api"].pop(preset_id, None)
            self.refresh_named_codex_profiles()
            self.tray_options_changed.emit()
            self.set_codex_api_status("API 配置已保存。选择 API 登录后，Codex 启动时会应用此配置。", "codex.api.save")
        except (OSError, ValueError, RuntimeError) as error:
            self.set_codex_api_status("API 配置保存失败：" + str(error), "codex.api.save")

    def save_codex_pool_model(self):
        model = self.codex_pool_model.text().strip()
        if model != self.codex_store.data["pool_model"]:
            try:
                self.codex_store.save({**self.codex_store.data, "pool_model": model})
            except (OSError, ValueError, RuntimeError) as error:
                self.report("账号池模型保存失败：" + str(error), "codex.pool.model")

    def launch_route(self, name, environment=None, preset_id=None):
        if name != "codex":
            return f"assistant/{name}"
        mode = environment or self.codex_environment.currentData()
        if mode == "pool":
            return "codex/pool"
        key = preset_id or self.codex_store.data[f"selected_{mode}"]
        return f"codex/{mode}/{key}" if key else ""

    def refresh_favorite_buttons(self):
        favorites = self.codex_store.data["favorites"]
        for name, profile in self.profiles.items():
            if profile.favorite_button is None:
                continue
            route = self.launch_route(name)
            selected = route in favorites
            profile.favorite_button.setEnabled(bool(route))
            profile.favorite_button.setChecked(selected)
            profile.favorite_button.setText("取消收藏" if selected else "收藏启动")
            if name == "codex":
                profile.configured_launch_button.setEnabled(bool(route) and not self.stopping)

    def toggle_launch_favorite(self, name):
        route = self.launch_route(name)
        enabled = route not in self.codex_store.data["favorites"]
        try:
            self.codex_store.set_favorite(route, enabled)
            self.tray_options_changed.emit()
            self.report("已收藏启动配置。" if enabled else "已取消收藏。", "profile.favorite")
        except (ValueError, OSError, RuntimeError) as error:
            self.report("收藏设置保存失败：" + str(error), "profile.favorite")
        self.refresh_favorite_buttons()

    def tray_launch_options(self):
        options = []
        for route in self.codex_store.data["favorites"]:
            if target := self.codex_store.resolve_route(route):
                options.append((route, self.launch_target_title(target)))
        return tuple(options)

    def tray_last_launch_option(self):
        route = self.codex_store.data["last_launch"]
        if target := self.codex_store.resolve_route(route):
            return route, self.launch_target_title(target)
        return None

    def launch_target_title(self, target):
        title = DESKTOP_ASSISTANTS[target["assistant"]][0]
        mode = target["environment"]
        if mode:
            title += " · " + _CODEX_ENVIRONMENTS[mode]
            if mode != "pool":
                title += " / " + target["name"]
        return self.redacted_text(title)

    def launch_from_tray(self, route):
        if self.stopping:
            return False
        if route != self.codex_store.data["last_launch"] and route not in self.codex_store.data["favorites"]:
            self.report("启动配置已从托盘菜单移除。", "profile.launch")
            return False
        target = self.codex_store.resolve_route(route)
        if target is None:
            self.report("所选启动配置已移除。", "profile.launch")
            return False
        if route == _NATIVE_CODEX_ROUTE:
            return self.launch_primary_codex(saved_only=True, route=route)
        name = target["assistant"]
        profile = _desktop_profile(name, self.store.data["profiles"][name])
        if not valid_desktop_program(name, profile["program"]):
            self._auto_detection_attempted.discard(name)
            self.maybe_detect_desktop_program(name)
            self.report("未找到已保存的程序，请在启动页检测并保存程序位置。", "profile.launch")
            return False
        if name == "antigravity":
            return self._launch_antigravity(route, target, profile)
        return self.start_launch(route, target, profile, saved_only=True)

    def launch_primary_codex(self, *, saved_only=False, route=None):
        if self.stopping:
            return False
        profile = self.profiles["codex"]
        if saved_only:
            saved = self.store.data["profiles"]["codex"]
            program = saved.get("program", "") if saved.get("desktop") else ""
        else:
            program = profile.program.text().strip()
        status = profile.primary_launch_status
        try:
            pid = launch_primary_codex({"program": program})
        except (ValueError, OSError, RuntimeError) as error:
            message = self.redacted_text(error)
            status.setText(message)
            status.show()
            self.report(message, "profile.launch.primary")
            return False
        message = "已请求打开 Codex 主程序。" if pid is None else f"已打开 Codex 主程序（PID {pid}）。"
        status.setText(message)
        status.show()
        self.report(message, "profile.launch.primary")
        if route is not None:
            self.remember_launch_route(route)
        return True

    def launch_profile(self, name, *, environment=None, preset_id=None, with_plugin=False):
        route = self.launch_route(name, environment, preset_id)
        target = self.codex_store.resolve_route(route)
        if target is None:
            self.report("请先在「API 配置」选择或保存启动配置。", "profile.launch")
            return False
        if route == _NATIVE_CODEX_ROUTE:
            return self.launch_primary_codex(route=route)
        profile = self.save_profile(name)
        if not profile:
            return False
        if name == "antigravity":
            return self._launch_antigravity(route, target, profile, with_plugin=with_plugin)
        return self.start_launch(route, target, profile)

    def _launch_antigravity(self, route, target, profile, *, with_plugin=False):
        cfg = copy.deepcopy(self.antigravity_plugin_store.data)
        program = profile.get("program", "")
        ag_profile = self.profiles["antigravity"]

        if with_plugin:
            integrity = inspect_antigravity_host_integrity(program)
            if not integrity.get("installed"):
                if not cfg.get("install_viewer_on_plugin_launch", True):
                    message = "尚未安装插件。请在高级设置中安装或重置插件安装设置。"
                    ag_profile.status.setText(message)
                    self.report(message, "antigravity.plugin.install")
                    return False
                ag_profile.status.setText("正在下载并安装 antigravity-context-viewer 插件，安装完成后将自动启动…")

                def installed(result):
                    self._finish_antigravity_launch(
                        route,
                        target,
                        profile,
                        with_plugin=True,
                        installed_now=True,
                        plugin_version=result.get("version", ""),
                    )

                return self._run_antigravity_plugin_operation("install", profile, cfg, installed, ag_profile.status)
            return self._finish_antigravity_launch(route, target, profile, with_plugin=True, installed_now=False)

        if cfg.get("restore_clean_on_plain_launch", True):
            integrity = inspect_antigravity_host_integrity(program)
            if integrity.get("found") and not integrity.get("clean"):
                ag_profile.status.setText("检测到已安装插件，正在还原官方纯净版 Antigravity 后启动…")

                def restored(_result):
                    self._finish_antigravity_launch(route, target, profile, with_plugin=False, restored_now=True)

                return self._run_antigravity_plugin_operation("restore", profile, cfg, restored, ag_profile.status)
        return self._finish_antigravity_launch(route, target, profile, with_plugin=False, restored_now=False)

    def _finish_antigravity_launch(
        self,
        route,
        target,
        profile,
        *,
        with_plugin=False,
        installed_now=False,
        restored_now=False,
        plugin_version="",
    ):
        launched = self.start_launch(route, target, profile)
        if not launched:
            return False
        ag_profile = self.profiles["antigravity"]
        if self.antigravity_context.isVisible():
            self.antigravity_context.refresh()
        if with_plugin:
            ver = f" v{plugin_version}" if plugin_version else ""
            if installed_now:
                msg = f"已安装 antigravity-context-viewer{ver} 插件并启动 Antigravity（若旧窗口仍在运行，请完全退出后重开）。"
            else:
                msg = "已带插件启动 Antigravity 反重力（客户端插件已就绪）。"
            ag_profile.status.setText(msg)
            self.report(msg, "profile.launch.plugin")
        elif restored_now:
            msg = "已还原官方纯净版并启动 Antigravity 反重力。"
            ag_profile.status.setText(msg)
            self.report(msg, "profile.launch.clean")
        return True

    def launch_antigravity_with_plugin(self):
        return self.launch_profile("antigravity", with_plugin=True)

    def _run_antigravity_plugin_operation(self, operation, profile, settings, success, status_label, *, force_download=None):
        program = profile.get("program", "")
        if operation == "install":
            change_plugin = install_antigravity_plugin
            options = {"profile": profile}
            if force_download is not None:
                options["force_download"] = force_download
        else:
            change_plugin = restore_antigravity_plugin
            options = {"restore_all": True}

        def action(worker):
            return change_plugin(self.root, program, settings=settings, progress=worker.progress.emit, **options)

        def finished(result):
            self.antigravity_plugin_controls.refresh_status()
            success(result)

        def failed(message):
            status_label.setText(message)
            self.report(message, f"antigravity.plugin.{operation}")

        return self.run_action(action, finished, failure=failed)

    def install_antigravity_plugin_manual(self):
        profile = self.profiles["antigravity"].raw_value()
        cfg = copy.deepcopy(self.antigravity_plugin_store.data)
        status_label = self.antigravity_plugin_controls.integrity_label
        status_label.setText("正在从仓库拉取并安装 antigravity-context-viewer 插件…")

        def done(result):
            ver = f" v{result.get('version')}" if result.get("version") else ""
            msg = f"antigravity-context-viewer{ver} 插件已安装完成；完全退出并重新启动 Antigravity 后即可生效。"
            self.profiles["antigravity"].status.setText(msg)
            self.report(msg, "antigravity.plugin.install")

        self._run_antigravity_plugin_operation(
            "install", profile, cfg, done, status_label, force_download=not bool(cfg.get("plugin_local_dir")),
        )

    def restore_antigravity_plugin_manual(self):
        profile = self.profiles["antigravity"].raw_value()
        cfg = copy.deepcopy(self.antigravity_plugin_store.data)
        status_label = self.antigravity_plugin_controls.integrity_label
        status_label.setText("正在卸载插件并还原官方纯净版 Antigravity…")

        def done(result):
            msg = (
                "Antigravity 当前已是官方纯净原版，无需还原。"
                if result.get("already_clean")
                else "已卸载插件并还原官方纯净版 Antigravity；重启客户端即可生效。"
            )
            self.profiles["antigravity"].status.setText(msg)
            self.report(msg, "antigravity.plugin.restore")

        self._run_antigravity_plugin_operation("restore", profile, cfg, done, status_label)

    def start_launch(self, route, target, profile, *, saved_only=False):
        name = target["assistant"]
        title = self.launch_target_title(target)
        try:
            if name == "codex":
                mode, preset_id = target["environment"], target["profile_id"]
                api = None
                pool = None
                if mode == "api":
                    saved = self.codex_store.data["api_profiles"][preset_id]
                    api = {key: saved[key] for key in ("base_url", "model", "api_key")}
                    if not api["api_key"]:
                        raise ValueError("请先在「API 配置」填写并保存 API 配置。")
                if mode == "pool":
                    if not (self.ready and self.is_running and self.active_pool):
                        raise ValueError("请先在「账号池」页启动本地账号池。")
                    model = self.codex_store.data["pool_model"] if saved_only else self.codex_pool_model.text().strip()
                    if not model:
                        raise ValueError("请先在「账号池」页的「连接与调度设置」填写 Model ID。")
                    if not saved_only:
                        self.save_codex_pool_model()
                    pool = {"port": self.active_pool["port"], "model": model, "api_key": self.active_pool["api_key"]}
                pid = launch_codex(profile, root=self.root, environment=mode, api=api, pool=pool, profile_id=preset_id)
            else:
                pid = launch_assistant(name, profile, root=self.root)
        except (ValueError, OSError, RuntimeError) as error:
            self.profiles[name].status.setText(self.redacted_text(error))
            self.report(error, "profile.launch")
            return False

        if pid is None:
            self.profiles[name].status.setText("已向 Windows 开始菜单发送启动请求。")
            self.report(f"已请求 Windows 启动 {title}。", "profile.launch")
        else:
            self.profiles[name].status.setText(f"已启动应用（PID {pid}）。")
            self.report(f"已启动 {title}（PID {pid}）。", "profile.launch")
        self.remember_launch_route(route)
        return True

    def remember_launch_route(self, route):
        try:
            self.codex_store.set_last_launch(route)
            self.tray_options_changed.emit()
        except (ValueError, OSError, RuntimeError) as error:
            self.report("最近启动记录保存失败：" + str(error), "profile.launch.recent")

    def pool_value(self):
        pool = copy.deepcopy(self.store.data["pool"])
        pool.update(port=self.port.value(), proxy=validate_proxy(self.pool_proxy.text(), allow_empty=True),
                    strategy=self.strategy.currentData(), session_affinity=self.affinity.isChecked(),
                    background=self.background.isChecked(),
                    resume_on_launch=self.resume.isChecked())
        pool_config(self.root, pool)
        return pool

    def save_pool(self):
        try:
            pool = self.pool_value()
            data = copy.deepcopy(self.store.data)
            data["pool"] = pool
            self.store.save(data)
            self.persist_state()
            self.report("账号池配置已保存。" + ("调度变更请点击「保存并应用调度」。" if self.ready else ""))
            return pool
        except (ValueError, OSError, RuntimeError) as error:
            self.report(str(error))
            return None

    def schedule_changed(self):
        strategy = self.strategy.currentData()
        if strategy == "balanced":
            if not getattr(self, "_balanced_mode", False):
                self._affinity_before_balanced = self.affinity.isChecked()
            self.affinity.setChecked(False)
        elif getattr(self, "_balanced_mode", False):
            self.affinity.setChecked(getattr(self, "_affinity_before_balanced", True))
        self._balanced_mode = strategy == "balanced"
        self.strategy_hint.setText(SCHEDULING[strategy][1] + " 优先级仅在优先模式使用。")
        self.update_controls()

    def apply_schedule(self):
        if self.worker is not None: return
        pool = self.save_pool()
        if pool is None: return
        if not self.is_running:
            self.report("账号池调度已保存，下次启动服务生效。")
            return
        try:
            client = self.client()
            force_providers = bool(self.pending_api_removals)
            self.api_routes_confirmed = False
            self.set_accounts(self.accounts, persist=False)
            def action(worker):
                value = remember_member_rules(pool, client.accounts())
                rows = client.apply_scheduling(value, cancelled=worker.isInterruptionRequested,
                                              force_providers=force_providers)
                return value, rows
            def success(result):
                if not self.ready or not self.is_running:
                    return
                value, rows = result
                self.active_pool = copy.deepcopy(value)
                self.api_routes_confirmed = True
                self.pending_api_removals.clear()
                self.unconfirmed_accounts.clear()
                data = copy.deepcopy(self.store.data); data["pool"] = value; self.store.save(data)
                self.set_accounts(rows)
                self.report("引擎已确认成员配置，调度策略为「" + SCHEDULING[value["strategy"]][0] + "」。")
            self.run_action(action, success, self.schedule_failed)
        except ValueError as error:
            self.schedule_failed(str(error))

    def schedule_failed(self, message):
        self.api_routes_confirmed = False
        self.set_accounts(self.accounts, persist=False)
        self.report(f"成员配置待确认，可点击「保存并应用调度」重试。{message}", "member.apply.error")

    def edit_member_rule(self):
        row = self.selected_account()
        if not row: return
        rule = member_rule(self.store.data["pool"], row)
        dialog = QDialog(self); dialog.setWindowTitle("成员调度设置")
        layout = QFormLayout(dialog)
        account = QLabel(str(row.get("email") or row["name"])); account.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow("成员", account)
        priority = QSpinBox(); priority.setRange(-1000000, 1000000); priority.setValue(rule["priority"])
        weight = QSpinBox(); weight.setRange(1, 1000000); weight.setValue(rule["weight"])
        layout.addRow("优先级（数值大先用）", priority); layout.addRow("权重（比例）", weight)
        note = QLabel("优先级用于优先账号模式；权重用于加权轮询。保存后，运行中的账号池会自动加载设置。")
        note.setWordWrap(True); layout.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); layout.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.save_member_rule(row, {"priority": priority.value(), "weight": weight.value()})

    def save_member_rule(self, row, rule):
        data = copy.deepcopy(self.store.data)
        data["pool"].setdefault("member_rules", {})[row["name"]] = rule
        member_rule(data["pool"], row)
        try:
            self.store.save(data)
            self.report(f"已保存成员 {row.get('email') or row['name']} 的优先级 {rule['priority']}、权重 {rule['weight']}。", "member.rule")
            self.apply_schedule()
        except (OSError, RuntimeError, ValueError) as error:
            self.report(str(error))

    def prefer_account(self):
        row = self.selected_account()
        if not row: return
        data = copy.deepcopy(self.store.data)
        data["pool"] = remember_member_rules(data["pool"], self.accounts)
        for name, rule in data["pool"]["member_rules"].items():
            rule["priority"] = 100 if name == row["name"] else 0
        try:
            self.store.save(data)
            self.report("已设为优先账号：" + str(row.get("email") or row["name"]) + "。", "member.prefer")
            self.strategy.setCurrentIndex(self.strategy.findData("fill-first"))
            self.apply_schedule()
        except (OSError, RuntimeError, ValueError) as error:
            self.report(str(error))

    def copy_key(self):
        # Persist the generated key before allowing clients to copy it.
        pool = self.save_pool()
        if pool:
            QApplication.clipboard().setText(pool["api_key"])
            self.report("已复制本地 API Key。")

    def install(self):
        if self.worker is not None or self.stopping:
            return
        try:
            proxy = validate_proxy(self.pool_proxy.text(), allow_empty=True)
        except ValueError as error:
            self.report(str(error))
            return
        release = self._available_engine
        if release is None:
            self.report("正在检查 GitHub 上的 CLIProxyAPI 正式版…", "engine.check")
            self.run_action(
                lambda worker: check_engine_update(self.root, proxy, cancelled=worker.isInterruptionRequested),
                self._engine_checked,
            )
            return
        self.report(f"正在下载并校验 CLIProxyAPI v{release.version}…", "engine.update")
        self.run_action(
            lambda worker: install_engine_update(self.root, release, proxy, worker.progress.emit,
                                                 worker.isInterruptionRequested),
            lambda _: self._engine_updated(release.version),
        )

    def _engine_checked(self, release):
        self._available_engine = release
        message = (f"发现 CLIProxyAPI v{release.version}，点击更新按钮即可安装。"
                   if release else "当前 CLIProxyAPI 引擎无需更新。")
        self.report(message, "engine.check")
        self.update_controls()

    def _engine_updated(self, version):
        self._available_engine = None
        message = f"CLIProxyAPI v{version} 已安装并通过 SHA-256 校验。"
        if self.is_running:
            message += "下次启动账号池时使用新版。"
        self.report(message, "engine.update")
        self.update_controls()

    def start_pool(self):
        if self.is_running or self.worker is not None:
            return
        pool = self.save_pool()
        if pool is None:
            return
        executable = engine_path(self.root)
        if executable is None:
            self.report("请先检查并安装账号池引擎，再启动服务。")
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.lock = QLockFile(str(self.root / "pool.lock"))
            self.lock.setStaleLockTime(0)
            if not self.lock.tryLock(0):
                self.lock = None
                raise ValueError("另一个工具箱窗口正在运行此账号池。")
            available_port(pool["port"])
            (self.root / "auths").mkdir(exist_ok=True)
            backup_credentials(self.root)
            self.runtime = tempfile.TemporaryDirectory(prefix="omini-codex-pool-")
            config = Path(self.runtime.name) / "config.yaml"
            atomic_json(config, pool_config(self.root, pool))
            environment = proxy_environment({"mode": "direct"})
            environment.pop("MANAGEMENT_PASSWORD", None)
            env = QProcessEnvironment()
            for key, value in environment.items():
                env.insert(key, value)
            self.process.setProcessEnvironment(env)
            self._running_engine_version = engine_version(self.root)
            self.process.setProgram(str(executable))
            self.process.setArguments(["--config", str(config), "--local-model"])
            self.process.setWorkingDirectory(self.runtime.name)
            self.active_pool = copy.deepcopy(pool)
            self._stop_requested = False
            self._engine_output = b""
            self._engine_skip_line = False
            self.ready = False
            self.started_at = time.monotonic()
            self.service_wanted = True
            self.persist_state()
            self.process.start()
            self.start_timer.start()
            self.report("正在启动本地账号池…", "service.start")
        except (ValueError, OSError, RuntimeError) as error:
            self.cleanup_runtime()
            self.report(str(error))
        self.update_controls()

    def check_ready(self):
        if not self.is_running:
            self.start_timer.stop()
            return
        if time.monotonic() - self.started_at > 25:
            self.stop_pool(remember=False)
            self.report("服务启动超时，请检查端口和引擎日志后重试。")
            return
        client = PoolClient(self.active_pool)
        pool = copy.deepcopy(self.active_pool)
        def action(worker):
            value = remember_member_rules(pool, client.accounts())
            return value, client.apply_scheduling(value, cancelled=worker.isInterruptionRequested)
        def success(result):
            if self.is_running:
                value, rows = result
                self.active_pool = copy.deepcopy(value)
                data = copy.deepcopy(self.store.data); data["pool"] = value; self.store.save(data)
                self.ready = True
                self.api_routes_confirmed = True
                self.start_timer.stop()
                self.set_accounts(rows)
                self.report("本地账号池已就绪，可逐个添加成员。")
                self.update_controls()
        self.run_action(action, success, lambda _: None, quiet=True)

    def client(self):
        if not self.ready or not self.is_running:
            raise ValueError("请先启动账号池服务。")
        return PoolClient(self.active_pool)

    def refresh_accounts(self):
        if not self.ready:
            rows, errors = local_members(self.root)
            self.set_accounts(rows)
            self.report(f"已读取 {len(rows)} 个本地成员。" + (f"{errors} 个凭据文件需检查。" if errors else "启动服务后可查询实时状态与额度。"), "member.refresh")
            return
        try:
            client = self.client()
            check_providers = (client.pool.get("api_members") or self.store.data["pool"]["api_members"]
                               or self.pending_api_removals)
            def action(worker):
                rows = client.accounts()
                if check_providers:
                    client.confirm_api_providers(api_providers(client.pool), worker.isInterruptionRequested)
                return rows
            def success(rows):
                if not self.ready or not self.is_running:
                    return
                self.api_routes_confirmed = True
                self.unconfirmed_accounts.clear()
                self.set_accounts(rows)
                self.report(f"已刷新 {len(rows)} 个成员。", "member.refresh")
            def failed(message):
                self.unconfirmed_accounts.update(row["name"] for row in self.accounts if not row.get("api_member"))
                self.schedule_failed(message)
            self.run_action(action, success, failed)
        except ValueError as error:
            self.report(str(error))

    def api_member_status(self, row, current):
        pending = "待移出" if row.get("pending_removal") else "待停用" if row.get("disabled") else "待应用"
        if not self.is_running:
            return pending + " · 服务未启动", "服务未启动", True
        if not self.ready or not self.api_routes_confirmed:
            return pending, "待确认", True
        previous = self.active_pool["api_members"].get(row["name"])
        if previous is None:
            return pending, "未参与", True
        participation = "已停用" if previous.get("disabled") else "已启用"
        if current != previous:
            return pending, participation, True
        return ("已停用" if previous.get("disabled") else "已应用"), participation, False

    def set_accounts(self, rows, *, persist=True):
        selected = self.selected_account()
        selected_name = selected.get("name") if selected else None
        rows = [row for row in rows if not row.get("api_member")]
        rows += api_member_rows(self.store.data["pool"])
        for row in api_member_rows({"api_members": self.pending_api_removals}):
            rows.append({**row, "pending_removal": True})
        self.accounts = rows
        # Keep the user's preference even when non-priority modes neutralize engine priorities.
        data = copy.deepcopy(self.store.data)
        value = remember_member_rules(data["pool"], rows)
        if value != data["pool"]:
            data["pool"] = value
            try: self.store.save(data)
            except (OSError, ValueError, RuntimeError) as error: self.report(str(error))
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            current = self.store.data["pool"]["api_members"].get(row["name"])
            disabled = row.get("disabled", False)
            participation = "已停用" if disabled else "已启用"
            status = {"ready": "就绪", "active": "可用", "error": "需检查", "disabled": "已停用"}.get(
                row.get("status"), row.get("status", ""))
            if row.get("unavailable") and not disabled:
                status = "等待恢复 / 额度冷却"
            if row.get("api_member"):
                status, participation, row["pending_apply"] = self.api_member_status(row, current)
            elif not self.ready or row.get("offline"):
                participation = "服务未启动" if not self.is_running else "待确认"
                status = f"待停用 · {participation}" if disabled else participation
            elif row["name"] in self.unconfirmed_accounts:
                status = participation = "待确认"
            elif disabled:
                status = "已停用"
            rule = member_rule(self.store.data["pool"], row)
            snapshot = self.quotas.get(row.get("name"))
            five, five_tip = quota_cell(snapshot, "five_hour")
            weekly, weekly_tip = quota_cell(snapshot, "weekly")
            if row.get("api_member"):
                five = weekly = "—"
                five_tip = weekly_tip = "API Key 线路的用量请在上游控制台查看。"
            check = self.api_checks.get(row["name"], {}) if row.get("api_member") else {}
            if check and (row.get("pending_removal") or check.get("fingerprint") != settings_fingerprint(current)):
                check = {}
            values = (row.get("email") or row.get("label") or row.get("id", "—"), status, five, weekly,
                      rule["priority"], rule["weight"], participation,
                      API_PROTOCOLS[row["protocol"]][0] if row.get("api_member") else "Codex OAuth",
                      ", ".join(m["alias"] for m in row.get("models", [])) if row.get("api_member") else "自动读取",
                      (("通过" if check.get("ok") else "需检查") + f" · {check.get('latency_ms', 0)} ms") if check else "未检查" if row.get("api_member") else "—")
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value)); self.table.setItem(index, col, item)
                item.setToolTip(five_tip if col == 2 else weekly_tip if col == 3 else
                                (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(check.get("checked_at", 0))) + "\n" + check.get("message", "")) if col == 9 and check else
                                row.get("base_url", "") if col == 7 and row.get("api_member") else
                                (str(value) + "\n凭据文件：" + row.get("name", "")))
            self.table.setRowHeight(index, 54)
            if row.get("name") == selected_name:
                self.table.selectRow(index)
        self.table.blockSignals(False)
        # An empty live response or stopped service must never erase saved quotas.
        if persist and not self._restoring:
            try:
                backup_credentials(self.root)
            except (OSError, ValueError, RuntimeError) as error:
                self.report("成员备份失败：" + str(error), "backup.error")
            self.persist_state()
        self.update_controls()

    def query_quotas(self, all_accounts=False):
        if self.worker is not None: return
        try:
            client = self.client()
            selected = self.selected_account()
            rows = [row for row in self.accounts if not row.get("api_member")] if all_accounts else ([selected] if selected and not selected.get("api_member") else [])
            if not rows:
                self.report("请先添加成员账号，并选择要查询的成员。")
                return
            self.report(f"正在查询 {len(rows)} 个成员的额度" +
                        ("：" + str(rows[0].get("email") or rows[0]["name"]) if len(rows) == 1 else "") + "…", "quota.start")
            def action(worker):
                results = {}
                with ThreadPoolExecutor(max_workers=min(3, len(rows)), thread_name_prefix="codex-quota") as executor:
                    pending = {executor.submit(client.quota, row): row["name"] for row in rows}
                    for future in as_completed(pending):
                        if worker.isInterruptionRequested():
                            for item in pending: item.cancel()
                            break
                        name = pending[future]
                        try:
                            results[name] = future.result()
                        except (ValueError, OSError) as error:
                            results[name] = {"error": str(error), "checked_at": int(time.time())}
                        worker.progress.emit(f"额度查询 {len(results)}/{len(rows)}")
                return results
            def success(results):
                updated = 0
                for name, snapshot in results.items():
                    if snapshot.get("error"):
                        old = copy.deepcopy(self.quotas.get(name, snapshot))
                        old["error"] = snapshot["error"]
                        self.quotas[name] = old
                    else:
                        updated += 1; self.quotas[name] = snapshot
                    row = next((row for row in rows if row["name"] == name), {"name": name})
                    details = ("查询失败：" + snapshot["error"] if snapshot.get("error") else
                               "5 小时 " + quota_cell(snapshot, "five_hour")[0].splitlines()[0] +
                               "；周 " + quota_cell(snapshot, "weekly")[0].splitlines()[0])
                    self.report(str(row.get("email") or name) + "：" + details, "quota.result")
                self.set_accounts(self.accounts)
                self.quota_note.setText(f"本次已更新 {updated}/{len(results)} 个账号。额度为查询时的快照；悬停可查看查询时间与错误原因。")
                self.report(f"额度查询完成：成功 {updated}，失败 {len(results) - updated}。")
            self.run_action(action, success)
        except ValueError as error:
            self.report(str(error))

    def selected_account(self):
        index = self.table.currentRow()
        return self.accounts[index] if 0 <= index < len(self.accounts) else None

    def begin_login(self):
        try:
            client = self.client()
            def success(data):
                parsed = urlsplit(data.get("url", ""))
                if (parsed.scheme != "https" or parsed.hostname not in
                        ("auth.openai.com", "auth0.openai.com", "chatgpt.com") or not data.get("state")):
                    self.report("登录服务未返回有效的 OpenAI 登录链接。")
                    return
                self.login_state = data["state"]
                self.login_started = time.monotonic()
                self.login_url.setText(data["url"])
                self.open_login_url()
                self.login_timer.start()
                self.report("请在浏览器完成当前成员登录。完成后会自动刷新账号池。")
                self.update_controls()
            self.run_action(lambda _: client.begin_login(), success)
        except ValueError as error:
            self.report(str(error))

    def open_login_url(self):
        if self.login_url.text():
            QDesktopServices.openUrl(QUrl(self.login_url.text()))

    def clear_login(self):
        self.login_timer.stop()
        self.login_state = ""
        self.login_url.clear()
        self.update_controls()

    def poll_login(self):
        if not self.login_state or not self.ready:
            self.login_timer.stop()
            return
        if time.monotonic() - self.login_started > 600:
            self.cancel_login()
            return
        client, state = self.client(), self.login_state
        def action(_):
            data = client.login_status(state)
            if data.get("status") == "ok":
                data["accounts"] = client.accounts()
            return data
        def success(data):
            if state != self.login_state:
                return
            if data.get("status") == "ok":
                self.clear_login()
                self.set_accounts(data.get("accounts", []))
                self.report("成员已加入账号池；可继续登录下一个成员。")
            elif data.get("status") == "error":
                self.clear_login()
                self.report("成员登录未完成，请重新添加。")
        self.run_action(action, success, lambda message: self.report(message), quiet=True)

    def cancel_login(self):
        if not self.login_state:
            return
        try:
            client, state = self.client(), self.login_state
            self.run_action(lambda _: client.cancel_login(state),
                            lambda _: (self.clear_login(), self.report("已取消本次成员登录。")))
        except ValueError:
            self.clear_login()

    def import_accounts(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 Codex / CLIProxyAPI 账号凭据", "", "JSON 凭据 (*.json)")
        if not paths:
            return
        if len(paths) > 20:
            self.report("每次最多导入 20 个账号文件。")
            return
        try:
            client = self.client()
            backup_credentials(self.root)
            def action(worker):
                imported, errors = 0, []
                for path in paths:
                    if worker.isInterruptionRequested():
                        break
                    try:
                        client.import_account(Path(path))
                        imported += 1
                    except (OSError, ValueError) as error:
                        errors.append(Path(path).name + "：" + str(error))
                return imported, errors, client.accounts()
            def success(value):
                imported, errors, rows = value
                self.set_accounts(rows)
                self.report(f"已导入 {imported} 个账号。" + ("\n" + "\n".join(errors) if errors else ""))
            self.run_action(action, success)
        except ValueError as error:
            self.report(str(error))

    def toggle_account(self):
        row = self.selected_account()
        if row:
            if row.get("api_member"):
                if self.ready and row.get("pending_apply"):
                    self.apply_schedule()
                    return
                value = copy.deepcopy(self.store.data["pool"]["api_members"][row["name"]])
                value["disabled"] = not value.get("disabled", False)
                self.save_api_member(row["name"], value)
                return
            client = self.client()
            def action(_):
                backup_credentials(self.root)
                return client.set_disabled(row["name"], not row.get("disabled", False))
            def success(rows):
                if not self.ready or not self.is_running:
                    return
                self.unconfirmed_accounts.discard(row["name"])
                self.set_accounts(rows)
                self.report(("已启用成员：" if row.get("disabled") else "已停用成员：") + str(row.get("email") or row["name"]) + "。", "member.toggle")
            self.run_action(action, success, lambda message: self.member_change_failed(row["name"], message))

    def member_change_failed(self, name, message):
        self.unconfirmed_accounts.add(name)
        self.set_accounts(self.accounts, persist=False)
        self.report(message, "member.change.error")

    def remove_account(self):
        row = self.selected_account()
        if not row:
            return
        answer = QMessageBox.question(self, "移出账号池", "移出所选 API 线路？" if row.get("api_member") else "移出所选成员，并删除本地账号池里的凭据副本？")
        if answer != QMessageBox.StandardButton.Yes:
            return
        if row.get("api_member"):
            self.remove_api_member(row["name"])
            return
        client = self.client()
        def action(_):
            backup_credentials(self.root)
            return client.remove(row["name"])
        def success(rows):
            if not self.ready or not self.is_running:
                return
            self.unconfirmed_accounts.discard(row["name"])
            self.set_accounts(rows)
            self.report("已移出成员：" + str(row.get("email") or row["name"]) + "；移出前已保存加密备份。", "member.remove")
        self.run_action(action, success, lambda message: self.member_change_failed(row["name"], message))

    def edit_api_member(self, editing=False):
        row = self.selected_account() if editing else None
        if editing and (not row or not row.get("api_member")): return
        member = self.store.data["pool"].get("api_members", {}).get(row["name"]) if row else None
        dialog = ApiMemberDialog(self, member)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.save_api_member(row["name"] if row else "api-" + uuid.uuid4().hex, dialog.value)

    def save_api_member(self, name, value):
        try:
            value = validate_api_member(value)
            data = copy.deepcopy(self.store.data)
            data["pool"].setdefault("api_members", {})[name] = value
            validate_api_members(data["pool"]["api_members"])
            self.store.save(data)
            self.api_checks.pop(name, None)
            self.set_accounts(self.accounts)
            self.report("已保存 API 线路：" + value["label"] + "。", "member.api.save")
            if self.ready:
                self.apply_schedule()
            return True
        except (ValueError, OSError, RuntimeError) as error:
            self.report(str(error)); return False

    def remove_api_member(self, name):
        try:
            if name in self.pending_api_removals:
                self.apply_schedule()
                return
            data = copy.deepcopy(self.store.data)
            member = data["pool"]["api_members"].pop(name)
            data["pool"].get("member_rules", {}).pop(name, None)
            self.store.save(data)
            if self.ready:
                self.pending_api_removals[name] = member
            self.api_checks.pop(name, None)
            self.set_accounts(self.accounts)
            self.report(("等待引擎确认移出：" if self.ready else "已移出本地 API 线路：") + member["label"] + "。", "member.api.remove")
            if self.ready: self.apply_schedule()
        except (KeyError, ValueError, OSError, RuntimeError) as error:
            self.report(str(error))

    def check_api_member(self, generate=False):
        row = self.selected_account()
        if not row or not row.get("api_member"): return
        try:
            member = copy.deepcopy(self.store.data["pool"]["api_members"][row["name"]])
            proxy = validate_proxy(self.pool_proxy.text(), allow_empty=True)
            def success(result):
                result["checked_at"] = int(time.time())
                result["fingerprint"] = settings_fingerprint(member)
                self.api_checks[row["name"]] = result
                self.set_accounts(self.accounts)
                self.report(member["label"] + "：" + result["message"], "member.api.check")
            self.run_action(lambda _: probe_api_member(member, proxy, generate=generate), success)
        except (ValueError, OSError) as error:
            self.report(str(error))

    def update_controls(self):
        busy = self.worker is not None
        self.update_codex_api_controls()
        running = self.is_running
        row = self.selected_account() or {}
        selected = bool(row)
        api_selected = bool(row.get("api_member"))
        editable = selected and not row.get("pending_removal")
        for field in (self.port, self.pool_proxy):
            field.setEnabled(not running and not busy and not self.stopping)
        self.strategy.setEnabled(not busy and not self.stopping and (not running or self.ready))
        self.affinity.setEnabled(self.strategy.currentData() != "balanced" and not busy and not self.stopping
                                 and (not running or self.ready))
        self.install_button.setEnabled(not busy and not self.stopping)
        self.start_button.setVisible(not running)
        self.start_button.setEnabled(not running and not busy and not self.stopping)
        self.save_pool_button.setEnabled(not busy and not self.stopping)
        self.stop_button.setVisible(running or self.service_wanted)
        self.stop_button.setEnabled((running or self.service_wanted) and not busy and not self.stopping)
        self.import_button.setEnabled(self.ready and not busy and not self.stopping)
        self.refresh_button.setEnabled(not busy and not self.stopping)
        login_active = bool(self.login_state)
        self.pool_login_controls.setVisible(login_active)
        self.login_button.setEnabled(self.ready and not busy and not login_active and not self.stopping)
        self.cancel_button.setEnabled(login_active and not busy and not self.stopping)
        self.reopen_login.setEnabled(login_active and not self.stopping)
        member_actions = not busy and not self.stopping and (self.ready or api_selected and not running)
        self.toggle_button.setEnabled(member_actions and editable)
        self.toggle_button.setText("重试应用" if self.ready and api_selected and row.get("pending_apply") else "启用 / 停用")
        self.remove_button.setEnabled(member_actions and selected)
        self.quota_button.setEnabled(self.ready and selected and not api_selected and not busy and not self.stopping)
        self.all_quotas_button.setEnabled(self.ready and any(not row.get("api_member") for row in self.accounts) and not busy and not self.stopping)
        self.add_api_button.setEnabled(not busy and not self.stopping and (not running or self.ready))
        for button in (self.edit_api_button, self.check_api_button, self.verify_api_button):
            button.setEnabled(api_selected and editable and member_actions)
        self.member_rule_button.setEnabled(editable and not busy and not self.stopping and (not running or self.ready))
        self.prefer_button.setEnabled(self.member_rule_button.isEnabled() and not row.get("disabled")
                                     and not (running and (row.get("pending_apply") or row.get("name") in self.unconfirmed_accounts)))
        ag_profile = self.profiles["antigravity"]
        for button in (
            self.antigravity_plugin_controls.install_button,
            self.antigravity_plugin_controls.restore_button,
            self.antigravity_plugin_controls.reset_install_button,
            ag_profile.launch_button,
            ag_profile.plugin_launch_button,
            ag_profile.detect_button,
        ):
            button.setEnabled(not busy and not self.stopping)
        ag_profile.test_button.setEnabled(
            not busy and not self.stopping and not is_shell_program("antigravity", ag_profile.program.text().strip())
        )
        installed = engine_path(self.root)
        version = engine_version(self.root) if installed else ""
        release = self._available_engine
        if release:
            self.install_button.setText(("更新到" if installed else "安装") + f" v{release.version}")
        else:
            self.install_button.setText("检查引擎更新" if installed else "查找可安装引擎")
        status = "运行中" if self.ready else "正在启动" if running else "已停止"
        label_version = self._running_engine_version if running else version
        label = "CLIProxyAPI" + (f" v{label_version}" if label_version else "")
        if running and version and version != self._running_engine_version:
            label += f"（下次启动使用 v{version}）"
        self.engine_status.setText(f"{status} · {label}" if installed or running else "尚未安装 CLIProxyAPI")

    def read_output(self, *, final=False):
        output = self._engine_output + bytes(self.process.readAllStandardOutput())
        if self._engine_skip_line:
            _, separator, output = output.partition(b"\n")
            if not separator:
                return
            self._engine_skip_line = False
        lines = output.split(b"\n")
        self._engine_output = b"" if final else lines.pop()
        if len(self._engine_output) > _MAX_ENGINE_LINE:
            self._engine_output = b""
            self._engine_skip_line = True
            self.report("已跳过一条过长的账号池引擎记录。", "engine")
        for line in lines:
            if len(line) > _MAX_ENGINE_LINE:
                self.report("已跳过一条过长的账号池引擎记录。", "engine")
            elif line:
                self.report("账号池引擎：" + line.decode("utf-8", "replace").rstrip("\r"), "engine")

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.start_timer.stop()
            self.ready = False
            self.cleanup_runtime()
            self.report("代理引擎启动失败：" + self.process.errorString())
            self.update_controls()

    def process_finished(self, code, _status):
        self.read_output(final=True)
        self.start_timer.stop()
        self.ready = False
        self.clear_login()
        self.cleanup_runtime()
        self.set_accounts(local_members(self.root)[0])
        if not self.stopping:
            self.report("账号池服务已停止，本地成员与记录已保留。" if self._stop_requested else
                        f"账号池服务已退出（退出码 {code}）；本地成员与记录已保留。", "service.exit")
        self.update_controls()

    def cleanup_runtime(self):
        if self.runtime is not None:
            self.runtime.cleanup()
            self.runtime = None
        if self.lock is not None:
            self.lock.unlock()
            self.lock = None
        self.active_pool = None
        self.api_routes_confirmed = False
        self.pending_api_removals.clear()
        self.unconfirmed_accounts.clear()

    def stop_pool(self, *, remember=True):
        self._stop_requested = True
        if remember:
            self.service_wanted = False
            self.persist_state()
            self.report("已手动停止账号池；下次打开工具箱保持停止。", "service.stop")
        self.start_timer.stop()
        self.ready = False
        self.clear_login()
        if self.is_running:
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)
        self.cleanup_runtime()
        self.set_accounts(local_members(self.root)[0])
        self.update_controls()

    def active_workers(self):
        return (
            self.worker,
            self.antigravity_manager.worker,
            self.antigravity_context._worker,
            *(stats._worker for stats in self.token_stats.values()),
        )

    def stop(self):
        if self.stopping:
            return
        self.history_timer.stop()
        self.antigravity_manager.stop()
        self.antigravity_context.stop()
        for stats in self.token_stats.values():
            stats.stop()
        saved = self.save_session()
        self.report("退出工具箱，已保存操作与运行状态。" if saved else
                    "退出工具箱，部分状态保存失败；请检查操作记录与数据目录。", "app.close")
        self.stopping = True
        if self.worker is not None:
            self.worker.requestInterruption()
        self.stop_pool(remember=False)
