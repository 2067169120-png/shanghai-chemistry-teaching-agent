"""Native student page in a Fusion workbench with synthetic, isolated local records."""
from __future__ import annotations

from itertools import combinations
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
)
from test_desktop_studio_ui import ROOT, settle
from test_desktop_ui import _ManualStudentBridge, _StudentFacade
from test_work_batches import references

from integrations.deeptutor_shchem_v1.desktop_facade import build_default_facade
from integrations.deeptutor_shchem_v1.desktop_paths import DesktopPaths
from integrations.deeptutor_shchem_v1.desktop_review_fixture import seed_review
from integrations.deeptutor_shchem_v1.desktop_work_batches import WorkBatchStore
from integrations.deeptutor_shchem_v1.desktop_workbench.app import create_application
from integrations.deeptutor_shchem_v1.desktop_workbench.main_window import (
    TeacherWorkbenchWindow,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.student_page import (
    NewStudentDialog,
    StudentPage,
)


@pytest.fixture(scope="module")
def app():
    # Install Fusion once, before any workbench or modal window in this module.
    return create_application(["student-page-test"])


@pytest.fixture
def workbench(app, tmp_path):
    paths = DesktopPaths.from_workspace(ROOT, state_root=tmp_path / "isolated")
    assert paths.student_visual_root.is_relative_to(tmp_path)
    facade = build_default_facade(paths)
    for grade in ("高一", "高二"):
        facade.create_student_profile(grade=grade, retention_days=30, consent_recorded=True)
    win = TeacherWorkbenchWindow(facade)
    win.resize(360, 560)
    win.show()
    win.navigate("student")
    page = win.student_page
    try:
        settle(app, lambda: not win.home_page._loading and page.student_combo.count() == 2
               and not page._context_task_id and not page._recent_task_id)
        yield win, page
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


@pytest.fixture
def manual(app, tmp_path):
    facade = _StudentFacade(tmp_path)
    bridge = _ManualStudentBridge()
    page = StudentPage(facade, bridge)
    page.show()
    try:
        settle(app)
        context = bridge.take("读取学生分析本机状态").operation()
        second = SimpleNamespace(student_id="opaque-b", label_zh="匿名学生-B", grade="高一")
        context["students"] = (facade.student, second)
        page._context_loaded(context)
        bridge.succeed(bridge.take("读取学生最近任务"), ())
        yield page, bridge, facade
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def _rect(widget, parent):
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


def _wheel_down(field):
    window = field.window()
    point = field.mapTo(window, field.rect().center())
    handle = window.windowHandle()
    QTest.wheelEvent(handle, point * handle.devicePixelRatio(), QPoint(0, -120))


def _inside(parent, *controls):
    boxes = []
    for control in controls:
        box = _rect(control, parent)
        assert control.isVisible() and parent.rect().contains(box), (control, box, parent.size())
        assert control.height() >= control.minimumSizeHint().height()
        if isinstance(control, QPushButton):
            assert control.width() >= control.sizeHint().width(), (control.text(), box, control.sizeHint())
        boxes.append(box)
    assert not any(a.intersects(b) for a, b in combinations(boxes, 2)), boxes


def _select_files(page, tmp_path):
    for number, panel in enumerate(page.file_panels.values()):
        path = tmp_path / f"synthetic-{number}.png"
        image = QImage(96, 96, QImage.Format.Format_RGB32)
        image.fill((Qt.GlobalColor.white, Qt.GlobalColor.green, Qt.GlobalColor.blue)[number])
        assert image.save(str(path))
        panel.file_list._append_paths([str(path)])
    return [panel.paths() for panel in page.file_panels.values()]


def test_workbench_keeps_actions_and_anonymous_selector_reachable(workbench, app):
    win, page = workbench
    viewport = page.scroll.viewport()
    actions = page.review_desk_button, page.work_batch_button, page.exam_analysis_button
    for size in ((360, 560), (720, 620), (1024, 720), (1440, 900), (360, 560)):
        win.resize(*size)
        page.scroll.verticalScrollBar().setValue(0)
        settle(app)
        assert (win.width(), win.height()) == size
        assert win.stack.currentWidget() is page
        assert page.scroll.widget().width() <= viewport.width()
        assert page.scroll.horizontalScrollBar().maximum() == 0
        _inside(page, *actions, viewport)
        assert viewport.height() >= page.height() - 80
        _inside(viewport, page.student_combo, page.new_student_button, page.roster_button)
        assert not page.review_desk_button.isEnabled()
        assert page.work_batch_button.isEnabled() and page.exam_analysis_button.isEnabled()
        for panel in page.file_panels.values():
            _inside(panel, panel.file_list, panel.choose_button, panel.folder_button,
                    panel.move_up_button, panel.move_down_button, panel.remove_button, panel.clear_button)
        page.scroll.verticalScrollBar().setValue(page.scroll.verticalScrollBar().maximum())
        app.processEvents()
        _inside(viewport, page.recent_status)
        _inside(page, *actions, viewport)


def test_consent_fits_and_creation_captures_only_confirmed_values(workbench, app):
    win, page = workbench
    dialog = NewStudentDialog(page)
    dialog.show()
    settle(app)
    try:
        assert dialog.width() <= win.width() and dialog.height() <= win.height()
        _inside(dialog, dialog.scroll, *dialog.findChildren(QPushButton))
        _inside(dialog.scroll.viewport(), dialog.grade, dialog.retention_days, dialog.consent)
        assert dialog.consent.width() >= dialog.consent.sizeHint().width()
        assert not dialog.create_button.isEnabled()
        dialog.consent.click()
        assert dialog.create_button.isEnabled()
        dialog.consent.click()
        assert not dialog.create_button.isEnabled()
    finally:
        dialog.reject()
        dialog.deleteLater()

    def complete():
        popup = QApplication.activeModalWidget()
        popup.grade.setCurrentText("高三")
        popup.retention_days.setValue(42)
        popup.consent.click()
        popup.create_button.click()

    QTimer.singleShot(30, complete)
    page.new_student_button.click()
    settle(app, lambda: page.student_combo.count() == 3 and not page._recent_task_id)
    profile = page._selected_student()
    assert (profile.grade, profile.retention_days) == ("高三", 42)
    assert profile in win.facade.student_profiles()


def test_short_consent_form_scrolls_instead_of_compressing_controls(workbench, app):
    _, page = workbench
    dialog = NewStudentDialog(page)
    try:
        dialog.resize(320, 320)
        dialog.show()
        settle(app)
        assert dialog.size().toTuple() == (320, 320)
        assert dialog.scroll.verticalScrollBar().maximum() > 0
        assert not dialog.scroll.horizontalScrollBar().maximum()
        bar = dialog.scroll.verticalScrollBar()
        for field in (dialog.grade, dialog.retention_days):
            field.setFocus()
            bar.setValue(0)
            settle(app)
            _inside(dialog.scroll.viewport(), field)
            _wheel_down(field)
            settle(app)
            assert dialog.grade.currentIndex() == 0 and dialog.retention_days.value() == 180
            assert bar.value() > 0
        QTest.keyClick(dialog.retention_days, Qt.Key.Key_Up)
        assert dialog.retention_days.value() == 181
        QTest.keyClick(dialog.retention_days, Qt.Key.Key_Tab)
        settle(app)
        assert dialog.consent.hasFocus()
        _inside(dialog.scroll.viewport(), dialog.consent)
        for field in (dialog.grade, dialog.retention_days, dialog.consent):
            dialog.scroll.ensureWidgetVisible(field, 0, 4)
            settle(app)
            _inside(dialog.scroll.viewport(), field)
            _inside(dialog, dialog.scroll, *dialog.findChildren(QPushButton))
        assert dialog.consent.width() >= dialog.consent.sizeHint().width()
        assert not dialog.create_button.isEnabled() and not dialog.consent.isChecked()
        dialog.consent.click()
        assert dialog.create_button.isEnabled()
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_wheel_scroll_and_local_submission_keep_selected_owner(workbench, app, tmp_path, monkeypatch):
    win, page = workbench
    combo = page.student_combo
    owner = page._selected_student()
    paths = _select_files(page, tmp_path)
    page.scroll.ensureWidgetVisible(combo)
    settle(app)
    combo.setFocus()
    before_scroll = page.scroll.verticalScrollBar().value()
    _wheel_down(combo)
    settle(app)
    assert page._selected_student() == owner
    assert [panel.paths() for panel in page.file_panels.values()] == paths
    assert page.scroll.verticalScrollBar().value() > before_scroll
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key.Key_Down)
    settle(app, lambda: not page._recent_task_id)
    assert page._selected_student() != owner
    assert all(not panel.paths() for panel in page.file_panels.values())

    for panel, files in zip(page.file_panels.values(), paths, strict=True):
        monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_, files=files: (files, ""))
        page.scroll.ensureWidgetVisible(panel.choose_button)
        app.processEvents()
        _inside(page.scroll.viewport(), panel.choose_button, panel.folder_button)
        panel.choose_button.click()
        assert panel.paths() == files
    page.scroll.ensureWidgetVisible(page.prepare_button)
    _inside(page.scroll.viewport(), page.prepare_button)
    page.prepare_button.click()
    settle(app, lambda: not page._local_task_id and not page._recent_task_id)
    # The last worker callback adds recent rows, triggering another Qt layout pass.
    settle(app)
    summary = page._current_summary
    assert summary.student_id == page._selected_student().student_id
    assert not win.facade.student_submissions(student_id=owner.student_id)
    assert tuple(item.role for item in summary.pages) == tuple(page.file_panels)
    assert not page.student_combo.isEnabled() and not page.analyze_button.isEnabled()
    assert page.match_editors
    _inside(page.scroll.viewport(), page.match_editors[0].question_combo)
    editor = page.match_editors[0]
    binding = editor.edit_payload()
    page.scroll.ensureWidgetVisible(editor.maximum_score)
    editor.maximum_score.setFocus()
    settle(app)
    _inside(page.scroll.viewport(), editor.maximum_score)
    _wheel_down(editor.maximum_score)
    settle(app)
    assert editor.edit_payload() == binding
    for size in ((720, 620), (1024, 720), (1440, 900), (360, 560)):
        win.resize(*size)
        settle(app)
        for combo in (editor.question_combo, editor.work_combo, editor.reference_combo):
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            area = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo,
            )
            assert "第 1 页" in combo.currentText()
            assert area.width() >= combo.fontMetrics().horizontalAdvance(combo.currentText())
        assert editor.edit_payload() == binding
    for control in (page.match_editors[0].work_combo, page.match_editors[0].question_number,
                    page.confirm_matching_button, page.analyze_button, page.new_submission_button):
        page.scroll.ensureWidgetVisible(control)
        app.processEvents()
        _inside(page.scroll.viewport(), control)
    page.new_submission_button.click()
    settle(app)
    assert page.student_combo.isEnabled() and page.student_combo.hasFocus()
    assert page._current_summary is None
    _inside(page.scroll.viewport(), page.student_combo)


def test_refresh_and_late_creation_preserve_current_student_inputs(manual, tmp_path, monkeypatch):
    page, bridge, facade = manual
    first, second = page._student_profiles
    paths = _select_files(page, tmp_path)
    page._context_loaded({"students": (second, first), "profiles": (), "sections": ()})
    assert page._selected_student() == first
    assert [panel.paths() for panel in page.file_panels.values()] == paths
    created = SimpleNamespace(student_id="opaque-c", label_zh="匿名学生-C", grade="高三")

    def accept(dialog):
        dialog.consent.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(NewStudentDialog, "exec", accept)
    page.new_student_button.click()
    pending = bridge.take("创建匿名学生")
    bridge.succeed(pending, created)
    assert page._selected_student() == first and page.new_student_button.isEnabled()
    assert [panel.paths() for panel in page.file_panels.values()] == paths
    assert page.student_combo.itemData(2) == created
    page.new_student_button.click()
    pending = bridge.take("创建匿名学生")
    page.student_combo.setCurrentIndex(0)
    assert page._selected_student() == second
    replacement = page._recent_task_id
    bridge.succeed(pending, SimpleNamespace(student_id="opaque-d", label_zh="匿名学生-D", grade="高二"))
    assert page._selected_student() == second and page._recent_task_id == replacement
    assert all(not panel.paths() for panel in page.file_panels.values())
    assert not facade.add_calls


@pytest.mark.parametrize("outcome", ["failure", "wrong-student", "wrong-task"])
def test_recent_failure_releases_intake_without_erasing_files(manual, tmp_path, outcome):
    page, bridge, facade = manual
    paths = _select_files(page, tmp_path)
    original = facade.ready_summary()
    page._open_recent(original)
    job = bridge.take("打开学生分析任务")
    assert not page.prepare_button.isEnabled()
    if outcome == "failure":
        job.on_failure("合成读取失败")
    else:
        reply = facade.ready_summary()
        if outcome == "wrong-student":
            reply.student_id = "opaque-b"
        else:
            reply.submission_id = "different"
        bridge.succeed(job, reply)
    assert page._current_summary is None and page._open_task_id is None
    assert page.student_combo.isEnabled() and page.prepare_button.isEnabled()
    assert all(panel.isEnabled() for panel in page.file_panels.values())
    assert [panel.paths() for panel in page.file_panels.values()] == paths
    assert page.status.objectName() == "StatusError" and "opaque" not in page.status.text()
    page._open_recent(original)
    bridge.succeed(bridge.take("打开学生分析任务"), original)
    assert page._current_summary is original and not page.student_combo.isEnabled()
    assert all(not panel.paths() for panel in page.file_panels.values())


def test_stale_recent_button_cannot_open_a_different_students_work(manual, tmp_path):
    page, bridge, facade = manual
    original = facade.ready_summary()
    page._render_recent((original,))
    old = page.recent_card.findChild(QPushButton)
    page.student_combo.setCurrentIndex(1)
    paths = _select_files(page, tmp_path)
    old.click()
    assert old.isHidden() or old.parentWidget().isHidden()
    assert not any(job.label == "打开学生分析任务" for job in bridge.pending)
    assert [panel.paths() for panel in page.file_panels.values()] == paths
    assert page._selected_student().student_id == "opaque-b" and page._current_summary is None


@pytest.mark.parametrize("change", ["student", "submission", "provider"])
def test_old_confirmation_never_starts_analysis_for_changed_target(manual, change):
    page, bridge, facade = manual
    original = facade.ready_summary()
    page._render_submission(original)
    confirmation = facade.prepare_student_analysis_confirmation()
    if change == "student":
        page.student_combo.setCurrentIndex(1)
    elif change == "submission":
        replacement = facade.ready_summary()
        replacement.submission_id = "not-the-confirmed-submission"
        page._render_submission(replacement)
    else:
        page.profile_combo.addItem("合成模型乙", SimpleNamespace(
            profile_id="provider-b", revision="other-version", key_saved=True,
            capabilities=("vision", "structured_output"),
        ))
        page.profile_combo.setCurrentIndex(1)
    page._start_analysis(confirmation, identifiers_clear=True, egress_confirmed=True)
    assert not any(job.label == "启动学生视觉分析" for job in bridge.pending)
    assert not facade.start_calls and page._analysis_task_id is None
    assert not page.progress_card.isVisible()


def test_missing_selected_student_requires_a_fresh_choice(manual, tmp_path):
    page, bridge, _facade = manual
    second = page._student_profiles[1]
    _select_files(page, tmp_path)
    page._context_loaded({"students": (second,), "profiles": (), "sections": ()})
    assert page.student_combo.currentIndex() == -1
    assert not page.prepare_button.isEnabled()
    assert not bridge.pending and page.new_student_button.isEnabled()
    assert all(not panel.isEnabled() and not panel.paths() for panel in page.file_panels.values())
    page.student_combo.setCurrentIndex(0)
    assert page._selected_student() == second
    assert page.prepare_button.isEnabled() and all(panel.isEnabled() for panel in page.file_panels.values())


def test_cancel_or_unchecked_create_preserves_existing_files(manual, tmp_path, monkeypatch):
    page, bridge, _facade = manual
    original = page._selected_student()
    paths = _select_files(page, tmp_path)
    for result in (QDialog.DialogCode.Rejected, QDialog.DialogCode.Accepted):
        monkeypatch.setattr(NewStudentDialog, "exec", lambda _dialog, result=result: result)
        page.new_student_button.click()
        assert not bridge.pending and page._selected_student() == original
        assert [panel.paths() for panel in page.file_panels.values()] == paths


def test_switching_from_edited_match_requires_explicit_discard(manual, tmp_path, monkeypatch):
    page, bridge, facade = manual
    _select_files(page, tmp_path)
    page.prepare_button.click()
    bridge.succeed(bridge.take("在本机准备学生页面"), run=True)
    bridge.succeed(bridge.take("读取学生最近任务"), run=True)
    original = page._current_summary
    editor = page.match_editors[0]
    editor.question_number.setText("12(2)")
    editor.maximum_score.setValue(4.5)
    questions = []

    def decline(_parent, _title, _text, _buttons, default):
        questions.append(default)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", decline)
    page.new_submission_button.click()
    assert questions == [QMessageBox.StandardButton.No]
    assert page._current_summary is original and not page.student_combo.isEnabled()
    assert page.match_editors[0] is editor
    assert editor.question_number.text() == "12(2)" and editor.maximum_score.value() == 4.5
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    page.new_submission_button.click()
    assert page.student_combo.isEnabled() and not page.match_editors
    page.student_combo.setCurrentIndex(1)
    assert all(not panel.paths() for panel in page.file_panels.values())
    assert not facade.confirm_calls and not facade.start_calls


def test_reopening_recent_cannot_silently_discard_teacher_input(manual, monkeypatch):
    page, bridge, facade = manual
    original = facade.candidate_summary()
    page._render_submission(original)
    bridge.succeed(bridge.take("读取学生分析候选"), facade.review)
    editor = page.review_editors[0]
    editor.score_reason.setText("合成未提交说明")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    page._open_recent(original)
    bridge.succeed(bridge.take("打开学生分析任务"), original)
    assert page._open_task_id is None and page._current_summary is original
    assert page.review_editors[0] is editor and editor.score_reason.text() == "合成未提交说明"
    assert not facade.score_calls and not facade.diagnosis_calls and not bridge.pending


def test_real_destinations_preserve_active_review_and_separate_viewer_controls(app, tmp_path):
    # seed_review injects an in-process synthetic transport. No online provider is configured.
    facade, _students, submissions, transport, _sources = seed_review(ROOT, tmp_path / "state", tmp_path / "sources")
    WorkBatchStore(facade).save_batch("合成批次", "合成班级", references(submissions))
    win = TeacherWorkbenchWindow(facade)
    win.resize(360, 560)
    win.show()
    win.navigate("student")
    page = win.student_page
    calls = transport.calls
    seen = []

    def inspect():
        dialog = QApplication.activeModalWidget()
        if dialog is None or getattr(dialog, "_busy", False) is True:
            return
        timer.stop()
        try:
            desk = getattr(dialog, "desk", dialog)
            if hasattr(desk, "viewer"):
                viewer = desk.viewer
                controls = viewer.findChildren(QPushButton)
                seen.append((type(dialog).__name__, desk.student_id, desk.submission_id,
                             _rect(viewer.view, dialog), [_rect(button, dialog) for button in controls],
                             dialog.size(), desk.pane_tabs.isVisible()))
            else:
                seen.append((type(dialog).__name__, dialog.size()))
        finally:
            dialog.reject()

    def timeout():
        timer.stop()
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            seen.append(("timeout", type(dialog).__name__))
            dialog.done(QDialog.DialogCode.Rejected)

    timer = QTimer(win)
    timer.timeout.connect(inspect)
    guard = QTimer(win)
    guard.setSingleShot(True)
    guard.timeout.connect(timeout)

    def open_dialog(button):
        before = len(seen)
        timer.start(100)
        guard.start(10000)
        try:
            button.click()
        finally:
            timer.stop()
            guard.stop()
        settle(app)
        assert len(seen) == before + 1 and seen[-1][0] != "timeout", (button.text(), seen)
        return seen[-1]

    try:
        settle(app, lambda: len(page._recent_rows) == 1 and not page._recent_task_id)
        owner = page._selected_student()
        page._recent_rows[0].itemAt(1).widget().click()
        settle(app, lambda: page.review_desk_button.isEnabled() and len(page.review_editors) == 2)
        task = page._current_summary
        review = open_dialog(page.review_desk_button)
        assert review[:3] == ("StudentReviewDesk", owner.student_id, task.submission_id)
        editor = page.review_editors[0]
        editor.score_reason.setText("本页尚未记录的合成评分理由")
        page.scroll.ensureWidgetVisible(editor.score_reason)
        settle(app)
        _inside(page.scroll.viewport(), editor.score_reason)
        batch = open_dialog(page.work_batch_button)
        assert batch[:3] == ("WorkBatchDialog", submissions[0].student_id, submissions[0].submission_id)
        for _name, _student, _task, image, controls, size, paged in (review, batch):
            assert size.width() <= win.width() and size.height() <= win.height() and paged
            assert controls and all(not image.intersects(button) for button in controls)
        exam = open_dialog(page.exam_analysis_button)
        assert exam[0] == "ExamDashboard" and exam[1].width() <= win.width()
        assert page._selected_student() == owner and page._current_summary is task
        assert page.review_editors[0].score_reason.text() == "本页尚未记录的合成评分理由"
        assert transport.calls == calls
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
