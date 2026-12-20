"""Responsive batch review with the workbench theme and synthetic local pages."""
from itertools import combinations

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton, QWidget

from test_desktop_studio_ui import settle
from test_student_review_desk_core import case
from test_work_batches import references, review

from integrations.deeptutor_shchem_v1.desktop_work_batches import WorkBatchStore
from integrations.deeptutor_shchem_v1.desktop_workbench.app import create_application
from integrations.deeptutor_shchem_v1.desktop_workbench.tasks import DesktopTaskBridge
from integrations.deeptutor_shchem_v1.desktop_workbench.work_batch_desk import (
    BatchMemberDialog,
    WorkBatchDialog,
)


@pytest.fixture
def batch(case):
    app = create_application(["batch-desk-test"])
    facade, _, submissions, transport, _ = case
    calls = transport.calls
    WorkBatchStore(facade).save_batch("合成作业批次", "合成班级", references(submissions))
    host = QWidget()
    host.resize(360, 480)
    host.show()
    tasks = DesktopTaskBridge()
    dialog = WorkBatchDialog(facade, tasks, host)
    # Simulate restoring a large dialog on a smaller host.
    dialog.resize(800, 744)
    dialog.show()
    try:
        settle(app, lambda: dialog.desk and dialog.desk.viewer.loaded_identity)
        assert dialog.width() <= host.width() and dialog.height() <= host.height()
        yield dialog, app, submissions
    finally:
        tasks.wait_for_done(5000)
        app.processEvents()
        dialog.close()
        tasks.shutdown()
        host.close()
        host.deleteLater()
        app.processEvents()
    assert transport.calls == calls


def _inside(parent, *widgets):
    boxes = []
    for widget in widgets:
        rect = QRect(widget.mapTo(parent, QPoint()), widget.size())
        assert widget.isVisible() and rect.isValid() and parent.rect().contains(rect), (widget, rect, parent.size())
        if isinstance(widget, QPushButton):
            assert widget.width() >= widget.sizeHint().width(), widget.text()
        boxes.append(rect)
    for a, b in combinations(boxes, 2):
        assert not a.intersects(b), (a, b)


def _press(widget, key):
    widget.setFocus()
    QTest.keyClick(widget, key)


def test_wheel_over_batch_choices_keeps_the_same_answer_and_draft(batch):
    d, app, _ = batch
    d.resize(360, 480)
    desk = d.desk
    key, identity = desk._current, desk.viewer.loaded_identity
    desk._editors[key].score_reason.setText("保留当前作答的评分理由")
    handle = d.windowHandle()
    for index, choices in ((0, (d.student, desk.question, desk.viewer.role)), (2, (desk.condition,))):
        desk.pane_tabs.setCurrentIndex(index)
        settle(app)
        for choice in choices:
            choice.setFocus()
            settle(app)
            _inside(d, choice)
            before = choice.currentIndex()
            assert choice.count() > 1
            point = choice.mapTo(d, choice.rect().center())
            step = -120 if before < choice.count() - 1 else 120
            QTest.wheelEvent(handle, point * handle.devicePixelRatio(), QPoint(0, step))
            settle(app)
            assert choice.currentIndex() == before
            assert d.desk is desk and desk._current == key and desk.viewer.loaded_identity == identity
    assert desk._editors[key].score_reason.text() == "保留当前作答的评分理由"
    assert not desk._write_count


def test_batch_layout_keeps_canvas_and_actions_reachable(batch):
    d, app, _ = batch
    desk = d.desk
    viewer = desk.viewer
    toolbar = viewer.findChildren(QPushButton)
    assert toolbar
    sizes = ((360, 360), (360, 480), (480, 560), (720, 480),
             (1024, 480), (800, 700), (1366, 900), (360, 560))
    for size in sizes:
        d.resize(*size)
        desk.pane_tabs.setCurrentIndex(0)
        settle(app)
        assert d.size().toTuple() == size
        assert d.scroll.horizontalScrollBar().maximum() == desk.selectors.horizontalScrollBar().maximum() == 0
        _inside(d, d.batch, d.new, d.edit, d.overview, d.student, d.previous, d.next, d.scroll, d.status_area, d.back)
        _inside(d.scroll.viewport(), desk.question, desk.previous, desk.next, desk.reload,
                desk.selectors, viewer.view, *toolbar)
        assert viewer.view.height() >= 100 and viewer.view.width() >= 240
        if size[0] >= 720:
            assert desk.pane_tabs.isHidden()
            assert desk.outline.isVisible() == (size[0] == 1366)
            _inside(d.scroll.viewport(), viewer, desk.editor_stack, desk.score_button, desk.diagnosis_button,
                    desk.condition, desk.condition_note, desk.condition_save, desk.stash, desk.discard)
            continue
        assert desk.pane_tabs.isVisible() and desk.grading.isHidden()
        if size == (360, 360):
            desk.pane_tabs.setFocus()
            for selector in (viewer.role, viewer.pages, viewer.location):
                QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
                settle(app)
                assert selector.hasFocus()
                _inside(desk.selectors.viewport(), selector)
            previous = d.status.text()
            d.status.setText("模拟保存失败，所有未记录输入仍保留。" * 12)
            settle(app)
            assert d.status_area.verticalScrollBar().maximum() > 0
            _inside(d.scroll.viewport(), viewer.view, *toolbar)
            _inside(d, d.scroll, d.status_area, d.back)
            d.status.setText(previous)
        _press(desk.pane_tabs, Qt.Key.Key_Right)
        settle(app)
        assert viewer.isHidden()
        _inside(d.scroll.viewport(), desk.pane_tabs, desk.editor_stack, desk.score_button, desk.diagnosis_button)
        _press(desk.pane_tabs, Qt.Key.Key_Right)
        settle(app)
        _inside(d.scroll.viewport(), desk.pane_tabs, desk.condition, desk.condition_note, desk.condition_save)
        d.scroll.ensureWidgetVisible(desk.discard)
        settle(app)
        _inside(d.scroll.viewport(), desk.stash, desk.discard)


def test_resize_keeps_question_page_focus_and_explicit_records(batch):
    d, app, subs = batch
    desk = d.desk
    _press(desk.question, Qt.Key.Key_Down)
    settle(app, lambda: desk.viewer.loaded_identity and
           desk.viewer.loaded_identity[1] == subs[0].matches[1].student_work_page_sha256)
    desk.viewer.zoom(1.25)
    page, zoom = desk.viewer.loaded_identity, desk.viewer._zoom
    key = desk._current
    editor = desk._editors[key]
    desk.pane_tabs.setCurrentIndex(1)
    editor.score_edit.setText("1")
    editor.score_reason.setText("核对第二题")
    editor.score_reason.setFocus()
    for size in ((1366, 900), (480, 480), (800, 700), (360, 480)):
        d.resize(*size)
        settle(app)
        assert d.desk is desk and desk._current == key and desk._editors[key] is editor
        assert editor.score_reason.hasFocus() and editor.score_reason.text() == "核对第二题"
        assert desk.viewer.loaded_identity == page and desk.viewer._zoom == zoom
    assert not d.store.load_pending(subs[0]).get("changes")
    assert review(d.facade, subs[0]).items[1].latest_teacher_score is None
    _press(desk.score_button, Qt.Key.Key_Space)
    settle(app, lambda: desk._write_count == 1 and not desk._busy)
    assert review(d.facade, subs[0]).items[1].latest_teacher_score == 1
    assert review(d.facade, subs[1]).items[1].latest_teacher_score is None
    desk.pane_tabs.setCurrentIndex(2)
    desk.condition.setCurrentIndex(desk.condition.findData("needs_review"))
    desk.condition_note.setText("复核单位")
    _press(desk.condition_save, Qt.Key.Key_Space)
    assert d.store.conditions(subs[0])["items"][key]["note"] == "复核单位"


def test_keyboard_switch_and_escape_use_same_batch_save_guard(batch, monkeypatch):
    d, app, subs = batch
    original = d._batch["batch_id"]
    other = d.store.save_batch("另一次合成练习" * 12, "另一组合成班级", references(subs[1:]))
    d.reload_batches(original)
    settle(app, lambda: not d._busy and d.desk and d.desk.viewer.loaded_identity)
    desk = d.desk
    key = desk._current
    desk.pane_tabs.setCurrentIndex(1)
    reason = desk._editors[key].score_reason
    reason.setText("第一份的暂存")
    target_key = Qt.Key.Key_Up if d.batch.currentIndex() else Qt.Key.Key_Down

    def failed_write(*args, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(QMessageBox, "question", lambda *_: pytest.fail("unexpected discard prompt"))
    with monkeypatch.context() as blocked:
        blocked.setattr(d.store, "save_pending", failed_write)
        _press(d.student, Qt.Key.Key_Down)
        _press(d.batch, target_key)
        _press(reason, Qt.Key.Key_Escape)
        d.accept()
        assert not d.close()
        assert d.isVisible() and d.desk is desk and not desk._closed
        assert d.student.currentIndex() == 0 and d.batch.currentData()["batch_id"] == original
        assert reason.text() == "第一份的暂存" and "暂存失败" in d.status.text()

    _press(d.student, Qt.Key.Key_Down)
    settle(app, lambda: d.desk and d.desk.viewer.loaded_identity)
    assert d.desk.student_id == subs[1].student_id
    assert d.desk.viewer.loaded_identity[1] == subs[1].matches[0].student_work_page_sha256
    assert d.store.load_pending(subs[0])["changes"][key]["score_reason"] == "第一份的暂存"
    _press(d.batch, target_key)
    settle(app, lambda: d.desk and d.desk.viewer.loaded_identity)
    assert d.batch.currentData()["batch_id"] == other["batch_id"] and d.student.count() == 1
    assert d.desk.submission_id == subs[1].submission_id
    d.desk.pane_tabs.setCurrentIndex(2)
    note = d.desk.condition_note
    note.setText("第二份的状态")
    second = d.desk._current
    _press(note, Qt.Key.Key_Escape)
    assert d._closed and not d.isVisible()
    assert d.store.load_pending(subs[1])["observations"][second]["note"] == "第二份的状态"
    assert not d.store.conditions(subs[1]).get("items")


def test_member_picker_wraps_rows_and_retains_hidden_selections(batch):
    d, app, _ = batch
    picker = BatchMemberDialog(d.store.available_submissions(), d._batch, d)
    picker.show()
    try:
        settle(app)
        assert picker.width() <= d.width() and picker.height() <= d.height()
        _inside(picker, picker.title, picker.class_label, picker.search, picker.rows, *picker.findChildren(QPushButton))
        assert picker.rows.horizontalScrollBar().maximum() == 0
        selected = picker.selection()
        picker.search.setText("无结果")
        assert len(selected) == 2 and picker.selection() == selected
        picker.search.clear()
        picker.rows.setCurrentRow(0)
        _press(picker.rows, Qt.Key.Key_Space)
        assert len(picker.selection()) == 1
    finally:
        picker.reject()
        picker.deleteLater()
