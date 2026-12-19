"""The desk must open the work selected by the teacher, even after a refresh."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QItemSelectionModel
from test_desktop_library_ui import _ManualBridge
from test_desktop_studio_ui import settle
from test_desktop_studio_ui import window as window  # noqa: PLC0414
from test_teacher_desk import add_draft


def test_open_uses_selection_not_keyboard_focus_and_refresh_respects_deselection(window):
    win, app = window
    home = win.home_page
    add_draft(win, "合成草稿甲")
    add_draft(win, "合成草稿乙")
    win.navigate("home")
    settle(app, lambda: not home._loading)
    table = home.table
    table.selectRow(1)
    table.selectionModel().setCurrentIndex(table.model().index(0, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
    assert table.currentRow() == 0
    selected = home.records[1]
    chosen = []
    home.open_requested.disconnect(win.open_work_record)
    home.open_requested.connect(chosen.append)
    home.open_button.click()
    assert chosen == [selected] and selected["title"] in home.selection_detail.text()
    home.refresh()
    settle(app, lambda: not home._loading)
    assert home._selected_record()["id"] == selected["id"]
    table.clearSelection()
    home.refresh()
    settle(app, lambda: not home._loading)
    assert home._selected_record() is None and not home.open_button.isEnabled()
    home._open()
    assert chosen == [selected]


def test_cancelled_refresh_releases_controls_and_rejects_late_results(window, monkeypatch):
    win, app = window
    home = win.home_page
    settle(app, lambda: not home._loading)
    tasks = _ManualBridge()
    monkeypatch.setattr(home, "tasks", tasks)
    home.refresh()
    first = tasks.take("读取最近备课")
    win.tasks.task_cancelled.emit(first.task_id, first.label)
    assert not home._loading and home.refresh_button.isEnabled()
    assert "已停止" in home.status.text()
    home.refresh()
    retry = tasks.take("读取最近备课")
    tasks.succeed(retry, run=True)
    tasks.succeed(first, {"total": 0, "works": [], "warnings": [], "basket": [{"title_zh": "过期"}]})
    assert "已选 0 项" in home.basket_count.text() and "过期" not in home.basket_excerpt.text()
    home.diagnostics.toggle.click()
    request = tasks.take("读取资料状态")
    win.tasks.task_cancelled.emit(request.task_id, request.label)
    assert not home._registry_loading and home.registry_refresh.isEnabled()
    tasks.succeed(request, SimpleNamespace())
    assert "已停止" in home.registry_text.text()


@pytest.mark.parametrize("field", ["timing", "audience", "route"])
def test_a_lesson_with_only_partial_input_remains_resumable(window, field):
    win, _ = window
    win.navigate("preparation")
    editor = win.preparation_page
    if field == "timing":
        editor.lesson_minutes.setValue(45)
    elif field == "audience":
        editor.audience.setText("高二")
    else:
        editor.route.setCurrentText("讲评")
    previous = editor._payload()
    win.navigate("home")
    assert win.home_page.editing_strip.isVisible()
    win.home_page.resume_button.click()
    assert win.stack.currentWidget() is editor and editor._payload() == previous
