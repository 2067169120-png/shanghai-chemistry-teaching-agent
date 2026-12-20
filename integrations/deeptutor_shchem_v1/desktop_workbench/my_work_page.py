"""Search and organize local drafts and generation tasks without editing their content."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from ..desktop_work_organization import WorkOrganizationError, validate_title
from .components import CardFrame, section_title, set_status
from .local_time import local_timestamp
from .studio_navigation import studio_icon
from .studio_templates import bind_search, text_label

SHELF_LABELS = {"current": "当前作品", "archived": "已归档", "trash": "回收站"}
WORK_KINDS = (("全部作品", "全部", "all"), ("离线草稿", "草稿", "draft"), ("生成任务", "任务", "task"))


def _button(text, slot, role="Chip"):
    button = QPushButton(text)
    button.setObjectName(role)
    button.clicked.connect(slot)
    return button


class _WorkDialog(QDialog):
    """Show a full title or warning without letting its length size the window."""

    def __init__(self, parent, message, *, trash=False):
        super().__init__(parent)
        self.setWindowTitle("移入回收站" if trash else "作品详情")
        self.resize(min(480, parent.window().width()), 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(text_label("将这份作品移入回收站？" if trash else "作品详情", "CardTitle"))
        self.content = QPlainTextEdit()
        self.content.setPlainText(message)
        self.content.setReadOnly(True)
        self.content.setTabChangesFocus(True)
        self.content.setAccessibleName("待移入回收站的作品" if trash else "作品信息与提示")
        layout.addWidget(self.content, 1)
        buttons = QHBoxLayout()
        cancel = _button("取消" if trash else "关闭", self.reject, "QuietButton")
        cancel.setDefault(True)
        buttons.addWidget(cancel)
        if trash:
            layout.addWidget(text_label("原内容与文件都会保留，可从回收站还原。"))
            buttons.addWidget(_button("移入回收站", self.accept, "PrimaryAction"))
        layout.addLayout(buttons)
        cancel.setFocus()


class _WorkDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        # Let the list allocate its viewport width, even for a long unbroken title.
        size = super().sizeHint(option, index)
        size.setWidth(1)
        return size


class MyWorkPage(QWidget):
    backup_requested = Signal()
    open_requested = Signal(object)
    navigate_requested = Signal(str)
    PAGE_SIZE = 25

    def __init__(self, facade, tasks, parent=None):
        super().__init__(parent)
        self.facade, self.tasks = facade, tasks
        self.records = []
        self._loading = False
        self._epoch = 0
        self._task_id = None
        self._offset = self._total = 0
        self._mutating = False
        self._mutation_task = None
        self._notice = ""
        self._moved_to = None
        self._destination = None
        self._detail_text = ""
        self._selected_id = None
        self._focus_after_search = False
        self._focus_after_rename = False
        self._counts = {}
        self._compact = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.body = QVBoxLayout()
        outer.addLayout(self.body, 1)
        self._build_filters()
        self._build_results()
        self._build_footer()
        outer.addWidget(self.footer)
        self._selection_changed()

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        self.shelves.currentChanged.connect(self._filter)
        self.query.textChanged.connect(self._filter)
        self.kind.currentIndexChanged.connect(self._filter)
        self.order.currentIndexChanged.connect(self._filter)
        self.results.itemSelectionChanged.connect(self._selection_changed)
        self.results.itemActivated.connect(self._open)
        if hasattr(self.tasks, "task_cancelled"):
            self.tasks.task_cancelled.connect(self._task_cancelled)
        bind_search(self.query, self._focus_results)
        QShortcut(QKeySequence("F5"), self, activated=self.refresh)
        QShortcut(QKeySequence("Ctrl+G"), self, activated=self._jump)
        rename = QShortcut(QKeySequence("F2"), self.results, activated=self.rename_button.click)
        rename.setContext(Qt.ShortcutContext.WidgetShortcut)

    def _build_filters(self):
        heading = QHBoxLayout()
        heading.addWidget(section_title("我的备课"), 1)
        self.backup_button = _button("备份与恢复", self.backup_requested.emit, "QuietButton")
        heading.addWidget(self.backup_button)
        self.body.addLayout(heading)
        self.shelves = QTabBar()
        self.shelves.setAccessibleName("作品范围")
        self.shelves.setExpanding(False)
        self.shelves.setDrawBase(False)
        self.shelves.setUsesScrollButtons(False)
        for key, label in SHELF_LABELS.items():
            index = self.shelves.addTab(label)
            self.shelves.setTabData(index, key)
        self.body.addWidget(self.shelves)

        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索名称或原课题")
        self.query.setClearButtonEnabled(True)
        self.query.setAccessibleName("搜索全部历史备课")
        self.query.setToolTip("Ctrl+F 搜索作品名称或原课题，按 Enter 定位结果")
        self.reset_button = _button("重置", self._reset)
        self.reset_button.setToolTip("清空关键词，恢复全部类型和最近保存优先，保留所选范围")
        self.reset_button.setAccessibleName("重置作品搜索、类型与排序")
        self.reset_button.setEnabled(False)
        self.kind = QComboBox()
        for text, _, key in WORK_KINDS:
            self.kind.addItem(text, key)
        self.kind.setAccessibleName("作品类型")
        self.kind.setToolTip("筛选全部作品、离线草稿或生成任务")
        self.order = QComboBox()
        for text, key in (("最近保存", "newest"), ("最早保存", "oldest"), ("按名称", "title")):
            self.order.addItem(text, key)
        self.order.setAccessibleName("作品排序")
        self.order.setToolTip("按保存或更新时间排序，也可按作品名称排序")
        self.search_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        search = QHBoxLayout()
        search.addWidget(self.query, 1)
        search.addWidget(self.reset_button)
        self.search_row.addLayout(search, 1)
        filters = QHBoxLayout()
        filters.addWidget(self.kind)
        filters.addWidget(self.order)
        self.search_row.addLayout(filters)
        self.body.addLayout(self.search_row)

        row = QHBoxLayout()
        self.status = text_label("进入页面后读取本机作品。")
        row.addWidget(self.status, 1)
        self.details = _button("详情", self._show_details, "LinkButton")
        self.details.hide()
        row.addWidget(self.details)
        self.refresh_button = _button("刷新", self.refresh)
        self.refresh_button.setToolTip("重新读取本机作品  F5")
        row.addWidget(self.refresh_button)
        self.body.addLayout(row)

    def _build_results(self):
        self.results = QListWidget()
        self.results.setItemDelegate(_WorkDelegate(self.results))
        self.results.setMinimumHeight(78)
        self.results.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.results.setAccessibleName("当前页备课记录")
        self.results.setAccessibleDescription("按 Enter 或双击打开，F2 重命名，Ctrl+G 跳页。回收站作品须先还原。")
        self.results.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.body.addWidget(self.results, 1)

        self.empty_panel = CardFrame()
        empty = QVBoxLayout(self.empty_panel)
        empty.setContentsMargins(12, 10, 12, 10)
        empty.setSpacing(6)
        empty.addStretch()
        self.empty_icon = QLabel()
        self.empty_icon.setPixmap(studio_icon("draft", 40, tile="#E6F5F2").pixmap(40, 40))
        self.empty_title = text_label("", "DeskEmptyTitle")
        self.empty_label = text_label("")
        for label in (self.empty_icon, self.empty_title, self.empty_label):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.addWidget(label)
        self.empty_action = _button("", self._empty_action, "QuietButton")
        empty.addWidget(self.empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        empty.addStretch()
        self.empty_panel.hide()
        self.body.addWidget(self.empty_panel, 1)

    def _build_footer(self):
        # Only the results scroll. Paging and actions stay in reach on short windows.
        self.footer = QWidget()
        self.footer.setObjectName("WorkActionBar")
        self.footer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.foot = QVBoxLayout(self.footer)
        self.paging = QWidget()
        paging = QHBoxLayout(self.paging)
        paging.setContentsMargins(0, 0, 0, 0)
        self.previous = _button("上一页", lambda: self._page(-1))
        self.next = _button("下一页", lambda: self._page(1))
        self.page_label = _button("", self._jump, "LinkButton")
        self.page_label.setToolTip("跳到指定页  Ctrl+G")
        paging.addWidget(self.previous)
        paging.addWidget(self.page_label, 1)
        paging.addWidget(self.next)
        self.foot.addWidget(self.paging)
        self.selection_hint = text_label("", "DeskSelection")
        self.selection_hint.setWordWrap(False)
        self.selection_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.foot.addWidget(self.selection_hint)

        self.actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.management_row = QHBoxLayout()
        self.rename_button = _button("重命名", lambda: self._organize("rename"))
        self.rename_button.setToolTip("重命名作品，保留原课题和文件名  F2")
        self.archive_button = _button(
            "归档", lambda: self._organize("unarchive" if self.shelf == "archived" else "archive")
        )
        self.trash_button = _button("移入回收站", lambda: self._organize("trash"))
        self.trash_button.setToolTip("移入回收站后可以还原。草稿、图片和导出文件都会保留。")
        self.restore_button = _button("还原", lambda: self._organize("restore"))
        self.management_buttons = (self.rename_button, self.archive_button, self.trash_button, self.restore_button)
        for button in self.management_buttons:
            self.management_row.addWidget(button)
        self.actions.addLayout(self.management_row)
        primary = QHBoxLayout()
        self.resume_button = _button("继续编辑备课", lambda: self.navigate_requested.emit("preparation"), "QuietButton")
        self.resume_button.setToolTip("返回备课页，保留正在编辑的内容")
        self.open_button = _button("打开选中", self._open, "PrimaryAction")
        primary.addWidget(self.resume_button)
        primary.addWidget(self.open_button)
        self.actions.addLayout(primary)
        self.foot.addLayout(self.actions)

    @property
    def shelf(self):
        return self.shelves.tabData(self.shelves.currentIndex())

    def _update_tabs(self):
        for index, (key, label) in enumerate(SHELF_LABELS.items()):
            count = self._counts.get(key)
            full = label if count is None else f"{label}  {count}"
            if self.width() < 320:
                text = ("当前", "归档", "回收站")[index]
            elif self.width() < 430:
                text = label
            else:
                text = full
            self.shelves.setTabText(index, text)
            self.shelves.setTabToolTip(index, full)
            self.shelves.setAccessibleTabName(index, full)

    def _reset(self):
        with QSignalBlocker(self.kind), QSignalBlocker(self.order):
            self.kind.setCurrentIndex(0)
            self.order.setCurrentIndex(0)
        self.query.setFocus()
        if self.query.text():
            self.query.clear()  # Let QLineEdit also dismiss its built-in clear button.
        else:
            self._filter()

    def _filter(self, *_):
        if self._mutating:
            return
        self._epoch += 1  # A reply can arrive during the debounce interval.
        self._notice = ""
        self._moved_to = None
        self._focus_after_rename = False
        self._selected_id = None
        self._focus_after_search = False
        if self._task_id:
            previous, self._task_id = self._task_id, None
            self.tasks.cancel(previous)
        self._offset = 0
        self._counts = {}
        self._update_tabs()
        self._loading = True
        self._clear_results()
        self._status("info", "正在查找本机作品…")
        self._timer.start()

    def _clear_results(self):
        self.records = []
        self._total = 0
        self.results.clear()
        self.results.setVisible(self._loading)
        self.empty_panel.hide()
        self._selection_changed()

    def _focus_results(self):
        if self._loading:
            self._focus_after_search = True
            if self._timer.isActive():
                self.refresh()
        elif self.records:
            if not self.results.selectedItems():
                self.results.setCurrentRow(0)
            self.results.setFocus()
            self.results.scrollToItem(self.results.currentItem())
        elif self.empty_panel.isVisible():
            self.empty_action.setFocus()

    def refresh(self):
        if self._mutating or (self._loading and self._task_id is not None):
            return
        self._timer.stop()
        self._epoch += 1
        epoch = self._epoch
        self._loading = True
        self.refresh_button.setEnabled(False)
        self._selection_changed()
        self._status("info", "正在查找本机作品…")
        request = {
            "query": self.query.text().strip(), "kind": self.kind.currentData(), "order": self.order.currentData(),
            "offset": self._offset, "limit": self.PAGE_SIZE, "shelf": self.shelf,
        }
        try:
            task_id = self.tasks.submit(
                "查找历史备课", lambda: self.facade.search_preparation_work(**request),
                on_success=lambda result: self._loaded(result, epoch),
                on_failure=lambda message: self._failed(message, epoch),
            )
        except (OSError, RuntimeError):
            self._failed("未能启动作品读取，请刷新后重试。", epoch)
        else:
            if self._loading and epoch == self._epoch:
                self._task_id = task_id

    def _task_cancelled(self, task_id, _label):
        if self._loading and task_id == self._task_id:
            self._epoch += 1
            self._failed("读取已停止，请刷新后重试。")
        elif self._mutating and task_id == self._mutation_task:
            self._epoch += 1
            self._organize_failed("整理已停止，请刷新后核对作品状态。")

    def _loaded(self, result, epoch=None):
        if epoch is not None and epoch != self._epoch:
            return
        self._task_id = None
        self._loading = False
        self.refresh_button.setEnabled(True)
        self.records = result["items"]
        self._offset, self._total = result["offset"], result["total"]
        self._counts = result.get("shelf_counts", {})
        self._update_tabs()
        with QSignalBlocker(self.results):
            self.results.clear()
            for record in self.records:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, record)
                self.results.addItem(item)
                if (record["kind"], record["id"]) == self._selected_id:
                    self.results.setCurrentItem(item)
            self._format_rows()
        self.results.setVisible(bool(self.records))
        warnings = result["warnings"]
        self._show_empty(bool(warnings))
        if warnings:
            self._status("attention", f"读取不完整 · {self._total} 条", "\n".join(warnings))
        else:
            summary = f"{SHELF_LABELS[self.shelf]} · 共 {self._total} 条"
            if self._notice and (self.records or self._moved_to == self.shelf):
                summary = self._notice
            self._status("success" if self._notice else "info", summary)
        self._notice = ""
        self._moved_to = None
        self._selection_changed()
        if self.results.currentItem():
            self.results.scrollToItem(self.results.currentItem(), QAbstractItemView.ScrollHint.PositionAtCenter)
            if self._focus_after_rename and self.isVisible():
                self.results.setFocus()
        else:
            self.results.scrollToTop()
        self._focus_after_rename = False
        if self._focus_after_search and self.query.hasFocus():
            self._focus_results()
        self._focus_after_search = False

    def _format_rows(self):
        for index, record in enumerate(self.records):
            item = self.results.item(index)
            original = record.get("original_title", record["title"])
            date = local_timestamp(record["date"])
            status = record["status"]
            name = record["title"]
            source = f"\n原课题：{original}" if original != name else ""
            full = f"{name}\n{status} · {date}{source}"
            item.setToolTip("<qt>" + escape(full).replace("\n", "<br>") + "</qt>")
            item.setData(Qt.ItemDataRole.AccessibleTextRole, full)
            if self._compact:
                item.setText(f"{name}\n{status} · {date[:10]}{source}")
            else:
                item.setText(full)

    def _status(self, role, message, details=""):
        set_status(self.status, role, message)
        self._detail_text = details
        self.status.setToolTip(details)
        self._update_details()

    def _update_details(self):
        details = self._detail_text
        ready = not self._loading and not self._mutating and bool(self.results.selectedItems())
        self.details.setVisible(bool(details) or ready)
        self.details.setAccessibleName("查看提示详情" if details else "查看作品完整名称、保存时间和原课题")
        self.details.setAccessibleDescription(details)

    def _show_details(self):
        parts = [self._detail_text]
        selected = self.results.selectedItems()
        if selected:
            parts.append(selected[0].data(Qt.ItemDataRole.AccessibleTextRole))
        message = "\n\n".join(filter(None, parts))
        if message:
            dialog = _WorkDialog(self, message)
            dialog.exec()
            dialog.deleteLater()

    def _show_empty(self, incomplete=False):
        self.empty_panel.setVisible(not self.records)
        if self.records:
            return
        self._destination = None
        if incomplete:
            title, hint, action = "作品未完整读取", "请核对提示后刷新，原记录仍保留。", "重新读取"
        else:
            other = next((key for key in (self._moved_to, *SHELF_LABELS)
                          if key != self.shelf and self._counts.get(key)), None)
            if other:
                name = SHELF_LABELS[other]
                title = "此处没有匹配的作品"
                hint = f"“{name}”中有 {self._counts[other]} 条符合条件。"
                if self._moved_to == other:
                    title, hint = self._notice, "原文件保留，可切换范围查看。"
                self._destination, action = other, "查看" + name
            elif self.query.text().strip() or self.kind.currentIndex():
                title, hint, action = "没有匹配的作品", "试试原课题或其他作品类型。", "重置筛选"
                self._destination = "reset"
            elif self.shelf == "current":
                title, hint, action = "还没有保存的备课", "保存草稿后，就能在这里查找和整理。", "浏览教学模板"
                self._destination = "templates"
            elif self.shelf == "archived":
                title, hint, action = "暂无归档", "归档的作品仍可打开或移回当前。", "查看当前作品"
                self._destination = "current"
            else:
                title, hint, action = "回收站为空", "移入回收站的作品可以还原，原文件会保留。", "查看当前作品"
                self._destination = "current"
        self.empty_title.setText(title)
        self.empty_label.setText(hint)
        self.empty_action.setText(action)

    def _empty_action(self):
        if self._destination == "templates":
            self.navigate_requested.emit("templates")
        elif self._destination == "reset":
            self._reset()
        elif self._destination in SHELF_LABELS:
            self.shelves.setCurrentIndex(list(SHELF_LABELS).index(self._destination))
        else:
            self.refresh()

    def _failed(self, message, epoch=None):
        if epoch is not None and epoch != self._epoch:
            return
        self._loading = self._focus_after_search = self._focus_after_rename = False
        self._notice = ""
        self._moved_to = None
        self._selected_id = self._task_id = None
        self._counts = {}
        self._update_tabs()
        self.refresh_button.setEnabled(True)
        self._clear_results()
        self._show_empty(True)
        self._status("error", "读取失败，请刷新", message)

    def _page(self, delta):
        offset = self._offset + delta * self.PAGE_SIZE
        if self._loading or self._mutating or not 0 <= offset < self._total or not delta:
            return
        # Never display or accept the previous page's selection under a new page number.
        self._loading = True
        self._clear_results()
        self._offset = offset
        self.refresh()

    def _jump(self):
        if self._loading or self._mutating or self._total <= self.PAGE_SIZE:
            return
        current = self._offset // self.PAGE_SIZE + 1
        pages = (self._total - 1) // self.PAGE_SIZE + 1
        epoch = self._epoch
        page, accepted = QInputDialog.getInt(self, "定位作品", f"页码（1 至 {pages}）", current, 1, pages)
        if accepted and epoch == self._epoch:
            self._page(page - current)

    def _selected_record(self):
        selected = self.results.selectedItems()
        return selected[0].data(Qt.ItemDataRole.UserRole) if selected else None

    def _open(self, *_):
        record = self._selected_record()
        if record and not self._loading and not self._mutating and self.shelf != "trash":
            self.open_requested.emit(record)

    def _selection_changed(self, *_):
        record = self._selected_record()
        idle = not self._loading and not self._mutating
        # A same-page refresh leaves the list interactive. Respect a later click
        # or deselection even while that read is still in flight.
        if not self._mutating:
            self._selected_id = (record["kind"], record["id"]) if record else None
        has_rows = bool(self.records)
        ready = idle and bool(record)
        self._update_details()
        trash = self.shelf == "trash"
        archived = self.shelf == "archived"
        self.reset_button.setEnabled(not self._mutating and bool(
            self.query.text() or self.kind.currentIndex() or self.order.currentIndex()
        ))
        self.paging.setVisible(self._total > self.PAGE_SIZE)
        self.previous.setEnabled(idle and self._offset > 0 and has_rows)
        self.next.setEnabled(idle and self._offset + self.PAGE_SIZE < self._total)
        page = self._offset // self.PAGE_SIZE + 1
        pages = max(1, (self._total - 1) // self.PAGE_SIZE + 1)
        self.page_label.setText(f"{page} / {pages}")
        self.page_label.setAccessibleName(f"第 {page} 页，共 {pages} 页。跳到指定页")
        self.page_label.setEnabled(idle)
        self.open_button.setVisible(has_rows and not trash)
        self.open_button.setEnabled(ready and not trash)
        self.archive_button.setText(("移回" if self._compact else "移回当前") if archived else "归档")
        self.archive_button.setToolTip("移回当前作品" if archived else "归档后仍可打开或移回当前作品")
        target = record.get("restore_shelf", "current") if record else "current"
        self.restore_button.setText("还原到" + SHELF_LABELS.get(target, "当前作品"))
        for button in self.management_buttons:
            visible = has_rows and (button is self.restore_button) == trash
            button.setVisible(visible)
            button.setEnabled(visible and ready and record.get("manageable", False))
        if ready and not record.get("manageable", False):
            hint = "任务尚未结束，只能查看状态。"
        elif trash:
            hint = "还原后可打开，原文件保留。"
        elif ready and record.get("organization_note"):
            hint = record["organization_note"]
        else:
            hint = "Enter 打开 · F2 重命名" if self._compact else "选中后按 Enter 或双击打开，F2 重命名。归档保留原文件。"
        # The selected row can scroll out of sight while the actions remain
        # pinned. Identify the actual selection, even when keyboard focus moved.
        summary = hint
        if ready:
            row = self.results.row(self.results.selectedItems()[0]) + self._offset + 1
            prefix = f"已选第 {row} 项" if record.get("manageable", False) else "任务尚未结束"
            summary = f"{prefix} · {record['title']}"
        margins = self.foot.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        self.selection_hint.setText(self.selection_hint.fontMetrics().elidedText(
            summary, Qt.TextElideMode.ElideMiddle, max(0, available)
        ))
        self.selection_hint.setAccessibleName(summary)
        self.selection_hint.setAccessibleDescription(hint)
        tooltip = (escape(summary) + "<br>" if ready else "") + escape(hint)
        self.selection_hint.setToolTip("<qt>" + tooltip + "</qt>")
        self.selection_hint.setVisible(has_rows)

    def _ask_title(self, record):
        title, accepted = QInputDialog.getText(
            self, "重命名作品", "作品名称（1—160 字）\n原课题和文件名保持不变。",
            QLineEdit.EchoMode.Normal, record["title"]
        )
        return title if accepted else None

    def _confirm_trash(self, record):
        dialog = _WorkDialog(self, record["title"], trash=True)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return accepted

    def _organize(self, action):
        record = self._selected_record()
        if not record or self._loading or self._mutating:
            return
        if not record.get("manageable", False) or (self.shelf == "trash") != (action == "restore"):
            return
        epoch = self._epoch
        title = None
        if action == "rename":
            title = self._ask_title(record)
            if title is None:
                return
            try:
                title = validate_title(title)
            except WorkOrganizationError as exc:
                self._status("attention", "名称限1—160字", str(exc))
                return
            if title == record["title"]:
                return
        elif action == "trash" and not self._confirm_trash(record):
            return
        # Modal prompts run a nested event loop. The search or selected work
        # may have changed since the prompt was opened.
        if epoch != self._epoch or self._selected_id != (record["kind"], record["id"]):
            return
        self._mutating = True
        self._focus_after_rename = action == "rename" and self.results.hasFocus()
        self._epoch += 1
        epoch = self._epoch
        self._timer.stop()
        self._selected_id = (record["kind"], record["id"])
        for widget in (self.query, self.kind, self.order, self.shelves, self.refresh_button, self.results):
            widget.setEnabled(False)
        self._selection_changed()
        self._status("info", "正在保存整理结果…")
        request = {
            "expected_source": record["source_revision"],
            "expected_organization": record["organization_revision"],
            "title": title,
        }
        try:
            task_id = self.tasks.submit(
                "整理备课作品",
                lambda: self.facade.organize_preparation_work(record["kind"], record["id"], action, **request),
                on_success=lambda result: self._organized(result, epoch),
                on_failure=lambda message: self._organize_failed(message, epoch),
            )
        except (OSError, RuntimeError):
            self._organize_failed("未能启动整理，请刷新后重试。", epoch)
        else:
            if self._mutating and epoch == self._epoch:
                self._mutation_task = task_id

    def _release_controls(self):
        self._mutating = False
        self._mutation_task = None
        for widget in (self.query, self.kind, self.order, self.shelves, self.refresh_button, self.results):
            widget.setEnabled(True)

    def _organized(self, result, epoch):
        if epoch != self._epoch or not self._mutating:
            return
        self._release_controls()
        self._moved_to = result["shelf"]
        self._notice = {
            "rename": "已重命名", "archive": "已归档", "unarchive": "已移回当前",
            "trash": "已移入回收站", "restore": "已还原到归档" if result["shelf"] == "archived" else "已还原到当前作品",
        }[result["action"]]
        self.refresh()

    def _organize_failed(self, message, epoch=None):
        if epoch is not None and (epoch != self._epoch or not self._mutating):
            return
        self._release_controls()
        # A stale identity must be chosen explicitly again, even after refresh.
        self._selected_id = None
        self._focus_after_rename = False
        self._counts = {}
        self._update_tabs()
        self._clear_results()
        self._show_empty(True)
        self.empty_title.setText("未能保存整理结果")
        self.empty_label.setText("请刷新并重新选择作品。")
        self._status("attention", "作品已变化，请刷新" if "变化" in message else "整理失败，请刷新", message)

    def resizeEvent(self, event):
        width = event.size().width()
        self._compact = width < 500
        margin = 10 if self._compact else 20
        spacing = 5 if self._compact or event.size().height() < 550 else 10
        self.body.setContentsMargins(margin, spacing + 2, margin, spacing)
        self.body.setSpacing(spacing)
        self.foot.setContentsMargins(margin, 4 if self._compact else 6, margin, 6 if self._compact else 8)
        self.foot.setSpacing(4 if self._compact else 5)
        self.actions.setSpacing(4 if self._compact else 6)
        self.search_row.setDirection(QBoxLayout.Direction.TopToBottom if width < 540 else QBoxLayout.Direction.LeftToRight)
        self.search_row.setSpacing(spacing)
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if width < 610 else QBoxLayout.Direction.LeftToRight)
        self.management_row.setSpacing(4 if self._compact else 8)
        policy = QSizePolicy.Policy.Ignored if width < 310 else QSizePolicy.Policy.Preferred
        self.kind.setSizePolicy(policy, QSizePolicy.Policy.Fixed)
        with QSignalBlocker(self.kind):
            for index, (label, short, _) in enumerate(WORK_KINDS):
                self.kind.setItemText(index, short if width < 310 else label)
        if (event.oldSize().width() < 500) != self._compact:
            self._format_rows()
        self.empty_icon.setVisible(event.size().height() >= 510)
        self._update_tabs()
        self._selection_changed()
        super().resizeEvent(event)
