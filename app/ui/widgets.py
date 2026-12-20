from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, Property, Signal
from PySide6.QtGui import QColor, QFocusEvent, QFontMetrics, QIcon, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QAbstractButton, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

# 只有键盘把焦点移进来（Tab / Shift+Tab / 助记键）才显示焦点圈，和按钮、复选框的行为一致；
# 鼠标点进来的焦点不画，否则点过的开关会一直带着蓝圈，像被额外选中了一样
KEYBOARD_FOCUS_REASONS = frozenset((Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason))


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
        self._focus_ring_visible = False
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

    def checkStateSet(self) -> None:
        # 代码直接改选中状态时也挪滑块。鼠标点击那一路由 toggled 信号负责，这里管不到它；
        # 但调用方屏蔽着信号改状态时（例如日志写入失败后自动关闭），信号发不出来，只能靠这里
        super().checkStateSet()
        self._animate_to_state(self.isChecked())

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        # 窗口切回前台时焦点其实没有移动，保持原来的状态
        if event.reason() != Qt.ActiveWindowFocusReason:
            self._focus_ring_visible = event.reason() in KEYBOARD_FOCUS_REASONS
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()  # 悬停颜色靠 underMouse() 判断，但 Qt 不会因为鼠标进出而重绘

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()

    def sizeHint(self):
        metrics = QFontMetrics(self.font())
        return QSize(
            metrics.horizontalAdvance(self.text()) + 60,
            max(28, metrics.height() + 8),
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        # 轨道左侧留 2px 给焦点圈：贴着控件边缘画，左半边会被裁掉
        track_x = 2
        track_width = 40
        track_height = 22
        track_y = (self.height() - track_height) / 2
        track = QRectF(track_x, track_y, track_width, track_height)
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
        knob_x = track_x + 3 + self._knob_position * (track_width - knob_size - 6)
        knob = QRectF(knob_x, track_y + 3, knob_size, knob_size)
        painter.setBrush(QColor("#ffffff") if self.isEnabled() else QColor("#64748b"))
        painter.drawRoundedRect(knob, knob_size / 2, knob_size / 2)

        if self.hasFocus() and self._focus_ring_visible:
            painter.setPen(QColor("#60a5fa"))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 13, 13)

        painter.setPen(QColor("#c4d2e6") if self.isEnabled() else QColor("#5c6e88"))
        text_x = track_x + 50
        text_rect = QRectF(text_x, 0, max(0, self.width() - text_x), self.height())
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
        # 样式表按 selected 属性高亮；先给个初值，外面比较时不用区分“没设置”和 False
        self.setProperty("selected", False)
        self._status_text = status_text
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(4)

        title_row = QFrame()
        title_layout = QVBoxLayout(title_row)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(2)
        self.name_label = QLabel(name)
        self.name_label.setObjectName("deviceName")
        self.name_label.setWordWrap(False)
        self.address_label = QLabel(address)
        self.address_label.setObjectName("deviceAddress")
        self.address_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        title_layout.addWidget(self.name_label)
        title_layout.addWidget(self.address_label)
        layout.addWidget(title_row)

        self.signal_label = QLabel(self._signal_text(rssi))
        self.signal_label.setObjectName("deviceSignal")
        self.signal_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.signal_label)

    def update_device(self, name: str, address: str, rssi: int | None) -> None:
        """扫描时同一台设备会反复出现：只改卡片上的文字，不重建卡片。"""
        self.name_label.setText(name)
        self.address_label.setText(address)
        self.signal_label.setText(self._signal_text(rssi))

    def _signal_text(self, rssi: int | None) -> str:
        if self._status_text is not None:
            return self._status_text
        return "无信号" if rssi is None else f"{rssi} dBm"
