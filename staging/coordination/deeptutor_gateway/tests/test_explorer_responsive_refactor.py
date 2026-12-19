"""Responsive teacher workflows with temporary synthetic data and no external renderers."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from mixed_pagination_test_support import synthetic_pagination
from PySide6.QtCore import QRect, QSignalBlocker, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QFrame, QLabel, QPushButton, QScrollArea
from test_desktop_studio_ui import settle
from test_local_word_library_entry_ui import memory_facade
from test_personal_visual_questions import (
    imported_visual_batch as imported_visual_batch,  # noqa: PLC0414
)
from test_question_explorer_ui import window as window  # noqa: PLC0414
from test_unified_exam_handoff_ui import _request
from test_unified_question_search_ui import DeferredTasks
from test_unified_question_search_ui import _memory_facade as unified_facade
from test_unified_question_search_ui import real_sources as real_sources  # noqa: PLC0414

from integrations.deeptutor_shchem_v1 import paper_export_renderer
from integrations.deeptutor_shchem_v1.desktop_mixed_paper_service import (
    MixedPaperService,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.app import create_application
from integrations.deeptutor_shchem_v1.desktop_workbench.explorer_basket import (
    ExplorerBasketDialog,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.independent_paper_workspace import (
    IndependentPaperWorkspace,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.main_window import ImportDialog
from integrations.deeptutor_shchem_v1.desktop_workbench.question_explorer_page import (
    QuestionCard,
    QuestionExplorerPage,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.tasks import DesktopTaskBridge


def _capture(widget, name):
    directory = os.environ.get("SHCHEM_EXPLORER_SCREENSHOTS")
    if directory:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        assert widget.grab().save(str(folder / f"{name}.png"))


def _rect(widget, parent):
    return QRect(widget.mapTo(parent, widget.rect().topLeft()), widget.size())


def _visible(widget, parent):
    assert widget.isVisible()
    rect = _rect(widget, parent)
    assert parent.rect().contains(rect), (widget.accessibleName(), rect, parent.size())
    assert widget.visibleRegion().contains(widget.rect().center()), widget.accessibleName()
    assert widget.height() >= widget.minimumSizeHint().height()
    if isinstance(widget, QPushButton):
        assert widget.width() >= widget.minimumSizeHint().width(), widget.text()
    return rect


def _click(button):
    _visible(button, button.window())
    assert button.isEnabled(), button.text()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def _show(scroll, widget, app):
    # The worker can finish before Qt has measured the wrapped card/reader.
    settle(app)
    scroll.ensureWidgetVisible(widget, 0, 5)
    settle(app)
    _visible(widget, scroll.viewport())


def _show_standalone(page, app):
    page.setObjectName("WindowRoot")
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    page.resize(266, 463)
    page.show()
    settle(app)
    assert (page.width(), page.height()) == (266, 463)


def _check_rows(page, *controls):
    rects = [_visible(control, page) for control in controls]
    for index, rect in enumerate(rects):
        assert not any(rect.intersects(other) for other in rects[:index]), rects


@pytest.fixture(scope="module", autouse=True)
def _application():
    return create_application(["responsive-explorer-test"])


@pytest.fixture
def desk(window):
    win, app = window
    win.resize(360, 560)
    settle(app)
    assert (win.width(), win.height()) == (360, 560)
    return win, win.library_page, app


def test_duplicate_heading_suppressed_after_closing_reader_but_distinct_values_survive():
    entry = {"lane": "word_native", "unit": "Word", "subtitle": "合成材料",
             "title": "【例1】求 c(A) = 0.20 mol/L", "excerpt": "【例1】求 c(A) = 0.20 mol/L\n"}
    card = QuestionCard(entry, 1)
    distinct = QuestionCard({**entry, "excerpt": "【例1】求 c(A) = 0.02 mol/L"}, 2)
    try:
        assert card.excerpt.isHidden() and card.note.isHidden() and entry["excerpt"].endswith("\n")
        card.set_note("读取中")
        assert not card.note.isHidden()
        host = SimpleNamespace(_reader_epoch=2, _detail_task=None, _reader=None, _active_card=card)
        QuestionExplorerPage.close_reader(host)
        assert card.note.isHidden() and card.excerpt.isHidden()
        assert not distinct.excerpt.isHidden() and "0.02" in distinct.excerpt.text()
    finally:
        card.deleteLater()
        distinct.deleteLater()


def test_native_search_filter_paging_and_import_return(desk, monkeypatch):
    win, page, app = desk
    for width, height in ((1440, 900), (1024, 720), (720, 620), (360, 560)):
        win.resize(width, height)
        settle(app)
        _check_rows(page, page.page_heading, page.query, page.search_button, page.previous, page.next,
                    page.clear_button, page.basket_button, page.preview_button, page.scroll)
        assert page.scroll.viewport().height() >= 200
        assert page.list_body.width() <= page.scroll.viewport().width()
        assert not page.scroll.horizontalScrollBar().maximum()
        assert page.filter_toggle.isVisible() == (width < 1024)
        _capture(win, f"{width}x{height}-library")
    tabs = page._reader.tabs
    assert tabs.tabBar().tabRect(1).right() < tabs.width()
    _show(page.scroll, tabs.tabBar(), app)
    QTest.mouseClick(tabs.tabBar(), Qt.MouseButton.LeftButton, pos=tabs.tabBar().tabRect(1).center())
    assert tabs.currentIndex() == 1 and page._reader.loaded_tabs == {0, 1}
    monkeypatch.setattr(ImportDialog, "exec", lambda _: QDialog.DialogCode.Rejected)
    anchor = page.cards[2]
    page.scroll.verticalScrollBar().setValue(anchor.y() + 24)
    key = anchor.entry["key"]
    assert page._reading_position()["key"] == key
    win.open_import()
    settle(app, lambda: bool(page.cards) and page.cards[0].ready and page._reading_restore is None)
    assert page.cards[2].entry["key"] == key
    assert page.scroll.verticalScrollBar().value() == page.cards[2].y() + 24
    page.PAGE_SIZE = 2
    _click(page.filter_toggle)
    settle(app)
    assert page.sidebar.isVisible() and not page.results.isVisible()
    _check_rows(page, page.scope, page.filter_toggle, page.facet_query, page.tree)
    branch = page.tree.topLevelItem(0)
    branch.setExpanded(False)
    page.facet_query.setText("无此标签")
    assert page.no_facets.isVisible() and not page.filters
    page.facet_query.setText("化学平衡")
    assert branch.isExpanded() and not page.no_facets.isVisible()
    target = next(branch.child(i) for i in range(branch.childCount()) if not branch.child(i).isHidden())
    page.tree.setCurrentItem(target)
    QTest.keyClick(page.tree, Qt.Key.Key_Space)
    settle(app, lambda: not page._search_timer.isActive() and not page._loading and len(page.cards) == 2)
    assert page.filters["knowledge"] == {"K09"}
    page.facet_query.clear()
    assert not page.tree.topLevelItem(0).isExpanded()
    _capture(win, "360x560-filter")
    _click(page.filter_toggle)
    settle(app)
    assert page.chips.count() == 1 and page.next.isEnabled()
    _click(page.next)
    settle(app, lambda: not page._loading and bool(page.cards) and page.cards[0].ready)
    assert page._page == 1
    _capture(win, "360x560-page2")
    _click(page.previous)
    settle(app, lambda: not page._loading and bool(page.cards))
    _click(page.chips.itemAt(0).widget())
    settle(app, lambda: not page._loading)
    assert page._page == 0 and not any(page.filters.values())
    page.query.setText("找不到的合成条件")
    QTest.keyClick(page.query, Qt.Key.Key_Return)
    settle(app, lambda: not page._loading and not page.cards)
    clear = next(b for b in page.findChildren(QPushButton) if b.text() == "清空筛选条件" and b.isVisible())
    _visible(clear, page.scroll.viewport())
    _capture(win, "360x560-no-matches")
    _click(clear)
    settle(app, lambda: bool(page.cards) and page.cards[0].ready)
    assert not page.query.text()


def test_narrow_sources_empty_recovery_home_and_practice(desk, monkeypatch):
    win, page, app = desk
    with monkeypatch.context() as single:
        single.setattr(win.facade, "search_themes", lambda **_: SimpleNamespace(
            cards=[], scope="master", total_themes=0, has_more=False, next_cursor=None))
        _click(page.filter_toggle)
        page.scope.setCurrentIndex(page.scope.findData("master"))
        settle(app, lambda: not page._loading)
        assert not page.cards and page.advanced_button.isVisible()
    page.scope.setCurrentIndex(page.scope.findData("unified"))
    for checkbox in page.source_checks.values():
        checkbox.setChecked(False)
    settle(app, lambda: not page._loading and not page._search_timer.isActive())
    _capture(win, "360x560-unified-filter")
    _click(page.filter_toggle)
    settle(app)
    choose = next(b for b in page.findChildren(QPushButton) if b.text() == "选择检索来源" and b.isVisible())
    _show(page.scroll, choose, app)
    _click(choose)
    settle(app)
    assert page.filter_toggle.isChecked()
    _click(page.source_checks["word_native"])
    settle(app, lambda: not page._loading and not page._search_timer.isActive() and bool(page.cards))
    assert {card.entry["lane"] for card in page.cards} == {"word_native"}
    saved = win.facade.state_store.snapshot()["question_explorer"]
    win.navigate("home")
    win.home_page.question_query.setText("平衡")
    QTest.keyClick(win.home_page.question_query, Qt.Key.Key_Return)
    settle(app, lambda: not page._loading and bool(page.cards))
    assert page.results.isVisible() and page.query.text() == "平衡"
    assert win.facade.state_store.snapshot()["question_explorer"] == saved
    request = _request()
    assert win.open_exam_practice(request)
    settle(app, lambda: not page._loading and bool(page.cards))
    assert page.practice_context == request and page.exam_context.isVisible()
    _show(page.scroll, page.exam_context_back, app)
    _capture(win, "360x560-practice")
    calls = []
    monkeypatch.setattr(win, "open_exam_dialog", lambda **kw: calls.append(kw))
    _click(page.exam_context_back)
    assert calls == [{"identity": request["exam_id"], "task_id": request["task_id"]}]
    assert win.facade.state_store.snapshot()["question_explorer"] == saved


def test_cancel_and_late_delivery_never_enable_old_card():
    app = create_application(["explorer-cancel-test"])
    tasks = DeferredTasks()
    facade, memory = memory_facade(lane="word_native")
    row = memory.catalog["items"][0]
    row.update(lightweight=True, revision="demo-only", selection_ready=True)
    facade.word_question_detail = lambda *_: row
    page = QuestionExplorerPage(facade, tasks)
    _show_standalone(page, app)
    try:
        old = page._search_task
        result = tasks.execute(old)
        _click(page.stop_button)
        tasks.deliver(old, result)
        assert old in tasks.cancelled and not page.cards and not page._loading
        _click(page.search_button)
        tasks.finish(page._search_task)
        detail = page._detail_task
        card = page.cards[0]
        tasks.cancel(detail)
        tasks.deliver(detail, row)
        assert page._reader is None and not card.ready and not card.add.isEnabled()
        assert "重新读取" in card.open.text()
        card.open.click()
        tasks.flush()
        assert card.ready and card.add.isEnabled()
        signals = []
        page.preview_requested.connect(lambda: signals.append("preview"))
        page.basket_changed.connect(signals.append)
        read = facade.basket
        def unavailable():
            raise OSError("synthetic-unreadable")
        facade.basket = unavailable
        _click(page.preview_button)
        settle(app)
        assert not signals and "待核对" in page.basket_button.text()
        assert not card.add.isEnabled() and not page.preview_button.isEnabled()
        _check_rows(page, page.basket_button, page.retry_basket)
        _capture(page, "266x463-basket-retry")
        facade.basket = read
        _click(page.retry_basket)
        assert signals == [1] and card.add.isEnabled() and page.preview_button.isEnabled()
        assert not page.retry_basket.isVisible() and not memory.writes
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_catalog_retry_keeps_basket_and_new_keyword_resets_page():
    app = create_application(["explorer-catalog-test"])
    tasks = DeferredTasks()
    facade, memory = memory_facade(lane="word_native")
    load = facade.word_question_catalog

    def offline():
        raise OSError("合成目录暂时不可用")

    facade.word_question_catalog = offline
    page = QuestionExplorerPage(facade, tasks)
    page.PAGE_SIZE = 1
    _show_standalone(page, app)
    try:
        tasks.flush()
        settle(app)
        assert not page.cards and not page.next.isEnabled()
        retry = next(b for b in page.findChildren(QPushButton) if b.text() == "重新读取目录")
        _show(page.scroll, retry, app)
        _capture(page, "266x463-library-retry")
        facade.word_question_catalog = load
        _click(retry)
        tasks.flush()
        settle(app)
        assert page.next.isEnabled() and len(page.cards) == 1
        page.query.setText("另一条")
        _click(page.next)
        tasks.flush()
        assert page._page == 0 and page.cards[0].entry["key"] == memory.catalog["items"][1]["key"]
        assert facade.basket() == memory.basket and not memory.writes
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


@pytest.fixture
def paged_library():
    app = create_application(["explorer-page-lifetime"])
    tasks = DeferredTasks()
    facade, memory = memory_facade(lane="word_native")
    for row in memory.catalog["items"]:
        row.update(selection_ready=True, revision="synthetic-revision")
    page = QuestionExplorerPage(facade, tasks)
    page.PAGE_SIZE = 1
    _show_standalone(page, app)
    try:
        yield page, tasks, memory, app
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_changed_keyword_blocks_old_selection_and_cancels_pending_page(paged_library):
    page, tasks, memory, app = paged_library
    tasks.flush()
    settle(app)
    first = page.cards[0]
    assert first.ready and first.add.isEnabled()
    summary = page.result_summary.text()
    page.query.setText("另一条")
    assert not first.add.isEnabled() and not first.open.isEnabled()
    page.refresh_basket()
    page.add(first)
    assert not first.add.isEnabled() and not page._adding and len(tasks.jobs) == 1
    page.query.clear()
    assert first.add.isEnabled() and page.result_summary.text() == summary
    _click(page.next)
    old = page._search_task
    late = tasks.execute(old)
    page.query.setText("无此检索词")
    assert old in tasks.cancelled and not page._loading
    tasks.deliver(old, late)
    assert not page.cards and not page.next.isEnabled() and not page.previous.isEnabled()
    QTest.keyClick(page.query, Qt.Key.Key_Return)
    tasks.flush()
    assert not page.cards and page._page == 0 and not tasks.errors
    assert page.facade.basket() == memory.basket and not memory.writes


def test_source_controls_follow_blocked_scope_changes_without_search_or_save(paged_library):
    page, tasks, memory, _ = paged_library
    pending = page._search_task
    for lane in ("unified", "visual_native", "word_native", "master"):
        with QSignalBlocker(page.scope):
            page.scope.setCurrentIndex(page.scope.findData(lane))
        page._sync_source_controls()
        assert page.source_box.isHidden() == (lane != "unified")
        assert page.word_composition_button.isHidden() == (lane != "word_native")
        assert page.advanced_button.isHidden() == (lane == "unified")
        assert page.advanced_button.text() == ("题图与标签管理" if lane == "visual_native" else "Word原文与标签管理")
    assert page._search_task == pending and len(tasks.jobs) == 1
    assert not tasks.cancelled and not memory.writes


def test_late_cancelled_add_cannot_unlock_a_retry_or_publish_stale_count(paged_library):
    page, tasks, memory, app = paged_library

    def add_word(choices):
        memory.basket.append({"word_selection": choices[0]})
        return len(memory.basket)

    page.facade.add_word_questions_to_basket = add_word
    tasks.flush()
    card = page.cards[0]
    counts = []
    page.basket_changed.connect(counts.append)
    _show(page.scroll, card.add, app)
    before = page.scroll.verticalScrollBar().value()
    _click(card.add)
    old, = page._basket_tasks
    tasks.cancel(old)
    assert page.scroll.verticalScrollBar().value() == before
    _visible(card.add, page.scroll.viewport())
    _click(card.add)
    retry, = page._basket_tasks
    tasks.deliver(old, 99)
    assert not counts and page._adding and not card.add.isEnabled()
    _click(page.next)
    tasks.finish(page._search_task)
    tasks.finish(retry)
    assert counts == [2] and not page._adding and not page._basket_tasks
    assert page._page == 1 and page.cards[0].add.isEnabled()
    assert memory.basket[-1]["word_selection"]["key"] == memory.catalog["items"][0]["key"]


@pytest.mark.parametrize("reason", ["hidden_import", "maintenance", "facet"])
def test_invalidation_retires_pending_results_before_delivery(paged_library, reason):
    page, tasks, memory, app = paged_library
    tasks.flush()
    settle(app)
    _click(page.next)
    old = page._search_task
    late = tasks.execute(old)
    if reason == "hidden_import":
        page.hide()
        page.invalidate_catalogs()
    elif reason == "maintenance":
        page.invalidate_cache_projection()
    else:
        source = next(page.tree.topLevelItem(i) for i in range(page.tree.topLevelItemCount())
                      if page.tree.topLevelItem(i).text(0) == "资料来源")
        source.child(0).setCheckState(0, Qt.CheckState.Checked)
        assert page._search_timer.isActive()
    assert old in tasks.cancelled
    tasks.jobs[old]["callbacks"]["on_progress"]({"message": "过期进度"})
    tasks.deliver(old, late)
    assert not page.cards and page._reader is None and not page._loading
    assert "过期进度" not in page.result_summary.text()
    if reason != "facet":
        assert not page._catalogs and not page._sessions and page._needs_reload
        memory.catalog["items"].pop()
    if reason == "hidden_import":
        page.show()
    elif reason == "maintenance":
        _click(page.search_button)
    else:
        settle(app, lambda: page._loading)
    tasks.flush()
    assert page._page == 0 and page.cards[0].entry["key"] == memory.catalog["items"][0]["key"]
    assert not memory.writes and not tasks.errors


def test_import_removing_last_page_returns_to_remaining_results(paged_library):
    page, tasks, memory, app = paged_library
    tasks.flush()
    settle(app)
    _click(page.next)
    tasks.flush()
    assert page._page == 1 and not page.next.isEnabled()
    memory.catalog["items"].pop()
    page.invalidate_catalogs()
    tasks.flush()
    settle(app)
    assert page._page == 0 and len(page.cards) == 1
    assert page.cards[0].entry["key"] == memory.catalog["items"][0]["key"]
    assert not page.next.isEnabled() and not page.previous.isEnabled()
    assert page._reading_restore is None and page.scroll.verticalScrollBar().value() == 0
    assert len(memory.reads) == 2 and not memory.writes


def test_unified_paging_ignores_obsolete_search_and_restarts_after_import():
    app = create_application(["explorer-unified-paging"])
    tasks = DeferredTasks()
    facade = unified_facade(count=4)
    page = QuestionExplorerPage(facade, tasks)
    sources = ("master", "word_native", "visual_native")
    assert page.apply_unified_handoff({"sources": sources, "query": "合成题面"})
    _show_standalone(page, app)
    try:
        tasks.flush()
        settle(app)
        first = [card.entry["entry_id"] for card in page.cards]
        assert len(first) == page.PAGE_SIZE and page.next.isEnabled()
        _click(page.next)
        old = page._search_task
        late = tasks.execute(old)
        page.query.setText("无此合成词")
        assert old in tasks.cancelled and page._search_timer.isActive()
        tasks.deliver(old, late)
        assert not page.cards and not page.next.isEnabled()
        page.query.setText("合成题面")
        QTest.keyClick(page.query, Qt.Key.Key_Return)
        tasks.flush()
        settle(app)
        assert [card.entry["entry_id"] for card in page.cards] == first
        _click(page.next)
        tasks.flush()
        assert page._page == 1 and page.cards and page._cursors[1]
        assert set(first).isdisjoint(card.entry["entry_id"] for card in page.cards)
        page.invalidate_catalogs()
        tasks.flush()
        assert page._page == 0 and page._cursors == [None]
        assert [card.entry["entry_id"] for card in page.cards] == first
        assert facade.basket() == facade.saved_basket and not tasks.errors
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_narrow_original_readers_expose_all_tabs_without_horizontal_overflow(real_sources):
    app = create_application(["explorer-original-readers"])
    facade, _, _, _ = real_sources
    tasks = DesktopTaskBridge()
    page = QuestionExplorerPage(facade, tasks)
    lanes = ("master", "wave1", "supplemental", "word_native", "visual_native")
    assert page.apply_unified_handoff({"sources": lanes, "query": "电化学", "filters": {"knowledge": ["K10"]}})
    _show_standalone(page, app)
    try:
        settle(app, lambda: not page._loading)
        assert {card.entry["lane"] for card in page.cards} == set(lanes)
        for lane in ("master", "word_native", "visual_native"):
            card = next(c for c in page.cards if c.entry["lane"] == lane)
            _show(page.scroll, card.open, app)
            _click(card.open)
            settle(app, lambda c=card: c.ready)
            tabs = page._reader.tabs
            bar = tabs.tabBar()
            _show(page.scroll, bar, app)
            page.scroll.verticalScrollBar().setValue(bar.mapTo(page.list_body, bar.rect().topLeft()).y())
            settle(app)
            _capture(page, f"266x463-{lane}")
            for index in range(tabs.count()):
                assert bar.rect().contains(bar.tabRect(index))
                QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
                settle(app)
                assert tabs.currentIndex() == index
                for scroll in tabs.findChildren(QScrollArea):
                    if scroll.isVisible():
                        assert scroll.widget().width() <= scroll.viewport().width()
                        for button in scroll.widget().findChildren(QPushButton):
                            if button.isVisible():
                                assert button.width() >= button.minimumSizeHint().width(), button.text()
            _show(page.scroll, card.add, app)
            assert card.add.isEnabled()
        assert not facade.basket()
    finally:
        page.close()
        assert tasks.shutdown(5000)
        page.deleteLater()
        app.processEvents()


def test_open_cancellation_and_retry_preserve_saved_selection():
    app = create_application(["explorer-paper-cancel"])
    tasks = DeferredTasks()
    item = {"title": "合成保存卷", "count": 1, "id": "synthetic-legacy", "legacy": True}
    library = SimpleNamespace(list=lambda: [item], create=lambda **_: None)
    facade = SimpleNamespace(independent_paper_library=lambda: library, basket=lambda: [{"key": "demo"}])
    page = IndependentPaperWorkspace(facade, tasks)
    _show_standalone(page, app)
    try:
        page.saved_papers.setCurrentIndex(1)
        _click(page.open_button)
        old = page._open_task
        tasks.cancel(old)
        tasks.deliver(old, None)
        assert not page._busy and page._mixed_panel is None and page.open_button.isEnabled()
        assert "已停止" in page.status.text()
        def unavailable():
            raise OSError("synthetic-error")
        library.list = facade.basket = unavailable
        _click(page.refresh_button)
        assert not page.new_button.isEnabled() and not page.open_button.isEnabled()
        assert "待核对" in page.scope_label.text() and "0 项" not in page.scope_label.text()
        settle(app)
        _capture(page, "266x463-paper-retry")
        library.list = lambda: [item]
        facade.basket = lambda: [{"key": "demo"}]
        _click(page.refresh_button)
        assert page.new_button.isEnabled() and page.saved_papers.currentData() == item["id"]
        assert "待核对" not in page.scope_label.text() and page.open_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def _check_order_controls(panel):
    viewport = panel.scroll.viewport()
    _check_rows(viewport, panel.up_button, panel.down_button, panel.remove_button)
    # The selected number and first line identify what the move buttons act on.
    sections = panel.sections
    line = sections.visualItemRect(sections.currentItem())
    line.setHeight(sections.fontMetrics().lineSpacing() + 10)
    assert sections.viewport().rect().contains(line), (line, sections.viewport().rect())
    line.moveTopLeft(sections.viewport().mapTo(viewport, line.topLeft()))
    assert viewport.rect().contains(line), (line, viewport.rect())


def test_cross_page_selection_and_repeated_order_moves(desk):
    win, page, app = desk
    page.PAGE_SIZE = 2
    selected = []
    for index in range(3):
        _click(page.next if index else page.search_button)
        settle(app, lambda: not page._loading and bool(page.cards) and page.cards[0].ready)
        assert page._page == index
        card = page.cards[0]
        selected.append(card.entry["key"])
        _show(page.scroll, card.add, app)
        _click(card.add)
        settle(app, lambda: not page._adding)
        assert [row["word_selection"]["key"] for row in page.facade.basket()] == selected
    assert len(set(selected)) == 3 and not page.next.isEnabled()
    _click(page.previous)
    settle(app, lambda: not page._loading and bool(page.cards) and page.cards[0].ready)
    card = page.cards[0]
    assert card.entry["key"] == selected[1]
    _show(page.scroll, card.add, app)
    assert card.add.text() == "已在题篮" and not card.add.isEnabled()
    _capture(win, "360x560-return-to-selected-page")
    keys = [row["key"] for row in page.facade.basket()]
    shell = win.paper_page._composer
    win.navigate("paper")
    settle(app)
    _click(shell.new_button)
    settle(app, lambda: shell._mixed_panel is not None and not shell._mixed_panel._busy)
    panel = shell._mixed_panel
    assert panel.model.order == keys
    _click(shell.order_jump)
    settle(app)
    _capture(win, "360x560-order-first")
    _check_order_controls(panel)
    for row, button in ((1, panel.down_button), (2, panel.down_button), (1, panel.up_button)):
        _click(button)
        settle(app)
        assert panel.sections.currentRow() == row and panel._current_key() == keys[0]
        assert panel.model.order[row] == keys[0]
        _check_order_controls(panel)
    _capture(win, "360x560-order-middle")
    _click(panel.undo_button)
    settle(app)
    assert panel.model.order == [keys[1], keys[2], keys[0]]
    _click(panel.redo_button)
    settle(app)
    assert panel.model.order == [keys[1], keys[0], keys[2]]
    assert [row["key"] for row in page.facade.basket()] == keys
    for width, height in ((1024, 720), (360, 560)):
        win.resize(width, height)
        settle(app)
        _click(shell.order_jump)
        settle(app)
        _check_order_controls(panel)
        _click(shell.preview_jump)
        settle(app)
        _check_rows(panel.scroll.viewport(), panel.preview_button, panel.export_button)


def test_title_commit_keeps_the_other_paper_selected_for_open(desk):
    win, page, app = desk
    _show(page.scroll, page.cards[0].add, app)
    _click(page.cards[0].add)
    settle(app, lambda: not page._adding)
    win.navigate("paper")
    shell = win.paper_page._composer
    settle(app)
    _click(shell.new_button)
    settle(app, lambda: shell._mixed_panel is not None and not shell._mixed_panel._busy)
    first = shell._mixed_panel
    identity = first.facade.paper_id
    _click(shell.new_button)
    settle(app, lambda: shell._mixed_panel is not first and not shell._mixed_panel._busy)
    second = shell._mixed_panel
    assert second.facade.paper_id != identity
    shell.saved_papers.setCurrentIndex(shell.saved_papers.findData(identity))
    _show(second.scroll, second.title, app)
    second.title.setFocus()
    second.title.selectAll()
    QTest.keyClicks(second.title, "Second draft")
    QTest.keyClick(second.title, Qt.Key.Key_Return)
    settle(app)
    assert shell.saved_papers.currentData() == identity
    index = shell.saved_papers.findData(second.facade.paper_id)
    assert "Second draft" in shell.saved_papers.itemText(index)
    _click(shell.open_button)
    settle(app, lambda: shell._mixed_panel is not second and not shell._mixed_panel._busy)
    assert shell._mixed_panel.facade.paper_id == identity
    assert shell._mixed_panel.title.text() != "Second draft"


def test_real_window_selection_reorder_saved_reopen_and_two_preview_tabs(desk, monkeypatch):
    win, page, app = desk
    shell = win.paper_page._composer
    win.navigate("paper")
    for width, height in ((1440, 900), (1024, 720), (720, 620), (360, 560)):
        win.resize(width, height)
        settle(app)
        _check_rows(shell, shell.saved_papers, shell.open_button, shell.new_button,
                    shell.choose_button, shell.refresh_button, shell.scope_label, shell.empty_panel)
        assert not shell.new_button.isEnabled() and not shell.open_button.isEnabled()
        assert shell.empty.height() >= shell.empty.heightForWidth(shell.empty.width())
        _visible(shell.empty, shell.intro_scroll.viewport())
        _capture(win, f"{width}x{height}-paper")
    _click(shell.choose_button)
    settle(app)
    for card in page.cards[:2]:
        if page._active_card is not card:
            _show(page.scroll, card.open, app)
            _click(card.open)
        settle(app, lambda c=card: c.ready)
        _show(page.scroll, card.add, app)
        _click(card.add)
        settle(app, lambda: not page._adding)
        assert card.add.text() == "已在题篮"
    keys = [row["key"] for row in page.facade.basket()]
    assert len(keys) == 2
    def edit(dialog):
        dialog.show()
        settle(app)
        assert dialog.size() == win.size()
        _show(dialog.scroll, dialog.down, app)
        _click(dialog.down)
        _capture(dialog, "360x560-basket-reorder")
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(ExplorerBasketDialog, "exec", edit)
    _click(page.basket_button)
    assert [row["key"] for row in page.facade.basket()] == keys[::-1]
    win.navigate("paper")
    settle(app)
    _click(shell.new_button)
    settle(app, lambda: shell._mixed_panel is not None and not shell._mixed_panel._busy)
    panel = shell._mixed_panel
    assert panel.model.order == keys[::-1] and not panel._restore_failed
    assert panel.scroll.viewport().height() >= 150 and not panel.scroll.horizontalScrollBar().maximum()
    _check_rows(shell, shell.scope_label, shell.versions_button, shell.saved_papers, shell.refresh_button,
                shell.open_button, shell.new_button, shell.choose_button, panel.scroll, panel.status,
                panel.save_button, panel.undo_button, panel.redo_button, shell.order_jump,
                shell.preview_jump, panel.back_button)
    _click(shell.order_jump)
    settle(app)
    _visible(panel.down_button, panel.scroll.viewport())
    _click(panel.down_button)
    settle(app)
    _visible(panel.up_button, panel.scroll.viewport())
    assert panel.model.order == keys and [row["key"] for row in page.facade.basket()] == keys[::-1]
    _capture(win, "360x560-paper-reorder")
    panel.title.setText("合成调序卷")
    _click(panel.save_button)
    identity = panel.facade.paper_id
    page.facade.state_store.clear_basket()
    _click(shell.refresh_button)
    assert not shell.new_button.isEnabled() and shell.open_button.isEnabled()
    assert shell.saved_papers.currentData() == identity
    _click(shell.open_button)
    settle(app, lambda: shell._mixed_panel is not panel and not shell._mixed_panel._busy)
    panel = shell._mixed_panel
    assert panel.model.order == keys and panel.title.text() == "合成调序卷"
    settle(app)
    assert panel.status.height() >= panel.status.heightForWidth(panel.status.width())
    _capture(win, "360x560-paper-reopen")
    _click(shell.preview_jump)
    settle(app)
    _visible(panel.preview_button, panel.scroll.viewport())
    _capture(win, "360x560-paper-preview-controls")
    paginate = MixedPaperService.prepare_pagination
    def synthetic(service, identity, fingerprint):
        service._pagination_builder = synthetic_pagination
        return paginate(service, identity, fingerprint)
    monkeypatch.setattr(MixedPaperService, "prepare_pagination", synthetic)
    monkeypatch.setattr(paper_export_renderer, "_render_with_canonical_docx_tool",
                        lambda *_args, **_kw: pytest.fail("External renderer is forbidden"))
    _click(panel.preview_button)
    settle(app, lambda: panel._preview_dialog is not None or not panel._busy)
    dialog = panel._preview_dialog
    assert dialog is not None, panel.status.text()
    try:
        dialog.resize(360, 560)
        for index in (0, 1):
            dialog.tabs.setCurrentIndex(index)
            settle(app, lambda: dialog.review_page_button.isEnabled())
            assert not dialog.confirmed and not panel.export_button.isEnabled()
            _capture(dialog, f"360x560-synthetic-preview-{index}")
    finally:
        dialog.reject()


def test_unfiltered_import_and_long_filter_removal():
    app = create_application(["explorer-empty-test"])
    tasks = DeferredTasks()
    facade, memory = memory_facade(lane="word_native")
    memory.catalog["items"].clear()
    page = QuestionExplorerPage(facade, tasks)
    _show_standalone(page, app)
    try:
        tasks.flush()
        settle(app)
        intro = page.findChild(QFrame, "StartPanel")
        labels = intro.findChildren(QLabel)
        _check_rows(intro, *labels)
        button = intro.findChild(QPushButton)
        _visible(button, page.scroll.viewport())
        events = []
        page.import_requested.connect(lambda: events.append("import"))
        _capture(page, "266x463-empty-library")
        _click(button)
        assert events == ["import"] and not memory.writes
        values = {"合成&超长文件名" * 8 + str(index) for index in range(12)}
        page.filters = {"source": values}
        page._render_chips()
        settle(app)
        assert page.chips.count() == 12
        assert page.list_body.width() <= page.scroll.viewport().width()
        for index in range(page.chips.count()):
            chip = page.chips.itemAt(index).widget()
            assert page.chip_body.rect().contains(chip.geometry())
            assert chip.text().endswith("×") and chip.toolTip() in values
        _show(page.scroll, chip, app)
        _click(chip)
        assert len(values) == 11
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
