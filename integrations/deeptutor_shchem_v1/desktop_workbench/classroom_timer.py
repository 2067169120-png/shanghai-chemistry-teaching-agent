"""A single local countdown shared by the classroom tab and its projection."""
from __future__ import annotations

from math import ceil

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..desktop_studio import Countdown
from .components import CardFrame
from .studio_templates import text_label


class _ClockFace(QWidget):
    """Display and controls shared by the tab and the projected view."""

    def __init__(self, panel, *, projection=False):
        super().__init__()
        self.projection = projection
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.phase = QLabel()
        self.phase.setObjectName("Badge")
        root.addWidget(self.phase, 0, Qt.AlignmentFlag.AlignHCenter)
        self.display = QLabel()
        self.display.setObjectName("TimerDisplay")
        self.display.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.display.setAccessibleName("课堂倒计时，分和秒")
        self.display.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.display, 1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("倒计时剩余秒数")
        self.progress.setStyleSheet("min-height: 12px; max-height: 12px;")
        root.addWidget(self.progress)
        self.controls = QHBoxLayout()
        self.start = QPushButton()
        self.start.setObjectName("PrimaryAction")
        self.start.clicked.connect(panel.toggle)
        self.reset = QPushButton("重置")
        self.reset.setObjectName("QuietButton")
        self.reset.clicked.connect(panel.restore_duration)
        self.screen = QPushButton("返回（Esc）" if projection else "投屏大字")
        self.screen.setObjectName("QuietButton")
        for action in (self.start, self.reset, self.screen):
            action.setAutoDefault(False)
            self.controls.addWidget(action)
        root.addLayout(self.controls)

    def fit(self, width, pixels):
        compact = width < 350
        self.controls.setSpacing(5 if compact else 10)
        self.layout().setSpacing(8 if compact else 14)
        self.display.setStyleSheet(f"font-size: {pixels}px;")
        self.phase.setStyleSheet("font-size: 22pt;" if self.projection and not compact else "")
        if self.projection:
            self.screen.setText("返回" if compact else "返回（Esc）")
        else:
            self.screen.setText("投屏" if compact else "投屏大字")
        for action in (self.start, self.reset, self.screen):
            action.setStyleSheet("padding: 8px 6px;" if compact else
                                 "font-size: 16pt;" if self.projection and width >= 530 else "")

    def update_time(self, phase, action, remaining, duration):
        self.phase.setText(phase)
        self.start.setText(action)
        self.start.setEnabled(duration > 0)
        self.display.setText(f"{remaining // 60:02d}:{remaining % 60:02d}")
        self.progress.setRange(0, max(1, duration))
        self.progress.setValue(remaining)


class TimerProjection(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.setMinimumSize(260, 240)
        self.setWindowTitle("课堂倒计时 · Esc 返回工作台")
        root = QVBoxLayout(self)
        self.face = _ClockFace(panel, projection=True)
        self.face.screen.clicked.connect(self.reject)
        self.face.display.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        root.addWidget(self.face)

    def resizeEvent(self, event):
        w, h = self.width(), self.height()
        margin = min(56, w // 20, h // 18)
        self.layout().setContentsMargins(margin, margin, margin, margin)
        available = w - 2 * margin
        # Reserve room for three-digit minutes even during a short countdown.
        self.face.fit(available, max(24, min(int(available / 3.6), int((h - 2 * margin - 150) / 1.3))))
        super().resizeEvent(event)


class TimerPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clock = Countdown()
        self.projection = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        self.card = CardFrame()
        self.card.setMaximumWidth(760)
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root.addWidget(self.card)
        root.addStretch()
        body = QVBoxLayout(self.card)
        self.face = _ClockFace(self)
        self.start, self.display, self.progress = self.face.start, self.face.display, self.face.progress
        self.face.screen.clicked.connect(self.present)
        body.addWidget(self.face)

        self.settings = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        presets = QHBoxLayout()
        presets.setSpacing(4)
        self.presets = {}
        for seconds in (30, 60, 180, 300, 600):
            chip = QPushButton("30 秒" if seconds == 30 else f"{seconds // 60} 分")
            chip.setObjectName("Chip")
            chip.setAccessibleName("预设 " + chip.text())
            chip.setCheckable(True)
            chip.clicked.connect(lambda _checked, value=seconds: self.reset(value))
            self.presets[seconds] = chip
            presets.addWidget(chip)
        self.settings.addLayout(presets, 3)
        custom = QHBoxLayout()
        custom.setSpacing(5)
        self.minutes, self.seconds = QSpinBox(), QSpinBox()
        for spin, maximum, unit in ((self.minutes, 180, "分"), (self.seconds, 59, "秒")):
            spin.setRange(0, maximum)
            spin.setSuffix(" " + unit)
            spin.setKeyboardTracking(False)
            spin.setAccessibleName("倒计时时长，" + unit)
            spin.valueChanged.connect(self._set_custom_duration)
            custom.addWidget(spin)
        self.settings.addLayout(custom, 2)
        body.addLayout(self.settings)
        self.status = text_label("")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.status)
        self.reset(300)

    def _set_custom_duration(self):
        self.reset(min(180 * 60, self.minutes.value() * 60 + self.seconds.value()))

    def reset(self, seconds):
        self.clock.reset(seconds)
        self.duration = seconds
        self.paused = False
        minutes, rest = divmod(ceil(seconds), 60)
        with QSignalBlocker(self.minutes), QSignalBlocker(self.seconds):
            self.minutes.setValue(minutes)
            self.seconds.setMaximum(0 if minutes == 180 else 59)
            self.seconds.setValue(rest)
        for value, chip in self.presets.items():
            chip.setChecked(seconds == value)
        self.tick()

    def restore_duration(self):
        self.reset(self.duration)

    @property
    def expired(self):
        return self.duration > 0 and self._remaining == 0

    @property
    def active(self):
        return self.clock.deadline is not None or self.paused or self.expired

    def toggle(self):
        if self.clock.deadline is not None:
            self.clock.pause()
            self.paused = True
        else:
            if not self.clock.seconds:
                self.clock.reset(self.duration)
            self.clock.start()
            self.paused = False
        self.tick()

    def tick(self):
        # Subtracting a large monotonic timestamp can introduce a fractional
        # overrun just after start. Never display more than the chosen time.
        left = min(self.duration, self.clock.seconds)
        remaining = ceil(left)
        self._remaining = remaining
        if not remaining and self.clock.deadline is not None:
            self.clock.pause()
        running = self.clock.deadline is not None
        if running:
            # Wake at the next displayed second. The monotonic deadline remains
            # authoritative even after a delayed event or a fractional pause.
            self.timer.start(ceil(1000 * (left - remaining + 1)))
        else:
            self.timer.stop()
        if not self.duration:
            phase, action, hint = "待设置", "开始计时", "请设置至少 1 秒。"
        elif not remaining:
            phase, action, hint = "时间到", "再来一次", "按原时长再来一次，或选择新的时长。"
        elif running:
            phase, action, hint = "计时中", "暂停", "切换页面仍会计时，暂停后可调整时长。"
        elif self.paused:
            phase, action, hint = "已暂停", "继续计时", "继续本轮，或调整时长重新开始。"
        else:
            phase, action, hint = "待开始", "开始计时", "切页继续计时，关闭应用后停止。"
        for control in (self.minutes, self.seconds, *self.presets.values()):
            control.setEnabled(not running)
        self.status.setText(hint)
        self.face.update_time(phase, action, remaining, ceil(self.duration))
        if self.projection is not None:
            self.projection.face.update_time(phase, action, remaining, ceil(self.duration))
        self.changed.emit()

    def present(self):
        if self.projection is None:
            self.projection = TimerProjection(self)
            self.projection.finished.connect(self._projection_finished)
        self.tick()
        self.projection.showFullScreen()

    def _projection_finished(self, *_):
        dialog, self.projection = self.projection, None
        dialog.deleteLater()

    def resizeEvent(self, event):
        width = min(self.width(), self.card.maximumWidth())
        inset = (self.width() - width) // 2
        self.layout().setContentsMargins(inset, 8, inset, 0)
        margin = 10 if width < 390 else 18 if width < 680 else 28
        self.card.layout().setContentsMargins(margin, margin, margin, margin)
        self.card.layout().setSpacing(10 if width < 680 else 18)
        available = width - 2 * margin - 2
        self.settings.setDirection(QBoxLayout.Direction.TopToBottom if available < 580 else
                                   QBoxLayout.Direction.LeftToRight)
        for chip in self.presets.values():
            chip.setStyleSheet("padding: 4px 2px;" if available < 340 else "")
        for spin in (self.minutes, self.seconds):
            spin.setStyleSheet("padding-left: 4px; padding-right: 25px;" if available < 270 else "")
        self.face.fit(available, max(24, min(int(available / 3.6), 76 if width < 680 else 100)))
        super().resizeEvent(event)

    def stop(self):
        if self.projection is not None:
            self.projection.close()
        if self.clock.deadline is not None:
            self.toggle()

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)
