"""Settings editor with labels and values, without instructional prose."""

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeyEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gigas.game_io.capture.config import PONKAN_SOURCE
from gigas.game_io.input.config import PROTOCOLS, get_protocol, resolve_baudrate
from gigas.storage.settings import Settings
from gigas.ui.archived_chats import ArchivedChats
from gigas.ui.capture_choices import capture_device_choices
from gigas.ui.layout import WINDOW_SIZE_PRESETS

if TYPE_CHECKING:
    from pathlib import Path

    from gigas.game_io.capture.models import DeviceInfo
    from gigas.game_io.input.serial import SerialPort
    from gigas.runtime.codex.management_models import ThreadPage


class SettingsDialog(QDialog):
    """Edit one settings snapshot in a modal window owned by the main window.

    Args:
        path: Settings location shown as a read-only value.
        parent: Main window that owns the dialog.
    """

    changed = Signal()
    capture_refresh_requested = Signal()
    serial_refresh_requested = Signal()
    close_requested = Signal()
    archived_requested = Signal(object)
    restore_requested = Signal(str)

    def __init__(self, path: "Path", parent: QWidget) -> None:
        """Create the form and action buttons."""
        super().__init__(parent)
        self._snapshot = Settings()
        self._devices: tuple[DeviceInfo, ...] = ()
        self._serial_ports: tuple[SerialPort, ...] = ()
        self.setModal(True)
        self.setWindowTitle("設定")
        self.resize(620, 440)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs, 1)
        general_form = self._tab("一般")
        self.location = QLineEdit(str(path), self)
        self.location.setReadOnly(True)
        location_row = QHBoxLayout()
        location_row.addWidget(self.location, 1)
        self.open_folder_button = QPushButton("フォルダを開く", self)
        self.open_folder_button.setAutoDefault(False)
        location_row.addWidget(self.open_folder_button)
        general_form.addRow("設定ファイル", location_row)
        display_form = self._group(general_form, "表示")
        self.window_size_preset = QComboBox(self)
        for preset in WINDOW_SIZE_PRESETS:
            self.window_size_preset.addItem(preset.label, preset.key)
        self.window_size_preset.setCurrentIndex(self.window_size_preset.findData("full_hd"))
        self.window_size_preset.currentIndexChanged.connect(self.changed)
        display_form.addRow("ウィンドウサイズ", self.window_size_preset)
        self.preview_mode = QComboBox(self)
        self.preview_mode.addItem("レターボックス", True)
        self.preview_mode.addItem("ストレッチ", False)
        self.preview_mode.currentIndexChanged.connect(self.changed)
        display_form.addRow("プレビュー方式", self.preview_mode)
        self.preview_fps = self._rate_field(30)
        display_form.addRow("表示FPS", self.preview_fps)
        self.show_reasoning = QCheckBox("推論要約の表示", self)
        self.show_reasoning.setChecked(True)
        self.show_reasoning.toggled.connect(self.changed)
        display_form.addRow(self.show_reasoning)
        io_form = self._tab("I/O")
        capture_form = self._group(io_form, "映像入力")
        self.capture_choices = QComboBox(self)
        self.capture_choices.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.capture_choices.setMinimumContentsLength(12)
        self.capture_choices.addItem("未接続", "")
        self.capture_choices.currentIndexChanged.connect(self.changed)
        self.capture_refresh_button = QPushButton("一覧更新", self)
        self.capture_refresh_button.clicked.connect(self.capture_refresh_requested)
        selection = QHBoxLayout()
        selection.addWidget(self.capture_choices, 1)
        selection.addWidget(self.capture_refresh_button)
        capture_form.addRow("機器", selection)
        self.capture_fps = self._rate_field(60)
        capture_form.addRow("取得FPS", self.capture_fps)
        self.capture_resolution = QComboBox(self)
        for label, key in (
            ("自動", "auto"),
            ("4K", "four_k"),
            ("WQHD", "wqhd"),
            ("Full HD", "full_hd"),
            ("HD", "hd"),
        ):
            self.capture_resolution.addItem(label, key)
        self.capture_resolution.setCurrentIndex(self.capture_resolution.findData("full_hd"))
        self.capture_resolution.currentIndexChanged.connect(self.changed)
        capture_form.addRow("取得解像度", self.capture_resolution)
        self.observation_resolution = QComboBox(self)
        self.macro_resolution = QComboBox(self)
        self.macro_resolution.addItem("MCP観測と同じ", "mcp")
        for label, key in (
            ("オリジナル", "original"),
            ("Full HD", "full_hd"),
            ("HD", "hd"),
            ("960×540", "960x540"),  # noqa: RUF001 -- image dimensions
            ("640×360", "640x360"),  # noqa: RUF001 -- image dimensions
        ):
            self.observation_resolution.addItem(label, key)
            self.macro_resolution.addItem(label, key)
        self.observation_resolution.setCurrentIndex(self.observation_resolution.findData("full_hd"))
        self.observation_resolution.currentIndexChanged.connect(self.changed)
        capture_form.addRow("観測解像度", self.observation_resolution)
        self.macro_resolution.currentIndexChanged.connect(self.changed)
        capture_form.addRow("マクロ解像度", self.macro_resolution)
        controller_form = self._group(io_form, "コントローラー")
        self.serial_port = QComboBox(self)
        self.serial_port.addItem("未接続", "")
        self.serial_port.currentIndexChanged.connect(self.changed)
        self.serial_refresh_button = QPushButton("一覧更新", self)
        self.serial_refresh_button.setAutoDefault(False)
        self.serial_refresh_button.clicked.connect(self.serial_refresh_requested)
        serial_selection = QHBoxLayout()
        serial_selection.addWidget(self.serial_port, 1)
        serial_selection.addWidget(self.serial_refresh_button)
        controller_form.addRow("シリアルポート", serial_selection)
        self.serial_protocol = QComboBox(self)
        for protocol in PROTOCOLS:
            self.serial_protocol.addItem(protocol.label, protocol.key)
        self.serial_baudrate = QComboBox(self)
        self._set_serial_baudrate(None)
        self.serial_protocol.currentIndexChanged.connect(self._serial_protocol_changed)
        self.serial_baudrate.currentIndexChanged.connect(self.changed)
        controller_form.addRow("プロトコル", self.serial_protocol)
        controller_form.addRow("通信速度", self.serial_baudrate)
        agent_form = self._tab("Codex")
        self.codex_tab = self.tabs.count() - 1
        self.codex_form = agent_form
        execution_form = self._group(self.codex_form, "実行")
        self.web_search_enabled = QCheckBox("Web検索", self)
        self.web_search_enabled.setChecked(True)
        self.web_search_enabled.toggled.connect(self.changed)
        execution_form.addRow(self.web_search_enabled)
        self.memory_enabled = QCheckBox("自動記憶", self)
        self.memory_enabled.setChecked(True)
        self.memory_enabled.toggled.connect(self.changed)
        execution_form.addRow(self.memory_enabled)
        self.approvals_reviewer = QComboBox(self)
        self.approvals_reviewer.addItem("代わりに承認", "auto_review")
        self.approvals_reviewer.addItem("自分で承認", "user")
        self.approvals_reviewer.currentIndexChanged.connect(self.changed)
        execution_form.addRow("承認方法", self.approvals_reviewer)
        self.archive = ArchivedChats(self.tabs)
        self.archive_tab = self.tabs.addTab(self.archive, "アーカイブ済みチャット")
        self.archive.days.currentIndexChanged.connect(self.changed)
        self.archive.page_requested.connect(self.archived_requested)
        self.archive.restore_requested.connect(self.restore_requested)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        layout.addWidget(self.status)
        actions = QDialogButtonBox(self)
        self.ok_button = actions.addButton(QDialogButtonBox.StandardButton.Ok)
        self.close_button = actions.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.save_button = actions.addButton(QDialogButtonBox.StandardButton.Apply)
        self.close_button.setText("キャンセル")
        self.save_button.setText("適用")
        for button in (self.ok_button, self.close_button, self.save_button):
            button.setAutoDefault(False)
            button.setDefault(False)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)
        self.capture_choices.currentIndexChanged.connect(self._sync_camera_controls)
        self._sync_capture_choice("")

    def _tab(self, title: str) -> QFormLayout:
        scroll = QScrollArea(self.tabs)
        scroll.setWidgetResizable(True)
        page = QWidget(scroll)
        form = QFormLayout(page)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, title)
        return form

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 -- Qt override
        """Handle Enter only for a focused button, never for an implicit default.

        Child widgets handle their own keys first, including combo-popup selection.
        Other keys retain the dialog's standard navigation and Escape behavior.
        """
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            focused = self.focusWidget()
            if isinstance(focused, QAbstractButton) and focused.isEnabled():
                focused.click()
            return
        super().keyPressEvent(event)

    def _group(self, parent_form: QFormLayout, title: str) -> QFormLayout:
        group = QGroupBox(title, self)
        form = QFormLayout(group)
        parent_form.addRow(group)
        return form

    def _rate_field(self, default: int) -> QComboBox:
        field = QComboBox(self)
        self._set_rate(field, default)
        field.currentIndexChanged.connect(self.changed)
        return field

    def set_archived_page(
        self,
        page: "ThreadPage",
        *,
        append: bool = False,
        project_names: dict[str, str] | None = None,
    ) -> None:
        """Display an archive page while retaining edited settings.

        Args:
            page: Server-ordered rows and continuation cursor.
            append: Add to the current rows when loading a continuation.
            project_names: Known display names indexed by project ID.
        """
        self.archive.set_page(page, append=append, project_names=project_names or {})

    def set_archive_availability(
        self, connected: bool, *, busy: bool = False, can_restore: bool = True
    ) -> None:
        """Set admission for archived chat requests independently of setting edits.

        Args:
            connected: Whether the current connection can list archived chats.
            busy: Whether a list or mutation request is pending.
            can_restore: Whether the current execution state permits restoration.
        """
        self.archive.set_availability(connected, busy=busy, can_restore=can_restore)

    @staticmethod
    def _set_rate(field: QComboBox, value: int) -> None:
        with QSignalBlocker(field):
            field.clear()
            for rate in sorted({15, 30, 60, value}):
                field.addItem(str(rate), rate)
            field.setCurrentIndex(field.findData(value))

    def set_capture_devices(self, devices: "tuple[DeviceInfo, ...]") -> None:
        """Refresh candidates without changing the edited device or other fields.

        Args:
            devices: Latest successful catalog with stable identifiers.
        """
        devices = tuple(device for device in devices if device.path)
        if devices != self._devices:
            selected = str(self.capture_choices.currentData() or "")
            self._devices = devices
            self._sync_capture_choice(selected)

    def _sync_capture_choice(self, selected: str) -> None:
        with QSignalBlocker(self.capture_choices):
            self.capture_choices.clear()
            self.capture_choices.addItem("未接続", "")
            for label, path in capture_device_choices(self._devices, selected):
                self.capture_choices.addItem(label, path)
            index = self.capture_choices.findData(selected)
            self.capture_choices.setCurrentIndex(index)
            if selected == PONKAN_SOURCE and all(d.path != selected for d in self._devices):
                model = self.capture_choices.model()
                if isinstance(model, QStandardItemModel):
                    model.item(index).setEnabled(False)

        self._sync_camera_controls()

    def _sync_camera_controls(self) -> None:
        enabled = (
            self.capture_choices.isEnabled() and self.capture_choices.currentData() != PONKAN_SOURCE
        )
        self.capture_fps.setEnabled(enabled)
        self.capture_resolution.setEnabled(enabled)

    def set_serial_ports(self, ports: "tuple[SerialPort, ...]") -> None:
        """Update port candidates while retaining the edited native identifier.

        Args:
            ports: Latest successful catalog; enumeration does not open ports.
        """
        self._serial_ports = tuple(port for port in ports if port.identifier)
        self._sync_serial_choice(str(self.serial_port.currentData() or ""))

    def _sync_serial_choice(self, selected: str) -> None:
        with QSignalBlocker(self.serial_port):
            self.serial_port.clear()
            self.serial_port.addItem("未接続", "")
            for port in self._serial_ports:
                label = (
                    f"{port.identifier} · {port.description}"
                    if port.description
                    else port.identifier
                )
                self.serial_port.addItem(label, port.identifier)
            if self.serial_port.findData(selected) < 0:
                self.serial_port.addItem(selected, selected)
            self.serial_port.setCurrentIndex(self.serial_port.findData(selected))

    def _set_serial_baudrate(self, value: int | None) -> None:
        protocol = get_protocol(self.serial_protocol.currentData())
        rate = resolve_baudrate(protocol, value)
        with QSignalBlocker(self.serial_baudrate):
            self.serial_baudrate.clear()
            for choice in protocol.baudrates:
                self.serial_baudrate.addItem(str(choice), choice)
            self.serial_baudrate.setCurrentIndex(self.serial_baudrate.findData(rate))

    def _serial_protocol_changed(self) -> None:
        self._set_serial_baudrate(None)
        self.changed.emit()

    def reject(self) -> None:
        """Route Cancel, Escape and the window close button through the owner."""
        self.close_requested.emit()

    def values(self) -> Settings:
        """Return the edited snapshot, including the selected device or empty value."""
        return replace(
            self._snapshot,
            capture_device=str(self.capture_choices.currentData() or ""),
            serial_port=str(self.serial_port.currentData() or ""),
            serial_protocol=str(self.serial_protocol.currentData()),
            serial_baudrate=int(self.serial_baudrate.currentData()),
            capture_fps=int(self.capture_fps.currentData()),
            preview_fps=int(self.preview_fps.currentData()),
            window_size_preset=str(self.window_size_preset.currentData()),
            capture_resolution=str(self.capture_resolution.currentData()),
            preview_letterbox=bool(self.preview_mode.currentData()),
            macros=replace(
                self._snapshot.macros,
                resolution=None
                if self.macro_resolution.currentIndex() == 0
                else self.macro_resolution.currentData(),
            ),
            observation_resolution=self.observation_resolution.currentData(),
            show_reasoning=self.show_reasoning.isChecked(),
            web_search_enabled=self.web_search_enabled.isChecked(),
            memory_enabled=self.memory_enabled.isChecked(),
            approvals_reviewer=self.approvals_reviewer.currentData(),
            auto_archive_days=int(self.archive.days.currentData()),
        )

    def set_values(self, values: Settings) -> None:
        """Replace the complete edited snapshot without emitting change notifications."""
        self._snapshot = values
        with QSignalBlocker(self):
            self._sync_serial_choice(values.serial_port)
            with QSignalBlocker(self.serial_protocol):
                self.serial_protocol.setCurrentIndex(
                    self.serial_protocol.findData(values.serial_protocol)
                )
            self._set_serial_baudrate(values.serial_baudrate)
            for field, value in (
                (self.capture_fps, values.capture_fps),
                (self.preview_fps, values.preview_fps),
            ):
                self._set_rate(field, value)
            self._sync_capture_choice(values.capture_device)
            self.window_size_preset.setCurrentIndex(
                self.window_size_preset.findData(values.window_size_preset)
            )
            self.capture_resolution.setCurrentIndex(
                self.capture_resolution.findData(values.capture_resolution)
            )
            self.preview_mode.setCurrentIndex(self.preview_mode.findData(values.preview_letterbox))
            self.show_reasoning.setChecked(values.show_reasoning)
            self.web_search_enabled.setChecked(values.web_search_enabled)
            self.archive.days.setCurrentIndex(self.archive.days.findData(values.auto_archive_days))
            self.memory_enabled.setChecked(values.memory_enabled)
            self.approvals_reviewer.setCurrentIndex(
                self.approvals_reviewer.findData(values.approvals_reviewer)
            )
            self.macro_resolution.setCurrentIndex(
                self.macro_resolution.findData(values.macros.resolution or "mcp")
            )
            self.observation_resolution.setCurrentIndex(
                self.observation_resolution.findData(values.observation_resolution)
            )

    def set_editable(
        self, enabled: bool, *, capture_refresh: bool = True, serial_refresh: bool = True
    ) -> None:
        """Control editing during I/O while retaining copying and dialog closure.

        Args:
            enabled: Whether settings can be edited and enumeration requested.
            capture_refresh: Whether the capture service can enumerate devices.
            serial_refresh: Whether another serial enumeration can start.
        """
        for field in (
            self.serial_port,
            self.serial_protocol,
            self.serial_baudrate,
            self.capture_choices,
            self.preview_fps,
            self.window_size_preset,
            self.observation_resolution,
            self.macro_resolution,
            self.preview_mode,
            self.show_reasoning,
            self.web_search_enabled,
            self.memory_enabled,
            self.approvals_reviewer,
            self.archive.days,
        ):
            field.setEnabled(enabled)
        self.capture_refresh_button.setEnabled(enabled and capture_refresh)
        self.serial_refresh_button.setEnabled(enabled and serial_refresh)
        self._sync_camera_controls()
