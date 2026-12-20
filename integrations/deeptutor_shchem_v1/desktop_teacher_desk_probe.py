"""Explicit synthetic teacher-desk acceptance; not loaded in normal operation."""
from __future__ import annotations
from copy import deepcopy
from pathlib import Path


def check_empty_library(window, settle, capture):
    """Drive the first-run personal sources before seeding any synthetic work."""
    from PySide6.QtWidgets import QLabel, QPushButton

    page = window.library_page
    assert window.stack.currentWidget() is page
    assert page._personal_only and page.scope.currentData() == "word_native"
    assert page.selected_sources() == ("word_native", "visual_native")
    lanes = []
    for lane in ("word_native", "visual_native", "unified"):
        page.scope.setCurrentIndex(page.scope.findData(lane))
        settle(lambda: not page._loading and any(
            b.isVisible() and b.isEnabled() and b.accessibleName() == "打开资料导入预览"
            for b in page.list_body.findChildren(QPushButton)
        ))
        labels = [label.text() for label in page.list_body.findChildren(QLabel) if label.isVisible()]
        assert "从导入资料开始" in labels and not page.cards
        assert not any("未就绪" in text or "无法读取" in text or "未知" in text for text in labels)
        if lane == "unified":
            assert {key: item["status"] for key, item in page._unified_version.items()} == {
                "word_native": "ok", "visual_native": "ok",
            }
        if lane != "word_native":
            capture(window, f"desk-empty-{lane}.png")
        lanes.append(lane)
    page.scope.setCurrentIndex(page.scope.findData("word_native"))
    settle(lambda: not page._loading)
    return {"lanes": lanes, "import_available": True, "empty_counts_known": True}


def _check_student_consent(window, settle, capture):
    from PySide6.QtCore import QRect
    from .desktop_workbench.student_page import NewStudentDialog

    window.navigate("student")
    page = window.student_page
    settle(lambda: not page._context_task_id)
    before = window.facade.student_profiles()
    dialog = NewStudentDialog(page)
    try:
        dialog.resize(360, 360)
        dialog.show()
        settle()
        viewport = dialog.scroll.viewport()
        for field in (dialog.grade, dialog.retention_days, dialog.consent):
            rect = QRect(field.mapTo(viewport, field.rect().topLeft()), field.size())
            assert viewport.rect().contains(rect) and field.height() >= field.minimumSizeHint().height()
        assert not dialog.create_button.isEnabled() and not dialog.consent.isChecked()
        capture(dialog, "desk-student-consent.png")
        dialog.resize(320, 320)
        settle()
        assert dialog.scroll.verticalScrollBar().maximum() > 0
        dialog.scroll.ensureWidgetVisible(dialog.consent, 0, 4)
        settle()
        box = QRect(dialog.consent.mapTo(viewport, dialog.consent.rect().topLeft()), dialog.consent.size())
        assert viewport.rect().contains(box)
        assert dialog.create_button.mapTo(dialog, dialog.create_button.rect().topLeft()).y() > dialog.scroll.geometry().bottom()
        dialog.consent.click()
        assert dialog.create_button.isEnabled()
    finally:
        dialog.reject()
        dialog.deleteLater()
    settle()
    assert window.facade.student_profiles() == before


def _workbench_checks(window, settle, capture):
    """Exercise the actual installed index and controls without a teacher profile."""
    basket = window.facade.basket()
    form = window.preparation_page._payload()
    window.navigate("home")
    home = window.home_page
    settle(lambda: not home._loading)
    home.question_query.setText("平衡常数")
    home.find_button.click()
    library = window.library_page
    settle(lambda: not library._loading)
    assert window.stack.currentWidget() is library
    assert library.query.text() == "平衡常数" and library.cards
    if library._personal_only:
        assert library.selected_sources() == ("word_native", "visual_native")
        assert library._unified_version["visual_native"]["status"] == "ok"
        assert library._unified_version["word_native"]["status"] == "ok"
    assert any(card.entry["key"] in {item["key"] for item in basket} or
               "平衡常数" in card.entry.get("excerpt", "") for card in library.cards)
    capture(window, "desk-unified-search.png")
    window.history.back.click()
    settle(lambda: not home._loading)
    assert window.stack.currentWidget() is home
    assert home.question_query.text() == "平衡常数"
    window.history.forward.click()
    settle(lambda: not library._loading)
    assert window.stack.currentWidget() is library
    assert library.query.text() == "平衡常数" and library.cards
    window.navigate("textbooks")
    shelf = window.textbook_page
    settle(lambda: not shelf._loading)
    panel = shelf._index_panel
    assert panel.index is not None and len(panel.index.books) == 5
    entries = panel.table.rowCount()
    assert entries == len(panel.index.find()) and entries > 0
    panel.query.setText("溶度积")
    settle()
    assert panel.selected() is not None and "75" in panel.detail.text() and "82" in panel.detail.text()
    capture(window, "desk-textbook-lookup.png")
    panel.reset()
    window.navigate("classroom")
    window.resize(360, 560)
    settle()
    timer = window.classroom_page.timer_panel
    timer.presets[180].click()
    assert timer.display.text() == "03:00"
    timer.start.click()
    assert timer.clock.deadline is not None
    window.history.back.click()
    assert window.stack.currentWidget() is shelf and timer.clock.deadline is not None
    window.history.forward.click()
    settle()
    timer.start.click()
    assert timer.paused and timer.clock.deadline is None
    capture(window, "desk-paused-timer.png")
    timer.face.reset.click()
    assert timer.display.text() == "03:00" and not timer.paused
    _check_student_consent(window, settle, capture)
    window.resize(1360, 900)
    settle()
    assert form == window.preparation_page._payload()
    assert basket == window.facade.basket()
    return {"textbook_entries": entries, "textbook_books": len(panel.index.books),
            "home_search": True, "page_history": True, "compact_timer": True,
            "compact_student_consent_cancelled": True, "basket_and_editor_unchanged": True}


def exercise(window, settle, capture, output):
    from datetime import datetime
    from docx import Document
    from PySide6.QtCore import QPoint, Qt
    from .desktop_workbench.main_window import ALL_ROUTES
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    prep, facade = window.preparation_page, window.facade
    for title in ("物质分类 · 新授课", "离子反应 · 课后讲评", "原电池 · 实验探究",
                  "化学反应速率 · 练习", "氧化还原反应 · 单元复习"):
        prep.topic.setText(title + "（合成演示）")
        prep.audience.setText("软件验收")
        prep.objective.setPlainText("保留材料依据，核对作答条件。仅用于软件运行验收。")
        prep.materials.setPlainText("合成演示材料：不作为真实试题或教师课程。")
        facade.create_preparation_draft(prep._payload())
    doc = Document()
    doc.add_heading("首页题篮演示（合成，非真实试卷）", 0)
    doc.add_paragraph("【例1】恒温密闭容器中，A(g) ⇌ B(g) 达到平衡时，正、逆反应速率的关系是______。")
    doc.add_paragraph("【答案】正、逆反应速率相等且不为零。")
    doc.add_paragraph("【例2】对于 A(g) ⇌ B(g)，某温度下平衡时 c(A)=0.20 mol/L，c(B)=0.60 mol/L。计算平衡常数。")
    doc.add_paragraph("【答案】K=c(B)/c(A)=3.0。")
    path = output / "首页合成题篮.docx"
    doc.save(path)
    facade.save_visual_import_batch(handout_files=(path,), source_type="教师讲义")
    rows = [r for r in facade.word_question_catalog()["items"] if r["source_name"] == path.name]
    assert len(rows) == 2
    facade.add_word_questions_to_basket([{"key": r["key"], "revision": r["revision"]} for r in rows])
    prep.topic.setText("化学平衡 · 第二课时（正在编辑演示）")
    before = deepcopy(prep._payload())
    saved = deepcopy(facade.state_store.snapshot())
    window.navigate("home"); settle(lambda: not window.home_page._loading)
    home = window.home_page
    assert len(home.records) == 5 and home.basket_count.text() == "已选 2 项"
    assert not home.diagnostics.toggle.isChecked()
    home.table.selectRow(0)
    recent = home.records[0]
    local_time = datetime.fromisoformat(recent["date"]).astimezone().strftime("%Y-%m-%d %H:%M")
    assert local_time in home.selection_detail.text()
    capture(window, "home-current.png")
    home.resume_button.click()
    assert prep._payload() == before and window.stack.currentWidget() is prep
    window.navigate("home"); settle(lambda: not home._loading)
    assert facade.state_store.snapshot() == saved
    window.resize(800, 700); settle()
    capture(window, "home-compact.png")
    window.navigate("mywork")
    page = window.my_work_page
    page.query.clear(); page.shelves.setCurrentIndex(0); page.refresh()
    settle(lambda: not page._loading)
    match = next(i for i, row in enumerate(page.records)
                 if (row["kind"], row["id"]) == (recent["kind"], recent["id"]))
    assert page.records[match]["date"] == recent["date"]
    assert local_time in page.results.item(match).data(Qt.ItemDataRole.AccessibleTextRole)
    page.results.setCurrentRow(match)
    page.results.scrollToBottom()
    settle()
    assert page._selected_record()["id"] == recent["id"]
    assert recent["title"] in page.selection_hint.text() and page.selection_hint.isVisible()
    for control in (page.open_button, page.rename_button, page.archive_button, page.backup_button):
        point = control.mapTo(page, QPoint(0, 0))
        assert control.isVisible() and 0 <= point.y() and point.y() + control.height() <= page.height()
    assert window.size().width() == 800 and window.size().height() == 700
    capture(window, "works-pinned-actions.png")
    page.results.scrollToItem(page.results.item(match))
    window.resize(1360, 900); settle()
    # These are real page views, not evidence every underlying business is complete.
    for route in ALL_ROUTES:
        window.navigate(route)
        if route == "home": settle(lambda: not home._loading)
        elif route == "mywork": settle(lambda: not page._loading)
        else: settle()
        capture(window, "desk-page-" + route + ".png")
    return {**_workbench_checks(window, settle, capture),
            "same_local_time_on_home_and_shelf": True,
            "pinned_work_title": True,
            "recent_current_five": True, "real_word_basket": True,
            "resume_preserved_editor": True, "home_did_not_write_state": True,
            "collapsed_diagnostics": True, "actions_visible_800x700": True,
            "model_calls": 0}
