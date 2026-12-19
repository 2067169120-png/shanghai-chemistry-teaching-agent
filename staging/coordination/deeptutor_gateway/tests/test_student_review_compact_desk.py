"""Standalone review at workbench scale, using only the synthetic local submission."""
from itertools import combinations

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton, QWidget
from test_desktop_studio_ui import settle
from test_student_review_desk_core import case

from integrations.deeptutor_shchem_v1.desktop_workbench.app import create_application
from integrations.deeptutor_shchem_v1.desktop_workbench.student_review_desk import StudentReviewDesk
from integrations.deeptutor_shchem_v1.desktop_workbench.tasks import DesktopTaskBridge


@pytest.fixture
def desk(case, monkeypatch):
    app = create_application(["compact-review-test"])
    facade, students, submissions, transport, _ = case
    summary = submissions[0]
    review = facade.student_analysis_review(student_id=summary.student_id, submission_id=summary.submission_id)
    tasks = DesktopTaskBridge()
    host = QWidget()
    host.resize(360, 560)
    host.show()
    dialog = StudentReviewDesk(facade, tasks, summary, review, facade.student_curriculum_sections(),
                               student_label=students[0].label_zh, parent=host)
    dialog.resize(800, 700)  # StudentPage's initial request, even on a small host.
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    calls = transport.calls
    try:
        dialog.show()
        settle(app, lambda: dialog.viewer.loaded_identity is not None)
        yield dialog, app
    finally:
        tasks.wait_for_done(5000)
        app.processEvents()
        dialog.close()
        host.close()
        host.deleteLater()
        tasks.shutdown()
        app.processEvents()
        assert transport.calls == calls


def _inside(parent, *controls):
    boxes = []
    for control in controls:
        box = QRect(control.mapTo(parent, QPoint()), control.size())
        assert control.isVisible() and not box.isEmpty() and parent.rect().contains(box), (control, box)
        if isinstance(control, QPushButton):
            assert control.width() >= control.sizeHint().width(), (control.text(), box)
        boxes.append(box)
    assert not any(a.intersects(b) for a, b in combinations(boxes, 2)), boxes


def _viewer_controls(d):
    _inside(d, d.identity, d.previous, d.question, d.next, d.reload, d.selectors, d.viewer.view,
            *d.viewer.findChildren(QPushButton), d.status_area, d.dirty_label, d.close_button)
    assert d.viewer.view.height() >= 90
    assert d.selectors.horizontalScrollBar().maximum() == 0


def test_host_bounds_and_narrow_to_wide_layouts(desk):
    d, app = desk
    assert d.width() <= d.parentWidget().width() and d.height() <= d.parentWidget().height()
    assert d.screen().availableGeometry().size().boundedTo(d.size()) == d.size()
    for size in ((360, 480), (480, 560), (680, 480), (800, 700), (1366, 820), (360, 560)):
        d.resize(*size)
        settle(app)
        assert d.size().toTuple() == size
        narrow = size[0] < 680
        assert d.pane_tabs.isVisible() == narrow
        assert d.outline.isVisible() == (size[0] >= 1100)
        if narrow:
            d.pane_tabs.setCurrentIndex(0)
            settle(app)
            assert not d.editor_stack.isVisible()
            _inside(d, d.pane_tabs, d.summary_label, d.selectors)
        _viewer_controls(d)
        assert d.selectors.verticalScrollBar().maximum() == 0
        _inside(d.selectors.viewport(), d.viewer.role, d.viewer.pages, d.viewer.location, d.viewer.notice)
        if narrow:
            d.pane_tabs.setCurrentIndex(1)
            settle(app)
            assert not d.viewer.isVisible()
        else:
            _inside(d, d.viewer, d.grading)
        _inside(d, d.editor_stack, d.score_button, d.diagnosis_button, d.status, d.close_button)
        editor = d._editors[d._current]
        form = d._tabs[d._current].widget(0)
        assert form.horizontalScrollBar().maximum() == 0
        _inside(form.viewport(), editor.score_edit, editor.score_reason)


def test_short_screen_scrolls_material_choices_without_changing_page(desk):
    d, app = desk
    d.resize(360, 360)
    settle(app)
    assert d.size().toTuple() == (360, 360)
    _viewer_controls(d)
    _inside(d.selectors.viewport(), d.viewer.role)
    identity = d.viewer.loaded_identity
    point = d.viewer.role.mapTo(d, d.viewer.role.rect().center())
    # QTest injects window-system wheel events in device pixels.
    window = d.windowHandle()
    QTest.wheelEvent(window, point * window.devicePixelRatio(), QPoint(0, -120))
    settle(app)
    assert d.selectors.verticalScrollBar().value() > 0
    assert d.viewer.loaded_identity == identity
    d.selectors.verticalScrollBar().setValue(0)
    d.viewer.role.setFocus()
    QTest.keyClick(d.viewer.role, Qt.Key.Key_Tab)
    QTest.keyClick(d.viewer.pages, Qt.Key.Key_Tab)
    settle(app)
    assert d.viewer.location.hasFocus()
    _inside(d.selectors.viewport(), d.viewer.location)
    assert d.selectors.verticalScrollBar().value() > 0
    assert d.viewer.loaded_identity == identity
    d._failed("合成写入失败。请重新读取已保存的教师评分。" * 5)
    settle(app)
    _viewer_controls(d)
    assert "合成写入失败" in d.status.text()
    messages = d.status_area.verticalScrollBar()
    assert messages.maximum() > 0
    d.status_area.setFocus()
    QTest.keyClick(d.status_area, Qt.Key.Key_PageDown)
    assert messages.value() > 0
    d.pane_tabs.setFocus()
    QTest.keyClick(d.pane_tabs, Qt.Key.Key_Right)
    settle(app)
    editor = d._editors[d._current]
    form = d._tabs[d._current].widget(0)
    for field in (editor.score_edit, editor.score_reason, editor.teacher_note):
        form.ensureWidgetVisible(field)
        settle(app)
        _inside(form.viewport(), field)
        _inside(d, form, d.score_button, d.diagnosis_button, d.status_area, d.close_button)


def test_switches_keep_focus_page_edits_and_explicit_save_binding(desk, monkeypatch):
    d, app = desk
    first = d._current
    d.viewer.role.setCurrentIndex(d.viewer.role.findData("question_pages"))
    settle(app, lambda: d.viewer.loaded_identity is not None)
    identity = d.viewer.loaded_identity
    assert identity[1] == d.summary.matches[0].question_page_sha256
    d.viewer.zoom(1.25)
    zoom = d.viewer.view.transform().m11()
    d.pane_tabs.setFocus()
    QTest.keyClick(d.pane_tabs, Qt.Key.Key_Right)
    settle(app)
    editor = d._editors[first]
    d.score_button.click()
    settle(app)
    _inside(d._tabs[first].widget(0).viewport(), editor.score_error)
    assert not d._write_count and editor.score_edit.hasFocus()
    QTest.keyClicks(editor.score_edit, "0.5")
    QTest.keyClick(editor.score_edit, Qt.Key.Key_Tab)
    assert editor.score_reason.hasFocus()
    editor.score_reason.setText("合成复核依据")
    d.resize(1366, 820)
    settle(app)
    d.resize(480, 560)
    settle(app)
    assert d.grading.isVisible() and editor.score_reason.hasFocus()
    assert d._editors[first] is editor and d.dirty_keys() == [first]
    d.pane_tabs.setFocus()
    QTest.keyClick(d.pane_tabs, Qt.Key.Key_Left)
    settle(app)
    assert d.viewer.loaded_identity == identity and d.viewer.view.transform().m11() == zoom
    d.next.click()
    settle(app, lambda: d.viewer.loaded_identity is not None)
    second = d._current
    assert first != second and d.viewer.loaded_identity[1] == d.summary.matches[1].student_work_page_sha256
    d.pane_tabs.setCurrentIndex(1)
    d._editors[second].score_reason.setText("另一题未记录")
    d.previous.click()
    settle(app, lambda: d.viewer.loaded_identity == identity)
    assert editor.score_reason.text() == "合成复核依据"
    d.score_button.setFocus()
    QTest.keyClick(d.score_button, Qt.Key.Key_Space)
    settle(app, lambda: not d._busy and d._write_count == 1)
    assert d.review.items[0].latest_teacher_score == .5
    assert d.review.items[1].latest_teacher_score is None and d.dirty_keys() == [second]
    assert d.diagnosis_button.isEnabled()
    editor = d._editors[first]
    editor.teacher_note.setText("合成诊断备注")
    d.diagnosis_button.click()
    settle(app, lambda: not d._busy and d._write_count == 2)
    assert d.review.items[0].latest_diagnostic_note_zh == "合成诊断备注"
    assert d.dirty_keys() == [second] and d.viewer.loaded_identity == identity
    with monkeypatch.context() as patch:
        patch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
        QTest.keyClick(d, Qt.Key.Key_Escape)
    assert d.isVisible() and d.edit_values()[second]["score_reason"] == "另一题未记录"
