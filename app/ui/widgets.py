from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, Property, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QAbstractButton, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget


class FittingScrollArea(QScrollArea):
    """内容至少占满可视区域；窗口太矮、连内容的最小高度都放不下时才出滚动条，而不是把控件挤到一起。

    没有用 Qt 自带的 widgetResizable：它按内容的“首选高度”决定要不要滚动条，默认窗口尺寸下也会多出一条。
    """

    def __init__(self, content: QWidget) -> None:
        super().__init__()
        self._content = content
        self._fitting = False
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.NoFrame)
        # 宽度不够时让内容自己收窄（它的最小宽度远小于这一列的宽度），只留纵向滚动条
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().installEventFilter(self)
        content.installEventFilter(self)
        self.setWidget(content)

    def minimumSizeHint(self) -> QSize:
        # 分隔条拖动时的下限：按内容原来的最小宽度算，滚动区域自己算出来的偏小
        size = super().minimumSizeHint()
        content = getattr(self, "_content", None)
        return QSize(max(size.width(), content.minimumWidth() if content else 0), size.height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_content()

    def eventFilter(self, watched, event) -> bool:
        # 滚动条出现或消失会改变可视区域；模式切换时面板换位置，内容的最小尺寸也会变
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest):
            self._fit_content()
        return super().eventFilter(watched, event)

    def _fit_content(self, attempts: int = 4) -> None:
        content = getattr(self, "_content", None)
        if content is None or self._fitting or attempts <= 0:
            return
        layout = content.layout()
        needed = layout.minimumSize() if layout else content.minimumSizeHint()
        viewport = self.viewport().size()
        target = QSize(max(viewport.width(), needed.width()), max(viewport.height(), needed.height()))
        self._fitting = True
        try:
            if content.size() != target:
                content.resize(target)
        finally:
            self._fitting = False
        if self.viewport().size() != viewport:
            self._fit_content(attempts - 1)  # 调整过程中滚动条出现了，可视区域变了，再适配一次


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
        self.setObjectName("brandBadge")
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
        self.setObjectName("deviceCard")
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
