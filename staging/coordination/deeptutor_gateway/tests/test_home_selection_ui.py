"""The desk must open the work selected by the teacher, even after a refresh."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from test_desktop_library_ui import _ManualBridge
from test_desktop_studio_ui import settle
from test_desktop_studio_ui import window as window  # noqa: PLC0414
from test_teacher_desk import add_draft
from integrations.deeptutor_shchem_v1.desktop_workbench.local_time import local_timestamp


@pytest.mark.parametrize("value, expected", [
    ("2026-12-20T00:25:59", "2026-12-20 00:25"), ("2026-12-20", "2026-12-20"),
    ("", ""), (None, ""), ("not a date", "时间待核对"), ("2026-02-30", "时间待核对"),
])
def test_display_preserves_local_clock_and_date_only_records(value, expected):
    assert local_timestamp(value) == expected


def test_same_instant_displays_in_system_time_across_year_boundary():
    local = datetime(2027, 1, 1, 0, 5, 12).astimezone()
    for offset in (-8, 0, 8):
        stamp = local.astimezone(timezone(timedelta(hours=offset))).isoformat().replace("+00:00", "Z")
        assert local_timestamp(stamp) == "2027-01-01 00:05"
        assert local_timestamp(stamp, short=True, seconds=True) == "01-01 00:05:12"


def test_draft_and_recovery_agree_without_inventing_midnight_for_legacy_dates():
    from integrations.deeptutor_shchem_v1.desktop_workbench.preparation_draft_dialog import PreparationDraftDialog
    from integrations.deeptutor_shchem_v1.desktop_workbench.preparation_recovery import PreparationRecoveryController

    for raw, expected in (
        ("2026-02-28", "2026-02-28"),
        ("2026-02-28 18:23:17", "02-28 18:23:17"),
        ("2026-02-30", "时间待核对"),
        (None, "保存时间待核对"),
    ):
        row = {"title": "合成草稿", "created_at": raw}
        assert PreparationDraftDialog._label(row) == expected + " · 合成草稿"
        assert PreparationRecoveryController._stamp(raw) == expected
        assert row["created_at"] == raw


def test_home_and_work_list_show_same_local_date_without_changing_saved_identity(window):
    win, app = window
    draft = add_draft(win, "合成跨日备课")
    home = win.home_page
    home.refresh()
    settle(app, lambda: not home._loading and bool(home.records))
    record = home.records[0]
    assert record["id"] == draft
    original = record["date"]
    local = datetime.fromisoformat(original).astimezone().strftime("%Y-%m-%d %H:%M")
    home.table.selectRow(0)
    assert local in home.selection_detail.text() and original in home.selection_detail.toolTip()
    assert home.table.item(0, 2).text() == local[5:]
    win.navigate("mywork")
    works = win.my_work_page
    settle(app, lambda: not works._loading and bool(works.records))
    for width in (1280, 360):
        win.resize(width, 720)
        settle(app)
        item = works.results.item(0)
        assert item.data(Qt.ItemDataRole.UserRole)["id"] == draft
        assert item.data(Qt.ItemDataRole.UserRole)["date"] == original
        assert local in item.data(Qt.ItemDataRole.AccessibleTextRole)
        assert (local if width > 1000 else local[:10]) in item.text()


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
