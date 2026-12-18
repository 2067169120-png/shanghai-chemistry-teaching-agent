"""Offline classroom interactions in the available workbench page area."""
from __future__ import annotations

import json

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QApplication,
    QFileDialog,
    QScrollArea,
    QStackedWidget,
    QWidget,
)

from integrations.deeptutor_shchem_v1.desktop_workbench import classroom_page
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_style import (
    WORKBENCH_STYLE,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.typography import (
    install_ui_font,
)


@pytest.fixture(scope="module")
def app():
    value = QApplication.instance() or QApplication([])
    install_ui_font(value)
    return value


def settle():
    for _ in range(8):
        QApplication.processEvents()


@pytest.fixture
def page(app):
    widget = classroom_page.ClassroomPage()
    widget.setStyleSheet(WORKBENCH_STYLE)
    widget.resize(266, 463)
    widget.show()
    settle()
    yield widget
    widget.close()
    widget.deleteLater()
    settle()


def bounds(widget, target):
    return QRect(widget.mapTo(target, QPoint()), widget.size())


@pytest.mark.parametrize("size", [(266, 463), (542, 523), (810, 623), (1226, 803)])
def test_first_view_and_independent_tool_scrolling(page, size):
    page.resize(*size)
    settle()
    assert page.size().toTuple() == size
    tabs = page.tabs
    bar = tabs.tabBar()
    assert all(bar.rect().contains(bar.tabRect(i)) for i in range(4))
    timer = page.timer_panel
    timer.minutes.setValue(180)
    timer.start.click()
    settle()
    assert timer.display.text() == "180:00"
    assert timer.display.fontMetrics().horizontalAdvance("180:00") <= timer.display.width()
    first = tabs.currentWidget()
    assert isinstance(first, QScrollArea) and first.widget() is timer
    viewport = first.viewport()
    for control in (
        timer.start, timer.face.reset, timer.face.screen, timer.display, timer.progress,
        timer.minutes, timer.seconds, *timer.presets.values(),
    ):
        assert control.isVisible()
        assert viewport.rect().contains(bounds(control, viewport))
    assert first.verticalScrollBar().value() == 0

    page.equilibrium.settings.toggle.click()
    for index, panel in enumerate((page.participation, page.equilibrium, page.feedback), 1):
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
        settle()
        scroll = tabs.currentWidget()
        assert isinstance(scroll, QScrollArea) and scroll.widget() is panel
        assert scroll.verticalScrollBar().value() == 0
        assert scroll.horizontalScrollBar().maximum() == 0
        assert page.timer_indicator.isVisible() and timer.timer.isActive()
        assert page.rect().contains(bounds(page.timer_indicator, page))
        view = scroll.viewport()
        if index == 1:
            assert view.rect().contains(bounds(panel.draw_button, view))
        if index == 2:
            assert view.rect().contains(bounds(panel.start, view))
            assert scroll.verticalScrollBar().maximum() > 0
        for control in panel.findChildren(QAbstractButton) + panel.findChildren(QAbstractSpinBox):
            if not control.isVisible():
                continue
            scroll.ensureWidgetVisible(control, 0, 0)
            settle()
            assert view.rect().contains(bounds(control, view)), control
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    page.timer_indicator.click()
    settle()
    assert tabs.currentWidget() is first and not page.timer_indicator.isVisible()
    assert first.verticalScrollBar().value() == 0
    assert viewport.rect().contains(bounds(timer.start, viewport))
    tabs.setCurrentIndex(2)
    settle()
    assert tabs.widget(2).verticalScrollBar().value() > 0


def test_presets_custom_seconds_and_zero_are_consistent(page):
    timer = page.timer_panel
    assert not timer.timer.isActive()
    assert timer.display.text() == "05:00" and timer.presets[300].isChecked()
    for seconds, chip in timer.presets.items():
        chip.click()
        assert timer.progress.maximum() == timer.progress.value() == seconds
        assert timer.minutes.value() * 60 + timer.seconds.value() == seconds
        assert chip.isChecked() and sum(p.isChecked() for p in timer.presets.values()) == 1
        assert not timer.timer.isActive()
    timer.minutes.setValue(1)
    timer.seconds.setValue(15)
    assert not any(chip.isChecked() for chip in timer.presets.values())
    assert timer.display.text() == "01:15"
    timer.minutes.setValue(180)
    assert timer.seconds.maximum() == 0 and timer.display.text() == "180:00"
    timer.minutes.setValue(0)
    assert not timer.start.isEnabled() and not timer.timer.isActive()
    assert timer.progress.maximum() > 0 and timer.progress.value() == 0
    timer.seconds.setValue(2)
    assert timer.start.isEnabled() and timer.display.text() == "00:02"


def test_pause_resume_expiry_and_restart_use_the_same_deadline_on_screen(page):
    timer = page.timer_panel
    now = [100.]
    timer.clock.clock = lambda: now[0]
    timer.presets[30].click()
    timer.face.screen.click()
    settle()
    dialog = timer.projection
    face = dialog.face
    assert dialog.isVisible() and not timer.timer.isActive()
    face.start.click()
    assert timer.timer.isActive() and timer.timer.isSingleShot()
    assert not timer.seconds.isEnabled() and not timer.presets[60].isEnabled()
    now[0] += 6.25
    timer.tick()
    assert face.display.text() == timer.display.text() == "00:24"
    assert face.progress.value() == timer.progress.value() == 24
    assert timer.timer.interval() == 750
    face.start.click()
    assert not timer.timer.isActive() and timer.clock.seconds == 23.75
    now[0] += 100
    timer.start.click()
    assert timer.clock.seconds == 23.75 and timer.timer.isActive()
    now[0] += 28
    timer.tick()
    assert face.display.text() == timer.display.text() == "00:00"
    assert timer.progress.value() == 0 and not timer.timer.isActive()
    assert timer.clock.deadline is None and "时间到" in face.phase.text()
    face.start.click()
    assert timer.clock.seconds == 30 and timer.timer.isActive()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    settle()
    assert timer.projection is None and timer.timer.isActive()
    timer.face.screen.click()
    timer.projection.face.reset.click()
    assert not timer.timer.isActive() and timer.clock.seconds == 30
    timer.start.click()
    page.close()
    assert not timer.timer.isActive() and timer.projection is None


def test_close_host_while_another_page_is_selected_stops_both_windows(app):
    host = QStackedWidget()
    page = classroom_page.ClassroomPage()
    host.addWidget(page)
    host.addWidget(QWidget())
    host.show()
    settle()
    try:
        timer = page.timer_panel
        timer.start.click()
        timer.present()
        page.tabs.setCurrentIndex(2)
        model = page.equilibrium
        model.start.click()
        model.present()
        host.setCurrentIndex(1)
        settle()
        assert timer.timer.isActive() and model.timer.isActive()
        assert timer.projection.isVisible() and model.projection.isVisible()
        host.close()
        settle()
        assert not timer.timer.isActive() and not model.timer.isActive()
        assert timer.projection is None and model.projection is None
    finally:
        host.close()
        host.deleteLater()
        settle()


@pytest.mark.parametrize("size", [(360, 560), (720, 320), (1440, 900)])
def test_projected_timer_controls_and_three_digit_minutes_fit(page, size):
    timer = page.timer_panel
    timer.minutes.setValue(180)
    timer.present()
    dialog = timer.projection
    dialog.showNormal()
    dialog.resize(*size)
    settle()
    assert dialog.size().toTuple() == size
    face = dialog.face
    for child in (face.start, face.reset, face.screen, face.progress, face.display):
        assert dialog.rect().contains(bounds(child, dialog))
    assert face.display.fontMetrics().horizontalAdvance("180:00") <= face.display.width()
    assert face.display.fontMetrics().height() <= face.display.height()
    face.screen.click()
    assert timer.projection is None and not timer.timer.isActive()


def test_model_timer_stops_on_pause_hide_reset_and_completion(page, monkeypatch):
    panel = page.equilibrium
    page.tabs.setCurrentIndex(2)
    settle()
    now = [10.]
    monkeypatch.setattr(classroom_page.time, "monotonic", lambda: now[0])
    assert not panel.timer.isActive() and not page.timer_panel.timer.isActive()
    panel.start.click()
    assert panel.timer.isActive()
    now[0] += 1.5
    panel.start.click()
    assert not panel.timer.isActive() and panel.elapsed == 1.5
    panel.start.click()
    now[0] += .5
    page.tabs.setCurrentIndex(1)
    assert not panel.running and not panel.timer.isActive() and panel.elapsed == 2.
    page.tabs.setCurrentIndex(2)
    panel.start.click()
    panel.initial.setValue(.25)
    assert not panel.timer.isActive() and panel.elapsed == 0.
    panel.start.click()
    now[0] += 50
    panel.tick()
    assert not panel.timer.isActive() and panel.elapsed == panel.duration.value()
    panel.start.click()
    assert panel.timer.isActive() and panel.elapsed == 0.
    page.close()
    assert not panel.timer.isActive()


def test_tab_focus_reveals_fields_and_scrolling_does_not_change_model(page):
    page.tabs.setCurrentIndex(2)
    panel = page.equilibrium
    panel.settings.toggle.click()
    settle()
    scroll = page.tabs.currentWidget()
    view = scroll.viewport()
    panel.speed.setFocus(Qt.FocusReason.TabFocusReason)
    settle()
    assert view.rect().contains(bounds(panel.speed, view))
    panel.start.setFocus(Qt.FocusReason.BacktabFocusReason)
    settle()
    assert view.rect().contains(bounds(panel.start, view))
    scroll.ensureWidgetVisible(panel.forward, 0, 130)
    settle()
    before = scroll.verticalScrollBar().value()
    point = panel.forward.mapTo(page, panel.forward.rect().center())
    QTest.wheelEvent(page.windowHandle(), point, QPoint(0, 120))
    settle()
    assert scroll.verticalScrollBar().value() < before
    assert panel.forward.value() == .3


def test_group_changes_keep_the_draw_round_and_clear_stale_results(page):
    page.tabs.setCurrentIndex(1)
    panel = page.participation
    panel.class_size.setValue(7)
    panel.fill_button.click()
    panel.draw_button.click()
    first = panel.draw_display.text()
    assert len(panel.picker.remaining) == 6
    panel.group_count.setValue(3)
    panel.group_button.click()
    assert "第3组" in panel.groups.toPlainText() and panel.copy_groups.isEnabled()
    panel.group_count.setValue(2)
    assert not panel.groups.toPlainText() and not panel.copy_groups.isEnabled()
    assert first not in panel.picker.remaining and len(panel.picker.remaining) == 6
    for _ in range(6):
        panel.draw_button.click()
    assert not panel.draw_button.isEnabled() and "全部抽完" in panel.status.text()
    panel.reset_round()
    assert panel.draw_button.isEnabled()
    panel.group_button.click()
    panel.clear_roster.click()
    assert not panel.roster.toPlainText() and not panel.groups.toPlainText()
    assert panel.picker is None and panel.picker_roster is None
    panel.roster.setPlainText("<b>01</b>")
    panel.draw()
    assert panel.draw_display.textFormat() == Qt.TextFormat.PlainText
    assert panel.draw_display.text() == "<b>01</b>"
    panel.roster.setPlainText("ABCDEF" * 10)
    panel.draw()
    settle()
    label = panel.draw_display
    assert label.text() == "ABCDEF" * 10
    metrics = label.fontMetrics()
    assert label.height() >= metrics.height() * 3
    assert bounds(label, panel).bottom() < bounds(panel.status, panel).top()
    panel.clear_roster.click()
    settle()
    assert label.text() == "待点名" and label.height() < metrics.height() * 2


def test_manual_totals_are_local_and_explicit_only(page, tmp_path, monkeypatch):
    panel = page.feedback
    received = []
    page.reference_requested.connect(received.append)
    panel.send()
    panel.question.setText("合成课堂问题")
    panel.notes.setPlainText("合成教师记录")
    for (_, spin), count in zip(panel.counts, (12, 5, 3)):
        spin.setValue(count)
    assert panel.total.text() == "合计 20 人" and not received
    path = tmp_path / "manual.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    panel.export()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["total"] == 20 and record["kind"] == "teacher_entered_exit_ticket"
    assert "教师手动汇总" in record["source"] and not received
    panel.send()
    assert len(received) == 1 and "合计 20 人" in received[0] and "合成教师记录" in received[0]
    panel.reset_counts.click()
    assert not panel.reset_counts.isEnabled() and panel.total.text() == "合计 0 人"
    assert panel.question.text() == "合成课堂问题" and panel.notes.toPlainText() == "合成教师记录"
    with pytest.raises(ValueError):
        panel.report()
