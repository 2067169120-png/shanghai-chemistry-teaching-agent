"""Browse local textbook references without changing the teaching bookshelf."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .studio_navigation import studio_icon


def _label(text, role="MutedLabel"):
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class TextbookIndexPanel(QFrame):
    def __init__(self, facade, tasks, parent=None):
        super().__init__(parent)
        self.facade, self.tasks = facade, tasks
        self.index = self._dialog = None
        self._version_dialog = None
        self._book_filter = None
        self._availability = {}
        self._results = []
        self._layout_mode = None
        self.setObjectName("DeskPanel")
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        heading = QHBoxLayout()
        self.hint = _label("五册速查", "CardTitle")
        heading.addWidget(self.hint, 1)
        self.reset_button = QPushButton("重置")
        self.reset_button.setObjectName("LinkButton")
        self.reset_button.setAccessibleName("清空关键词、册别、类型和页码")
        self.reset_button.clicked.connect(self.reset)
        heading.addWidget(self.reset_button)
        layout.addLayout(heading)

        self.filters = QGridLayout()
        layout.addLayout(self.filters)
        self.query = QLineEdit()
        self.query.setMaxLength(160)
        self.query.setAccessibleName("搜索教材目录与节选")
        self.query.setClearButtonEnabled(True)
        self.books = QComboBox()
        self.books.setAccessibleName("限定教材册")
        self.kind = QComboBox()
        self.kind.setAccessibleName("限定章节或节选")
        self.kind.addItem("全部类型", None)
        for kind in ("章节", "节选"):
            self.kind.addItem(kind, kind)
        self.page_type = QComboBox()
        self.page_type.addItem("印刷页", "printed")
        self.page_type.addItem("PDF 页", "pdf")
        self.page_type.setAccessibleName("选择按印刷页或 PDF 文件页查找")
        self.page_number = QLineEdit()
        self.page_number.setMaxLength(8)
        self.page_number.setPlaceholderText("页码")
        self.page_number.setAccessibleName("直达页码，从 1 开始")
        self.page_number.setToolTip("只查已收录的页。可同时限定教材、类型或关键词。")
        self._inputs = (self.query, self.books, self.kind, self.page_type, self.page_number)
        for control in self._inputs:
            control.setMinimumWidth(0)
            control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            if isinstance(control, QComboBox):
                # Qt reserves the arrow width in addition to the QSS padding.
                control.setStyleSheet("QComboBox { padding-right: 4px; }")
                control.currentIndexChanged.connect(self.search)
            else:
                control.textChanged.connect(self.search)
                control.returnPressed.connect(self._focus_results)

        self.table = QTableWidget(0, 4)
        self.table.setObjectName("DeskWorkTable")
        self.table.setAccessibleName("对应教材与印刷页、PDF 文件页")
        self.table.setHorizontalHeaderLabels(["章节或节选", "教材", "印刷页", "PDF 页"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.horizontalHeader().setStyleSheet("QHeaderView::section { padding: 6px 12px; }")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for column in (1, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumSize(0, 86)
        layout.addWidget(self.table, 1)
        self.detail = _label("")
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)
        version_row = QHBoxLayout()
        self.notice = _label("")
        version_row.addWidget(self.notice, 1)
        self.version_button = QPushButton("版本详情")
        self.version_button.setObjectName("LinkButton")
        self.version_button.setAccessibleName("查看索引版本、教材 SHA-256 和条目详情")
        self.version_button.clicked.connect(self._show_version)
        version_row.addWidget(self.version_button)
        layout.addLayout(version_row)
        self.actions = QHBoxLayout()
        self.open_button = QPushButton()
        self.open_button.setObjectName("PrimaryAction")
        self.open_button.setIcon(studio_icon("textbooks", color="#FFFFFF"))
        self.open_button.setAccessibleName("核对版本并阅读目标原页")
        self.locate_button = QPushButton()
        self.locate_button.setObjectName("QuietButton")
        self.locate_button.setAccessibleName("选择本地 PDF 核对版本并阅读")
        self.locate_button.setToolTip("只校验和阅读所选原件，不导入、不改动文件")
        self.actions.addWidget(self.open_button)
        self.actions.addWidget(self.locate_button)
        self.actions.addStretch(1)
        layout.addLayout(self.actions)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemActivated.connect(lambda *_: self._activate_result())
        self.open_button.clicked.connect(lambda: self.open_reference())
        self.locate_button.clicked.connect(self._locate)
        self._arrange(self.width())
        self._selection()

    def set_index(self, index, availability=None):
        if self._dialog is not None:
            self._dialog.reject()
        if self._version_dialog is not None:
            self._version_dialog.reject()
        if self.index is not None:
            self._book_filter = self.books.currentData()
        self.index = index
        if availability is None:
            availability = index.availability() if index is not None else {}
        self._availability = availability
        with QSignalBlocker(self.books):
            self.books.clear()
            self.books.addItem("全部教材", None)
            if index:
                for book in index.books.values():
                    self.books.addItem(book.title, book.id)
            self.books.setCurrentIndex(max(0, self.books.findData(self._book_filter)))
        self.search()

    def reset(self):
        with (QSignalBlocker(self.query), QSignalBlocker(self.books), QSignalBlocker(self.kind),
              QSignalBlocker(self.page_type), QSignalBlocker(self.page_number)):
            self.query.clear()
            self.page_number.clear()
            self.books.setCurrentIndex(0)
            self.kind.setCurrentIndex(0)
            self.page_type.setCurrentIndex(0)
        self.search()
        self.query.setFocus()

    def _focus_results(self):
        if self.selected() is not None:
            self.table.setFocus()

    def _activate_result(self):
        if self.open_button.isEnabled():
            self.open_button.click()
        else:
            self.locate_button.click()

    def _target_page(self):
        text = self.page_number.text().strip()
        if not text:
            return None
        return int(text) if text.isdecimal() else 0

    def _result_title(self, row):
        title = f"{row.section or '节选'}  {row.title}"
        if self.table.isColumnHidden(1) and not self.books.currentData():
            return f"{row.book.short_title}  {title}"
        return title

    def search(self, *_):
        old = self.selected()
        self._results = self.index.find(
            self.query.text(), self.books.currentData(), self.kind.currentData(),
            page=self._target_page(), numbering=self.page_type.currentData(),
        ) if self.index else []
        self.hint.setText(f"五册速查  ·  {len(self._results)} 条")
        self.books.setToolTip(self.books.currentText())
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            self.table.setRowCount(len(self._results))
            selected = 0
            for i, row in enumerate(self._results):
                if old and old.id == row.id:
                    selected = i
                first, last = row.first, row.last
                offset = row.book.offset
                values = (self._result_title(row), row.book.short_title,
                          str(first-offset) if first == last else f"{first-offset}–{last-offset}",
                          str(first) if first == last else f"{first}–{last}")
                for j, text in enumerate(values):
                    cell = QTableWidgetItem(text)
                    cell.setToolTip(f"{row.book.title}\n{row.title}\n{row.location}")
                    self.table.setItem(i, j, cell)
            if self._results:
                self.table.setCurrentCell(selected, 0)
                self.table.selectRow(selected)
                self.table.scrollToItem(self.table.item(selected, 0))
        self._selection()

    def selected(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._results) and self.table.selectionModel().isRowSelected(row):
            return self._results[row]
        return None

    def _selection(self):
        row = self.selected()
        page = self._target_page()
        state = self._availability.get(row.book.id) if row else None
        available = row is not None and state in ("个人书架有记录", "工作区有原件")
        self.open_button.setEnabled(available)
        self.open_button.setToolTip("核对原书页数和 SHA-256 后阅读" if self.open_button.isEnabled()
                                    else "可选择本地 PDF 单次核对，安装原书后请刷新")
        self.locate_button.setEnabled(row is not None)
        self.version_button.setEnabled(row is not None)
        self.version_button.setVisible(row is not None)
        if row is None:
            if not self.index:
                message = "五册索引暂不可用。"
            elif page == 0:
                message = "请输入从 1 开始的整数页码。"
            elif page is not None:
                message = "此页未收录或不符合筛选条件。"
            else:
                message = "没有匹配项，请调整筛选条件。"
            self.detail.setText(message)
            self.detail.setToolTip("")
            self.notice.setText("仅检索目录与节选")
            self.notice.setToolTip("")
            return
        target = row.pdf_page(page, self.page_type.currentData())
        location = row.location if target is None else f"直达  印刷 {target-row.book.offset} 页  ·  PDF {target} 页"
        title = f"{row.book.title}  ·  {row.title}"
        keywords = "、".join(row.keywords)
        self.detail.setToolTip(f"{title}\n{row.location}\n{keywords}".strip())
        if self.width() < 420:
            title = f"{row.book.short_title}  ·  {row.title}"
        elif keywords and self.width() > 650:
            location += "    " + keywords
        metrics = self.detail.fontMetrics()
        width = self.contentsRect().width() - self.layout().contentsMargins().left() * 2
        self.detail.setText("\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideRight, width)
                                      for line in (title, location)))
        notice = state or "原书状态待刷新"
        if self.width() >= 420:
            notice += f"  ·  SHA-256 {row.book.sha256[:12]}…"
        if self.width() >= 720:
            notice += f"  ·  索引 {self.index.batch}，仅查目录与节选"
        self.notice.setText(notice)
        self.notice.setToolTip(f"{row.book.version_label}\nSHA-256 {row.book.sha256}\n打开时核对完整文件。")

    def _show_version(self):
        row = self.selected()
        if row is None or self._version_dialog is not None:
            return
        dialog = QDialog(self)
        self._version_dialog = dialog
        dialog.setWindowTitle("五册速查 · 版本详情")
        dialog.resize(min(490, self.window().width()), min(400, self.window().height()))
        layout = QVBoxLayout(dialog)
        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setPlainText(
            f"{row.book.title}  ·  {row.book.pages} 页 PDF\n{row.book.version_label}\n"
            f"{row.section or '节选'}  {row.title}\n{row.location}\n"
            + ("关键词  " + "、".join(row.keywords) + "\n" if row.keywords else "")
            + f"\n原书 SHA-256\n{row.book.sha256}\n\n索引批次 {self.index.batch}\n{self.index.revision}\n"
            "\n打开时核对原书大小、页数和完整 SHA-256。选择本地 PDF 只供本次阅读，不会导入书架或加入备课。"
        )
        layout.addWidget(info)
        close = QPushButton("返回速查")
        close.clicked.connect(dialog.reject)
        layout.addWidget(close)
        def finished(_result):
            self._version_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _locate(self):
        row, page, numbering = self.selected(), self._target_page(), self.page_type.currentData()
        filename, _ = QFileDialog.getOpenFileName(self, "选择与索引匹配的教材原件", "", "PDF (*.pdf)")
        if (filename and row is self.selected() and page == self._target_page()
                and numbering == self.page_type.currentData()):
            self.open_reference(filename)

    def open_reference(self, filename=None):
        from .textbook_source_dialog import TextbookSourceDialog

        row = self.selected()
        if not row or self._dialog is not None or not self.isEnabled():
            return
        selection = {"index_id": row.id, "revision": self.index.revision, "selected_file": filename,
                     "reference": row, "initial_pdf_page": row.pdf_page(self._target_page(), self.page_type.currentData())}
        dialog = TextbookSourceDialog(self.facade, selection, self, tasks=self.tasks, reading_mode="section")
        self._dialog = dialog

        def finished(_result):
            self._dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _arrange(self, width):
        mode = "small" if width < 460 else "medium" if width < 760 else "wide"
        short = self.height() < 400
        if self._layout_mode == (mode, short):
            return
        self._layout_mode = (mode, short)
        small = mode == "small"
        gap = 3 if short else 5 if small else 8
        margin = 5 if short else 8 if small else 14
        self.setStyleSheet("QComboBox, QLineEdit { padding-top: 4px; padding-bottom: 4px; }" if short else "")
        self.table.setMinimumHeight(56 if short and small else 86)
        self.layout().setContentsMargins(margin, margin, margin, margin)
        self.layout().setSpacing(gap)
        self.actions.setSpacing(gap)
        self.filters.setSpacing(gap)
        self.query.setPlaceholderText("查章节、图表或关键词" if small else "查章节或图表，如“溶度积”")
        self.open_button.setText("读原页" if small else "阅读对应原页")
        self.locate_button.setText("选择 PDF…" if small else "选择本地 PDF…")
        if small:
            cells = ((0, 0, 2), (1, 0, 1), (1, 1, 1), (2, 0, 1), (2, 1, 1))
            stretches = (6, 5)
        elif mode == "medium":
            cells = ((0, 0, 2), (1, 0, 3), (1, 3, 1), (0, 2, 1), (0, 3, 1))
            stretches = (3, 2, 2, 2)
        else:
            cells = ((0, 0, 1), (0, 1, 1), (0, 2, 1), (0, 3, 1), (0, 4, 1))
            stretches = (11, 9, 5, 5, 4)
        for control in self._inputs:
            self.filters.removeWidget(control)
        for column in range(5):
            self.filters.setColumnStretch(column, stretches[column] if column < len(stretches) else 0)
            self.filters.setColumnMinimumWidth(column, 104 if column in (2, 3) and not small else 0)
        for control, (r, c, span) in zip(self._inputs, cells):
            self.filters.addWidget(control, r, c, 1, span)
        compact_rows = short and small
        self.table.setStyleSheet("QTableWidget#DeskWorkTable::item { padding: 4px 6px; }" if compact_rows
                                 else "QTableWidget#DeskWorkTable::item { padding: 9px 6px; }" if small else "")
        self.table.verticalHeader().setDefaultSectionSize(31 if compact_rows else 40 if mode == "medium" else 42)
        self.table.horizontalHeader().setVisible(not small)
        was_hidden = self.table.isColumnHidden(1)
        self.table.setColumnHidden(1, mode != "wide")
        self.table.setColumnHidden(2, small)
        self.table.setColumnHidden(3, small)
        if was_hidden != self.table.isColumnHidden(1):
            for i, row in enumerate(self._results):
                self.table.item(i, 0).setText(self._result_title(row))

    def resizeEvent(self, event):
        self._arrange(event.size().width())
        self._selection()
        super().resizeEvent(event)
