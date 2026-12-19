"""Explicit new/open entry for saved papers, using the existing mixed editor."""
from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .assembly_page import MixedPaperPanel, _label
from .components import page_scroll
from .paper_composer import PaperComposerModel
from .studio_navigation import studio_icon


class _EditorNavigation(QHBoxLayout):
    """Keep navigation, deferred scrolling and resize handling local to one editor."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.viewport = panel.scroll.viewport()
        self._list_minimum = panel.sections.minimumHeight()
        self._list_maximum = panel.sections.maximumHeight()
        self.setSpacing(4)
        self.order_jump = QPushButton("题序")
        self.preview_jump = QPushButton("预览区")
        for button, tip in (
            (self.order_jump, "定位到题序和上移、下移操作"),
            (self.preview_jump, "定位到预览与导出操作"),
        ):
            button.setObjectName("QuietButton")
            button.setAccessibleName(tip)
            button.setToolTip(tip)
            self.addWidget(button)
        panel.layout().removeWidget(panel.back_button)
        self.addWidget(panel.back_button)
        panel.layout().addLayout(self)
        self.viewport.installEventFilter(self)
        self._fit_list()

        # Moving a section rebuilds the list and may wrap the save message.
        # Wait for the new viewport before locating the selected item.
        self._order_timer = QTimer(self)
        self._order_timer.setSingleShot(True)
        self._order_timer.timeout.connect(self._show_order)
        for button in (self.order_jump, panel.up_button, panel.down_button, panel.remove_button):
            button.clicked.connect(self._queue_order)
        self.preview_jump.clicked.connect(self._show_preview)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.viewport:
            self._fit_list()
        return super().eventFilter(watched, event)

    def _fit_list(self):
        # QListWidget's preferred height can exceed its minimum. Bound both
        # so the list and the action row fit together in the outer viewport.
        panel = self.panel
        spacing = panel.scroll.widget().layout().spacing()
        available = self.viewport.height() - panel.up_button.sizeHint().height() - 2 * spacing
        height = max(3 * panel.sections.fontMetrics().lineSpacing(), available)
        panel.sections.setMinimumHeight(min(self._list_minimum, height))
        panel.sections.setMaximumHeight(min(self._list_maximum, height))

    def _queue_order(self):
        self._order_timer.start(0)

    def _show_order(self):
        sections = self.panel.sections
        if sections.currentItem() is not None:
            sections.scrollToItem(sections.currentItem(), QAbstractItemView.ScrollHint.PositionAtTop)
        self._show_group(sections, self.panel.up_button)

    def _show_preview(self):
        self._order_timer.stop()
        self._show_group(self.panel.preview_button, self.panel.export_button)

    def _show_group(self, first, last):
        scroll = self.panel.scroll
        top = first.mapTo(scroll.widget(), first.rect().topLeft()).y()
        bottom = last.mapTo(scroll.widget(), last.rect().bottomLeft()).y() + 1
        height = self.viewport.height()
        # Center the group when possible. At very short heights prioritize
        # the actual move buttons over the top edge of the scrolling list.
        scroll.verticalScrollBar().setValue(max(bottom - height, (top + bottom - height) // 2))


class IndependentPaperWorkspace(QWidget):
    preparation_requested = Signal(dict)
    choose_questions_requested = Signal()

    def __init__(self, facade, tasks, parent=None, *, panel_type=MixedPaperPanel):
        super().__init__(parent)
        self.facade, self.tasks, self.panel_type = facade, tasks, panel_type
        self.library = facade.independent_paper_library()
        self._mixed_panel = None
        self._navigation = None
        self._busy = False
        self._open_task = None
        self._retry_selection = None
        self._list_failed = False
        self._closed = False
        self._epoch = 0
        self._basket_count = None
        self._versions_dialog = None
        self._reopen_notice = None
        cancellation = getattr(tasks, "task_cancelled", None)
        if hasattr(cancellation, "connect"):
            cancellation.connect(self._cancelled)
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(9)
        self.welcome = _label("组卷与续编", "PageTitle")
        layout.addWidget(self.welcome)
        self.scope_label = _label("公共题篮与当前卷分别保存。", "MutedLabel")
        self.scope_label.setAccessibleName("公共题篮与独立当前卷范围")
        scope = QHBoxLayout()
        scope.addWidget(self.scope_label, 1)
        layout.addLayout(scope)
        self.selection = selection = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.saved_papers = QComboBox()
        self.saved_papers.setMinimumWidth(0)
        self.saved_papers.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.saved_papers.setMinimumContentsLength(3)
        self.saved_papers.setAccessibleName("选择已保存的独立卷或旧稿")
        self.saved_papers.currentTextChanged.connect(self.saved_papers.setToolTip)
        selection.addWidget(self.saved_papers, 1)
        self.refresh_button = QPushButton("重读列表")
        self.refresh_button.setObjectName("QuietButton")
        self.refresh_button.setIcon(studio_icon("refresh"))
        self.refresh_button.setAccessibleName("重新读取保存卷列表和公共题篮")
        self.refresh_button.setToolTip("重新读取保存卷列表和公共题篮")
        self.refresh_button.clicked.connect(self.refresh)
        selection.addWidget(self.refresh_button)
        layout.addLayout(selection)
        self.actions = actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.open_button = QPushButton("继续所选卷")
        self.open_button.setObjectName("QuietButton")
        self.new_button = QPushButton("从题篮新建")
        self.new_button.setObjectName("PrimaryAction")
        self.open_button.setAccessibleName("继续所选保存卷；旧稿会保留并另存独立卷")
        self.open_button.setToolTip("打开所选保存卷，旧稿会保留并另存为独立卷")
        self.new_button.setAccessibleName("按公共题篮顺序新建独立卷，保留已有卷")
        self.open_button.clicked.connect(self._open)
        self.new_button.clicked.connect(lambda: self._create())
        actions.addWidget(self.open_button, 1)
        actions.addWidget(self.new_button, 1)
        self.choose_button = QPushButton("去题库选题")
        self.choose_button.setIcon(studio_icon("library"))
        self.choose_button.setObjectName("QuietButton")
        self.choose_button.setAccessibleName("前往题库选择题目，保留当前试卷")
        self.choose_button.clicked.connect(self.choose_questions_requested.emit)
        actions.addWidget(self.choose_button)
        layout.addLayout(actions)
        self.versions_button = QPushButton("查看当前卷替题版本")
        self.versions_button.setAccessibleName("读取并核验恢复当前保存卷的完整来源版本")
        self.versions_button.clicked.connect(self._open_replacement_versions)
        self.versions_button.setAutoDefault(False)
        scope.addWidget(self.versions_button)
        self.versions_button.setObjectName("QuietButton")
        self.empty_panel = QFrame()
        self.empty_panel.setObjectName("StartPanel")
        self.intro = intro = QVBoxLayout(self.empty_panel)
        intro.setContentsMargins(20, 20, 20, 20)
        intro.setSpacing(10)
        self.intro_icon = icon = _label("")
        icon.setFixedSize(48, 48)
        icon.setPixmap(studio_icon("paper", 48, tile="#E4EEFD", color="#345FA2").pixmap(48, 48))
        intro.addWidget(icon)
        self.start_title = _label("先选题，再组卷", "StartTitle")
        intro.addWidget(self.start_title)
        self.empty = _label("", "MutedLabel")
        intro.addWidget(self.empty)
        intro_body = QWidget()
        intro_layout = QVBoxLayout(intro_body)
        intro_layout.setContentsMargins(0, 0, 0, 0)
        intro_layout.addWidget(self.empty_panel)
        intro_layout.addStretch(1)
        self.intro_scroll = page_scroll(intro_body)
        self.intro_scroll.setAccessibleName("组卷与续编说明")
        layout.addWidget(self.intro_scroll, 1)
        self.status = _label("", "MutedLabel")
        self.status.hide()
        layout.addWidget(self.status)
        self.saved_papers.currentIndexChanged.connect(self._scope)
        for button in (self.open_button, self.new_button, self.refresh_button):
            button.setAutoDefault(False)
        self.refresh()

    def minimumSizeHint(self):
        return QSize(0, 0)

    def _message(self, text):
        if self._mixed_panel is not None:
            self._mixed_panel.status.setText(text)
        else:
            self.status.setText(text)
            self.status.setVisible(bool(text))

    def refresh(self, *_args, selected=None):
        selected = selected or self.saved_papers.currentData() or self._retry_selection
        try:
            rows = self.library.list()
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            self._list_failed = True
            self._retry_selection = selected
            self.saved_papers.clear()
            self.saved_papers.addItem("列表待重读", None)
            self.update_basket_count()
            return
        self._list_failed = False
        self._retry_selection = None
        with QSignalBlocker(self.saved_papers):
            self.saved_papers.clear()
            self.saved_papers.addItem("选择保存卷…" if rows else "暂无保存卷", None)
            for row in rows:
                kind = "旧稿·继续时另存" if row["legacy"] else "保存卷"
                count = f" · {row['count']} 段" if row["count"] is not None else ""
                title = f"{row['title']}{count} · {kind}"
                self.saved_papers.addItem(title, row["id"])
                self.saved_papers.setItemData(self.saved_papers.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
            if selected:
                self.saved_papers.setCurrentIndex(max(0, self.saved_papers.findData(selected)))
        self.saved_papers.setToolTip(self.saved_papers.currentText())
        self.update_basket_count()

    def _scope(self, *_args):
        basket = "公共题篮待核对" if self._basket_count is None else f"公共题篮 {self._basket_count} 项"
        if self._mixed_panel is None:
            text = basket + " · 尚未打开当前卷"
            if self.saved_papers.currentData() is not None:
                self.start_title.setText("继续编辑所选卷")
                self.empty.setText(self.saved_papers.currentText() + "\n打开时会核对完整来源。公共题篮的变化不会改动保存卷。")
            elif self._basket_count is None:
                self.start_title.setText("暂时无法读取题篮")
                self.empty.setText("可重读列表，或选择保存卷继续编辑。已有试卷和题篮记录保留。")
            elif self._basket_count:
                self.start_title.setText("可以开始组卷了")
                self.empty.setText("按题篮顺序新建独立试卷。随后可调序、替题、设分，并预览学生版和教师版。")
            else:
                self.start_title.setText("先选题，再组卷")
                self.empty.setText("在题库打开题面，加入选题篮，再回这里从题篮新建。已有试卷可从上方列表继续。")
        else:
            panel = self._mixed_panel
            current = "待核对" if panel._restore_failed else f"{len(panel.model.order)} 段"
            text = f"{basket} · 当前卷 {current}\n此卷独立保存，题篮变化不会增删本卷。"
            if self.width() < 480:
                short = "题篮待核对" if self._basket_count is None else f"题篮 {self._basket_count} 项"
                text = f"{short} · 本卷 {current}\n本卷独立保存"
        if self._list_failed:
            text += "\n保存卷列表暂不可用，请重读。"
        self.scope_label.setText(text)
        self._actions()

    def _actions(self, *_args):
        panel = self._mixed_panel
        idle = not self._busy and not self._closed and (panel is None or not (panel._busy or panel._saving))
        self.open_button.setEnabled(idle and self.saved_papers.currentData() is not None)
        self.new_button.setEnabled(idle and bool(self._basket_count))
        self.choose_button.setEnabled(idle)
        self.versions_button.setVisible(self._mixed_panel is not None)
        self.refresh_button.setEnabled(idle)
        self.saved_papers.setEnabled(idle and self.saved_papers.count() > 1)
        self.versions_button.setEnabled(idle and panel is not None
            and bool(getattr(panel.facade, "paper_id", None))
            and not panel._restore_failed
            and callable(getattr(self.facade, "list_question_replacement_versions", None)))

    def _cancelled(self, task_id, *_):
        if self._closed or task_id != self._open_task or not self._busy:
            return
        self._epoch += 1
        self._open_task = self._reopen_notice = None
        self._busy = False
        self.refresh()
        self._message("已停止打开试卷。请核对保存卷列表后再继续。")

    def _run(self, operation, *, preview=False, replacement_result=None):
        if self._busy or self._closed:
            return
        if not self.prepare_leave():
            return
        self._reopen_notice = deepcopy(replacement_result) if replacement_result is not None else None
        self._busy = True
        self._epoch += 1
        epoch = self._epoch
        self._actions()
        self._message("正在核对保存卷的完整来源…")

        def ready(session):
            if self._closed or epoch != self._epoch:
                return
            self._open_task = None
            self._busy = False
            old = self._mixed_panel
            if old is not None:
                if not old.prepare_leave() or not old.close():
                    self._actions()
                    return
                self.layout().removeWidget(old)
                old.deleteLater()
            panel = self.panel_type(session, self.tasks, PaperComposerModel(), self)
            self._mixed_panel = panel
            self.layout().addWidget(panel, 1)
            self._fit_editor(panel)
            panel.load_finished.connect(lambda success: self._loaded(panel, success, preview))
            panel.scope_changed.connect(self._scope)
            panel.draft_saved.connect(lambda: self._saved_label(panel))
            panel.replacement_saved.connect(lambda result: self._reopen_replacement(panel, result))
            panel.action_state_changed.connect(self._actions)
            panel.load()
            self.refresh(selected=session.paper_id)

        def failed(message):
            if self._closed or epoch != self._epoch:
                return
            self._open_task = None
            self._busy = False
            self._reopen_notice = None
            self._message(str(message) or "保存卷未能打开，旧稿保留；请重新读取。")
            self.refresh()

        try:
            def execute():
                from ..desktop_facade import DesktopFacadeError
                from ..desktop_state import DesktopStateError
                try:
                    return operation()
                except DesktopStateError as exc:
                    raise DesktopFacadeError("independent_paper_blocked", str(exc)) from exc
            task = self.tasks.submit("打开独立当前卷", execute, on_success=ready, on_failure=failed)
            if self._busy and self._epoch == epoch:
                self._open_task = task
        except (OSError, RuntimeError, ValueError, TypeError):
            failed("打开任务未能启动，请重读保存卷列表后再试。")

    def _loaded(self, panel, success, preview):
        if panel is not self._mixed_panel or self._closed:
            return
        self._scope()
        if success and self._reopen_notice is not None:
            result = self._reopen_notice
            self._reopen_notice = None
            if result.get("paper_id") == panel.facade.paper_id:
                if result.get("new_key") in panel.model.order:
                    panel.sections.setCurrentRow(panel.model.order.index(result["new_key"]))
                panel.status.setText("已重开保存后的完整来源版本；请核对本次配分并重新查看完整学生版与教师版。旧预览确认已失效。")
        elif not success:
            self._reopen_notice = None
        if success and preview:
            panel._preview_request()

    def _saved_label(self, panel):
        """Update only the committed row, preserving selection and edit position."""
        if panel is not self._mixed_panel or panel._draft_session.current is None:
            return
        payload = panel._draft_session.current.record["payload"]
        index = self.saved_papers.findData(panel.facade.paper_id)
        if index >= 0:
            title = f"{payload['settings_ui'].get('title') or '未命名卷'} · {len(payload['order'])} 段 · 保存卷"
            self.saved_papers.setItemText(index, title)
            self.saved_papers.setItemData(index, title, Qt.ItemDataRole.ToolTipRole)

    def _create(self, *, preview=False):
        self._run(self.library.create, preview=preview)

    def _open(self):
        identity = self.saved_papers.currentData()
        if identity is None:
            return
        from ..desktop_independent_paper import PREFIX
        self._run(lambda: self.library.open(identity) if identity.startswith(PREFIX)
                  else self.library.create(legacy_id=identity))

    def _reopen_replacement(self, panel, result):
        if panel is not self._mixed_panel or self._closed:
            return
        identity = panel.facade.paper_id
        self._run(lambda: self.library.open(identity),
                  replacement_result={**dict(result), "paper_id": identity})

    def _open_replacement_versions(self):
        panel = self._mixed_panel
        if (panel is None or self._busy or self._closed or panel._busy
                or not panel.prepare_leave() or panel._restore_failed):
            return
        from .question_replacement_dialog import QuestionReplacementVersionsDialog
        dialog = QuestionReplacementVersionsDialog(self.facade, self.tasks, panel.facade.paper_id, self)
        self._versions_dialog = dialog
        dialog.saved.connect(lambda result: self._version_restored(panel, result))
        dialog.save_unconfirmed.connect(panel._replacement_unconfirmed)
        dialog.finished.connect(lambda _result: self._versions_closed(dialog))
        dialog.open()

    def _versions_closed(self, dialog):
        if self._versions_dialog is dialog:
            self._versions_dialog = None
        self._actions()
        dialog.deleteLater()

    def _version_restored(self, panel, result):
        if panel is self._mixed_panel:
            panel._replacement_committed(result)

    def update_basket_count(self, _count=None):
        # Basket navigation never reloads or rebuilds an already opened paper.
        try:
            self._basket_count = len(self.facade.basket())
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            self._basket_count = None
        self._scope()

    def _fit_editor(self, panel):
        # A host can attach an existing editor with uncommitted input. Install
        # navigation on its first layout as well, without reloading the draft.
        if self._navigation is None or self._navigation.panel is not panel:
            self._navigation = _EditorNavigation(panel)
            self.order_jump = self._navigation.order_jump
            self.preview_jump = self._navigation.preview_jump
            self.intro_scroll.hide()
            self.welcome.hide()
            self.status.hide()
        # The shared editor owns its scrolling body and its fixed save row.
        # Shorten only the labels in this workspace. Keep the same slots,
        # source checks, history and keyboard shortcuts at every width.
        compact = self.width() < 360
        self.order_jump.setText("题序" if compact else "定位题序")
        self.preview_jump.setText("预览区" if compact else "预览与导出区")
        for button, short, full in (
            (panel.save_button, "保存", "保存当前卷"),
            (panel.undo_button, "撤销", "撤销上一步"),
            (panel.redo_button, "重做", "重做上一步"),
            (panel.remove_button, "移除", "从本卷移除"),
            (panel.replace_button, "替换所选完整段", "按明确目标替换所选完整段"),
            (panel.preview_button, "预览学生版与教师版", "查看完整学生版与教师版"),
            (panel.export_button, "导出两版 DOCX、PDF", "导出学生与教师版 DOCX、PDF"),
        ):
            if button is None:  # Shared editors without a dedicated save action.
                continue
            button.setText(short if compact else full)
            if not button.toolTip():
                button.setToolTip(full)
        panel.scroll.widget().layout().setContentsMargins(*((2, 4, 2, 4) if compact else (9, 9, 9, 9)))

    def resizeEvent(self, event):
        narrow = event.size().width() < 480
        self.open_button.setText("打开" if narrow else "继续所选卷")
        self.new_button.setText("题篮新建" if narrow else "从题篮新建")
        self.choose_button.setText("选题" if narrow else "去题库选题")
        self.choose_button.setIcon(QIcon() if narrow else studio_icon("library"))
        self.refresh_button.setText("重读" if narrow else "重读列表")
        self.versions_button.setText("替题版本" if narrow else "查看当前卷替题版本")
        self.actions.setSpacing(4 if narrow else 9)
        self.actions.setStretch(1, 2 if narrow else 1)
        self.layout().setSpacing(6 if narrow else 9)
        self.layout().setContentsMargins(*((8, 6, 8, 6) if narrow else (18, 14, 18, 10)))
        self.intro_icon.setVisible(not narrow)
        self.intro.setContentsMargins(*((12, 12, 12, 12) if narrow else (20, 20, 20, 20)))
        if self._mixed_panel is not None:
            self._fit_editor(self._mixed_panel)
            self._scope()
        super().resizeEvent(event)

    def request_layout_preview(self):
        # This entry comes from the explicitly named public-basket preview.
        # It creates a new paper instead of resetting an existing paper order.
        self._create(preview=True)

    def request_current_details(self):
        if self._mixed_panel is None:
            self._message("请先选择保存卷继续，或从题篮新建，再查看当前卷细目。")
        else:
            self._mixed_panel._open_details()

    def prepare_leave(self):
        if self._versions_dialog is not None:
            if self._versions_dialog._busy:
                self._message("正在核验来源版本，请等待结果后再离开当前卷。")
                return False
            self._versions_dialog.reject()
        return self._mixed_panel is None or self._mixed_panel.prepare_leave()

    def closeEvent(self, event):
        if not self.prepare_leave() or (self._mixed_panel is not None and not self._mixed_panel.close()):
            event.ignore()
            return
        self._closed = True
        self._epoch += 1
        if self._open_task:
            self.tasks.cancel(self._open_task)
        super().closeEvent(event)
