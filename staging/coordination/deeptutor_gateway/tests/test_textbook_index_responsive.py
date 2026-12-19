"""Exercise the desk's real content rectangles with entirely synthetic originals."""
import hashlib
import json
from copy import deepcopy
from shutil import copyfile
from types import SimpleNamespace

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit
from test_personal_textbook_study import book_fixture, chapter, note, pdf
from test_personal_textbook_ui import Bridge, complete
from test_personal_textbook_ui import facade_for as personal_facade
from test_textbook_asset_catalog import asset_fixture
from test_textbook_bookshelf import shelf_fixture
from test_textbook_bookshelf_ui import facade_for
from test_textbook_reading_hints import note as reading_note
from test_textbook_reading_hints import write_packet
from test_textbook_reading_preparation import write_notes
from test_textbook_reference_index import local_index
from test_textbook_section_reader import section_fixture, ui_source

from integrations.deeptutor_shchem_v1.desktop_textbook_index import (
    RESOURCE_DIR,
    IndexUnavailable,
    TextbookIndex,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_style import (
    WORKBENCH_STYLE,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.textbook_bookshelf_page import (
    TextbookBookshelfPage,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.textbook_source_dialog import (
    TextbookSourceDialog,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.typography import (
    install_ui_font,
)

__all__ = ["asset_fixture", "book_fixture", "local_index", "section_fixture", "shelf_fixture"]
SIZES = [(266, 463), (542, 523), (810, 623), (1226, 803)]


def settle(app):
    for _ in range(4):
        app.processEvents()


@pytest.fixture
def app():
    instance = QApplication.instance() or QApplication([])
    install_ui_font(instance)
    return instance


def load_page(app, facade, size=(266, 463)):
    bridge = Bridge()
    page = TextbookBookshelfPage(facade, bridge)
    page.setStyleSheet(WORKBENCH_STYLE)
    page.set_preparation_context({"topic": "合成课题", "lesson_timing": "1课时×40分钟"}, dirty=True)
    page.resize(*size)
    page.show()
    page.refresh()
    complete(bridge, "读取教材书架")
    settle(app)
    return page, bridge


@pytest.fixture
def empty_page(app, local_index, tmp_path):
    snapshot = {"volumes": [], "sections": [], "concepts": [], "assets": [], "unmapped_concept_count": 0,
                "local_books": [], "notices": ["合成测试 · 未接入旧目录"]}
    facade = SimpleNamespace(textbook_bookshelf=lambda: deepcopy(snapshot),
                             textbook_reference_index=lambda: TextbookIndex(tmp_path))
    page, bridge = load_page(app, facade)
    yield page, bridge, snapshot
    page.close()
    page.deleteLater()
    settle(app)


def assert_separate(container, *widgets):
    occupied = []
    for widget in widgets:
        rect = QRect(widget.mapTo(container, QPoint()), widget.size())
        assert widget.isVisible() and container.rect().contains(rect), (widget, rect)
        assert rect.width() >= 35 and rect.height() >= widget.fontMetrics().height()
        assert all(not rect.intersects(other) for other in occupied), (widget, rect, occupied)
        occupied.append(rect)


def test_real_content_sizes_and_resize_roundtrip_keep_inputs_and_results_usable(app, empty_page):
    page, bridge, _ = empty_page
    panel = page._index_panel
    assert panel.table.rowCount() == 78 and not page._shelf_body.isVisible()
    assert "原书未安装" in panel.notice.text()
    assert not panel.open_button.isEnabled() and panel.locate_button.isEnabled()
    panel.query.setText("溶度积")
    panel.table.selectRow(1)
    for size in (*SIZES, *reversed(SIZES)):
        page.resize(*size)
        settle(app)
        assert page.size().toTuple() == size
        assert_separate(page, page.import_button, page.index_button, page.refresh_button,
                        panel.hint, panel.reset_button, *panel._inputs, panel.table,
                        panel.detail, panel.notice, panel.version_button, panel.open_button, panel.locate_button)
        assert all(w.height() >= w.sizeHint().height() for w in panel._inputs)
        assert panel.table.viewport().height() >= 2 * panel.table.rowHeight(0)
        assert panel.table.horizontalScrollBar().maximum() == 0
        assert panel.selected().id == "q37-ksp"
        assert "75" in panel.detail.text() and "82" in panel.detail.text()
        assert not page.preparation_context_bar.isVisible()
    assert not bridge.pending


def test_index_missing_empty_shelf_retry_and_refresh_reset_stale_actions(app, empty_page, local_index):
    page, bridge, _ = empty_page
    panel = page._index_panel
    panel.query.setText("溶度积")
    panel.table.selectRow(1)
    page.refresh_button.click()
    assert not page.index_button.isEnabled() and not panel.isEnabled()
    complete(bridge, "读取教材书架")
    assert page.index_button.isChecked() and panel.selected().id == "q37-ksp"
    page.index_button.click()
    settle(app)
    assert page.shelf_notice.isVisible() and "书架还没有教材" in page.shelf_notice.text()
    assert not page.book.isVisible() and not page.personal.isVisible() and not page.splitter.isVisible()
    assert page.import_button.isEnabled() and page.preparation_context_bar.isVisible()
    page.index_button.click()
    original = (local_index / "manifest.json").read_bytes()
    panel.books.setCurrentIndex(panel.books.findData("xb1"))
    panel.version_button.click()
    version_dialog = panel._version_dialog
    assert version_dialog.isVisible()
    (local_index / "manifest.json").write_bytes(b"{}")
    page.refresh()
    complete(bridge, "读取教材书架")
    assert not page.index_button.isVisible() and not panel.isVisible()
    assert not version_dialog.isVisible() and panel._version_dialog is None
    assert panel.selected() is None and not panel.open_button.isEnabled()
    assert "五册索引" in page.shelf_notice.text()
    (local_index / "manifest.json").write_bytes(original)
    page.refresh()
    complete(bridge, "读取教材书架")
    assert panel.isVisible() and panel.table.rowCount() == 2
    assert panel.books.currentData() == "xb1"
    page.refresh()
    bridge.fail(bridge.take("读取教材书架"), "合成目录错误")
    assert page.shelf_notice.text() == "合成目录错误" and page.refresh_button.isEnabled()
    assert panel.selected() is None and not panel.locate_button.isEnabled()


def test_page_lookup_is_per_book_inside_indexed_ranges_and_composes_with_filters(empty_page):
    page, bridge, _ = empty_page
    panel = page._index_panel
    index = panel.index
    for row in index.find():
        for target in (row.first, row.last):
            assert row in index.find(book_id=row.book.id, page=target, numbering="pdf")
            assert row in index.find(book_id=row.book.id, page=target - row.book.offset, numbering="printed")
        assert row not in index.find(page=row.first - 1, numbering="pdf")
        assert row not in index.find(page=row.last + 1, numbering="pdf")
    assert not index.find(page=True) and not index.find(page=1, numbering="pdf")
    panel.query.setText("ＸＢ１ 溶度积")
    panel.page_number.setText("７５")
    assert panel.table.rowCount() == 2
    panel.kind.setCurrentIndex(panel.kind.findData("节选"))
    assert panel.selected().id == "q37-ksp"
    panel.page_type.setCurrentIndex(panel.page_type.findData("pdf"))
    assert panel.table.rowCount() == 0 and not panel.open_button.isEnabled()
    panel.page_number.setText("82")
    assert panel.selected().id == "q37-ksp"
    panel.books.setCurrentIndex(panel.books.findData("bx2"))
    assert panel.selected() is None and not panel.locate_button.isEnabled()
    for text in ("0", "-1", "页", "9999", "1.5"):
        panel.page_number.setText(text)
        assert not panel.table.rowCount() and not panel.version_button.isEnabled()
    panel.reset_button.click()
    assert panel.table.rowCount() == 78 and not bridge.pending


def test_cancelled_refresh_ignores_late_success_and_preserves_catalogue(empty_page):
    page, bridge, _ = empty_page
    panel = page._index_panel
    panel.query.setText("溶度积")
    panel.table.selectRow(1)
    page.refresh_button.click()
    pending = bridge.take("读取教材书架")
    bridge.task_cancelled.emit(pending.task_id, pending.label)
    bridge.task_finished.emit(pending.task_id)
    assert panel.isEnabled() and page.refresh_button.isEnabled() and page.index_button.isEnabled()
    bridge.succeed(pending, {"_reference_index": None})
    assert panel.isVisible() and panel.selected().id == "q37-ksp"
    page.refresh_button.click()
    complete(bridge, "读取教材书架")
    assert panel.isVisible() and panel.selected().id == "q37-ksp"


@pytest.fixture
def painted_index(local_index, tmp_path):
    """A green rectangle at the known normalized position on PDF page 82 only."""
    book = tmp_path / "synthetic.pdf"
    writer = PdfWriter()
    for page in range(1, 131):
        sheet = writer.add_blank_page(600, 800)
        if page == 82:
            stream = DecodedStreamObject()
            stream.set_data(b"0 0.7 0.25 rg 357 59 184 164 re f")
            sheet[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(book)
    digest = hashlib.sha256(book.read_bytes()).hexdigest()
    manifest = json.loads((local_index / "manifest.json").read_bytes())
    volume = next(b for b in manifest["books"] if b["id"] == "xb1")
    volume.update(sha256=digest, bytes=book.stat().st_size)
    (local_index / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    excerpts = json.loads((local_index / "excerpts.json").read_bytes())
    for row in excerpts:
        if row["book_id"] == "xb1":
            row["source_sha256"] = digest
    (local_index / "excerpts.json").write_text(json.dumps(excerpts), encoding="utf-8")
    return TextbookIndex(tmp_path), book


def open_reader(app, panel, bridge, filename=None):
    panel.open_reference(filename)
    settle(app)
    dialog = panel._dialog
    task = bridge.take("读取本节教材原页")
    bridge.succeed(task, run=True)
    settle(app)
    return dialog


def test_native_jump_and_bounded_excerpt_use_same_verified_original(app, empty_page, painted_index):
    page, bridge, _ = empty_page
    index, book = painted_index
    original = book.read_bytes()
    page.facade.textbook_index_source = index.read
    panel = page._index_panel
    panel.set_index(index)
    panel.query.setText("溶度积")
    panel.page_number.setText("78")
    QTest.keyClick(panel.page_number, Qt.Key.Key_Return)
    dialog = open_reader(app, panel, bridge, book)
    assert dialog.pages.currentData() == 85 and dialog.view.pageNavigator().currentPage() == 84
    assert dialog._source["source_sha256"] == hashlib.sha256(original).hexdigest()
    assert dialog.concept["revision"] == index.revision and dialog.pages.count() == 6
    dialog._jump(81 - 1)
    assert dialog.pages.currentData() == 85
    assert not dialog.preview.isVisible() and not dialog.current_page_crop_button.isVisible()
    dialog.reject()
    assert not dialog.buffer.isOpen() and panel._dialog is None
    panel.page_type.setCurrentIndex(panel.page_type.findData("pdf"))
    panel.page_number.setText("82")
    panel.kind.setCurrentIndex(panel.kind.findData("节选"))
    dialog = open_reader(app, panel, bridge, book)
    dialog.resize(340, 510)
    settle(app)
    assert dialog.pages.currentData() == 82 and dialog.pages.count() == 1
    assert dialog.preview.isVisible() and not dialog.view.isVisible() and not dialog.zoom.isEnabled()
    assert_separate(dialog, dialog.pages, dialog.zoom, dialog.reading_details, dialog.preview,
                    dialog.preview_button, dialog.position, dialog.status)
    image = dialog.preview.image
    for x, y in ((0.1, 0.1), (0.9, 0.9), (0.5, 0.5)):
        color = image.pixelColor(int(x * image.width()), int(y * image.height()))
        assert color.green() > 150 and color.red() < 10
    dialog.preview_button.click()
    assert dialog.view.isVisible() and dialog.zoom.isEnabled()
    assert dialog.view.pageNavigator().currentPage() == 81 and not dialog.excerpt_button.isVisible()
    dialog.reject()
    assert dialog.preview.image is None and not dialog.buffer.isOpen()
    assert book.read_bytes() == original and not bridge.pending


@pytest.mark.parametrize("mutation", [
    {"source_sha256": "0" * 64}, {"revision": "0" * 64}, {"pdf_pages": [81]},
    {"pdf_pages": [82.0]}, {"printed_pages": [75.0]}, {"section_title": "另一节"},
    {"printed_pages": [81]}, {"bbox_normalized": (0., 0., 1., 1.)},
    {"index_id": "xb1-3.4"}, {"entry_origin": "textbook_bookshelf"},
])
def test_mismatched_result_never_opens_preview_or_page(app, empty_page, painted_index, mutation):
    page, bridge, _ = empty_page
    index, book = painted_index
    panel = page._index_panel
    panel.set_index(index)
    page.facade.textbook_index_source = index.read
    panel.query.setText("q37-ksp")
    panel.open_reference(book)
    settle(app)
    dialog = panel._dialog
    task = bridge.take("读取本节教材原页")
    bridge.succeed(task, {**task.operation(), **mutation})
    assert dialog.status.isVisible() and "版本" in dialog.status.text()
    assert dialog.buffer.size() == 0 and not dialog._loaded_pages and dialog.preview.image is None
    dialog.reject()


def test_registered_reader_selection_and_preview_survive_switch_and_index_refresh(app, shelf_fixture, local_index):
    page, bridge = load_page(app, facade_for(shelf_fixture), (542, 523))
    try:
        page.book.setCurrentIndex(page.book.findData(shelf_fixture.row["volume_id"]))
        page.knowledge_list.item(0).setCheckState(Qt.CheckState.Checked)
        page._preview_reference()
        complete(bridge, "核对教材备课参考")
        page.read_button.click()
        settle(app)
        complete(bridge, "读取本节教材原页")
        reader = page._reader
        reader.next.click()
        before = (deepcopy(reader._source), reader.pages.currentData(), page.tree.currentItem(),
                  deepcopy(page._checked), deepcopy(page._reference))
        page.index_button.click()
        panel = page._index_panel
        panel.query.setText("溶度积")
        panel.table.selectRow(1)
        page.refresh_button.click()
        complete(bridge, "读取教材书架")
        assert panel.isVisible() and not page._shelf_scroll.isVisible()
        page.index_button.click()
        settle(app)
        assert page._reader is reader and page.book.count() == 5
        assert (reader._source, reader.pages.currentData(), page.tree.currentItem(),
                page._checked, page._reference) == before
        assert page.confirm_button.isEnabled() and not bridge.pending
        page.index_button.click()
        assert panel.selected().id == "q37-ksp"
    finally:
        page.close()
        page.deleteLater()
        settle(app)


def test_personal_notes_reader_and_sha_are_isolated_from_catalogue(app, book_fixture, local_index, monkeypatch):
    f = book_fixture
    note(f, chapter(f))
    directory = f.root / RESOURCE_DIR
    directory.mkdir(parents=True)
    for name in ("manifest.json", "sections.json", "excerpts.json"):
        copyfile(local_index / name, directory / name)
    page, bridge = load_page(app, personal_facade(f))
    owner = page.personal
    monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: True)
    try:
        complete(bridge, "读取个人教材章节与笔记")
        assert page.book.count() == 1 and page.book.currentData() == f.selection["source_id"]
        assert not page.index_button.isChecked() and owner.isVisible()
        owner.note_list.item(0).setCheckState(Qt.CheckState.Checked)
        owner._read(True, initial_page=3)
        settle(app)
        complete(bridge, "读取教材原页")
        reader = owner._reader
        settle(app)
        assert reader.view.viewport().height() >= 160
        assert reader.pages.height() >= reader.pages.sizeHint().height()
        owner.tabs.setCurrentIndex(owner._notes_tab)
        owner.note_text.setPlainText("草稿中的条件与用量")
        owner.note_confirmed.setChecked(True)
        before = (deepcopy(reader._source), deepcopy(owner._checked), owner._note_editor_owner,
                  owner.note_text.toPlainText(), owner.note_confirmed.isChecked())
        page.index_button.click()
        panel = page._index_panel
        assert "未安装" in panel.notice.text()
        panel.books.setCurrentIndex(panel.books.findData("xb1"))
        panel.page_number.setText("75")
        page.refresh_button.click()
        complete(bridge, "读取教材书架")
        assert panel.isVisible() and panel.books.currentData() == "xb1" and panel.page_number.text() == "75"
        page.index_button.click()
        settle(app)
        assert owner.isVisible() and owner._reader is reader and reader.pages.currentData() == 3
        assert owner.tabs.currentIndex() == owner._notes_tab
        assert (reader._source, owner._checked, owner._note_editor_owner,
                owner.note_text.toPlainText(), owner.note_confirmed.isChecked()) == before
        assert f.source.read_bytes() == f.original and not bridge.pending
        page.index_button.click()
        monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: False)
        assert not page.prepare_close()
        settle(app)
        assert owner.isVisible() and not panel.isVisible()
        assert owner.tabs.currentIndex() == owner._notes_tab
        assert owner.note_text.toPlainText() == "草稿中的条件与用量"
    finally:
        monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: True)
        page.close()
        page.deleteLater()
        settle(app)


def test_matching_personal_sha_is_a_hint_only_until_verified(app, empty_page, painted_index, tmp_path):
    page, bridge, _ = empty_page
    index, book = painted_index
    volume = index.books["xb1"]
    stored = tmp_path / (volume.sha256 + ".pdf")
    copyfile(book, stored)
    records = [{"source_sha256": volume.sha256, "source_id": "BOOK-" + volume.sha256}]
    personal = SimpleNamespace(root=tmp_path, books=lambda: records)
    assert index.availability(records)["xb1"] == "个人书架有记录"
    assert index.availability([{"source_name": volume.title}])["xb1"] == "原书未安装"
    assert index.read("q37-ksp", index.revision, personal=personal)["pdf_bytes"] == book.read_bytes()
    stored.write_bytes(stored.read_bytes().replace(b"/Producer", b"/ProducEr", 1))
    with pytest.raises(IndexUnavailable, match="版本"):
        index.read("q37-ksp", index.revision, personal=personal)
    panel = page._index_panel
    panel.set_index(index, index.availability(records))
    panel.query.setText("q37-ksp")
    panel.version_button.click()
    settle(app)
    dialog = panel.findChild(QDialog)
    text = dialog.findChild(QPlainTextEdit).toPlainText()
    assert volume.sha256 in text and volume.version_label in text and index.revision in text
    dialog.reject()
    assert not bridge.pending


def test_import_cancel_is_inert_and_saved_book_opens_once(app, empty_page, monkeypatch):
    from integrations.deeptutor_shchem_v1.desktop_workbench.textbook_import_dialog import (
        TextbookImportDialog,
    )

    page, bridge, snapshot = empty_page
    panel = page._index_panel
    panel.query.setText("溶度积")
    monkeypatch.setattr(TextbookImportDialog, "exec", lambda dialog: dialog.reject())
    page.import_button.click()
    assert not bridge.pending and panel.isVisible() and panel.table.rowCount() == 2
    sha = "d" * 64
    record = {"source_id": "BOOK-" + sha, "revision": sha, "source_name": "合成书.pdf",
              "page_count": 4, "section_count": 0, "note_count": 0, "source_sha256": sha, "study_revision": "a" * 64}

    def imported(dialog):
        snapshot["local_books"] = [record]
        dialog.imported_source_ids = [record["source_id"]]
        dialog.imported.emit()
        dialog.reject()

    monkeypatch.setattr(TextbookImportDialog, "exec", imported)
    page.import_button.click()
    complete(bridge, "读取教材书架")
    complete(bridge, "读取个人教材章节与笔记", run=False,
             value={"book": record, "sections": [], "notes": [], "study_revision": record["study_revision"]})
    settle(app)
    assert page.book.currentData() == record["source_id"] and page.personal.isVisible()
    assert not page.index_button.isChecked() and not bridge.pending
    page.index_button.click()
    assert panel.query.text() == "溶度积" and panel.table.rowCount() == 2


def test_old_catalogue_cannot_authorize_pdf_after_resource_change(painted_index, local_index):
    index, book = painted_index
    path = local_index / "manifest.json"
    data = json.loads(path.read_bytes())
    next(b for b in data["books"] if b["id"] == "xb1")["version_label"] = "合成修订版"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(IndexUnavailable, match="索引"):
        index.read("q37-ksp", index.revision, selected_file=book)
    current = TextbookIndex(index.workspace)
    assert current.revision != index.revision
    assert current.read("q37-ksp", current.revision, selected_file=book)["pdf_pages"] == [82]


def test_stale_personal_copy_falls_back_only_to_exact_workspace_original(painted_index, tmp_path):
    index, book = painted_index
    volume = index.books["xb1"]
    local = index.workspace / volume.path
    local.parent.mkdir(parents=True)
    copyfile(book, local)
    records = [{"source_sha256": volume.sha256, "source_id": "BOOK-" + volume.sha256}]
    personal = SimpleNamespace(root=tmp_path, books=lambda: records)
    cached = tmp_path / (volume.sha256 + ".pdf")
    wrong = book.read_bytes().replace(b"/Producer", b"/ProducEr", 1)
    assert len(wrong) == volume.size and hashlib.sha256(wrong).hexdigest() != volume.sha256
    for damaged in (False, True):
        if damaged:
            cached.write_bytes(wrong)
        result = index.read("q37-ksp", index.revision, personal=personal)
        assert result["source_name"] == local.name and result["pdf_bytes"] == book.read_bytes()
    with pytest.raises(IndexUnavailable, match="版本"):
        index.read("q37-ksp", index.revision, personal=personal, selected_file=cached)
    local.write_bytes(wrong)
    with pytest.raises(IndexUnavailable, match="版本"):
        index.read("q37-ksp", index.revision, personal=personal)
    assert cached.read_bytes() == local.read_bytes() == wrong


@pytest.mark.parametrize(("filename", "change"), [
    ("manifest", lambda data: data.update(schema_version=True)),
    ("sections", lambda data: data[0].update(book_id="bx2")),
    ("sections", lambda data: data[1].update(printed_start=14, pdf_start=19)),
])
def test_wrong_volume_or_ambiguous_directory_is_rejected(local_index, tmp_path, filename, change):
    path = local_index / (filename + ".json")
    data = json.loads(path.read_bytes())
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(IndexUnavailable):
        TextbookIndex(tmp_path)


def test_cancelled_source_cannot_reappear_from_late_result(app, empty_page, painted_index):
    page, bridge, _ = empty_page
    index, book = painted_index
    panel = page._index_panel
    panel.set_index(index)
    page.facade.textbook_index_source = index.read
    panel.query.setText("q37-ksp")
    panel.open_reference(book)
    settle(app)
    dialog = panel._dialog
    pending = bridge.take("读取本节教材原页")
    bridge.task_cancelled.emit(pending.task_id, pending.label)
    bridge.task_finished.emit(pending.task_id)
    bridge.succeed(pending, run=True)
    settle(app)
    assert "停止" in dialog.status.text()
    assert not dialog._loaded_pages and not dialog.buffer.isOpen() and dialog.preview.image is None
    dialog.reject()
    retry = open_reader(app, panel, bridge, book)
    assert retry.pages.currentData() == 82 and retry.preview.isVisible()
    retry.reject()


def test_short_window_keeps_filters_and_book_identity_readable(app, empty_page):
    page, _, _ = empty_page
    panel = page._index_panel
    panel.query.setText("1.1")
    for size in ((250, 384), (542, 430), (810, 623), (266, 463)):
        page.resize(*size)
        settle(app)
        assert page.size().toTuple() == size
        assert_separate(page, *panel._inputs, panel.table, panel.detail, panel.reset_button,
                        panel.version_button, panel.open_button, panel.locate_button)
        assert all(w.height() >= w.sizeHint().height() for w in panel._inputs)
        assert panel.table.viewport().height() >= panel.table.rowHeight(0)
        if size == (250, 384):
            assert panel.table.viewport().height() >= 2 * panel.table.rowHeight(0)
        assert panel.table.horizontalScrollBar().maximum() == 0
        for i, row in enumerate(panel._results):
            column = 0 if panel.table.isColumnHidden(1) else 1
            assert row.book.title.split(" · ")[0] in panel.table.item(i, column).text()


def test_note_jump_rechecks_the_selected_note_not_just_the_directory(app, shelf_fixture):
    f = shelf_fixture
    write_notes(f)
    page, bridge = load_page(app, facade_for(f))
    try:
        page.book.setCurrentIndex(page.book.findData(f.row["volume_id"]))
        page._open_note()
        settle(app)
        write_notes(f, summary="同一编号和页码，笔记内容已变化")
        complete(bridge, "读取本节教材原页")
        reader = page._reader
        assert "研读提示" in reader.status.text() and "刷新" in reader.status.text()
        assert not reader._loaded_pages and not reader.buffer.isOpen()
        assert not page._note_checked
        page.refresh()
        complete(bridge, "读取教材书架")
        page._open_note()
        settle(app)
        complete(bridge, "读取本节教材原页")
        assert page._reader.pages.currentData() == 10
        assert "笔记内容已变化" in page._reader.reading_hints.toPlainText()
    finally:
        page.close()
        page.deleteLater()
        settle(app)


def test_narrow_registered_note_and_original_have_reachable_nonoverlapping_controls(app, shelf_fixture):
    f = shelf_fixture
    write_packet(f.root, [
        reading_note(id=f"NOTE-{p}", pdf_pages=[p], printed_pages=[p-4], summary=f"研读摘要专用内容 · 同名提示第{p}页",
                     textbook_evidence={"source_sha256": f.row["source_sha256"],
                                        "pdf_pages": [p], "printed_pages": [p-4]})
        for p in (8, 10)
    ])
    page, bridge = load_page(app, facade_for(f))
    try:
        page.book.setCurrentIndex(page.book.findData(f.row["volume_id"]))
        page.tabs.setCurrentIndex(page.note_tab)
        assert page.note_list.item(0).text() != page.note_list.item(1).text()
        page.note_list.setCurrentRow(1)
        settle(app)
        for size in ((266, 463), (542, 523), (1226, 803), (266, 463)):
            page.resize(*size)
            settle(app)
            assert page._shelf_scroll.horizontalScrollBar().maximum() == 0
            tab = page.tabs.currentWidget()
            assert_separate(tab, page.note_list, page.note_button, page.note_links_button, page.note_detail)
            for control in (page.note_button, page.note_links_button):
                page._shelf_scroll.ensureWidgetVisible(control)
                settle(app)
                assert control.visibleRegion().boundingRect() == control.rect()
        page.note_button.click()
        settle(app)
        complete(bridge, "读取本节教材原页")
        settle(app)
        reader = page._reader
        assert reader.pages.currentData() == 10 and "印刷第6页" in reader.position.text()
        for control in (page.return_to_note_button, reader.pages, reader.view, reader.previous, reader.position, reader.next):
            assert control.visibleRegion().boundingRect() == control.rect()
        reader.next.click()
        assert reader.pages.currentData() == 11 and "研读摘要专用内容" not in reader.reading_hints.toPlainText()
        assert reader.pages.currentData() == 11 and "同名提示" not in reader.reading_hints.toPlainText()
        page.return_to_note_button.click()
        settle(app)
        assert page.tabs.currentIndex() == page.note_tab
        assert page.note_list.currentRow() == 1 and "同名提示第10页" in page.note_detail.toPlainText()
        assert page.note_detail.visibleRegion().boundingRect() == page.note_detail.rect()
        assert reader is page._reader and reader.pages.currentData() == 11 and not bridge.pending
        assert not page._note_checked and not page.return_to_note_button.isVisible()
    finally:
        page.close()
        page.deleteLater()
        settle(app)


def test_same_name_book_and_note_jump_preserve_exact_editor(app, book_fixture, tmp_path, monkeypatch):
    f = book_fixture
    view = note(f, chapter(f))
    note(f, view, text="第二条笔记", page=3)
    other = pdf(tmp_path / "other" / f.source.name, pages=5)
    f.workspace.commit_books(f.workspace.preview_books([other]))
    page, bridge = load_page(app, personal_facade(f))
    owner = page.personal
    monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: True)
    try:
        complete(bridge, "读取个人教材章节与笔记")
        assert page.book.count() == 2 and page.book.itemText(0) != page.book.itemText(1)
        for i in range(2):
            assert page.book.itemData(i)[5:13] in page.book.itemText(i)
        owner.tabs.setCurrentIndex(owner._notes_tab)
        owner.note_list.setCurrentRow(1)
        owner.note_list.item(1).setCheckState(Qt.CheckState.Checked)
        owner.note_text.setPlainText("第二条草稿，保留核对状态")
        owner.note_confirmed.setChecked(True)
        key, checked = owner._note_editor_owner, deepcopy(owner._checked)
        assert owner.note_page.value() == 3
        settle(app)
        scroll = owner.tabs.currentWidget()
        scroll.ensureWidgetVisible(page.note_source_button)
        page._shelf_scroll.ensureWidgetVisible(page.note_source_button)
        settle(app)
        assert page.note_source_button.visibleRegion().boundingRect() == page.note_source_button.rect()
        page.note_source_button.click()
        settle(app)
        complete(bridge, "读取教材原页")
        reader = owner._reader
        settle(app)
        assert_separate(page, page.book, page.return_to_note_button, page.import_button, page.refresh_button,
                        reader.pages, reader.view, reader.previous, reader.position, reader.next)
        for control in (page.return_to_note_button, reader.pages, reader.previous, reader.next):
            assert control.visibleRegion().boundingRect() == control.rect()
        assert reader.pages.currentData() == 3 and reader.view.pageNavigator().currentPage() == 2
        assert reader._source["source_id"] == key[0] and reader._source["section_id"] == key[2]
        reader.previous.click()
        assert reader.pages.currentData() == 2
        page.return_to_note_button.click()
        settle(app)
        assert not page.return_to_note_button.isVisible()
        assert owner.note_text.visibleRegion().boundingRect().height() >= 160
        assert owner.tabs.currentIndex() == owner._notes_tab and owner._note_editor_owner == key
        assert owner.note_text.toPlainText() == "第二条草稿，保留核对状态"
        assert owner.note_page.value() == 3 and owner.note_confirmed.isChecked()
        assert owner._checked == checked and not bridge.pending
        assert f.study.book_study(f.selection)["notes"][1]["text"] == "第二条笔记"
    finally:
        page.close()
        page.deleteLater()
        settle(app)


def test_failed_shelf_refresh_keeps_unsaved_note_visible_without_stale_actions(app, book_fixture, monkeypatch):
    f = book_fixture
    note(f, chapter(f))
    page, bridge = load_page(app, personal_facade(f))
    owner = page.personal
    monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: False)
    try:
        complete(bridge, "读取个人教材章节与笔记")
        owner.tabs.setCurrentIndex(owner._notes_tab)
        owner.note_list.setCurrentRow(0)
        owner.note_text.setPlainText("刷新失败也能找回的草稿")
        owner.note_confirmed.setChecked(True)
        key = owner._note_editor_owner
        page.refresh()
        bridge.fail(bridge.take("读取教材书架"), "合成目录故障")
        assert not page.prepare_close()
        settle(app)
        assert owner.isVisible() and owner.note_text.isVisible() and owner.note_text.visibleRegion().rectCount()
        assert owner._note_editor_owner == key and owner.note_text.toPlainText() == "刷新失败也能找回的草稿"
        assert not owner.save_note.isEnabled() and not owner.read_section_button.isEnabled()
        assert not page.note_source_button.isEnabled()
        page.refresh_button.click()
        complete(bridge, "读取教材书架")
        complete(bridge, "读取个人教材章节与笔记")
        assert owner._note_editor_owner == key and owner.note_text.toPlainText() == "刷新失败也能找回的草稿"
        assert owner.save_note.isEnabled() and page.note_source_button.isEnabled()
    finally:
        monkeypatch.setattr(owner, "_confirm_note_close", lambda _count: True)
        page.close()
        page.deleteLater()
        settle(app)


@pytest.mark.parametrize("changes", [{"pdf_pages": [1, 2, 4]}, {"printed_pages": [10, 12, 13]}])
def test_in_document_page_gaps_cannot_enable_section_reader(app, changes):
    bridge = Bridge()
    dialog = TextbookSourceDialog(object(), {"concept_id": "C1", "revision": "r"},
                                  tasks=bridge, reading_mode="section")
    try:
        dialog.show()
        settle(app)
        complete(bridge, "读取本节教材原页", run=False, value={**ui_source(), **changes})
        assert "不连续" in dialog.status.text()
        assert not dialog._loaded_pages and not dialog.pages.isEnabled() and not dialog.next.isEnabled()
        assert not dialog.buffer.isOpen() and dialog.buffer.size() == 0
    finally:
        dialog.reject()
        dialog.deleteLater()
        settle(app)
