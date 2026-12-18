"""Explicit new/open entry for saved papers, using the existing mixed editor."""
from __future__ import annotations
from copy import deepcopy

from PySide6.QtCore import Signal, QSize
from PySide6.QtWidgets import QBoxLayout, QComboBox, QFrame, QPushButton, QVBoxLayout, QWidget

from .assembly_page import MixedPaperPanel, _label
from .paper_composer import PaperComposerModel
from .studio_navigation import studio_icon


class IndependentPaperWorkspace(QWidget):
    preparation_requested = Signal(dict)
    choose_questions_requested = Signal()

    def __init__(self, facade, tasks, parent=None, *, panel_type=MixedPaperPanel):
        super().__init__(parent)
        self.facade, self.tasks, self.panel_type = facade, tasks, panel_type
        self.library = facade.independent_paper_library()
        self._mixed_panel = None
        self._busy = False
        self._closed = False
        self._epoch = 0
        self._basket_count = None
        self._versions_dialog = None
        self._reopen_notice = None
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(9)
        self.welcome = _label("组卷与续编", "PageTitle")
        layout.addWidget(self.welcome)
        self.scope_label = _label("公共题篮与当前卷分别保存。", "MutedLabel")
        self.scope_label.setAccessibleName("公共题篮与独立当前卷范围")
        layout.addWidget(self.scope_label)
        self.selection = selection = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.saved_papers = QComboBox()
        self.saved_papers.setMinimumWidth(0)
        self.saved_papers.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.saved_papers.setMinimumContentsLength(3)
        self.saved_papers.setAccessibleName("选择已保存的独立卷或旧稿")
        selection.addWidget(self.saved_papers, 1)
        self.refresh_button = QPushButton("重读列表")
        self.refresh_button.setObjectName("QuietButton")
        self.refresh_button.setIcon(studio_icon("refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        selection.addWidget(self.refresh_button)
        layout.addLayout(selection)
        self.actions = actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.open_button = QPushButton("继续所选卷")
        self.open_button.setObjectName("QuietButton")
        self.new_button = QPushButton("从题篮新建")
        self.new_button.setObjectName("PrimaryAction")
        self.open_button.setAccessibleName("继续所选保存卷；旧稿会保留并另存独立卷")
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
        layout.addWidget(self.versions_button)
        self.versions_button.setObjectName("QuietButton")
        self.empty_panel = QFrame()
        self.empty_panel.setObjectName("StartPanel")
        intro = QVBoxLayout(self.empty_panel)
        intro.setContentsMargins(20, 20, 20, 20)
        intro.setSpacing(10)
        icon = _label("")
        icon.setFixedSize(48, 48)
        icon.setPixmap(studio_icon("paper", 48, tile="#E4EEFD", color="#345FA2").pixmap(48, 48))
        intro.addWidget(icon)
        self.start_title = _label("先选题，再组卷", "StartTitle")
        intro.addWidget(self.start_title)
        self.empty = _label("", "MutedLabel")
        intro.addWidget(self.empty)
        layout.addWidget(self.empty_panel)
        self._spacer = QWidget()
        layout.addWidget(self._spacer, 1)
        self.status = _label("尚未打开当前卷。", "MutedLabel")
        layout.addWidget(self.status)
        self.saved_papers.currentIndexChanged.connect(self._actions)
        for button in (self.open_button, self.new_button, self.refresh_button):
            button.setAutoDefault(False)
        self.refresh()

    def minimumSizeHint(self):
        return QSize(0, 0)

    def _message(self, text):
        (self._mixed_panel.status if self._mixed_panel is not None else self.status).setText(text)

    def refresh(self, *_args, selected=None):
        selected = selected or self.saved_papers.currentData()
        try:
            rows = self.library.list()
        except Exception:
            self.saved_papers.clear()
            self.update_basket_count()
            self._message("保存卷列表暂不能读取，原记录保留；请重读列表。")
            return
        self.saved_papers.blockSignals(True)
        self.saved_papers.clear()
        self.saved_papers.addItem("选择保存卷…", None)
        for row in rows:
            kind = "旧稿·继续时另存" if row["legacy"] else "保存卷"
            count = f" · {row['count']} 段" if row["count"] is not None else ""
            self.saved_papers.addItem(f"{row['title']}{count} · {kind}", row["id"])
        if selected:
            self.saved_papers.setCurrentIndex(max(0, self.saved_papers.findData(selected)))
        self.saved_papers.blockSignals(False)
        self.update_basket_count()

    def _scope(self):
        basket = "公共题篮待核对" if self._basket_count is None else f"公共题篮 {self._basket_count} 项"
        if self._mixed_panel is None:
            text = basket + " · 尚未打开当前卷"
            if self._basket_count is None:
                self.start_title.setText("暂时无法读取题篮")
                self.empty.setText("可重读列表，或选择保存卷继续编辑。已有试卷和题篮记录保留。")
            elif self._basket_count:
                self.start_title.setText("可以开始组卷了")
                self.empty.setText("点击“从题篮新建”，按当前顺序生成独立试卷。随后可调序、替题、设分，并预览学生版和教师版。")
            else:
                self.start_title.setText("先选题，再组卷")
                self.empty.setText("在题库中打开题面，加入选题篮。回到这里点击“从题篮新建”，即可编辑试卷。已有试卷可从上方列表继续。")
        else:
            panel = self._mixed_panel
            current = "待核对" if panel._restore_failed else f"{len(panel.model.order)} 段"
            text = f"{basket} · 当前卷 {current}\n此卷独立保存，题篮变化不会增删本卷。"
        self.scope_label.setText(text)
        self._actions()

    def _actions(self, *_args):
        idle = not self._busy and not self._closed
        self.open_button.setEnabled(idle and self.saved_papers.currentData() is not None)
        self.new_button.setEnabled(idle and bool(self._basket_count))
        self.choose_button.setEnabled(idle)
        self.versions_button.setVisible(self._mixed_panel is not None)
        self.refresh_button.setEnabled(idle)
        self.saved_papers.setEnabled(idle)
        self.versions_button.setEnabled(idle and self._mixed_panel is not None
            and bool(getattr(self._mixed_panel.facade, "paper_id", None))
            and not self._mixed_panel._busy and not self._mixed_panel._saving
            and not self._mixed_panel._restore_failed
            and callable(getattr(self.facade, "list_question_replacement_versions", None)))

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
            self.empty_panel.hide()
            self._spacer.hide()
            self.welcome.hide()
            self.status.hide()
            panel.load_finished.connect(lambda success: self._loaded(panel, success, preview))
            panel.scope_changed.connect(self._scope)
            panel.draft_saved.connect(lambda: self._saved_label(panel))
            panel.replacement_saved.connect(lambda result: self._reopen_replacement(panel, result))
            panel.action_state_changed.connect(self._actions)
            panel.title.editingFinished.connect(lambda: self.refresh(selected=session.paper_id))
            panel.load()
            self.refresh(selected=session.paper_id)

        def failed(message):
            if self._closed or epoch != self._epoch:
                return
            self._busy = False
            self._reopen_notice = None
            self._message(str(message) or "保存卷未能打开，旧稿保留；请重新读取。")
            self.refresh()

        try:
            def execute():
                from ..desktop_state import DesktopStateError
                from ..desktop_facade import DesktopFacadeError
                try:
                    return operation()
                except DesktopStateError as exc:
                    raise DesktopFacadeError("independent_paper_blocked", str(exc)) from exc
            self.tasks.submit("打开独立当前卷", execute, on_success=ready, on_failure=failed)
        except Exception as exc:
            failed(str(exc))

    def _loaded(self, panel, success, preview):
        if panel is not self._mixed_panel or self._closed:
            return
        self._scope()
        self._actions()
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
            self.saved_papers.setItemText(index,
                f"{payload['settings_ui'].get('title') or '未命名卷'} · {len(payload['order'])} 段 · 保存卷")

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
        except Exception:
            self._basket_count = None
            self._message("公共题篮暂不能读取；当前卷保留。可继续从保存卷核对来源。")
        self._scope()

    def resizeEvent(self, event):
        narrow = event.size().width() < 450
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.selection.setDirection(QBoxLayout.Direction.TopToBottom if event.size().width() < 340
                                    else QBoxLayout.Direction.LeftToRight)
        self.layout().setContentsMargins(*((8, 6, 8, 6) if narrow else (18, 14, 18, 10)))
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
        super().closeEvent(event)
