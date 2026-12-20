"""Real narrow Qt pages backed only by synthetic, isolated local state."""
from __future__ import annotations

from itertools import combinations
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QInputDialog,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
)
from test_desktop_studio_ui import settle, window
from test_phase_a_core import saved_state
from test_work_organization import change, row, save_draft

from integrations.deeptutor_shchem_v1.desktop_facade import build_default_facade
from integrations.deeptutor_shchem_v1.desktop_state import DesktopStateStore
from integrations.deeptutor_shchem_v1.desktop_workbench.main_window import (
    TeacherWorkbenchWindow,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.preparation_draft_dialog import (
    PreparationDraftDialog,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_style import (
    WORKBENCH_STYLE,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_templates import (
    TemplatePage,
    TemplatePreviewDialog,
)

isolated_window = window


def _rect(widget, parent):
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


def _visible_controls(page, *controls):
    rects = []
    for widget in controls:
        assert widget.isVisible()
        rect = _rect(widget, page)
        assert page.rect().contains(rect), (widget, rect)
        assert widget.height() >= widget.minimumSizeHint().height(), widget
        if isinstance(widget, (QComboBox, QPushButton)):
            assert widget.width() >= widget.sizeHint().width(), widget
        rects.append(rect)
    assert not any(a.intersects(b) for a, b in combinations(rects, 2)), rects


def _wait(page, app):
    settle(app, lambda: not page._mutating and not page._loading)


def _inspect_dialog(button):
    captured = []

    def inspect():
        dialog = QApplication.activeModalWidget()
        try:
            content = dialog.findChild(QPlainTextEdit)
            captured.append((dialog.width(), content.toPlainText(), content.horizontalScrollBar().maximum()))
            QTest.keyClick(dialog, Qt.Key.Key_Return)
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(30, inspect)
    button.click()
    width, text, scroll_range = captured[0]
    assert width <= 360 and scroll_range == 0
    return text


def test_empty_replaces_list_and_buttons_remain_reachable_even_with_long_titles(isolated_window):
    win, app = isolated_window
    page = win.my_work_page
    win.resize(360, 560)
    win.navigate("mywork")
    _wait(page, app)
    filters = (page.backup_button, page.query, page.kind, page.order, page.shelves,
               page.reset_button, page.refresh_button, page.status, page.resume_button)
    for width, height in ((360, 560), (720, 620)):
        win.resize(width, height)
        settle(app)
        assert (win.width(), win.height()) == (width, height)
        assert not page.results.isVisible() and not page.paging.isVisible()
        assert not any(button.isVisible() for button in page.management_buttons)
        _visible_controls(page, *filters, page.empty_title, page.empty_label, page.empty_action)
        assert page.empty_label.height() >= page.empty_label.heightForWidth(page.empty_label.width())
    page.empty_action.click()
    assert win.stack.currentWidget() is win.template_page
    saved_state(win.facade.paths.state_root, 51)
    long_name = "合成-" + "T" * 146 + "末尾"
    change(win.facade, row(win.facade, "prep-0050"), "rename", title=long_name)
    win.navigate("mywork")
    _wait(page, app)
    page.results.setCurrentRow(0)
    for width, height in ((360, 560), (720, 620), (1024, 720), (1440, 900), (360, 560)):
        win.resize(width, height)
        settle(app)
        assert (win.width(), win.height()) == (width, height)
        assert not page.empty_panel.isVisible()
        _visible_controls(page, *filters, page.results, page.previous, page.page_label, page.next,
                          page.rename_button, page.archive_button, page.trash_button, page.open_button,
                          page.selection_hint, page.details)
        assert all(page.shelves.rect().contains(page.shelves.tabRect(i)) for i in range(3))
        item = page.results.currentItem()
        assert long_name in item.data(Qt.ItemDataRole.AccessibleTextRole)
        assert long_name in page.selection_hint.accessibleName()
        assert "末尾" in page.selection_hint.text()
        assert page.selection_hint.fontMetrics().horizontalAdvance(
            page.selection_hint.text()) <= page.selection_hint.width()
        assert page.results.visualItemRect(item).width() <= page.results.viewport().width()
        assert page.results.viewport().height() >= page.results.sizeHintForRow(1)
        assert not page.results.horizontalScrollBar().isVisible()
    assert long_name in _inspect_dialog(page.details)
    before = win.facade.state_store.path.read_bytes()
    assert long_name == _inspect_dialog(page.trash_button)
    _wait(page, app)
    assert before == win.facade.state_store.path.read_bytes()
    page.results.clearSelection()
    assert not page.open_button.isEnabled()
    assert long_name not in page.selection_hint.accessibleName()
    assert not any(button.isEnabled() for button in page.management_buttons)


def test_filter_jump_and_keyboard_open_preserve_selected_identity(isolated_window, monkeypatch):
    win, app = isolated_window
    saved_state(win.facade.paths.state_root, 51)
    win.resize(360, 560)
    win.navigate("mywork")
    page = win.my_work_page
    _wait(page, app)
    monkeypatch.setattr(QInputDialog, "getInt", lambda *args: (3, True))
    page.page_label.click()
    _wait(page, app)
    assert [item["id"] for item in page.records] == ["prep-0000"]
    assert page.previous.isEnabled() and not page.next.isEnabled()
    page.order.setCurrentIndex(page.order.findData("oldest"))
    page.kind.setCurrentIndex(page.kind.findData("draft"))
    _wait(page, app)
    assert page._offset == 0 and page.records[0]["id"] == "prep-0000"
    QTest.keyClick(page.kind, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert page.query.hasFocus()
    page.query.setText("课题-0048")
    QTest.keyClick(page.query, Qt.Key.Key_Return)
    _wait(page, app)
    assert page.results.hasFocus()
    assert page.results.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "prep-0048"
    monkeypatch.setattr(page, "_ask_title", lambda _: "第二课时")
    QTest.keyClick(page.results, Qt.Key.Key_F2)
    _wait(page, app)
    assert page.results.hasFocus() and "第二课时" in page.results.currentItem().text()
    page.refresh_button.click()
    _wait(page, app)
    assert "原课题" in page.results.currentItem().text()
    opened = []
    page.open_requested.disconnect(win.open_work_record)
    page.open_requested.connect(opened.append)
    QTest.keyClick(page.results, Qt.Key.Key_Return)
    assert [record["id"] for record in opened] == ["prep-0048"]
    page.reset_button.click()
    _wait(page, app)
    assert page.query.text() == "" and page.order.currentData() == "newest"
    assert page.kind.currentData() == "all" and page._total == 51


def test_refresh_respects_last_selection_and_page_turn_discards_old_target(isolated_window, monkeypatch):
    win, app = isolated_window
    saved_state(win.facade.paths.state_root, 51)
    win.resize(360, 560)
    win.navigate("mywork")
    page = win.my_work_page
    _wait(page, app)
    page.kind.setCurrentIndex(page.kind.findData("draft"))
    page.query.setText("合成课题")
    _wait(page, app)
    page.next.click()
    _wait(page, app)
    assert page._offset == 25 and page.records[0]["id"] == "prep-0025"
    page.results.setCurrentRow(0)
    page.refresh_button.click()
    page.results.setCurrentRow(1)
    assert not page.open_button.isEnabled() and not page.archive_button.isEnabled()
    _wait(page, app)
    assert page._selected_record()["id"] == "prep-0024"
    page.results.scrollToBottom()
    settle(app)
    assert not page.results.viewport().rect().intersects(page.results.visualItemRect(page.results.item(1)))
    assert "第 27 项" in page.selection_hint.text()
    assert page._selected_record()["title"] in page.selection_hint.accessibleName()

    # The real draft picker and discard prompt must refer to the second-page selection.
    win.preparation_page.materials.setPlainText("合成未保存输入")
    before = win.preparation_page._payload()
    selected = []

    def accept(dialog):
        selected.append(dialog.selected["draft_id"])
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PreparationDraftDialog, "exec", accept)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    page.open_button.click()
    assert selected == ["prep-0024"] and win.preparation_page._payload() == before
    win.navigate("mywork")
    _wait(page, app)
    page.refresh_button.click()
    page.results.clearSelection()
    _wait(page, app)
    assert not page.results.selectedItems() and not page.open_button.isEnabled()
    page.results.setCurrentRow(0)
    page.next.click()
    assert not page.results.selectedItems() and not page.open_button.isEnabled()
    _wait(page, app)
    assert page._offset == 50 and page.records[0]["id"] == "prep-0000"
    page.results.setCurrentRow(0)
    page.archive_button.click()
    _wait(page, app)
    assert page._offset == 25 and not page.results.selectedItems()
    assert not page.archive_button.isEnabled() and not page.open_button.isEnabled()
    assert row(win.facade, "prep-0000", shelf="archived")["shelf"] == "archived"
    assert row(win.facade, "prep-0024")["shelf"] == "current"
    assert win.preparation_page._payload() == before


def test_filter_changed_during_prompt_does_not_submit_old_target(isolated_window, monkeypatch):
    win, app = isolated_window
    saved_state(win.facade.paths.state_root, 3)
    win.navigate("mywork")
    page = win.my_work_page
    _wait(page, app)
    page.results.setCurrentRow(0)

    def change_filter(_record):
        page.query.setText("课题-0000")
        return "不应写入"

    monkeypatch.setattr(page, "_ask_title", change_filter)
    page.rename_button.click()
    _wait(page, app)
    assert [record["id"] for record in page.records] == ["prep-0000"]
    assert row(win.facade, "prep-0002")["title"] == "合成课题-0002"
    assert not page.results.selectedItems() and not page.rename_button.isEnabled()


def test_cancelled_operations_unlock_without_replaying_stale_callbacks(isolated_window, monkeypatch):
    win, app = isolated_window
    saved_state(win.facade.paths.state_root, 3)
    win.navigate("mywork")
    page = win.my_work_page
    _wait(page, app)
    calls = []

    def hold(_label, operation, **callbacks):
        calls.append((operation, callbacks))
        return f"held-{len(calls)}"

    monkeypatch.setattr(page.tasks, "submit", hold)
    page.results.setCurrentRow(0)
    page.archive_button.click()
    assert page._mutating and not page.query.isEnabled()
    page.tasks.task_cancelled.emit("unrelated", "其他操作")
    assert page._mutating
    page.tasks.task_cancelled.emit("held-1", "整理备课作品")
    assert not page._mutating and page.query.isEnabled() and not page.records
    page.empty_action.click()
    assert page._loading
    page.tasks.task_cancelled.emit("held-2", "查找历史备课")
    assert not page._loading and page.refresh_button.isEnabled()
    page.query.setText("课题-0001")
    page.refresh()
    calls[2][1]["on_success"](calls[2][0]())
    calls[1][1]["on_success"](calls[1][0]())
    calls[0][1]["on_failure"]("过期错误")
    assert [record["id"] for record in page.records] == ["prep-0001"]
    assert not page.results.selectedItems() and not page.open_button.isEnabled()
    assert row(win.facade, "prep-0002")["shelf"] == "current"


def test_empty_match_links_to_archived_work_and_trash_never_opens(isolated_window, monkeypatch):
    win, app = isolated_window
    win.resize(360, 560)
    identity = save_draft(win.facade)
    save_draft(win.facade, "other", "保留另一份")
    change(win.facade, row(win.facade, identity), "archive")
    win.navigate("mywork")
    page = win.my_work_page
    page.query.setText("原课题")
    _wait(page, app)
    assert "已归档" in page.empty_action.text()
    page.empty_action.click()
    _wait(page, app)
    assert page.shelf == "archived" and page.records[0]["id"] == identity
    page.results.setCurrentRow(0)
    _visible_controls(page, page.rename_button, page.archive_button, page.trash_button)
    monkeypatch.setattr(page, "_confirm_trash", lambda _: True)
    page.trash_button.click()
    _wait(page, app)
    assert "回收站" in page.empty_action.text()
    page.empty_action.click()
    _wait(page, app)
    assert page.shelf == "trash" and page.results.count() == 1
    page.results.setCurrentRow(0)
    page.results.setFocus()
    QTest.keyClick(page.results, Qt.Key.Key_Return)
    QTest.keyClick(page.results, Qt.Key.Key_F2)
    assert win.stack.currentWidget() is page and not page.open_button.isEnabled()
    assert [b for b in page.management_buttons if b.isEnabled()] == [page.restore_button]
    page.query.clear()
    _wait(page, app)
    page.results.setCurrentRow(0)
    page.restore_button.click()
    _wait(page, app)
    assert "已归档" in page.empty_action.text()
    page.empty_action.click()
    _wait(page, app)
    assert page.shelf == "archived" and page.records[0]["id"] == identity


def test_conflict_clears_stale_selection_and_partial_reads_do_not_claim_empty(isolated_window):
    win, app = isolated_window
    identity = save_draft(win.facade)
    win.resize(360, 560)
    win.navigate("mywork")
    page = win.my_work_page
    _wait(page, app)
    page.results.setCurrentRow(0)
    change(win.facade, row(win.facade, identity), "rename", title="在外部修改")
    page.archive_button.click()
    _wait(page, app)
    assert not page.records and not page.open_button.isEnabled()
    assert "刷新" in page.status.text() and page.details.isVisible()
    assert "变化" in _inspect_dialog(page.details)
    page.empty_action.click()
    _wait(page, app)
    assert page.results.currentItem() is None and not page.archive_button.isEnabled()
    assert page.records[0]["title"] == "在外部修改"
    page._loaded({"items": [], "total": 0, "offset": 0, "warnings": ["合成读取警告"]})
    settle(app)
    assert "未完整" in page.empty_title.text()
    assert page.status.objectName() == "StatusAttention"
    _visible_controls(page, page.status, page.details, page.refresh_button, page.empty_action)
    assert _inspect_dialog(page.details) == "合成读取警告"
    page._failed("合成任务失败")
    assert page.status.objectName() == "StatusError" and page.records == []


class FavoritesStore:
    def __init__(self):
        self.values = ["experiment"]
        self.reads = 0
        self.writes = []
        self.fail_read = False
        self.fail_save = False

    def snapshot(self):
        self.reads += 1
        if self.fail_read:
            raise OSError("private diagnostics")
        return {"studio": {"favorites": self.values.copy()}}

    def save_studio_favorites(self, keys):
        if self.fail_save:
            raise OSError("private diagnostics")
        self.writes.append(keys)
        self.values = keys


@pytest.fixture
def gallery():
    app = QApplication.instance() or QApplication([])
    store = FavoritesStore()
    page = TemplatePage(SimpleNamespace(state_store=store))
    page.setStyleSheet(WORKBENCH_STYLE)
    page.resize(266, 463)
    page.show()
    settle(app)
    try:
        yield page, app, store
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_gallery_reuses_cards_and_preferences_until_a_write_or_reload(gallery):
    page, app, store = gallery
    assert store.reads == 1
    original = page.cards.copy()
    for text in ("实", "实验", "实验 设计", "不存在的合成模板", ""):
        page.query.setText(text)
    page.query.setText("单元 2课时")
    assert page.cards == [original[-1]]
    page.query.setFocus()
    QTest.keyClick(page.query, Qt.Key.Key_Escape)
    assert not page.query.text() and page.cards == original
    page.category.setCurrentText("复习")
    page.only_favorites.setChecked(True)
    assert not page.cards and page.empty.isVisible()
    page.reset_button.click()
    assert page.cards == original
    page.order.setCurrentIndex(page.order.findData("long"))
    assert page.cards[0].preview.accessibleName().endswith("单元整体备课")
    page.order.setCurrentIndex(page.order.findData("favorite"))
    assert page.cards[0].favorite.isChecked()
    assert store.reads == 1 and not store.writes
    store.values += ["unit", "other-version"]
    page._favorite("feedback", True)
    assert store.writes == [["experiment", "feedback", "other-version", "unit"]]
    assert store.reads == 2
    page.only_favorites.setChecked(True)
    settle(app)
    assert len(page.cards) == 3 and store.reads == 2


def test_gallery_failure_never_overwrites_favorites_and_preview_still_works(gallery):
    page, app, store = gallery
    first = page.cards[0]
    store.fail_read = True
    first.favorite.click()
    assert not first.favorite.isChecked() and not store.writes
    assert page.retry_button.isVisible() and "读取失败" in page.status.text()
    page.query.setText("概念")
    assert page.status.objectName() == "StatusAttention"
    assert "private" not in page.status.text()
    store.fail_read = False
    page.retry_button.click()
    assert not page.retry_button.isVisible()
    store.fail_save = True
    first.favorite.click()
    assert not first.favorite.isChecked() and "未保存" in page.status.text()
    assert store.values == ["experiment"]
    requested = []
    page.template_requested.connect(requested.append)
    first.preview.click()
    assert requested == ["concept"]
    store.fail_save = False
    first.favorite.click()
    settle(app)
    assert first.favorite.isChecked() and page.status.objectName() == "StatusSuccess"


def test_two_windows_merge_only_clicked_favorite_under_the_store_lock(gallery, tmp_path, monkeypatch):
    page, app, _store = gallery
    store = saved_state(tmp_path, 2)
    store.save_studio_favorites(["experiment"])
    page.facade.state_store = store
    page._reload_favorites()
    peer = DesktopStateStore(tmp_path)
    before = store.snapshot()
    locked_document = store._locked_document

    def peer_writes_first():
        # Another window both added and removed a favorite before this write acquired the lock.
        peer.save_studio_favorites(["unit", "other-version"])
        return locked_document()

    monkeypatch.setattr(store, "_locked_document", peer_writes_first)
    page.query.setText("概念")
    page.cards[0].favorite.click()
    settle(app)
    after = peer.snapshot()
    assert after["studio"]["favorites"] == ["concept", "other-version", "unit"]
    assert after["drafts"] == before["drafts"] and after["draft_revisions"] == before["draft_revisions"]
    assert page.query.text() == "概念" and page.cards == [page._cards["concept"]]
    page.query.clear()
    assert page._cards["unit"].favorite.isChecked()
    assert not page._cards["experiment"].favorite.isChecked()


def test_retry_restores_same_visible_favorite_without_replaying_write(gallery):
    page, app, store = gallery
    page.order.setCurrentIndex(page.order.findData("favorite"))
    button = page._cards["unit"].favorite
    page.scroll.ensureWidgetVisible(button)
    button.setFocus()
    store.fail_save = True
    QTest.keyClick(button, Qt.Key.Key_Space)
    settle(app)
    assert page.retry_button.hasFocus() and not button.isChecked()
    viewport = page.scroll.viewport()
    assert viewport.rect().contains(_rect(page.retry_button, viewport))
    store.fail_save = False
    store.values.append("feedback")
    QTest.keyClick(page.retry_button, Qt.Key.Key_Space)
    settle(app)
    assert button.hasFocus() and viewport.rect().contains(_rect(button, viewport))
    assert not store.writes and not button.isChecked()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert store.writes == [["experiment", "feedback", "unit"]]
    assert page._cards["unit"].favorite.isChecked()


def test_unfavorite_never_arms_another_cards_toggle(gallery):
    page, app, store = gallery
    store.values = ["unit", "experiment", "feedback"]
    page._reload_favorites()
    page.only_favorites.setChecked(True)
    settle(app)
    button = page._cards["unit"].favorite
    page.scroll.ensureWidgetVisible(button)
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    settle(app)
    assert store.writes == [["experiment", "feedback"]]
    assert page.only_favorites.hasFocus()
    viewport = page.scroll.viewport()
    assert viewport.rect().contains(_rect(page.only_favorites, viewport))
    QTest.keyClick(page.focusWidget(), Qt.Key.Key_Space)
    assert not page.only_favorites.isChecked() and store.writes == [["experiment", "feedback"]]


def test_template_preview_keeps_typed_input_until_explicit_apply(isolated_window):
    win, app = isolated_window
    win.resize(360, 560)
    win.navigate("templates")
    prep = win.preparation_page
    dialog = TemplatePreviewDialog("unit", win)
    dialog.show()
    settle(app)
    try:
        dialog.topic.setText("合成预览课题")
        dialog.topic.setFocus()
        QTest.keyClick(dialog.topic, Qt.Key.Key_Return)
        assert dialog.isVisible() and dialog.audience.hasFocus()
        dialog.audience.setText("合成对象")
        QTest.keyClick(dialog.audience, Qt.Key.Key_Enter)
        apply = dialog.findChild(QPushButton, "PrimaryAction")
        assert dialog.isVisible() and apply.hasFocus()
        prep._word_import_in_flight = True
        apply.click()
        assert dialog.isVisible() and "等待" in dialog.status.text()
        prep._word_import_in_flight = False
        prep.materials.setPlainText("预览期间另一次编辑")
        before = prep._payload()
        apply.click()
        settle(app)
        assert dialog.isVisible() and "变化" in dialog.status.text()
        assert (dialog.topic.text(), dialog.audience.text()) == ("合成预览课题", "合成对象")
        assert prep._payload() == before
        assert dialog.width() <= 360 and dialog.height() <= 560
        _visible_controls(dialog, dialog.topic, dialog.audience, dialog.status, *dialog.findChildren(QPushButton))
    finally:
        prep._word_import_in_flight = False
        dialog.reject()
        dialog.deleteLater()


def test_preview_applies_to_its_own_window_and_only_offers_empty_fields(isolated_window):
    win, app = isolated_window
    peer = TeacherWorkbenchWindow(build_default_facade(win.facade.paths))
    peer.show()
    other = TemplatePreviewDialog("unit", peer)
    try:
        settle(app, lambda: not peer.home_page._loading)
        other.show()
        other.topic.setText("窗口乙的课题")
        other.audience.setText("窗口乙的对象")
        win.resize(360, 560)
        win.navigate("templates")
        prep = win.preparation_page
        prep.topic.setText("窗口甲的原课题")
        prep.materials.setPlainText("合成资料")
        win.template_page.query.setText("概念")
        captured = []

        def apply_preview():
            dialog = QApplication.activeModalWidget()
            try:
                captured.append((dialog.topic.text(), dialog.topic.isReadOnly(),
                                 dialog.audience.isReadOnly(), dialog.status.text()))
                dialog.audience.setText("窗口甲的对象")
                dialog.apply_button.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(30, apply_preview)
        win.template_page.cards[0].preview.click()
        assert captured[0][:3] == ("窗口甲的原课题", True, False)
        assert "沿用" in captured[0][3]
        assert win.stack.currentWidget() is prep and "概念新授课" in prep.template_detail.text()
        assert (prep.topic.text(), prep.audience.text()) == ("窗口甲的原课题", "窗口甲的对象")
        assert prep.materials.toPlainText() == "合成资料"
        assert other.isVisible() and (other.topic.text(), other.audience.text()) == ("窗口乙的课题", "窗口乙的对象")
        assert not peer.preparation_page.template_detail.text()
    finally:
        other.reject()
        other.deleteLater()
        peer.close()
        peer.deleteLater()
        app.processEvents()


def test_template_filters_fit_and_keyboard_follows_favorite_after_resort(gallery):
    page, app, _store = gallery
    for width, height in ((266, 463), (542, 523), (810, 623), (1226, 803), (266, 463)):
        page.resize(width, height)
        settle(app)
        _visible_controls(page, page.my_templates, page.query, page.category, page.order,
                          page.only_favorites, page.reset_button, page.status)
        viewport = page.scroll.viewport()
        assert not page.scroll.horizontalScrollBar().isVisible()
        for card in page.cards:
            assert 0 <= card.mapTo(viewport, QPoint()).x() <= viewport.width() - card.width()
            _visible_controls(card, card.favorite, card.preview)
    page.order.setCurrentIndex(page.order.findData("favorite"))
    settle(app)
    button = page.cards[-1].favorite
    page.scroll.ensureWidgetVisible(button)
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    settle(app)
    assert page.cards[1].favorite is button and button.hasFocus()
    assert viewport.rect().contains(_rect(button, viewport))
    QTest.keyClick(button, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert page.query.hasFocus() and page.scroll.verticalScrollBar().value() == 0
    page.query.setText("错因")
    requested = []
    page.template_requested.connect(requested.append)
    QTest.keyClick(page.query, Qt.Key.Key_Return)
    assert page.cards[0].preview.hasFocus() and not requested
    QTest.keyClick(page.cards[0].preview, Qt.Key.Key_Return)
    assert requested == ["feedback"]
    page.reset_button.click()
    page.only_favorites.setChecked(True)
    for card in list(page.cards):
        card.favorite.click()
    settle(app)
    assert not page.cards and "没有收藏" in page.empty_title.text()
    _visible_controls(page, page.empty_title, page.empty, page.reset_button)
    dialog = TemplatePreviewDialog("unit", page)
    dialog.show()
    settle(app)
    try:
        _visible_controls(dialog, dialog.topic, dialog.audience, *dialog.findChildren(QPushButton))
        assert dialog.width() <= 360 and dialog.height() <= 560
    finally:
        dialog.reject()
        dialog.deleteLater()
