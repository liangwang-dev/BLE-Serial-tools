from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, Property, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPaintEvent
from PySide6.QtWidgets import QAbstractButton, QFrame, QLabel, QVBoxLayout


class ToggleSwitch(QAbstractButton):
    knobChanged = Signal()

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._knob_position = 0.0
        self._animation = QPropertyAnimation(self, b"knob_position", self)
        self._animation.setDuration(140)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate_to_state)

    def _get_knob_position(self) -> float:
        return self._knob_position

    def _set_knob_position(self, value: float) -> None:
        if self._knob_position == value:
            return
        self._knob_position = value
        self.knobChanged.emit()
        self.update()

    knob_position = Property(float, _get_knob_position, _set_knob_position, notify=knobChanged)

    def setChecked(self, checked: bool) -> None:
        if self.isChecked() == checked:
            return
        super().setChecked(checked)

    def _animate_to_state(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._animation.stop()
        if not self.isVisible():
            self._set_knob_position(target)
            return
        self._animation.setStartValue(self._knob_position)
        self._animation.setEndValue(target)
        self._animation.start()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()

    def sizeHint(self):
        metrics = QFontMetrics(self.font())
        return QSize(
            metrics.horizontalAdvance(self.text()) + 58,
            max(28, metrics.height() + 8),
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track_width = 40
        track_height = 22
        track_y = (self.height() - track_height) / 2
        track = QRectF(0, track_y, track_width, track_height)
        if self.isChecked():
            track_color = QColor("#2563eb")
        else:
            track_color = QColor("#2b3950")
        if self.isEnabled() and self.underMouse():
            track_color = track_color.lighter(115)
        if not self.isEnabled():
            track_color = QColor("#1b2638")
        painter.setPen(Qt.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, track_height / 2, track_height / 2)

        knob_size = 16
        knob_x = 3 + self._knob_position * (track_width - knob_size - 6)
        knob = QRectF(knob_x, track_y + 3, knob_size, knob_size)
        painter.setBrush(QColor("#ffffff") if self.isEnabled() else QColor("#64748b"))
        painter.drawRoundedRect(knob, knob_size / 2, knob_size / 2)

        if self.hasFocus():
            painter.setPen(QColor("#60a5fa"))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 13, 13)

        painter.setPen(QColor("#c4d2e6") if self.isEnabled() else QColor("#5c6e88"))
        text_rect = QRectF(50, 0, max(0, self.width() - 50), self.height())
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, self.text())


class LogoBadge(QFrame):
    def __init__(self, icon_path: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(42, 42)
        self.setProperty("brandBadge", True)
        self._icon = QIcon(str(icon_path))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self._icon.isNull():
            self._icon.paint(painter, self.rect())


class DeviceCard(QFrame):
    def __init__(
        self,
        name: str,
        address: str,
        rssi: int | None,
        status_text: str | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("deviceCard", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(4)

        title_row = QFrame()
        title_layout = QVBoxLayout(title_row)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(2)
        title = QLabel(name)
        title.setObjectName("deviceName")
        title.setWordWrap(False)
        address_label = QLabel(address)
        address_label.setObjectName("deviceAddress")
        address_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        title_layout.addWidget(title)
        title_layout.addWidget(address_label)
        layout.addWidget(title_row)

        signal = status_text if status_text is not None else "无信号" if rssi is None else f"{rssi} dBm"
        self.signal_label = QLabel(signal)
        self.signal_label.setObjectName("deviceSignal")
        self.signal_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.signal_label)
