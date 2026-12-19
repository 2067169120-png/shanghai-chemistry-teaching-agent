"""Real native routes on temporary profiles. No network or teacher originals."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from test_desktop_library_ui import _ManualBridge
from test_desktop_studio_ui import settle, window as window
from test_textbook_reference_index import bound_example as bound_example, local_index as local_index

from integrations.deeptutor_shchem_v1.desktop_state import DesktopStateStore
from integrations.deeptutor_shchem_v1.desktop_workbench.independent_paper_workspace import IndependentPaperWorkspace
from integrations.deeptutor_shchem_v1.desktop_workbench.question_explorer_page import QuestionExplorerPage
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_navigation import CommandPalette
from integrations.deeptutor_shchem_v1.desktop_workbench.textbook_index_panel import TextbookIndexPanel


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("route", ["textbooks", "paper", "classroom"])
def test_real_desk_shortcuts_open_requested_page_without_starting_models(window, route):
    win, app = window
    win.home_page.quick_buttons[route].click()
    settle(app, lambda: not getattr(win.pages[route], "_loading", False))
    assert win.stack.currentWidget() is win.pages[route]
    if route == "textbooks":
        panel = win.textbook_page._index_panel
        assert panel.isVisible() and panel.table.rowCount() == 78
        panel.query.setText("溶度积")
        assert panel.table.rowCount() == 2
        assert "75" in panel.detail.text() and "82" in panel.detail.text()
    elif route == "paper":
        win.paper_page.choose_button.click()
        assert win.stack.currentWidget() is win.library_page


def test_home_search_runs_only_the_requested_personal_sources_and_keeps_preferences(window, monkeypatch):
    win, app = window
    query = "平衡 常数"
    calls = []
    original = win.facade.search_unified_questions

    def search(**kwargs):
        calls.append((kwargs["query"], tuple(kwargs["lanes"])))
        return original(**kwargs)

    monkeypatch.setattr(win.facade, "search_unified_questions", search)
    win.facade.state_store.save_question_preferences(lane="word_native", sources=["word_native"], knowledge_mode="all")
    saved = win.facade.state_store.snapshot()["question_explorer"]
    page = win.library_page
    win.home_page.question_query.setText("  " + query + "  ")
    QTest.keyClick(win.home_page.question_query, Qt.Key.Key_Return)
    settle(app, lambda: not page._loading)
    assert win.stack.currentWidget() is page
    assert page.scope.currentData() == "unified"
    assert page.query.text() == query
    assert calls == [(query, ("word_native", "visual_native"))]
    assert win.facade.state_store.snapshot()["question_explorer"] == saved
    assert not page.cards and not page._loading
    assert page._unified_version is not None
    assert {row["status"] for row in page._unified_version.values()} == {"ok"}
    assert "未知" not in page.result_summary.text()
    settle(app, lambda: any(b.isVisible() and b.accessibleName() == "打开资料导入预览"
                            for b in page.list_body.findChildren(QPushButton)))


def test_clean_search_views_offer_import_and_keep_explicit_source_choices(window):
    win, app = window
    win.navigate("library")
    page = win.library_page
    assert page._personal_only and page.selected_sources() == ("word_native", "visual_native")
    for lane in ("word_native", "visual_native", "unified"):
        page.scope.setCurrentIndex(page.scope.findData(lane))
        settle(app, lambda: not page._loading and any(
            b.isVisible() and b.isEnabled() and b.accessibleName() == "打开资料导入预览"
            for b in page.list_body.findChildren(QPushButton)
        ))
        labels = [label.text() for label in page.list_body.findChildren(QLabel) if label.isVisible()]
        assert "从导入资料开始" in labels and "未知" not in page.result_summary.text()
        assert not any("无法读取" in label or "来源未就绪" in label for label in labels)
    page.source_checks["word_native"].setChecked(False)
    settle(app, lambda: not page._loading and not page._search_timer.isActive())
    reopened = QuestionExplorerPage(win.facade, _ManualBridge())
    assert reopened.scope.currentData() == "unified" and reopened.selected_sources() == ("visual_native",)
    reopened.close()


def test_unreadable_image_batch_has_retry_not_first_install_instructions(window, monkeypatch):
    win, app = window
    page = win.library_page
    original = win.facade.personal_visual_questions()
    with monkeypatch.context() as patch:
        patch.setattr(win.facade, "personal_visual_questions", lambda: {
            **original, "warnings": ["请核对已归档图片"], "unavailable_batches": 1,
        })
        page.scope.setCurrentIndex(page.scope.findData("visual_native"))
        win.navigate("library")
        settle(app, lambda: not page._loading and any(
            b.isVisible() and b.text() == "重新核对来源" for b in page.list_body.findChildren(QPushButton)
        ))
        assert "总数待核对" in page.result_summary.text() and "0 条" not in page.result_summary.text()
        buttons = [b for b in page.list_body.findChildren(QPushButton) if b.isVisible()]
        assert not any(b.accessibleName() == "打开资料导入预览" for b in buttons)
        retry = next(b for b in buttons if b.text() == "重新核对来源")
    retry.click()
    settle(app, lambda: not page._loading)
    assert "0 条" in page.result_summary.text() and "待核对" not in page.result_summary.text()


def test_pending_image_link_focuses_real_import_list_without_resuming_or_sending(window, monkeypatch, tmp_path):
    from PIL import Image
    from docx import Document
    from integrations.deeptutor_shchem_v1.desktop_workbench.dialogs import ImportDialog

    win, app = window
    image = tmp_path / "待核对图片.png"
    Image.new("RGB", (340, 200), "white").save(image)
    receipt = win.facade.save_visual_import_batch(question_files=(image,), source_type="试卷与答案")
    # A more recent Word-only receipt must not displace the pending image.
    word = tmp_path / "讲义.docx"
    doc = Document()
    doc.add_paragraph("【例1】合成演示正文。")
    doc.save(word)
    win.facade.save_visual_import_batch(handout_files=(word,), source_type="教师讲义")
    page = win.library_page
    page.scope.setCurrentIndex(page.scope.findData("visual_native"))
    win.navigate("library")
    buttons = lambda: [b for b in page.list_body.findChildren(QPushButton)
                       if b.isVisible() and b.accessibleName() == "查看已保存的图片识别批次"]
    settle(app, lambda: not page._loading and bool(buttons()))
    initial = win.facade.state_store.snapshot()["drafts"]
    observed = []

    def inspect(dialog):
        dialog.show()
        settle(app)
        observed.append((dialog.resume_combo.currentData(), dialog.resume_combo.count(),
                         dialog.resume_button.isEnabled(), dialog._saved_visual_receipt,
                         dialog._active_task_id, dialog.provider_card.isVisible()))
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(ImportDialog, "exec", inspect)
    buttons()[0].click()
    settle(app, lambda: not page._loading)
    assert observed == [(receipt.batch_id, 2, True, None, None, False)]
    assert win.facade.state_store.snapshot()["drafts"] == initial
    assert not page.cards and not win.facade.basket()


def test_unified_preference_survives_reopen_without_storing_terms(app, tmp_path):
    facade = SimpleNamespace(state_store=DesktopStateStore(tmp_path), basket=lambda: [])
    first = QuestionExplorerPage(facade, _ManualBridge())
    first.scope.setCurrentIndex(first.scope.findData("unified"))
    first.source_checks["master"].setChecked(False)
    first.knowledge_mode.setCurrentIndex(first.knowledge_mode.findData("all"))
    first.query.setText("never persist this text")
    second = QuestionExplorerPage(facade, _ManualBridge())
    assert second.scope.currentData() == "unified" and second.advanced_button.isHidden()
    assert second.selected_sources() == first.selected_sources()
    assert second.knowledge_mode.currentData() == "all" and not second.query.text()
    assert "never persist" not in facade.state_store.path.read_text(encoding="utf-8")
    first.close()
    second.close()


def test_palette_full_width_search_arrow_key_and_empty_selection(app):
    dialog = CommandPalette()
    dialog.show()
    dialog.query.setText("ＥＸＣＥＬ")
    assert dialog.results.count() == 1
    assert dialog.results.currentItem().data(Qt.ItemDataRole.UserRole) == "exam-analysis"
    dialog.query.clear()
    QTest.keyClick(dialog.query, Qt.Key.Key_Down)
    assert dialog.results.currentRow() == 1
    QTest.keyClick(dialog.query, Qt.Key.Key_Up)
    assert dialog.results.currentRow() == 0
    dialog.query.setText("not-a-teaching-command")
    dialog.choose()
    assert dialog.command is None and "未找到" in dialog.status.text()
    dialog.reject()


def test_basket_failure_disables_new_paper_but_recovery_reenables_it(app):
    facade = SimpleNamespace(basket=lambda: [{"key": "synthetic"}],
                             independent_paper_library=lambda: SimpleNamespace(list=lambda: []))
    page = IndependentPaperWorkspace(facade, _ManualBridge())
    assert page.new_button.isEnabled()

    def unavailable():
        raise OSError()

    facade.basket = unavailable
    page.update_basket_count()
    assert not page.new_button.isEnabled() and "待核对" in page.scope_label.text()
    facade.basket = lambda: [{"key": "synthetic"}]
    page.update_basket_count()
    assert page.new_button.isEnabled() and "1 项" in page.scope_label.text()
    page.close()


def test_reference_opens_verified_synthetic_pdf_at_the_right_page_and_releases_it(app, bound_example):
    idx, pdf = bound_example
    bridge = _ManualBridge()
    facade = SimpleNamespace(textbook_index_source=idx.read)
    panel = TextbookIndexPanel(facade, bridge)
    panel.set_index(idx)
    panel.query.setText("溶度积")
    panel.open_reference(str(pdf))
    app.processEvents()
    dialog = panel._dialog
    bridge.succeed(bridge.pending.pop(), run=True)
    app.processEvents()
    assert dialog.document.pageCount() == 130
    assert dialog.pages.currentData() == 82
    assert dialog.view.pageNavigator().currentPage() == 81
    assert "印刷第75页" in dialog.pages.currentText()
    dialog.reject()
    assert not dialog.buffer.isOpen() and panel._dialog is None
    panel.query.setText("no hit")
    assert panel.selected() is None and not panel.open_button.isEnabled()
    panel.close()

def test_status_tracks_concurrent_work_and_keeps_the_last_failure(window):
    win, app = window
    settle(app, lambda: not win.tasks._workers and not win._running_tasks)
    win._task_started("a", "读取备课")
    win._task_started("b", "读取教材")
    assert "2 项" in win.task_count.text() and win.task_count.isVisible()
    win._task_finished("b")
    assert win.statusBar().currentMessage() == "读取备课…"
    assert "1 项" in win.task_count.text()
    win._task_failed("a", "读取备课", "请检查文件")
    win._task_finished("a")
    assert "请检查文件" in win.statusBar().currentMessage()
    assert not win.task_count.isVisible()
