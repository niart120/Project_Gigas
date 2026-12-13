"""Inspect one conversation's recorded input sequences and their observations."""

import json
import re
from contextlib import suppress
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtGui import QResizeEvent
    from PySide6.QtWidgets import QWidget


class PlayHistory(QDialog):
    """Browse a snapshot of the recorded operations without controlling gameplay."""

    def __init__(self, directory: "Path", parent: "QWidget | None" = None) -> None:
        """Read the selected record directory in batches on the Qt loop."""
        super().__init__(parent)
        self.setWindowTitle("プレイ履歴")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(900, 520)
        self._directory = directory
        self._rows: dict[str, QTreeWidgetItem] = {}
        self._original = QPixmap()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["操作・撮影時点", "状態"])
        self.tree.setColumnWidth(0, 210)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(120, 90)
        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(self.preview)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([510, 368])
        layout = QVBoxLayout(self)
        layout.addWidget(splitter)
        self.tree.currentItemChanged.connect(self._select)
        splitter.splitterMoved.connect(self._scale)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._read_batch)
        try:
            self._stream = (directory / "events.jsonl").open(encoding="utf-8")
        except FileNotFoundError:
            self.preview.setText("操作記録なし")
            return
        except OSError as error:
            self.preview.setText(f"操作記録を開けません。{error}")
            return
        self.finished.connect(self._timer.stop)
        self.finished.connect(lambda _: self._stream.close())
        self._timer.start(0)

    def _read_batch(self) -> None:
        try:
            for _ in range(128):
                line = self._stream.readline()
                if not line:
                    self._timer.stop()
                    self._stream.close()
                    if not self._rows:
                        self.preview.setText("操作記録なし")
                    return
                event = json.loads(line)
                if isinstance(event, dict):
                    self._entry(
                        event.get("type"), event.get("payload"), str(event.get("recorded_at", ""))
                    )
        except (ValueError, OSError) as error:
            self._timer.stop()
            self._stream.close()
            self.preview.setText(f"操作記録を読み込めません。{error}")

    def _entry(self, kind: object, payload: object, timestamp: str) -> None:
        if not isinstance(payload, dict):
            return
        macro = kind in ("macro.started", "macro.input", "macro.observation", "macro.finished")
        if not macro and kind not in ("input.operation_started", "input.operation_finished"):
            return
        if macro:
            timestamp = str(payload.get("at", timestamp))
        identifier = payload.get("dispatch_id" if macro else "operation_id")
        if not isinstance(identifier, str):
            return
        row = self._rows.get(identifier)
        if row is None:
            try:
                local_time = datetime.fromisoformat(timestamp).astimezone()
                label = local_time.replace(tzinfo=None).isoformat(sep=" ", timespec="milliseconds")
            except ValueError:
                label = timestamp
            row = QTreeWidgetItem([label, ""])
            row.setToolTip(0, identifier)
            self.tree.addTopLevelItem(row)
            self._rows[identifier] = row
        if macro:
            self._macro_entry(row, kind, payload, timestamp)
            return
        if kind == "input.operation_started":
            steps = payload.get("sequence")
            if isinstance(steps, list):
                row.setToolTip(0, json.dumps(steps, ensure_ascii=False, indent=2))
                row.setText(1, f"{len(steps)} ステップ")
            return
        status = payload.get("result")
        row.setText(
            1,
            {"completed": "完了", "interrupted": "中止", "failed": "失敗"}.get(
                str(status), str(status)
            ),
        )
        row.setToolTip(1, str(payload.get("reason", "")))
        samples = payload.get("samples", [])
        for sample in samples if isinstance(samples, list) else ():
            if isinstance(sample, dict):
                label = f"{sample.get('offset_ms')} ms"
                if sample.get("step") is not None:
                    label += f" · 操作 {sample['step']}"
                self._frame(row, label, sample.get("observation_id"), sample.get("captured_at"))
        if payload.get("observation_id"):
            self._frame(row, "最終画像", payload["observation_id"])

    def _macro_entry(
        self, row: QTreeWidgetItem, kind: object, payload: dict, timestamp: str
    ) -> None:
        if kind == "macro.started":
            row.setText(1, "マクロ · 終了記録なし")
            QTreeWidgetItem(row, [str(payload.get("path")), str(payload.get("entrypoint"))])
        elif kind == "macro.input":
            state = payload.get("state")
            if not isinstance(state, dict):
                return
            buttons = state.get("buttons")
            parts = list(map(str, buttons)) if isinstance(buttons, list) else []
            for key, label in (("left_stick", "左"), ("right_stick", "右"), ("touch", "タッチ")):
                if state.get(key) is not None and (key == "touch" or state[key] != [0, 0]):
                    parts.append(label + str(state[key]))
            with suppress(ValueError):
                timestamp = (
                    datetime.fromisoformat(timestamp)
                    .astimezone()
                    .time()
                    .isoformat(timespec="milliseconds")
                )
            action = " + ".join(parts) or "中立"
            sent = "送出" if payload.get("sent") else "未確認"
            QTreeWidgetItem(row, [timestamp, f"{action} · {sent}"])
        elif kind == "macro.observation":
            self._frame(row, "途中画像", payload.get("observation_id"), payload.get("captured_at"))
        else:
            status = {"completed": "完了", "failed": "失敗", "interrupted": "中止"}.get(
                str(payload.get("status")), "不明"
            )
            row.setText(
                1,
                f"マクロ{status} · {payload.get('elapsed_ms')} ms"
                f" · 入力 {payload.get('inputs')} · 観測 {payload.get('observations')}",
            )
            QTreeWidgetItem(row, ["終了理由", str(payload.get("reason"))])
            neutral = {"not_needed": "不要", "sent": "送出", "unconfirmed": "未確認"}.get(
                str(payload.get("neutral")), "不明"
            )
            QTreeWidgetItem(row, ["入力解除", neutral])
            if payload.get("observation_id"):
                self._frame(row, "最終画像", payload["observation_id"])

    @staticmethod
    def _frame(row: QTreeWidgetItem, label: str, image: object, captured_at: object = None) -> None:
        child = QTreeWidgetItem(row, [label, "" if image else "未取得"])
        if isinstance(image, str) and re.fullmatch(r"[0-9]{8}T[0-9]{6}-[0-9]{3}Z?", image):
            child.setData(0, Qt.ItemDataRole.UserRole, image)
            child.setToolTip(0, str(captured_at or image))

    def _select(self, item: QTreeWidgetItem | None) -> None:
        image = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self._original = QPixmap()
        self.preview.clear()
        if image:
            self._original.load(str(self._directory / "observations" / f"{image}.png"))
            if self._original.isNull():
                self.preview.setText("記録画像を開けません。")
            else:
                self._scale()

    def _scale(self) -> None:
        if not self._original.isNull():
            self.preview.setPixmap(
                self._original.scaled(
                    self.preview.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def resizeEvent(self, event: "QResizeEvent") -> None:  # noqa: N802
        """Fit the selected image to the resized preview."""
        super().resizeEvent(event)
        self._scale()
