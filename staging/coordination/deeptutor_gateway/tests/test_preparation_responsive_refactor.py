"""Exercise the actual small preparation pane left by the workbench rail."""
from copy import deepcopy
from itertools import combinations
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionButton,
)
from test_desktop_preparation_drafts import _payload, _record, _state
from test_preparation_image_pixels_ui import asset, png

from integrations.deeptutor_shchem_v1.desktop_preparation_drafts import (
    PreparationDraftService,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.preparation_draft_dialog import (
    PreparationDraftDialog,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_preparation import (
    StudioPreparationPage,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_style import (
    WORKBENCH_STYLE,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.tasks import DesktopTaskBridge
from integrations.deeptutor_shchem_v1.desktop_workbench.typography import (
    install_ui_font,
)


def settle():
    for _ in range(4):
        QApplication.processEvents()


@pytest.fixture
def page(tmp_path):
    app = QApplication.instance() or QApplication([])
    install_ui_font(app)
    tasks = DesktopTaskBridge()
    facade = SimpleNamespace(paths=SimpleNamespace(state_root=tmp_path / "synthetic"))
    value = StudioPreparationPage(facade, tasks)
    value._availability_timer.stop()
    value.recovery.timer.stop()
    value.setStyleSheet(WORKBENCH_STYLE)
    value.resize(266, 463)
    value.show()
    value.activateWindow()
    settle()
    yield value
    value.close()
    tasks.shutdown(1000)
    value.deleteLater()
    settle()


def assert_reachable(page, *controls):
    rects = []
    for control in controls:
        rect = QRect(control.mapTo(page, QPoint()), control.size())
        assert control.isVisible() and page.rect().contains(rect)
        assert control.visibleRegion().boundingRect() == control.rect(), control.accessibleName()
        assert page.childAt(rect.center()) is control
        if isinstance(control, QPushButton):
            option = QStyleOptionButton()
            control.initStyleOption(option)
            label = control.style().subElementRect(
                QStyle.SubElement.SE_PushButtonContents, option, control
            )
            assert label.width() >= control.fontMetrics().horizontalAdvance(control.text())
        rects.append(rect)
    assert all(not a.intersects(b) for a, b in combinations(rects, 2))
    assert page.editor_scroll.horizontalScrollBar().maximum() == 0


def click(page, button):
    assert_reachable(page, button)
    assert button.isEnabled()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    settle()


def add_targets(page):
    page._lesson_design = {"id": "synthetic", "composition": {"resources": [
        {"id": "first", "title": "第一份合成讲义"},
        {"id": "second", "title": "第二份合成讲义" + "完整标题" * 32},
    ]}}
    page.refresh_material_insertion_targets()
    settle()


@pytest.mark.parametrize("width,height,editing,expanded", [(266, 463, 260, 175), (542, 523, 330, 300)])
def test_small_pane_keeps_source_actions_and_navigation_reachable(page, width, height, editing, expanded):
    page.resize(width, height)
    page.materials.setPlainText("\n".join(f"合成资料 {i}" for i in range(60)))
    settle()
    assert page.size().toTuple() == (width, height)
    cursor = page.materials.textCursor()
    cursor.setPosition(8)
    cursor.setPosition(23, cursor.MoveMode.KeepAnchor)
    page.materials.setTextCursor(cursor)
    page.materials.verticalScrollBar().setValue(8)
    selection = cursor.selectedText()
    before = page._payload()
    workspace = page.workspace
    assert page.editor_scroll.viewport().height() >= editing
    primary = (page.textbook_button, page.handout_button, page.lesson_design_button)
    footer = (page.open_draft_button, page.save_button, page.generate_button)
    assert_reachable(page, workspace.position_toggle, workspace.tools_toggle, *primary, *footer)
    click(page, workspace.position_toggle)
    assert page.editor_scroll.viewport().height() >= expanded
    assert_reachable(page, *primary, page.material_insertion_position, page.material_insertion_target, *footer)
    assert not page.material_insertion_target.isEnabled()
    click(page, workspace.tools_toggle)
    assert page.editor_scroll.viewport().height() >= expanded
    assert_reachable(page, workspace.requirements, workspace.materials, workspace.results,
                     page.recovery.new_button, workspace.more, page.personal_template_button, *footer)
    click(page, workspace.materials)
    assert page.editor_scroll.viewport().height() >= editing
    assert_reachable(page, page.blueprint_import_button, page.source_import_button, *footer)
    assert page.materials.textCursor().selectedText() == selection
    assert page.materials.verticalScrollBar().value() == 8
    assert page._payload() == before


def test_hidden_and_expanded_position_share_exactly_one_live_destination(page):
    add_targets(page)
    workspace = page.workspace
    position, target = page.material_insertion_position, page.material_insertion_target
    handouts = QSignalSpy(page.handout_requested)
    click(page, workspace.position_toggle)
    position.setCurrentIndex(position.findData("after"))
    target.setCurrentIndex(-1)
    click(page, workspace.position_toggle)
    click(page, page.handout_button)
    assert handouts.count() == 0 and target.hasFocus()
    assert "目标素材" in page.status.text()
    target.showPopup()
    settle()
    bounds = QRect(page.mapToGlobal(QPoint()), page.size())
    assert bounds.contains(target.view().window().geometry())
    QTest.keyClick(target.view(), Qt.Key.Key_End)
    QTest.keyClick(target.view(), Qt.Key.Key_Return)
    settle()
    assert target.currentData() == "second"
    assert target.currentText() == target.toolTip() == target.itemData(1, Qt.ItemDataRole.ToolTipRole)
    assert page.width() == 266
    before = deepcopy(page._payload())
    epoch = page._material_position_epoch
    notices = QSignalSpy(page.preparation_target_changed)
    click(page, workspace.position_toggle)
    assert "第2项后" in workspace.position_toggle.text()
    for size in ((810, 623), (542, 523), (420, 660), (266, 463)):
        page.resize(*size)
        settle()
        assert page.size().toTuple() == size
        assert target.currentData() == "second" and position.currentData() == "after"
        assert page._material_position_epoch == epoch and notices.count() == 0
        assert_reachable(page, page.handout_button, page.textbook_button)
    click(page, page.handout_button)
    assert handouts.count() == 1
    assert page._source_material_insertion["anchor_resource_id"] == "second"
    assert page._source_material_insertion["mode"] == "after"
    assert page._payload() == before


def test_actual_image_actions_preview_latest_and_remove_only_selected_image(page):
    images = page.image_assets_widget
    assert images.asset_list.isHidden()
    data = [png(color) for color in ("red", "blue", "green")]
    rows = [asset(raw, f"演示图 {i}") for i, raw in enumerate(data)]
    pixels = {row["asset_id"]: raw for row, raw in zip(rows, data)}
    page.facade.preparation_image_bytes = lambda row: pixels[row["asset_id"]]
    images.set_assets_strict(rows[:2])
    assert images.append_asset(rows[-1])
    settle()
    assert images.preview._caption == rows[-1]["caption"]
    assert images.asset_list.isVisible()
    page.workspace.locate(images.add_button)
    settle()
    assert_reachable(page, images.add_button, images.remove_button)
    assert images.remove_button.y() > images.add_button.geometry().bottom()
    images.asset_list.clearSelection()
    assert not images.remove_button.isEnabled() and not images.preview.has_image
    images._remove_selected()
    assert images.assets() == rows
    images.asset_list.setCurrentRow(1)
    settle()
    click(page, images.remove_button)
    assert images.assets() == [rows[0], rows[2]]
    assert images.asset_list.currentRow() == 1 and images.preview._caption == rows[2]["caption"]
    assert page._payload()["image_assets"] == images.assets()
    assert images.image_input_mode() == "local_only"


def test_focused_edit_remains_in_view_across_breakpoints_without_losing_selection(page):
    page.materials.setPlainText("\n".join(f"合成讲义 {i}" for i in range(80)))
    cursor = page.materials.textCursor()
    cursor.setPosition(62)
    cursor.setPosition(78, cursor.MoveMode.KeepAnchor)
    page.materials.setTextCursor(cursor)
    page.materials.verticalScrollBar().setValue(9)
    page.materials.setFocus()
    page.workspace.locate(page.materials)
    settle()
    for size in ((420, 660), (266, 463), (810, 623), (542, 523)):
        page.resize(*size)
        settle()
        assert page.materials.hasFocus()
        assert page.materials.visibleRegion().boundingRect() == page.materials.rect()
        assert page.materials.textCursor().selectedText() == cursor.selectedText()
        assert page.materials.verticalScrollBar().value() == 9


def test_recovery_actions_and_full_failure_message_do_not_displace_editor(page):
    message = "请检查这份合成草稿中的表格。" * 16
    page._render_summary({"task_id": "synthetic", "status": "failed", "message_zh": message,
                          "returned_candidate_available": True, "retryable": True})
    settle()
    workspace = page.workspace
    assert page.editor_scroll.viewport().height() >= 210
    assert_reachable(page, page.task_action_button, page.recover_returned_button,
                     page.save_button, page.open_draft_button, page.generate_button)
    assert page.status.text() == message
    bar = workspace.status_area.verticalScrollBar()
    bar.setValue(bar.maximum())
    settle()
    assert bar.value() == bar.maximum() > 0
    click(page, workspace.tools_toggle)
    click(page, workspace.results)
    assert page.result_card.visibleRegion().boundingRect() == page.result_card.rect()
    assert page._generation_qt_task_id is None
    page.status.setText("另一条合成消息")
    settle()
    assert bar.value() == bar.maximum() == 0


def test_shortcut_saves_one_snapshot_and_reports_edits_during_save(page, monkeypatch):
    submitted, snapshots = [], []

    def submit(label, operation, **callbacks):
        submitted.append((label, operation, callbacks))
        return "synthetic-save"

    def save(payload):
        snapshots.append(payload)
        return SimpleNamespace(draft_id="fresh-copy")

    page.facade.create_preparation_draft = save
    monkeypatch.setattr(page.tasks, "submit", submit)
    page.topic.setText("合成课题")
    page.topic.setFocus()
    before = page._payload()
    for _ in range(2):
        QTest.keyClick(page.topic, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert len(submitted) == 1 and not page.save_button.isEnabled()
    page.topic.setText("保存期间的新编辑")
    _, operation, callbacks = submitted[0]
    callbacks["on_success"](operation())
    assert snapshots == [before] and page._form_baseline == before
    assert page.isWindowModified() and page.topic.text() == "保存期间的新编辑"
    assert "再保存" in page.status.text() and page.save_button.isEnabled()


def test_open_shortcut_keeps_dirty_form_until_confirmation_and_resets_old_target(page, tmp_path, monkeypatch):
    saved = _payload(topic="合成草稿")
    service = PreparationDraftService(_state(tmp_path / "drafts", ("saved-copy", _record(saved))))
    page.facade.preparation_draft_options = service.options
    page.facade.load_preparation_draft = service.load
    add_targets(page)
    page.material_insertion_position.setCurrentIndex(1)
    page.material_insertion_target.setCurrentIndex(1)
    page.topic.setText("未另存的合成课题")
    before = page._payload()
    dialogs, prompts = [], []

    def choose():
        dialog = QApplication.activeModalWidget()
        dialogs.append(isinstance(dialog, PreparationDraftDialog))
        if dialogs[-1] and dialog.load_button.isEnabled():
            dialog.load_button.click()
        elif dialog:
            dialog.reject()

    def confirm(*args):
        prompts.append(args)
        return QMessageBox.StandardButton.No if len(prompts) == 1 else QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    page.topic.setFocus()
    QTimer.singleShot(20, choose)
    QTest.keyClick(page.topic, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert dialogs == [True] and len(prompts) == 1
    assert page._payload() == before and page.material_insertion_target.currentData() == "second"
    QTimer.singleShot(20, choose)
    click(page, page.open_draft_button)
    assert dialogs == [True, True] and len(prompts) == 2
    assert page._editor_draft_id == "saved-copy" and page._payload() == saved
    assert page.material_insertion_position.currentData() == "end"
    assert page.material_insertion_target.count() == 0
    assert not page.material_insertion_target.isEnabled()
