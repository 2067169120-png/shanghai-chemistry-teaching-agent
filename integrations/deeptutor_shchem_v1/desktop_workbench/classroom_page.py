"""Native offline classroom utilities. No student upload or model execution."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QApplication,
    QBoxLayout,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..desktop_classroom_models import ReversibleFirstOrderModel
from ..desktop_studio import NoRepeatPicker, make_groups, parse_roster
from .classroom_timer import TimerPanel
from .components import (
    CardFrame,
    CollapsibleSection,
    page_scroll,
    section_title,
    set_status,
)
from .studio_templates import text_label
from .typography import ui_font


def button(text, callback, *, quiet=False):
    value = QPushButton(text)
    value.setObjectName("QuietButton" if quiet else "PrimaryAction")
    value.clicked.connect(callback)
    return value


class _DrawLabel(QLabel):
    """Wrap long, unbroken identifiers without changing the original plain text."""

    _flags = Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWrapAnywhere.value

    def __init__(self):
        super().__init__()
        self.setObjectName("DrawDisplay")
        self.setAccessibleName("本次点名")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def _fit_text(self):
        metrics = self.fontMetrics()
        box = metrics.boundingRect(0, 0, max(1, self.width()), 0, self._flags, self.text())
        self.setMinimumHeight(box.height())

    def setText(self, text):
        super().setText(text)
        self._fit_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_text()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        painter.drawText(self.rect(), self._flags, self.text())


class ParticipationPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.picker = None
        self.picker_roster = None
        self.columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.columns.setContentsMargins(0, 8, 0, 0)
        self.columns.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.draw_card, self.group_card = CardFrame(), CardFrame()
        self.columns.addWidget(self.draw_card, 1)
        self.columns.addWidget(self.group_card, 1)
        draw = QVBoxLayout(self.draw_card)
        header = QHBoxLayout()
        header.addWidget(text_label("课堂点名", "CardTitle"), 1)
        self.clear_roster = button("清空名单", self._clear_roster, quiet=True)
        self.clear_roster.setObjectName("Chip")
        header.addWidget(self.clear_roster)
        draw.addLayout(header)
        draw.addWidget(text_label("建议用学号。名单只在当前窗口使用，不保存、不上传。"))
        row = QHBoxLayout()
        self.class_size = QSpinBox()
        self.class_size.setRange(1, 300)
        self.class_size.setValue(40)
        self.class_size.setSuffix(" 人")
        self.class_size.setAccessibleName("生成顺序学号的人数")
        row.addWidget(self.class_size)
        self.fill_button = button("填入学号", self.number_roster, quiet=True)
        self.fill_button.setToolTip("从 01 开始填入顺序学号，替换当前名单")
        row.addWidget(self.fill_button)
        draw.addLayout(row)
        self.roster = QPlainTextEdit()
        self.roster.setPlaceholderText("每行一个学号或代号，不能重复")
        self.roster.setAccessibleName("课堂参与名单，仅保存在内存")
        draw.addWidget(self.roster, 1)
        self.draw_display = _DrawLabel()
        draw.addWidget(self.draw_display)
        self.status = text_label("")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        draw.addWidget(self.status)
        draw_row = QHBoxLayout()
        self.draw_button = button("随机点名", self.draw)
        self.draw_button.setAccessibleName("随机点名，本轮不重复")
        draw_row.addWidget(self.draw_button)
        draw_row.addWidget(button("重开一轮", self.reset_round, quiet=True))
        draw.addLayout(draw_row)

        group = QVBoxLayout(self.group_card)
        group.addWidget(text_label("均衡分组", "CardTitle"))
        group.addWidget(text_label("按人数随机分组，不影响点名轮次。"))
        group_row = QHBoxLayout()
        self.group_count = QSpinBox()
        self.group_count.setRange(1, 30)
        self.group_count.setValue(6)
        self.group_count.setSuffix(" 组")
        self.group_count.setAccessibleName("课堂分组数量")
        group_row.addWidget(self.group_count)
        self.group_button = button("随机分组", self.group)
        group_row.addWidget(self.group_button)
        group.addLayout(group_row)
        self.groups = QPlainTextEdit()
        self.groups.setReadOnly(True)
        self.groups.setAccessibleName("本次分组结果")
        self.groups.setPlaceholderText("填入名单、设置组数后，点击“随机分组”。")
        group.addWidget(self.groups, 1)
        self.group_status = text_label("")
        group.addWidget(self.group_status)
        self.copy_groups = button("复制分组结果", self._copy_groups, quiet=True)
        group.addWidget(self.copy_groups)
        self.roster.textChanged.connect(self._roster_changed)
        self.group_count.valueChanged.connect(self._clear_groups)
        self._roster_changed()

    def _clear_roster(self):
        self.roster.clear()

    def _roster_changed(self):
        self.clear_roster.setEnabled(not self.roster.document().isEmpty())
        self.reset_round()
        self._clear_groups()

    def _clear_groups(self):
        self.groups.clear()
        self.copy_groups.setEnabled(False)
        set_status(self.group_status, "info", "更改名单或组数后，请重新分组。")

    def _copy_groups(self):
        QApplication.clipboard().setText(self.groups.toPlainText())
        set_status(self.group_status, "success", "已复制到系统剪贴板。")

    def number_roster(self):
        self.roster.setPlainText("\n".join(f"{n:02d}" for n in range(1, self.class_size.value() + 1)))

    def reset_round(self):
        self.picker = None
        self.picker_roster = None
        self.draw_display.setText("待点名")
        self.draw_button.setEnabled(True)
        if not self.roster.toPlainText().strip():
            set_status(self.status, "info", "填入名单后，本轮不重复点名。")
            return
        try:
            entries = parse_roster(self.roster.toPlainText())
        except ValueError as exc:
            set_status(self.status, "attention", str(exc))
            return
        set_status(self.status, "info", f"共 {len(entries)} 人，本轮不重复。")

    def draw(self):
        try:
            entries = parse_roster(self.roster.toPlainText())
        except ValueError as exc:
            set_status(self.status, "attention", str(exc))
            return
        if entries != self.picker_roster:
            self.picker = NoRepeatPicker(entries)
            self.picker_roster = entries
        result = self.picker.draw()
        if result is not None:
            self.draw_display.setText(result)
        left = len(self.picker.remaining)
        if left:
            set_status(self.status, "info", f"已抽 {len(entries) - left} 人，还剩 {left} 人。")
        else:
            self.draw_button.setEnabled(False)
            set_status(self.status, "success", "本轮已全部抽完，可重开一轮。")

    def group(self):
        try:
            groups = make_groups(parse_roster(self.roster.toPlainText()), self.group_count.value())
        except ValueError as exc:
            set_status(self.group_status, "attention", str(exc))
            return
        self.groups.setPlainText("\n\n".join(f"第{i}组  ·  {len(group)}人\n" + "、".join(group)
                                            for i, group in enumerate(groups, 1)))
        self.copy_groups.setEnabled(True)
        sizes = [len(group) for group in groups]
        size = str(min(sizes)) if min(sizes) == max(sizes) else f"{min(sizes)}–{max(sizes)}"
        set_status(self.group_status, "success", f"共 {sum(sizes)} 人，分为 {len(groups)} 组，每组 {size} 人。")

    def resizeEvent(self, event):
        compact = self.width() < 380
        self.columns.setDirection(QBoxLayout.Direction.TopToBottom if self.width() < 650 else
                                  QBoxLayout.Direction.LeftToRight)
        margin = 9 if compact else 16
        for card in (self.draw_card, self.group_card):
            card.layout().setContentsMargins(margin, margin, margin, margin)
            card.layout().setSpacing(6 if compact else 10)
        for spin in (self.class_size, self.group_count):
            spin.setStyleSheet("padding-left: 4px; padding-right: 25px;" if compact else "")
        if self.width() < 650:
            self.roster.setMaximumHeight(78 if compact else 112)
        else:
            self.roster.setMaximumHeight(132 if self.width() < 900 else 360)
        self.draw_display.setStyleSheet("font-size: 20pt;" if compact else "")
        super().resizeEvent(event)


class EquilibriumCanvas(QWidget):
    """Two quantities on a fixed, shared time axis; traces never slide or rescale time."""

    def __init__(self, parent=None, *, projection=False):
        super().__init__(parent)
        self.projection = projection
        self.model = ReversibleFirstOrderModel()
        self.elapsed, self.duration = 0., 15.
        self.state = self.model.at(0)
        self.trace = (self.state,)
        self.a, self.b = self.state.a, self.state.b
        self.setMinimumHeight(380)
        self.setAccessibleName("浓度和正逆反应速率随时间曲线，时间单位秒，浓度摩尔每升")

    def set_snapshot(self, model, elapsed, duration):
        self.model, self.duration = model, duration
        self.elapsed = min(elapsed, duration)
        self.state = model.at(self.elapsed)
        self.a, self.b = self.state.a, self.state.b
        self.trace = model.samples(self.elapsed) if self.elapsed else (self.state,)
        self.update()

    def plot_rects(self):
        margin, gap = (4. if self.width() < 380 else 12.), 28.
        if self.width() >= 860:
            width = (self.width() - 2 * margin - gap) / 2
            return (QRectF(margin, 4, width, self.height() - 8),
                    QRectF(margin + width + gap, 4, width, self.height() - 8))
        height = (self.height() - gap - 8) / 2
        return (QRectF(margin, 4, self.width() - 2 * margin, height),
                QRectF(margin, height + gap + 4, self.width() - 2 * margin, height))

    @staticmethod
    def _number(value):
        return f"{value:.3g}"

    def _plot(self, painter, area, *, rate=False):
        large = self.projection and area.width() >= 480
        compact = area.width() < 340
        font_size = 22 if large else 10 if compact else 12
        title_size = 24 if large else 13 if compact else 16
        initial = self.model.at(0)
        maximum = (max(initial.forward_rate, initial.reverse_rate) * 1.1 if rate else self.model.total)
        maximum = maximum if maximum > 0 else 1.
        y_labels = [self._number(maximum * tick / 4) for tick in range(5)]
        painter.setFont(ui_font(font_size))
        metrics = painter.fontMetrics()
        left = max(105 if large else 55 if compact else 72,
                   max(metrics.horizontalAdvance(label) for label in y_labels) + 10)
        chart = area.adjusted(left, 96 if large else 88 if compact else 73, -16, -78)
        if chart.width() < 35 or chart.height() < 35:
            return
        painter.setPen(QColor("#233A32"))
        painter.setFont(ui_font(title_size))
        title = "正逆反应速率随时间" if rate else "浓度随时间"
        painter.drawText(QRectF(area.left(), area.top(), area.width(), 38), Qt.AlignmentFlag.AlignCenter, title)
        painter.setFont(ui_font(20 if large else font_size))
        lines = "正向 实线 / 逆向 虚线" if rate else "[A] 实线 / [B] 虚线"
        unit = "mol·L⁻¹·s⁻¹" if rate else "mol·L⁻¹"
        legend = lines + ("\n" if compact else " · ") + unit
        painter.drawText(QRectF(area.left(), area.top() + 36, area.width(), 44 if compact else 36),
                         Qt.AlignmentFlag.AlignCenter, legend)
        painter.setFont(ui_font(font_size))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for tick, label in enumerate(y_labels):
            fraction = tick / 4
            y = chart.bottom() - fraction * chart.height()
            painter.setPen(QPen(QColor("#DCE5DF"), 1))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
            painter.setPen(QColor("#233A32"))
            painter.drawText(QRectF(area.left(), y - 18, left - 8, 36),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
        # Keep the two end labels inside the canvas, including long durations.
        for divisions in (4, 2, 1):
            ticks = []
            for tick in range(divisions + 1):
                x = chart.left() + tick * chart.width() / divisions
                label = f"{self.duration * tick / divisions:g}"
                width = metrics.horizontalAdvance(label) + 4
                start = min(x - width / 2, area.right() - width)
                if ticks and ticks[-1][0].right() + 6 > start:
                    break
                ticks.append((QRectF(start, chart.bottom() + 3, width, 38), label))
            else:
                break
        for box, label in ticks:
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
        painter.setPen(QPen(QColor("#6C8175"), 1.5))
        painter.drawLine(chart.bottomLeft(), chart.topLeft())
        painter.drawLine(chart.bottomLeft(), chart.bottomRight())
        painter.drawText(QRectF(chart.left(), chart.bottom() + 41, chart.width(), 37),
                         Qt.AlignmentFlag.AlignCenter, "时间 t / s")
        for index, color in enumerate(("#176B43", "#995C00")):
            path = QPainterPath()
            for number, state in enumerate(self.trace):
                values = (state.forward_rate, state.reverse_rate) if rate else (state.a, state.b)
                point = QPointF(chart.left() + chart.width() * state.t / self.duration,
                                chart.bottom() - chart.height() * values[index] / maximum)
                if number:
                    path.lineTo(point)
                else:
                    path.moveTo(point)
            pen = QPen(QColor(color), 5 if large else 3)
            if index:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawPath(path)
            state = self.trace[-1]
            values = (state.forward_rate, state.reverse_rate) if rate else (state.a, state.b)
            endpoint = QPointF(chart.left() + chart.width() * state.t / self.duration,
                               chart.bottom() - chart.height() * values[index] / maximum)
            painter.setBrush(QColor(color))
            painter.drawEllipse(endpoint, 4, 4)
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#F8FBF9"))
        concentration, rate = self.plot_rects()
        self._plot(painter, concentration)
        self._plot(painter, rate, rate=True)

    def resizeEvent(self, event):
        self.setMinimumHeight(380 if self.width() >= 860 else 680)
        super().resizeEvent(event)


class EquilibriumProjection(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.setMinimumSize(300, 240)
        self.panel = panel
        self.setWindowTitle("动态平衡 · 授课展示")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 12, 20, 12)
        self.content = QWidget()
        root = QVBoxLayout(self.content)
        root.setContentsMargins(32, 20, 32, 20)
        title = text_label("平衡时，两种物质的浓度必须相等吗？")
        title.setFont(ui_font(26))
        title.setStyleSheet("font-size: 26pt; color: #233A32; font-weight: 600;")
        root.addWidget(title)
        self.parameters = text_label("")
        self.parameters.setFont(ui_font(20))
        self.parameters.setStyleSheet("font-size: 20pt; color: #233A32;")
        root.addWidget(self.parameters)
        self.canvas = EquilibriumCanvas(projection=True)
        root.addWidget(self.canvas, 1)
        self.summary, self.rates = text_label(""), text_label("")
        for label in (self.summary, self.rates):
            label.setFont(ui_font(22))
            label.setStyleSheet("font-size: 22pt; color: #233A32;")
            root.addWidget(label)
        self.criterion = text_label("")
        self.criterion.setFont(ui_font(22))
        self.criterion.setStyleSheet("font-size: 22pt; color: #233A32;")
        root.addWidget(self.criterion)
        outer.addWidget(page_scroll(self.content), 1)
        self.content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout()
        self.start = button("开始", panel.toggle)
        row.addWidget(self.start)
        row.addWidget(button("重置", panel.reset, quiet=True))
        self.back = button("返回工作台（Esc）", self.reject, quiet=True)
        row.addWidget(self.back)
        self.controls = row
        outer.addLayout(row)
        panel.changed.connect(self.refresh)
        self.refresh()

    def resizeEvent(self, event):
        compact = self.width() < 600
        margin = 8 if compact else 20
        self.layout().setContentsMargins(margin, 12, margin, 12)
        self.content.layout().setContentsMargins(margin, 12, margin, 12)
        self.back.setText("返回（Esc）" if compact else "返回工作台（Esc）")
        for index in range(self.controls.count()):
            action = self.controls.itemAt(index).widget()
            action.setStyleSheet("padding: 8px;" if compact else "font-size: 18pt;")
        super().resizeEvent(event)

    def refresh(self):
        panel = self.panel
        self.parameters.setText("恒温恒容 · 一级可逆反应 A ⇌ B；v正 = k正[A]，v逆 = k逆[B]\n" + panel.model_caption.text())
        self.canvas.set_snapshot(panel.model, panel.elapsed, panel.duration.value())
        self.summary.setText(panel.summary.text())
        self.rates.setText(panel.rates.text())
        self.criterion.setText(panel.criterion.text())
        self.start.setText(panel.start.text())

    def done(self, result):
        self.panel.changed.disconnect(self.refresh)
        super().done(result)


class EquilibriumPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ClassroomEquilibriumPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QWidget#ClassroomEquilibriumPanel { background: #FFFFFF; }")
        self.running = False
        self.elapsed = 0.
        self.last_tick = time.monotonic()
        self.projection = None
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)
        root.addWidget(text_label("动态平衡 · 比较正逆反应速率", "CardTitle"))
        root.addWidget(text_label("恒温恒容 · 封闭体系 · 一级可逆反应 A ⇌ B（A 与 B 按 1∶1 转化）"))
        self.model_caption = text_label("")
        root.addWidget(self.model_caption)
        self.controls = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        playback, presentation = QHBoxLayout(), QHBoxLayout()
        self.start = button("开始", self.toggle)
        playback.addWidget(self.start)
        playback.addWidget(button("重置", self.reset, quiet=True))
        presentation.addWidget(button("授课大字", self.present, quiet=True))
        presentation.addWidget(button("保存示意截图", self.save_image, quiet=True))
        self.controls.addLayout(playback)
        self.controls.addLayout(presentation)
        root.addLayout(self.controls)
        self.canvas = EquilibriumCanvas()
        root.addWidget(self.canvas, 1)
        self.summary, self.rates, self.criterion = text_label(""), text_label(""), text_label("")
        for label in (self.summary, self.rates, self.criterion):
            label.setFont(ui_font(13))
            label.setStyleSheet("font-size: 13pt; color: #233A32;")
            root.addWidget(label)
        self.settings = CollapsibleSection("模型参数与原理")
        self.settings.content_layout.addWidget(text_label("修改参数后，演示将回到初始状态。"))
        form = QGridLayout()
        self.parameter_grid = form
        self.parameter_rows = []
        self._parameter_columns = self._stack_fields = None
        self.forward, self.reverse = QDoubleSpinBox(), QDoubleSpinBox()
        self.initial, self.initial_b = QDoubleSpinBox(), QDoubleSpinBox()
        for index, (box, value, title, unit) in enumerate((
                (self.forward, .3, "正向速率常数 k正", " s⁻¹"),
                (self.reverse, .1, "逆向速率常数 k逆", " s⁻¹"),
                (self.initial, 1., "初始浓度 [A]₀", " mol·L⁻¹"),
                (self.initial_b, 0., "初始浓度 [B]₀", " mol·L⁻¹"))):
            box.setRange(0, 10)
            box.setSingleStep(.05)
            box.setDecimals(3)
            box.setSuffix(unit)
            box.setValue(value)
            box.setAccessibleName(title + unit)
            label = text_label(title)
            self.parameter_rows.append((label, box))
            form.addWidget(label, index // 2, (index % 2) * 2)
            form.addWidget(box, index // 2, (index % 2) * 2 + 1)
            box.valueChanged.connect(self.reset)
        self.duration, self.speed = QDoubleSpinBox(), QDoubleSpinBox()
        self.duration.setRange(.1, 36000)
        self.duration.setValue(15)
        self.duration.setSuffix(" s")
        self.duration.setAccessibleName("模型观察时长，秒；改变后重置")
        self.speed.setRange(.1, 20)
        self.speed.setValue(1)
        self.speed.setSuffix(" 倍")
        self.speed.setAccessibleName("播放倍率，一秒播放经过的模型秒数；改变后重置")
        duration_label, speed_label = text_label("观察时间"), text_label("播放倍率")
        self.parameter_rows.extend(((duration_label, self.duration), (speed_label, self.speed)))
        form.addWidget(duration_label, 2, 0)
        form.addWidget(self.duration, 2, 1)
        form.addWidget(speed_label, 2, 2)
        form.addWidget(self.speed, 2, 3)
        self.duration.valueChanged.connect(self.reset)
        self.speed.valueChanged.connect(self.reset)
        self.settings.content_layout.addLayout(form)
        self.scale = text_label("")
        self.settings.content_layout.addWidget(self.scale)
        examples = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        examples.addWidget(button("浓度相等，速率不等", lambda: self.preset(.5, .5), quiet=True))
        examples.addWidget(button("浓度不等，已在平衡", lambda: self.preset(.25, .75), quiet=True))
        examples.addWidget(button("观察 6τ", self.observe_relaxation, quiet=True))
        self.examples = examples
        self.settings.content_layout.addLayout(examples)
        self.settings.content_layout.addWidget(text_label(
            "v正 = k正[A]；v逆 = k逆[B]；d[A]/dt = −v正 + v逆；[A]+[B] = C₀。\n"
            "k正+k逆>0 时，解析解：[A](t) = [A]平 + ([A]₀−[A]平)e⁻⁽ᵏ正⁺ᵏ逆⁾ᵗ；"
            "[A]平 = C₀k逆/(k正+k逆)，τ = 1/(k正+k逆)。\n"
            "接近平衡的显示阈值：正逆速率差 / 本次参考速率 ≤ 1%；"
            "参考速率取初始正向、初始逆向和理论平衡速率的最大值。"
        ))
        root.addWidget(self.settings)
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.tick)
        self.reset()

    def toggle(self):
        if self.running:
            self._advance()
            self.running = False
            self.timer.stop()
        else:
            if self.elapsed >= self.duration.value():
                self.elapsed = 0.
            self.last_tick = time.monotonic()
            self.running = True
            self.timer.start()
        self.render()

    def reset(self, *_):
        self.timer.stop()
        self.running = False
        self.elapsed = 0.
        self.last_tick = time.monotonic()
        self.model = ReversibleFirstOrderModel(kf=self.forward.value(), kr=self.reverse.value(),
                                              a0=self.initial.value(), b0=self.initial_b.value())
        self.render()

    def preset(self, a0, b0):
        for box, value in ((self.forward, .3), (self.reverse, .1), (self.initial, a0), (self.initial_b, b0)):
            box.blockSignals(True)
            box.setValue(value)
            box.blockSignals(False)
        self.reset()

    def observe_relaxation(self):
        self.duration.setValue(min(36000, max(.1, self.model.recommended_duration())))
        self.reset()

    def _advance(self):
        now = time.monotonic()
        dt = max(0., now - self.last_tick) * self.speed.value()
        self.last_tick = now
        self.elapsed = min(self.duration.value(), self.elapsed + dt)

    def tick(self):
        if not self.running:
            return
        self._advance()
        if self.elapsed >= self.duration.value():
            self.running = False
            self.timer.stop()
        self.render()

    def render(self):
        state = self.model.at(self.elapsed)
        self.model_caption.setText(
            f"k正 = {self.model.kf:g} s⁻¹，k逆 = {self.model.kr:g} s⁻¹；"
            f"[A]₀ = {self.model.a0:g}，[B]₀ = {self.model.b0:g} mol·L⁻¹\n"
            f"观察 0–{self.duration.value():g} s；播放 {self.speed.value():g} 倍"
        )
        self.canvas.set_snapshot(self.model, self.elapsed, self.duration.value())
        self.summary.setText(f"t = {state.t:.2f} s  |  [A] = {state.a:.3f}，[B] = {state.b:.3f} mol·L⁻¹  |  总浓度 {self.model.total:.3f} mol·L⁻¹")
        self.rates.setText(f"v正 = {state.forward_rate:.4g}，v逆 = {state.reverse_rate:.4g} mol·L⁻¹·s⁻¹")
        if state.regime == "dynamic":
            criterion = "动态平衡：v正 = v逆 > 0；正逆反应仍在进行，浓度保持不变。"
        elif state.regime == "stationary":
            criterion = "k正 = k逆 = 0：两方向速率均为零，组成保持初值。"
        elif state.regime == "empty":
            criterion = "总浓度为零：两个方向都没有物质转化。"
        elif state.regime == "one_way":
            initial = self.model.at(0)
            if initial.forward_rate == 0 and initial.reverse_rate == 0:
                criterion = "单向终态：可转化一侧浓度已为零，两个方向速率均为零，组成保持不变。"
            elif state.forward_rate == 0 and state.reverse_rate == 0:
                criterion = "单向过程趋近终态：两个方向的速率均趋于零。"
            else:
                criterion = "单向转化极限：一个速率常数为零，物质向另一侧转化。"
        elif state.near_equilibrium:
            criterion = "接近平衡：|v正−v逆| / max(v正₀, v逆₀, v平) ≤ 1%；理论上渐近到平衡。"
        else:
            criterion = "仍在趋近平衡：v正 ≠ v逆。平衡依据是速率相等，浓度曲线相交不代表平衡。"
        self.criterion.setText(criterion)
        relaxation = self.model.relaxation_time
        self.scale.setText(f"τ = {relaxation:.3g} s；" if relaxation is not None else "k正+k逆 = 0；")
        self.scale.setText(self.scale.text() + f"横轴固定 0–{self.duration.value():g} s；每秒播放经过 {self.speed.value():g} 模型秒。")
        self.start.setText("暂停" if self.running else ("重播" if self.elapsed >= self.duration.value() else "继续" if self.elapsed else "开始"))
        self.changed.emit()

    def present(self):
        if self.projection is None:
            self.projection = EquilibriumProjection(self)
            self.projection.finished.connect(self._projection_finished)
        self.projection.showFullScreen()

    def _projection_finished(self, *_):
        dialog, self.projection = self.projection, None
        if dialog is not None:
            dialog.deleteLater()
        if self.running and not self.isVisible():
            self.toggle()

    def save_image(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存教学模型示意图", "E:/任务输出/上海高中化学等级考/动态平衡模型.png", "PNG (*.png)")
        if path and not self.grab().save(path):
            set_status(self.summary, "error", "截图未保存，请检查目录后重试。")

    def resizeEvent(self, event):
        compact = self.width() < 380
        margin = 8 if compact else 16
        self.layout().setContentsMargins(margin, margin, margin, margin)
        self.layout().setSpacing(6 if compact else 10)
        self.settings.content_layout.setContentsMargins(margin, margin, margin, margin)
        self.controls.setDirection(QBoxLayout.Direction.TopToBottom if self.width() < 470 else
                                   QBoxLayout.Direction.LeftToRight)
        self.examples.setDirection(QBoxLayout.Direction.TopToBottom if self.width() < 620 else
                                   QBoxLayout.Direction.LeftToRight)
        columns = 1 if self.width() < 720 else 2
        if (columns, compact) != (self._parameter_columns, self._stack_fields):
            for label, field in self.parameter_rows:
                self.parameter_grid.removeWidget(label)
                self.parameter_grid.removeWidget(field)
            for index, (label, field) in enumerate(self.parameter_rows):
                row, column = divmod(index, columns)
                if compact:
                    self.parameter_grid.addWidget(label, row * 2, 0)
                    self.parameter_grid.addWidget(field, row * 2 + 1, 0)
                else:
                    self.parameter_grid.addWidget(label, row, column * 2)
                    self.parameter_grid.addWidget(field, row, column * 2 + 1)
            self._parameter_columns = columns
            self._stack_fields = compact
        super().resizeEvent(event)

    def stop(self):
        if self.running:
            self.toggle()
        if self.projection is not None:
            self.projection.close()

    def hideEvent(self, event):
        if self.running and self.projection is None:
            self.toggle()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)


class FeedbackPanel(QWidget):
    reference_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        self.card = CardFrame()
        root.addWidget(self.card)
        root.addStretch()
        body = QVBoxLayout(self.card)
        body.addWidget(text_label("教师手动汇总", "CardTitle"))
        body.addWidget(text_label("仅记录本次任务的人数，不联网投票，不自动判断掌握程度。"))
        self.question = QLineEdit()
        self.question.setPlaceholderText("本次检测目标或问题")
        self.question.setAccessibleName('课堂随堂反馈问题')
        body.addWidget(self.question)
        self.count_grid = QGridLayout()
        self.count_grid.setHorizontalSpacing(8)
        self.count_labels = []
        self._inline_counts = None
        self.counts = []
        for label in ("达成当前任务", "需要再讲", "尚未完成"):
            spin = QSpinBox()
            spin.setRange(0, 300)
            spin.setAccessibleName(label + "人数")
            spin.setSuffix(" 人")
            spin.valueChanged.connect(self._update_total)
            title = QLabel(label)
            title.setBuddy(spin)
            self.count_labels.append(title)
            self.counts.append((label, spin))
        self._arrange_counts(False)
        body.addLayout(self.count_grid)
        summary = QHBoxLayout()
        self.total = text_label("", "CardTitle")
        summary.addWidget(self.total, 1)
        self.reset_counts = button("清零人数", self._reset_counts, quiet=True)
        self.reset_counts.setObjectName("Chip")
        summary.addWidget(self.reset_counts)
        body.addLayout(summary)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("记录错因和下一步安排，请勿填入学生姓名等个人信息。")
        self.notes.setAccessibleName("教师课堂反馈备注")
        body.addWidget(self.notes)
        self.actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.actions.addWidget(button("追加到备课资料 →", self.send))
        self.actions.addWidget(button("另存反馈 JSON", self.export, quiet=True))
        body.addLayout(self.actions)
        self.status = text_label("")
        body.addWidget(self.status)
        self.question.textChanged.connect(self._update_total)
        self.notes.textChanged.connect(self._update_total)
        self._update_total()

    def _update_total(self):
        total = sum(spin.value() for _, spin in self.counts)
        self.total.setText(f"合计 {total} 人")
        self.reset_counts.setEnabled(total > 0)
        if self.question.text().strip() and total:
            set_status(self.status, "info", "可追加到备课资料或另存到本机，不自动调用模型。")
        else:
            set_status(self.status, "info", "请填写检测问题与至少一项人数。")

    def _reset_counts(self):
        for _, spin in self.counts:
            spin.setValue(0)

    def _arrange_counts(self, inline):
        if inline == self._inline_counts:
            return
        self._inline_counts = inline
        for index, (title, (_, spin)) in enumerate(zip(self.count_labels, self.counts)):
            self.count_grid.removeWidget(title)
            self.count_grid.removeWidget(spin)
            if inline:
                self.count_grid.addWidget(title, 0, index)
                self.count_grid.addWidget(spin, 1, index)
            else:
                self.count_grid.addWidget(title, index, 0)
                self.count_grid.addWidget(spin, index, 1)

    def resizeEvent(self, event):
        compact = self.width() < 380
        self._arrange_counts(self.width() >= 450)
        self.notes.setMaximumHeight(86 if self.width() < 650 else 105)
        margin = 8 if compact else 14 if self.width() < 650 else 18
        self.card.layout().setContentsMargins(margin, margin, margin, margin)
        self.card.layout().setSpacing(8 if self.width() < 650 else 10)
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if compact else
                                  QBoxLayout.Direction.LeftToRight)
        for _, spin in self.counts:
            spin.setStyleSheet("padding-left: 4px; padding-right: 25px;" if compact else "")
        super().resizeEvent(event)

    def report(self):
        counts = {name: spin.value() for name, spin in self.counts}
        if not self.question.text().strip() or sum(counts.values()) == 0:
            raise ValueError("请填写检测问题与至少一项人数。")
        return {"kind": "teacher_entered_exit_ticket", "created_at": datetime.now().astimezone().isoformat(),
                "question": self.question.text().strip(), "counts": counts, "total": sum(counts.values()),
                "notes": self.notes.toPlainText(), "source": "教师手动汇总，非学生端实时采集"}

    def send(self):
        try:
            report = self.report()
        except ValueError as exc:
            set_status(self.status, "attention", str(exc))
            return
        text = ('【课堂随堂反馈 · 教师手动汇总】\n' + report["created_at"] + "\n问题：" + report["question"] +
                f"\n合计 {report['total']} 人\n" + "；".join(f"{k} {v}人" for k, v in report["counts"].items()) +
                "\n教师备注：" + report["notes"] + "\n仅为本次任务反馈，不直接推断长期掌握程度。")
        self.reference_requested.emit(text)

    def export(self):
        try:
            report = self.report()
        except ValueError as exc:
            set_status(self.status, "attention", str(exc))
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存课堂反馈", '课堂随堂反馈.json', "JSON (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            set_status(self.status, "error", "反馈未保存，请检查目录权限。")
        else:
            set_status(self.status, "success", "反馈已保存到所选文件，未上传。")


class _ToolScroll(QScrollArea):
    """Keep a tool's scroll position and reveal whole controls on keyboard focus."""

    def __init__(self, panel):
        super().__init__()
        self.setObjectName("PageScroll")
        self.viewport().setObjectName("PageViewport")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if not panel.objectName():
            panel.setObjectName("PageContent")
        panel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setWidget(panel)
        for kind in (QAbstractButton, QAbstractSpinBox, QPlainTextEdit, QLineEdit):
            for control in panel.findChildren(kind):
                if isinstance(control, QAbstractSpinBox):
                    control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                control.installEventFilter(self)

    def ensureWidgetVisible(self, childWidget, xmargin=50, ymargin=50):
        # Qt normally targets the input cursor in a spin box. Include the
        # complete field, both arrows and the focus outline in the viewport.
        if isinstance(childWidget, (QAbstractButton, QAbstractSpinBox)):
            center = childWidget.mapTo(self.widget(), childWidget.rect().center())
            self.ensureVisible(center.x(), center.y(), xmargin, max(ymargin, childWidget.height() // 2 + 4))
        else:
            super().ensureWidgetVisible(childWidget, xmargin, ymargin)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and isinstance(watched, QAbstractSpinBox) and not watched.hasFocus():
            # Scrolling past a parameter must not silently reset a demonstration.
            event.ignore()
            return True
        if event.type() == QEvent.Type.FocusIn and event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason
        ) and self.widget() is not None and self.widget().isAncestorOf(watched):
            self.ensureWidgetVisible(watched)
        return super().eventFilter(watched, event)


class ClassroomPage(QWidget):
    reference_requested = Signal(str)
    _titles = ("倒计时", "点名与分组", "动态平衡", "随堂反馈")
    _compact_titles = ("计时", "点名分组", "动态平衡", "反馈")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._compact = None
        root = QVBoxLayout(self)
        header = QHBoxLayout()
        title = section_title("课堂工具", "离线计时、点名与演示，随堂反馈可带回备课。")
        self.subtitle = title.findChild(QLabel, "PageSubtitle")
        header.addWidget(title, 1)
        self.timer_indicator = QPushButton()
        self.timer_indicator.setObjectName("Chip")
        self.timer_indicator.setToolTip("返回课堂倒计时")
        self.timer_indicator.hide()
        header.addWidget(self.timer_indicator)
        root.addLayout(header)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.timer_panel = TimerPanel()
        self.participation = ParticipationPanel()
        self.equilibrium = EquilibriumPanel()
        self.feedback = FeedbackPanel()
        panels = self.timer_panel, self.participation, self.equilibrium, self.feedback
        for title, panel in zip(self._titles, panels):
            # The tallest tool must not set the height of the other three.
            index = self.tabs.addTab(_ToolScroll(panel), title)
            self.tabs.setTabToolTip(index, title)
            self.tabs.tabBar().setAccessibleTabName(index, title)
        self.timer_indicator.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.timer_panel.changed.connect(self._show_timer_status)
        self.tabs.currentChanged.connect(self._show_timer_status)
        self.feedback.reference_requested.connect(self.reference_requested)
        root.addWidget(self.tabs, 1)

    def _show_timer_status(self):
        timer = self.timer_panel
        active = timer.clock.deadline is not None or timer.paused or (timer.duration and not timer.clock.seconds)
        self.timer_indicator.setVisible(self.tabs.currentIndex() != 0 and bool(active))
        self.timer_indicator.setText(f"{timer.face.phase.text()}  {timer.display.text()}")

    def resizeEvent(self, event):
        compact = self.width() < 460
        tight = compact or self.height() < 560
        self.layout().setContentsMargins(*((8, 8, 8, 8) if compact else
                                           (16, 12, 16, 12) if tight else (28, 20, 28, 20)))
        self.layout().setSpacing(8 if tight else 14)
        self.subtitle.setVisible(not tight)
        if compact != self._compact:
            self._compact = compact
            self.tabs.tabBar().setStyleSheet(
                "QTabBar::tab { padding: 8px 5px; margin-right: 2px; }" if compact else ""
            )
            for index, title in enumerate(self._compact_titles if compact else self._titles):
                self.tabs.setTabText(index, title)
        super().resizeEvent(event)

    def closeEvent(self, event):
        self._stop_tools()
        super().closeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        # Closing the workbench hides its children without closing each page.
        # Observe the host even if a different page is selected at exit.
        if self.window() is not self:
            self.window().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Hide and not event.spontaneous() and watched is self.window():
            self._stop_tools()
        return super().eventFilter(watched, event)

    def _stop_tools(self):
        self.timer_panel.stop()
        self.equilibrium.stop()
