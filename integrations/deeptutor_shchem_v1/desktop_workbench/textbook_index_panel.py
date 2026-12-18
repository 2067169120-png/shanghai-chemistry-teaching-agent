"""Search installed textbook metadata before opening any original PDF."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QComboBox, QFileDialog, QFrame, QHeaderView,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .studio_navigation import studio_icon


def _label(text, role="MutedLabel"):
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    return label


class TextbookIndexPanel(QFrame):
    def __init__(self, facade, tasks, parent=None):
        super().__init__(parent)
        self.facade, self.tasks = facade, tasks
        self.index = self._dialog = None
        self._results = []
        self.setObjectName("DeskPanel")
        self.setMinimumSize(0, 0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.hint = _label("五册速查", "CardTitle")
        layout.addWidget(self.hint)

        self.filters = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.query = QLineEdit()
        self.query.setPlaceholderText("查章节、图表或关键词，如“溶度积”")
        self.query.setMaxLength(160)
        self.query.setAccessibleName("搜索教材目录与节选")
        self.query.setClearButtonEnabled(True)
        self.query.setMinimumWidth(0)
        self.books = QComboBox()
        self.books.setMinimumWidth(0)
        self.books.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.books.setMinimumContentsLength(9)
        self.books.setAccessibleName("限定教材册")
        self.kind = QComboBox()
        self.kind.setAccessibleName("限定章节或节选")
        self.kind.addItem("全部类型", None)
        for kind in ("章节", "节选"):
            self.kind.addItem(kind, kind)
        self.filters.addWidget(self.query, 4)
        self.filters.addWidget(self.books, 3)
        self.filters.addWidget(self.kind)
        layout.addLayout(self.filters)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("DeskWorkTable")
        self.table.setAccessibleName("对应教材与印刷页、PDF 文件页")
        self.table.setHorizontalHeaderLabels(["章节或节选", "教材", "印刷页", "PDF 页"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for column in (1, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumSize(0, 70)
        layout.addWidget(self.table, 1)
        self.detail = _label("")
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.open_button = QPushButton("阅读对应原页")
        self.open_button.setObjectName("PrimaryAction")
        self.open_button.setIcon(studio_icon("textbooks", color="#FFFFFF"))
        self.open_button.setToolTip("核对工作区原件或已导入的同版本 PDF 后阅读")
        self.locate_button = QPushButton("选择本地 PDF…")
        self.locate_button.setObjectName("QuietButton")
        self.locate_button.setToolTip("只校验和阅读所选原件，不导入、不改动文件")
        self.actions.addWidget(self.open_button)
        self.actions.addWidget(self.locate_button)
        self.actions.addStretch(1)
        layout.addLayout(self.actions)
        self.notice = _label("仅搜索目录和节选说明。打开原页时会核对本地 PDF 版本。")
        layout.addWidget(self.notice)
        self.query.textChanged.connect(self.search)
        self.books.currentIndexChanged.connect(self.search)
        self.kind.currentIndexChanged.connect(self.search)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemActivated.connect(lambda *_: self.open_reference())
        self.open_button.clicked.connect(lambda: self.open_reference())
        self.locate_button.clicked.connect(self._locate)
        self._selection()

    def set_index(self, index):
        self.index = index
        previous = self.books.currentData()
        with QSignalBlocker(self.books):
            self.books.clear()
            self.books.addItem("全部教材", None)
            for book in index.books.values():
                self.books.addItem(book.title, book.id)
            self.books.setCurrentIndex(max(0, self.books.findData(previous)))
        self.search()

    def search(self, *_):
        if self.index is None:
            return
        old = self.selected()
        self._results = self.index.find(self.query.text(), self.books.currentData(), self.kind.currentData())
        self.hint.setText(f"五册速查    {len(self._results)} 条结果")
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            self.table.setRowCount(len(self._results))
            selected = 0
            for i, row in enumerate(self._results):
                if old and old.id == row.id:
                    selected = i
                first, last = row.first, row.last
                offset = row.book.offset
                values = (f"{row.section or '节选'}  {row.title}", row.book.title.split(" · ")[0],
                          str(first-offset) if first == last else f"{first-offset}–{last-offset}",
                          str(first) if first == last else f"{first}–{last}")
                for j, text in enumerate(values):
                    cell = QTableWidgetItem(text)
                    cell.setToolTip(f"{row.book.title}\n{row.title}\n{row.location}")
                    self.table.setItem(i, j, cell)
            if self._results:
                self.table.selectRow(selected)
                self.table.scrollToItem(self.table.item(selected, 0))
        self._selection()

    def selected(self):
        row = self.table.currentRow()
        return self._results[row] if 0 <= row < len(self._results) else None

    def _selection(self):
        row = self.selected()
        self.open_button.setEnabled(row is not None)
        self.locate_button.setEnabled(row is not None)
        if row is None:
            self.detail.setText("没有匹配项，请缩短关键词或切换到全部教材。")
            return
        title = f"{row.book.title}  ·  {row.title}\n{row.location}"
        if row.keywords:
            title += "    " + "、".join(row.keywords)
        self.detail.setText(title)

    def _locate(self):
        filename, _ = QFileDialog.getOpenFileName(self, "选择与索引匹配的教材原件", "", "PDF (*.pdf)")
        if filename:
            self.open_reference(filename)

    def open_reference(self, filename=None):
        from .textbook_source_dialog import TextbookSourceDialog

        row = self.selected()
        if not row or self._dialog is not None:
            return
        selection = {"index_id": row.id, "revision": self.index.revision, "selected_file": filename}
        dialog = TextbookSourceDialog(self.facade, selection, self, tasks=self.tasks, reading_mode="section")
        self._dialog = dialog

        def finished(_result):
            self._dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def resizeEvent(self, event):
        width = event.size().width()
        self.filters.setDirection(QBoxLayout.Direction.TopToBottom if width < 540 else QBoxLayout.Direction.LeftToRight)
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if width < 350 else QBoxLayout.Direction.LeftToRight)
        self.table.setColumnHidden(1, width < 600)
        self.table.setColumnHidden(2, width < 410)
        self.table.setColumnHidden(3, width < 330)
        super().resizeEvent(event)
