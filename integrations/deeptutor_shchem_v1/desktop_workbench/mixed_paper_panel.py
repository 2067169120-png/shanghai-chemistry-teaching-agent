"""Mixed-source paper editing, saving and approval within one draft session."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Mapping

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..desktop_facade import DesktopFacadeError
from .components import page_scroll, section_title
from .paper_composer import MixedPaperComposerModel
from .paper_preview_dialogs import MixedPaperPaginationDialog
from .paper_widgets import _label, _quiet_button


class MixedPaperPanel(QWidget):
    """Edit the ordered sections of the existing basket without flattening sources."""

    load_finished = Signal(bool)
    scope_changed = Signal()
    draft_saved = Signal()
    replacement_saved = Signal(dict)
    action_state_changed = Signal()

    def __init__(self, facade, tasks, legacy_model, parent=None):
        super().__init__(parent)
        self.facade, self.tasks = facade, tasks
        self._independent = getattr(facade, "independent_paper", False) is True
        self.model = MixedPaperComposerModel()
        self._legacy_model = legacy_model
        self._generation = 0
        self._load_epoch = 0
        self._rendering = False
        self._busy = False
        self._closed = False
        self._preview = None
        self._operation_task = None
        self._cancel_requested = False
        if hasattr(tasks, "task_cancelled_detail"):
            tasks.task_cancelled_detail.connect(self._operation_cancelled)
        if hasattr(tasks, "task_finished"):
            tasks.task_finished.connect(self._operation_finished)
        self._preview_dialog = None
        self._approved = False
        self._loaded_once = False
        self._restore_failed = False
        self._artifact_paths = {}
        self._draft_session = None
        self._saving = False
        self._pending_title_fields = set()
        self._pending_title_failed = False
        self._title_recovery = None
        self._title_buffer_error = False
        self._last_title_binding = None
        self._title_recovered_needs_save = False
        self._details_dialog = None
        self._details_epoch = 0
        self._details_loading = False
        self._replacement_dialog = None
        self._legacy_details_expectation = None
        self._legacy_details_conflict = False
        self.setMinimumWidth(0)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        root = QVBoxLayout(body)
        root.addWidget(
            section_title(
                "组卷工作台",
                "当前卷使用已保存来源引用；公共题篮变化不会改动本卷。" if self._independent else
                "同一个题篮：图片整主题、原卷主题与 Word 原生题按这里的顺序编排，共同材料不拆散。",
            )
        )
        self.title = QLineEdit(legacy_model.title or "化学巩固练习")
        self.subtitle = QLineEdit(legacy_model.subtitle)
        self.title.setMaxLength(120)
        self.subtitle.setMaxLength(180)
        self.mode = QComboBox()
        self.mode.addItem("平时练习", "daily_practice")
        self.mode.addItem("模拟考试", "mock_exam")
        self.mode.setCurrentIndex(1 if legacy_model.mode == "mock_exam" else 0)
        self.duration = QSpinBox()
        self.duration.setRange(1, 300)
        self.duration.setValue(legacy_model.duration_minutes)
        self.duration.setSuffix(" 分钟")
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        for caption, field in (
            ("练习或试卷名称", self.title),
            ("范围说明（可选）", self.subtitle),
            ("用途", self.mode),
            ("时长", self.duration),
        ):
            field.setMinimumWidth(0)
            field.setAccessibleName(caption)
            form.addRow(caption, field)
        root.addLayout(form)
        self.title_recovery_note = _label("", "MutedLabel")
        self.title_recovery_note.hide()
        root.addWidget(self.title_recovery_note)
        self.save_recovered_title_button = _quiet_button("保存恢复的题名或范围说明")
        self.save_recovered_title_button.clicked.connect(self._save_explicitly)
        self.save_recovered_title_button.hide()
        root.addWidget(self.save_recovered_title_button)
        self.discard_title_buffer_button = _quiet_button("放弃旧版题名恢复缓冲")
        self.discard_title_buffer_button.clicked.connect(self._discard_title_buffer)
        self.discard_title_buffer_button.hide()
        root.addWidget(self.discard_title_buffer_button)
        self.show_scores = QCheckBox("学生题面额外显示分数")
        self.show_scores.setChecked(legacy_model.show_question_scores)
        root.addWidget(self.show_scores)
        self.include_questions = QCheckBox("教师版附原题（逐题讲评）")
        self.include_questions.setToolTip("默认单独排印答案与解析。勾选后保留原题、答案和来源。")
        root.addWidget(self.include_questions)
        root.addWidget(
            _label(
                "A4 模拟卷版式。默认导出独立答案与解析，分值和来源列于册末。原题分数和答题区保留。",
                "MutedLabel",
            )
        )
        self.summary = _label('正在读取选题篮…', "CardTitle")
        root.addWidget(self.summary)
        self.details_button = _quiet_button("查看当前卷细目表")
        self.details_button.setAccessibleName("核对来源后查看当前卷结构与分值细目")
        self.details_button.clicked.connect(self._open_details)
        root.addWidget(self.details_button)
        self.sections = QListWidget()
        self.sections.setAccessibleName("当前卷完整题目顺序")
        self.sections.setWordWrap(True)
        self.sections.setResizeMode(QListView.ResizeMode.Adjust)
        self.sections.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.sections.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.sections.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.sections.setMinimumSize(0, 180)
        self.sections.viewport().installEventFilter(self)
        root.addWidget(self.sections)
        row = QHBoxLayout()
        self.up_button, self.down_button = _quiet_button("上移"), _quiet_button("下移")
        self.remove_button = _quiet_button("从本卷移除")
        for button in (self.up_button, self.down_button, self.remove_button):
            row.addWidget(button)
        root.addLayout(row)
        self.restore_button = _quiet_button("恢复本卷移除项")
        root.addWidget(self.restore_button)
        self.replace_button = _quiet_button("按明确目标替换所选完整段")
        self.replace_button.setAccessibleName("检索并完整阅读候选后替换当前保存卷的所选完整段")
        self.replace_button.setVisible(self._independent and bool(getattr(facade, "paper_id", None)))
        self.replace_button.clicked.connect(self._replace_complete_section)
        root.addWidget(self.replace_button)
        self.settings_note = _label(
            "选中一道完整题，调整本次练习的分值。", "MutedLabel"
        )
        root.addWidget(self.settings_note)
        self.points = QDoubleSpinBox()
        self.points.setDecimals(1)
        self.points.setRange(0.1, 100)
        self.points.setAccessibleName("当前题本次练习分值")
        self.space = QSpinBox()
        self.space.setRange(0, 20)
        self.space.setAccessibleName("额外答题行数，默认零行")
        # A wrapped QFormLayout label with Ignored width gets a zero-width
        # label column in short windows. Full-width rows keep both captions
        # visible while the page, rather than individual fields, scrolls.
        self._points_label = _label("本题分值／主题内每个作答单元分值")
        self._space_label = _label("原卷题额外答题行数（默认 0）")
        for field in (self._points_label, self.points, self._space_label, self.space):
            root.addWidget(field)
        self.preview_button = QPushButton("查看完整学生版与教师版")
        self.preview_button.setObjectName("PrimaryAction")
        self.export_button = QPushButton("导出学生与教师版 DOCX、PDF")
        root.addWidget(self.preview_button)
        root.addWidget(self.export_button)
        self.status = _label(
            "请先查看完整题面、答案与共同材料，再确认导出。", "MutedLabel"
        )
        self.history_note = _label(
            "最近30步已保存编辑随本卷保留，重新打开后可撤销或重做；来源变化或外部更新时请重新核对。", "MutedLabel")
        root.addWidget(self.history_note)
        self.reload_button = _quiet_button("重新读取已保存草稿")
        self.reload_button.clicked.connect(self.load)
        root.addWidget(self.reload_button)
        self.restart_note = _label("旧稿无法直接沿用时，可保留旧稿并按当前题篮的默认顺序和配分开始；不沿用旧预览确认。", "MutedLabel")
        self.restart_button = _quiet_button("保留旧稿并重新开始")
        self.restart_button.setAccessibleName("保留旧草稿，确认后按当前题篮重新开始")
        self.restart_button.clicked.connect(self._restart)
        root.addWidget(self.restart_note)
        root.addWidget(self.restart_button)
        self.artifact_buttons = {}
        for key, title in (
            ("student_docx", "打开学生版 DOCX"),
            ("teacher_docx", "打开教师版 DOCX"),
            ("student_pdf", "打开学生版 PDF"),
            ("teacher_pdf", "打开教师版 PDF"),
        ):
            button = _quiet_button(title)
            button.clicked.connect(
                lambda _checked=False, name=key: self._open_artifact(name)
            )
            button.hide()
            root.addWidget(button)
            self.artifact_buttons[key] = button
        root.addWidget(
            _label(
                '导出学生、教师两版 DOCX 和 PDF，共四个文件。导出沿用本次已核对的文件。分页确认不代表已完成人工化学审核。',
                "MutedLabel",
            )
        )
        self.scroll = page_scroll(body)
        outer.addWidget(self.scroll, 1)
        self.status.setAccessibleName("当前卷草稿保存与预览状态")
        outer.addWidget(self.status)
        self.cancel_button = _quiet_button("停止本次任务")
        self.cancel_button.setAccessibleName("停止本次分页或文件导出，保留当前卷和已有成品")
        self.cancel_button.clicked.connect(self._cancel_operation)
        outer.addWidget(self.cancel_button)
        self.undo_button = _quiet_button("撤销上一步（Ctrl+Alt+Z）")
        self.undo_button.setAccessibleName("撤销当前卷上一步已保存编辑")
        self.undo_button.clicked.connect(self._undo)
        self.redo_button = _quiet_button("重做上一步（Ctrl+Alt+Y）")
        self.redo_button.setAccessibleName("重做当前卷上一步已保存编辑")
        self.redo_button.clicked.connect(self._redo)
        self.save_button = None
        if self._independent:
            self.undo_button.setText("撤销上一步")
            self.undo_button.setToolTip("撤销当前卷最近一次已保存编辑，重新打开后仍可使用（Ctrl+Alt+Z）")
            self.redo_button.setText("重做上一步")
            self.save_button = _quiet_button("保存当前卷")
            self.save_button.setAutoDefault(False)
            self.save_button.clicked.connect(self._save_explicitly)
            saved_actions = QHBoxLayout()
            saved_actions.addWidget(self.save_button, 1)
            saved_actions.addWidget(self.undo_button, 1)
            saved_actions.addWidget(self.redo_button, 1)
            outer.addLayout(saved_actions)
        else:
            outer.addWidget(self.undo_button)
            outer.addWidget(self.redo_button)
        self.back_button = _quiet_button("返回题库")
        self.back_button.clicked.connect(self._return_to_library)
        outer.addWidget(self.back_button)
        self.undo_shortcut = QShortcut(QKeySequence("Ctrl+Alt+Z"), self)
        self.undo_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.undo_shortcut.activated.connect(self._undo)
        self.redo_shortcut = QShortcut(QKeySequence("Ctrl+Alt+Y"), self)
        self.redo_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.redo_shortcut.activated.connect(self._redo)
        for button in (self.up_button, self.down_button, self.remove_button, self.restore_button,
                       self.replace_button, self.reload_button, self.restart_button, self.preview_button, self.export_button, self.undo_button, self.redo_button, self.back_button, self.details_button):
            button.setAutoDefault(False)
        self.sections.currentRowChanged.connect(self._selection_changed)
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))
        self.remove_button.clicked.connect(self._remove)
        self.restore_button.clicked.connect(self._restore)
        self.points.valueChanged.connect(self._settings_changed)
        self.space.valueChanged.connect(self._settings_changed)
        self.title.textChanged.connect(lambda _value: self._title_edited("title"))
        self.subtitle.textChanged.connect(lambda _value: self._title_edited("subtitle"))
        self.title.editingFinished.connect(self._flush_pending_title)
        self.subtitle.editingFinished.connect(self._flush_pending_title)
        self.mode.currentIndexChanged.connect(self._edited)
        self.duration.valueChanged.connect(self._edited)
        self.show_scores.toggled.connect(self._edited)
        self.include_questions.toggled.connect(self._edited)
        self.preview_button.clicked.connect(self._preview_request)
        self.export_button.clicked.connect(self._export_request)
        self._update_actions()

    def _current_key(self):
        item = self.sections.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _cancel_operation(self):
        if self._operation_task is None or self._cancel_requested:
            return
        if self.tasks.cancel(self._operation_task) is False:
            self.status.setText("本次结果已完成核对，正在显示结果。")
            return
        self._cancel_requested = True
        self._generation += 1
        self.status.setText("正在停止本次任务；已有卷稿与成品保留，等待转换器报告清理状态…")
        self._update_actions()

    def _operation_cancelled(self, identity, _label, message):
        if identity == self._operation_task and not self._closed:
            self.status.setText(message)

    def _operation_finished(self, identity):
        if identity != self._operation_task:
            return
        self._operation_task = None
        self._cancel_requested = False
        if not self._closed:
            self._busy = getattr(self, "_number_dialog", None) is not None
            self._update_actions()

    def _open_details(self):
        if self._busy or self._saving or self._closed:
            return
        if not self._flush_pending_title():
            return
        from .paper_details_dialog import PaperDetailsDialog
        if self._details_dialog is None:
            dialog = PaperDetailsDialog(self)
            self._details_dialog = dialog
            dialog.resize(max(320, min(760, self.window().width())),
                          max(400, min(650, self.window().height())))
            dialog.refresh_requested.connect(self.load)
            dialog.edit_requested.connect(self._details_edit)
            dialog.finished.connect(lambda _result: self._details_closed(dialog))
        self._details_dialog.open()
        if self._restore_failed or not self._loaded_once:
            self._details_dialog.set_error()
        else:
            self._verify_details()

    def _details_closed(self, dialog):
        if dialog is not self._details_dialog:
            return
        self._details_epoch += 1
        self._details_dialog = None
        if self._details_loading:
            self._details_loading = False
            self._busy = False
            self._update_actions()
        dialog.deleteLater()

    def _details_edit(self, key):
        if not self._restore_failed and key in self.model.order:
            self.sections.setCurrentRow(self.model.order.index(key))
            self.scroll.ensureWidgetVisible(self.settings_note, 0, 0)

    def _invalidate_details(self):
        self._details_epoch += 1
        if self._details_loading:
            self._details_loading = False
            self._busy = False
        if self._details_dialog is not None:
            self._details_dialog.set_error()

    def _show_current_details(self):
        if self._details_dialog is not None:
            self._details_dialog.set_details(
                self.model.details(duration_minutes=self.duration.value()), selected=self._current_key())

    def _verify_details(self):
        dialog = self._details_dialog
        if dialog is None:
            return
        try:
            checked = self._draft_session.check()
        except Exception:
            self._draft_failed("草稿或来源已变化，请重新读取后再查看细目。")
            return
        self._details_epoch += 1
        epoch = self._details_epoch
        basis = (self.model.basket_sha256, deepcopy(self.model.items))
        self._busy = self._details_loading = True
        dialog.set_pending()
        self._update_actions()

        def ready(value):
            if self._closed or epoch != self._details_epoch or dialog is not self._details_dialog:
                return
            self._busy = self._details_loading = False
            try:
                candidate = MixedPaperComposerModel()
                candidate.merge(value)
                if checked != self._draft_session.check() or basis != (candidate.basket_sha256, candidate.items):
                    raise ValueError("source or draft changed")
                self._show_current_details()
            except Exception:
                self._draft_failed("来源或草稿待核对，旧细目已清除；请重新读取。")
            self._update_actions()

        def failed(_message):
            if self._closed or epoch != self._details_epoch or dialog is not self._details_dialog:
                return
            self._busy = self._details_loading = False
            self._draft_failed("来源暂不能读取，旧细目已清除；请重新读取。")

        try:
            self.tasks.submit("核对当前卷细目来源", self.facade.paper_basket_projection,
                              on_success=ready, on_failure=failed)
        except Exception:
            failed(None)

    def _save(self, *, action="修改卷面设置", remember=True, selected=None, settings_ui=None):
        if self._saving or self._restore_failed or not self._loaded_once or self._draft_session is None:
            return False
        self._saving = True
        self._update_actions()
        try:
            result = self._draft_session.save(
                {**self.model.draft(), "settings_ui": settings_ui or self._request_settings()},
                action=action, selected=selected or self._current_key(), remember=remember,
            )
        except Exception:
            self._draft_failed("草稿暂未保存或状态待核对；已暂停操作，请重新读取已保存草稿。")
            return False
        finally:
            self._saving = False
            self._update_actions()
        self._update_actions()
        if self._pending_title_fields:
            saved_ui = self._draft_session.current.record["payload"]["settings_ui"]
            if all(saved_ui.get(field, "") == getattr(self, field).text().strip()
                   for field in self._pending_title_fields):
                self._pending_title_fields.clear()
                self._pending_title_failed = False
                self._title_recovered_needs_save = False
                self.save_recovered_title_button.hide()
                self._update_actions()
        if self._pending_title_fields:
            self._record_title_buffer()
        elif self._title_recovery is not None:
            try:
                saved_ui = self._draft_session.current.record["payload"]["settings_ui"]
                if self._title_recovery.clear(saved_ui):
                    self.title_recovery_note.hide()
                    self.discard_title_buffer_button.hide()
                    self._title_buffer_error = False
                else:
                    self.title_recovery_note.setText("当前卷已保存；另一版本的题名恢复缓冲已保留，重读后核对。")
                    self.title_recovery_note.show()
            except Exception:
                self.title_recovery_note.setText("当前卷已保存；恢复缓冲清理未完成，原缓冲保留。")
                self.title_recovery_note.show()
        if self._pending_title_fields:
            self.status.setText("保存期间收到的新题名或范围说明尚未保存；请结束编辑或再次保存。")
        elif result["changed"] and remember:
            self.status.setText(f"已保存{action}，可撤销；请重新核对预览。")
        self.draft_saved.emit()
        return True

    def _save_explicitly(self):
        if not self._flush_pending_title(explicit=True):
            return
        if self._save(remember=False):
            self.status.setText("当前卷已保存；之后改变公共题篮不会改动此卷。")

    def _draft_failed(self, message, *, preserve_recovery=False):
        if self._pending_title_fields:
            self._pending_title_failed = True
            message = "题名或范围说明尚未保存；" + message
        if self._draft_session is not None:
            self._draft_session.invalidate(preserve_recovery=preserve_recovery)
        self._restore_failed = True
        self._invalidate_preview()
        self.summary.setText("当前卷待重新核对，暂不统计。")
        if self._details_dialog is not None:
            self._details_dialog.set_error(message)
        self.status.setText(message)
        self._update_actions()
        self.scope_changed.emit()

    def _return_to_library(self):
        if not self.prepare_leave():
            return
        navigate = getattr(self.window(), "navigate", None)
        if callable(navigate):
            navigate("library")
        else:
            self.window().close()

    def _confirm_restart(self):
        return QMessageBox.question(
            self, "保留旧稿并重新开始", "保留旧稿，按当前题篮重新开始？\n新稿使用默认顺序和配分，\n旧预览确认与撤销记录失效。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _restart(self):
        if (self._independent or self._closed or self._busy or self._saving or self._draft_session is None
            or not self._draft_session.can_restart or not self._confirm_restart()):
            return
        self._busy = True
        self._load_epoch += 1
        epoch = self._load_epoch
        self.status.setText("正在重新核对来源并保留旧稿…")
        self._update_actions()

        def ready(projection):
            if self._closed or epoch != self._load_epoch:
                return
            try:
                result = self._draft_session.restart(projection)
                candidate = MixedPaperComposerModel()
                candidate.merge(projection)
                self.model = candidate
                self._apply_record(result["record"])
                self._loaded_once, self._restore_failed = True, False
                self._invalidate_preview()
                self._render()
                self.status.setText("旧稿已保留，新稿已保存；请重新编排并核对预览。")
            except Exception:
                self._draft_failed("新稿保存未能确认；请重新读取，旧稿保留记录不会自动重试。")
            finally:
                self._busy = False
                self._update_actions()

        def failed(_message):
            if self._closed or epoch != self._load_epoch:
                return
            self._busy = False
            self._draft_failed("来源暂不能核对，旧稿未覆盖；请返回题库核对来源后重新读取。")

        try:
            self.tasks.submit("核对来源并开始新稿", self.facade.paper_basket_projection,
                              on_success=ready, on_failure=failed)
        except Exception:
            failed(None)

    def _undo(self):
        self._travel_history(False)

    def _redo(self):
        self._travel_history(True)

    def _travel_history(self, redo):
        if not self._flush_pending_title():
            return
        count = (self._draft_session.redo_count if redo else self._draft_session.undo_count) if self._draft_session is not None else 0
        if self._busy or self._saving or self._restore_failed or not count:
            return
        self._busy = True
        self._update_actions()
        try:
            result = self._draft_session.redo() if redo else self._draft_session.undo()
            self._invalidate_preview()
            self._apply_record(result["record"])
            self._render(result["selected"])
            verb = "重做" if redo else "撤销"
            self.status.setText(f"已{verb}{result['action']}并保存；请重新核对预览。")
            self.draft_saved.emit()
        except Exception:
            self._draft_failed("历史操作未能确认保存；请重新读取已保存草稿并核对可用记录。")
        finally:
            self._busy = False
            self._update_actions()

    def _request_settings(self):
        return {
            "title": self.title.text().strip(),
            "subtitle": self.subtitle.text().strip(),
            "mode": self.mode.currentData(),
            "duration_minutes": self.duration.value(),
            "show_question_scores": self.show_scores.isChecked(),
            "answer_sheet": not self.include_questions.isChecked(),
        }

    def request(self):
        if not self._flush_pending_title():
            raise DesktopFacadeError("paper_title_unsaved", "题名或范围说明尚未保存，请先重新核对。")
        return {
            "schema_version": "shchem.desktop-mixed-paper-request.v1",
            **self._request_settings(),
            "basket_sha256": self.model.basket_sha256,
            "section_order": list(self.model.order),
            "settings_by_key": {
                key: deepcopy(self.model.settings[key]) for key in self.model.order
            },
            "draft_binding": self._draft_session.check(),
        }

    def load(self):
        if self._closed:
            return
        recovering_title = (self._pending_title_failed or self._title_recovered_needs_save) and bool(self._pending_title_fields)
        pending_text = {field: getattr(self, field).text() for field in self._pending_title_fields}
        if not recovering_title and not self._flush_pending_title():
            return
        self._load_epoch += 1
        epoch = self._load_epoch
        self._restore_failed = False
        self._invalidate_preview()
        self._busy = True
        self._update_actions()
        self.status.setText("正在按保存引用核对当前卷来源…" if self._independent else "正在读取同一题篮的完整来源…")
        self.summary.setText("正在重读来源，暂不显示旧统计。")
        if self._details_dialog is not None:
            self._details_dialog.set_pending()

        def ready(value):
            if self._closed or epoch != self._load_epoch:
                return
            self._busy = False
            try:
                if self._draft_session is None:
                    self._draft_session = self.facade.open_mixed_paper_draft_session()
                current = self._draft_session.read(value)
                candidate = MixedPaperComposerModel()
                candidate.merge(value)
                self.model = candidate
                if not self._restore_initial(current["record"]):
                    raise ValueError("invalid restored draft")
                self._loaded_once = True
                if recovering_title:
                    self._rendering = True
                    try:
                        for field, text in pending_text.items():
                            getattr(self, field).setText(text)
                    finally:
                        self._rendering = False
                    self._pending_title_failed = False
                self._render()
                saved = True if recovering_title else self._save(remember=False)
                if saved:
                    self.status.setText("已核对已保存草稿；保留的题名或范围说明仍未保存，请结束编辑或点击保存。" if recovering_title else
                                        "已读取当前草稿；旧撤销记录已失效。" if current["history_reset"]
                                        else "当前草稿已保存；可调整本卷并重新核对预览。")
                    self._restore_title_buffer()
                    self._show_current_details()
            except Exception:
                recovery = not self._independent and self._draft_session is not None and self._draft_session.can_restart
                self._draft_failed("旧稿不能直接沿用，原稿未覆盖；可保留旧稿并重新开始。" if recovery
                                   else "本卷草稿或来源待核对，原稿保留；可重读或从顶部题篮新建。" if self._independent
                                   else "旧草稿或来源无法恢复，原稿未覆盖；请重新读取或返回题库核对。",
                                   preserve_recovery=recovery)
                if recovery:
                    self.scroll.ensureWidgetVisible(self.restart_button)
                self.load_finished.emit(False)
                return
            self._update_actions()
            self.load_finished.emit(saved)

        def failed(message):
            if self._closed or epoch != self._load_epoch:
                return
            self._busy = False
            self._draft_failed("本卷草稿或来源待核对，原稿保留；可重读或从顶部题篮新建。" if self._independent
                               else "完整来源暂不能读取，当前草稿待核对；请重新读取。")
            self.load_finished.emit(False)

        try:
            self.tasks.submit(
                "读取混合题篮",
                self.facade.paper_basket_projection,
                on_success=ready,
                on_failure=failed,
            )
        except Exception:
            failed("题篮读取未启动，请重试。")

    def _restore_initial(self, record):
        legacy = self._legacy_model
        expectation = self._legacy_details_expectation
        if expectation is not None:
            current = self._draft_session.current
            if (current.revision, current.content_sha256) != expectation:
                self._legacy_details_conflict = True
                raise ValueError("saved mixed draft changed before legacy transition")
        known_core = {
            key
            for key, item in self.model.items.items()
            if item["kind"] == "core_theme"
        }
        old_ids = set(legacy.basket_signature_value)
        ordered = []
        for theme in legacy.themes:
            key = theme.source_identity_sha256
            if key not in known_core:
                continue
            ordered.append(key)
            if (
                legacy.revision > 0
                and theme.questions
                and all(not q.key.startswith("pending-") for q in theme.questions)
            ):
                self.model.settings[key] = {
                    "atomic_settings": {
                        q.key: {
                            "score": q.score or 2,
                            "answer_space_lines": q.answer_space or 0,
                        }
                        for q in theme.questions
                    }
                }
        # Lightweight legacy rows do not yet have a source identity.  They
        # are unread, not teacher-deleted: never infer a removal from them.
        deleted = (
            (known_core & old_ids) - set(ordered)
            if all(theme.source_identity_sha256 for theme in legacy.themes)
            else set()
        )
        self.model.excluded.update(deleted)
        self.model.order = ordered + [
            key for key in self.model.order if key not in ordered and key not in deleted
        ]
        if expectation is not None and record is None and legacy.revision > 0:
            try:
                details = {row["key"]: row for row in self.model.details(
                    duration_minutes=legacy.duration_minutes)["rows"]}
                for theme in legacy.themes:
                    row = details[theme.source_identity_sha256]
                    if row["selected"].get("atomic_ids") != [q.key for q in theme.questions]:
                        raise ValueError("legacy partial/reordered units cannot be represented as a whole theme")
            except Exception:
                self._legacy_details_conflict = True
                raise
        self._legacy_details_expectation = None
        if record is not None:
            self._apply_record(record)
        else:
            self._rendering = True
            try:
                self.title.setText(legacy.title or "化学巩固练习")
                self.subtitle.setText(legacy.subtitle)
                self.duration.setValue(legacy.duration_minutes)
                self.mode.setCurrentIndex(max(0, self.mode.findData(legacy.mode)))
                self.show_scores.setChecked(legacy.show_question_scores)
                self.include_questions.setChecked(False)
            finally:
                self._rendering = False
        return True

    def _apply_record(self, record):
        payload = record["payload"]
        if not self.model.restore(payload):
            raise ValueError("草稿无法映射当前来源")
        values = payload.get("settings_ui", {})
        self._rendering = True
        try:
            self.title.setText(values.get("title", self._legacy_model.title or "化学巩固练习"))
            self.subtitle.setText(values.get("subtitle", ""))
            self.duration.setValue(values.get("duration_minutes", 40))
            self.mode.setCurrentIndex(max(0, self.mode.findData(values.get("mode", "daily_practice"))))
            self.show_scores.setChecked(values.get("show_question_scores", False))
            self.include_questions.setChecked(not values.get("answer_sheet", True))
        finally:
            self._rendering = False

    def _render(self, selected=None):
        selected = selected or self._current_key()
        self.sections.blockSignals(True)
        self.sections.clear()
        for number, key in enumerate(self.model.order, 1):
            value = self.model.items[key]
            kind = {"word_question": "Word 完整题", "personal_visual_theme": "来源图片整主题 · 原分值", "core_theme": "原卷完整主题"}[value["kind"]]
            item = QListWidgetItem(
                f"{number}　{value.get('title_zh', '完整题目')}\n{kind} · {value.get('source_zh', '来源待核对')}"
            )
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.sections.addItem(item)
        self.sections.blockSignals(False)
        index = self.model.order.index(selected) if selected in self.model.order else 0
        self.sections.setCurrentRow(index if self.model.order else -1)
        self._size_section_rows()
        if self.sections.currentItem() is not None:
            self.sections.scrollToItem(self.sections.currentItem())
        self.summary.setText(
            f"本卷 {len(self.model.order)} 个完整题目段 · 本卷移除 {len(self.model.excluded)} 项"
            if self._independent else
            f"本卷 {len(self.model.order)} 个完整题目段 · 统一题篮 {len(self.model.items)} 项"
        )
        self._selection_changed()
        self._update_actions()
        self.scope_changed.emit()

    def _size_section_rows(self):
        # The shared style pads each item by 10px. Qt's default multi-line
        # size hint can retain the old width and elide the source line after
        # a resize, even with ElideNone; measure the full title and source.
        if self._closed:
            return
        width = max(80, self.sections.viewport().width() - 24)
        metrics = self.sections.fontMetrics()
        for index in range(self.sections.count()):
            item = self.sections.item(index)
            height = metrics.boundingRect(QRect(0, 0, width, 10000), Qt.TextFlag.TextWordWrap, item.text()).height()
            item.setSizeHint(QSize(0, height + 24))
        self.sections.doItemsLayout()

    def eventFilter(self, watched, event):
        if watched is self.sections.viewport() and event.type() == QEvent.Type.Resize:
            # The panel resize callback precedes the child layout. Measure
            # after the actual viewport width changes, including scrollbars.
            QTimer.singleShot(0, self._size_section_rows)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_section_rows()

    def _selection_changed(self, *_args):
        key = self._current_key()
        self._rendering = True
        try:
            value = self.model.items.get(key, {})
            settings = self.model.settings.get(key, {})
            word = value.get("kind") == "word_question"
            visual = value.get("kind") == "personal_visual_theme"
            for field in (self.points, self.space, self._points_label, self._space_label):
                field.setVisible(bool(key) and not visual)
            self.points.setRange(0.1 if word else 1, 100 if word else 30)
            self.points.setDecimals(1 if word else 0)
            self.points.setValue(
                float(settings.get("points" if word else "score_per_atomic", 2))
            )
            self.space.setValue(int(settings.get("answer_space_lines", 0)))
            self.space.setEnabled(bool(key) and not word and not visual and not self._busy)
            self.points.setEnabled(bool(key) and not visual and not self._busy)
            self.settings_note.setText(
                "本卷暂时没有题目。可撤销刚才的移出，或恢复本卷移除项；全局题篮保持不变。"
                if not key else "图片题按完整主题保留来源题面、共用材料和参考答案；使用来源分值，不追加答题线。分值缺失时明确标记，不能当作零分或补造分数。"
                if visual else "Word 原题文字、图表和已有答题区域整体保留，不额外补线。"
                if word
                else "原卷主题保持完整；修改这里的分值会统一应用于主题内各作答单元。已有逐题设置在未修改时保留。"
            )
        finally:
            self._rendering = False
        self._update_actions()

    def _settings_changed(self, *_args):
        key = self._current_key()
        if self._rendering or self._saving or self._restore_failed or not key:
            return
        if self.model.items[key]["kind"] == "personal_visual_theme":
            return
        if not self._flush_pending_title():
            return
        self.model.settings[key] = (
            {"points": self.points.value()}
            if self.model.items[key]["kind"] == "word_question"
            else {
                "score_per_atomic": int(self.points.value()),
                "answer_space_lines": self.space.value(),
                "atomic_settings": {},
            }
        )
        self._edited(action="修改配分或答题区")

    def _move(self, direction):
        if self._busy or self._saving or self._restore_failed:
            return
        if not self._flush_pending_title():
            return
        key = self._current_key()
        if self.model.move(key, direction):
            self._edited(action="调整题目顺序", selected=key)
            self._render(key)

    def _remove(self):
        key = self._current_key()
        if self._busy or self._saving or self._restore_failed or key not in self.model.order:
            return
        if not self._flush_pending_title():
            return
        self.model.remove(key)
        self._edited(action="移出本卷题目", selected=key)
        self._render()

    def _restore(self):
        if self._busy or self._saving or self._restore_failed or not self.model.excluded:
            return
        if not self._flush_pending_title():
            return
        self.model.restore_excluded()
        self._edited(action="恢复本卷移除项")
        self._render()

    def _replace_complete_section(self):
        if (not self._independent or not getattr(self.facade, "paper_id", None)
                or self._busy or self._saving or self._restore_failed
                or self._current_key() not in self.model.order
                or not self._flush_pending_title()):
            return
        try:
            self._draft_session.check()
        except Exception:
            self._draft_failed("当前卷或来源已变化，请重新读取后再替换完整段。")
            return
        from .question_replacement_dialog import QuestionReplacementDialog
        dialog = QuestionReplacementDialog(self.facade, self.tasks, self.facade.paper_id,
                                           self._current_key(), self)
        self._replacement_dialog = dialog
        self._busy = True
        self._update_actions()
        dialog.saved.connect(self._replacement_committed)
        dialog.save_unconfirmed.connect(self._replacement_unconfirmed)
        dialog.finished.connect(lambda _result: self._replacement_closed(dialog))
        dialog.open()

    def _replacement_closed(self, dialog):
        if dialog is self._replacement_dialog:
            self._replacement_dialog = None
            self._busy = False
            if not self._closed:
                self._update_actions()
        dialog.deleteLater()

    def _replacement_committed(self, result):
        self._busy = False
        self._invalidate_preview()
        # The old session has a fixed source basis. It must not save over the
        # committed replacement while the workspace opens a fresh session.
        self._restore_failed = True
        if self._draft_session is not None:
            self._draft_session.invalidate()
        self.status.setText("完整段替换已保存；正在重开当前卷，旧预览确认已失效。")
        self._update_actions()
        self.replacement_saved.emit(dict(result))

    def _replacement_unconfirmed(self, _message):
        self._draft_failed("替题或版本恢复的保存结果未能确认，旧预览与导出已停用；请关闭对话框，从顶部继续所选卷重新核对。不会自动重试或用旧稿覆盖。")

    def _invalidate_preview(self):
        self._invalidate_details()
        self._generation += 1
        self._preview = None
        self._approved = False
        self._artifact_paths = {}
        for button in self.artifact_buttons.values():
            button.hide()
        if self._preview_dialog is not None:
            self._preview_dialog.reject()
            self._preview_dialog = None
    def _title_edited(self, field):
        if self._rendering or self._restore_failed or self._closed or not self._loaded_once:
            return
        self._pending_title_fields.add(field)
        self._load_epoch += 1
        self._invalidate_preview()
        self._busy = False
        self.status.setText("题名或范围说明尚未保存；结束编辑、操作或离开页面前将合并保存。")
        self._record_title_buffer()
        self._update_actions()

    def _title_binding(self):
        from ..desktop_paper_history import digest, target
        current = self._draft_session.current if self._draft_session is not None else None
        if current is None or current.record is None:
            return deepcopy(self._last_title_binding)
        self._last_title_binding = {"draft": target(current), "basis_sha256": digest(self._draft_session._history_basis())}
        return deepcopy(self._last_title_binding)

    def _title_recovery_service(self):
        if self._title_recovery is None:
            from ..desktop_paper_title_recovery import PaperTitleRecovery
            store = self._draft_session.store
            self._title_recovery = PaperTitleRecovery(store.root,
                getattr(store, "paper_history_scope", "public-mixed-paper"))
        return self._title_recovery

    def _record_title_buffer(self):
        if self._title_buffer_error:
            self.status.setText("题名或范围说明尚未保存，恢复缓冲未能确认；当前文字保留，请显式保存或重读核对。")
            return False
        if not self._pending_title_fields:
            return False
        try:
            recovery = self._title_recovery_service()
            if not recovery.initialized:
                recovery.read(self._title_binding())
            recovery.write({field: getattr(self, field).text() for field in self._pending_title_fields},
                           self._title_binding())
            return True
        except Exception:
            self._title_buffer_error = True
            self.status.setText("题名或范围说明尚未保存，恢复缓冲也未能确认；当前文字保留，请显式保存或重读核对。")
            return False

    def _restore_title_buffer(self):
        result = self._title_recovery_service().read(self._title_binding())
        self._title_buffer_error = result["status"] in {"stale", "invalid"}
        if result["status"] == "matched":
            already_pending = bool(self._pending_title_fields)
            if not self._pending_title_fields:
                self._rendering = True
                try:
                    for field, text in result["texts"].items():
                        getattr(self, field).setText(text)
                finally:
                    self._rendering = False
                self._pending_title_fields.update(result["texts"])
                self._pending_title_failed = False
                self._title_recovered_needs_save = True
                self._invalidate_preview()
            self.status.setText("已核对已保存草稿；保留的题名或范围说明仍未保存，请显式保存。" if already_pending else
                                "已恢复尚未正式保存的题名或范围说明；请点击保存确认。")
            self.save_recovered_title_button.setVisible(self._title_recovered_needs_save)
            self.title_recovery_note.hide()
            self.discard_title_buffer_button.hide()
        elif result["status"] in {"stale", "invalid"}:
            texts = result["texts"]
            self.title_recovery_note.setText("存在另一版本或无法核验的题名缓冲，原文件保留，未套用到本卷。" +
                ("\n题名：" + texts.get("title", "") + "\n范围说明：" + texts.get("subtitle", "") if texts else ""))
            self.title_recovery_note.show()
            self.discard_title_buffer_button.setVisible(result.get("can_discard", False))
        else:
            self.title_recovery_note.hide()
            self.discard_title_buffer_button.hide()
        self._update_actions()

    def _discard_title_buffer(self):
        try:
            if not self._title_recovery_service().clear(discard=True):
                raise ValueError("recovery changed")
        except Exception:
            self.status.setText("恢复缓冲已变化或无法清理；原缓冲及当前文字均保留，请重新读取。")
            return
        self._title_buffer_error = False
        self.title_recovery_note.hide()
        self.discard_title_buffer_button.hide()
        if self._pending_title_fields:
            self._record_title_buffer()
        self.status.setText("旧版恢复缓冲已放弃；当前文字仍需正式保存。" if self._pending_title_fields else "旧版恢复缓冲已放弃，已保存草稿保持不变。")

    def _flush_pending_title(self, *, explicit=False):
        if not self._pending_title_fields:
            return True
        if self._title_recovered_needs_save and not explicit:
            self.status.setText("恢复的题名或范围说明尚未正式保存；请先点击保存确认，再继续操作。")
            return False
        if self._closed or self._saving or self._restore_failed or self._pending_title_failed:
            self.status.setText("题名或范围说明尚未保存，已暂停离开或切换；请重新读取核对后保存。")
            return False
        current = self._draft_session.current if self._draft_session is not None else None
        if current is None or current.record is None:
            return False
        settings = deepcopy(current.record["payload"]["settings_ui"])
        for field in self._pending_title_fields:
            settings[field] = getattr(self, field).text().strip()
        saved = self._save(action="修改题名或范围说明", settings_ui=settings)
        return saved and not self._pending_title_fields

    def prepare_leave(self):
        if self._replacement_dialog is not None:
            if self._replacement_dialog._committing:
                self.status.setText("正在核对替题保存结果，请等待结果后再离开当前卷。")
                return False
            self._replacement_dialog.reject()
        return self._flush_pending_title()

    def _edited(self, *_args, action="修改卷面设置", selected=None):
        if self._rendering or self._saving or self._restore_failed:
            return
        if not self._flush_pending_title():
            return
        self._invalidate_preview()
        self._busy = False
        self._save(action=action, selected=selected)
        self._update_actions()

    def _update_actions(self):
        self.cancel_button.setVisible(self._busy and self._operation_task is not None)
        self.cancel_button.setEnabled(not self._cancel_requested)
        enabled = self._loaded_once and not self._busy and not self._saving and not self._restore_failed
        history = self._draft_session.undo_count if self._draft_session is not None else 0
        action = self._draft_session.undo_action if history else ""
        self.undo_button.setEnabled(enabled and (history > 0 or bool(self._pending_title_fields)))
        if self.save_button is not None:
            self.save_button.setEnabled(enabled)
        self.save_recovered_title_button.setEnabled(enabled)
        self.undo_shortcut.setEnabled(enabled and (history > 0 or bool(self._pending_title_fields)))
        self.undo_button.setAccessibleName(f"撤销当前卷上一步{action}，Ctrl+Alt+Z")
        redo = self._draft_session.redo_count if self._draft_session is not None else 0
        self.redo_button.setEnabled(enabled and redo > 0)
        self.redo_shortcut.setEnabled(enabled and redo > 0)
        self.reload_button.setEnabled(not self._busy and not self._saving)
        self.details_button.setEnabled(self._loaded_once and not self._busy and not self._saving)
        recovery = not self._independent and self._draft_session is not None and self._draft_session.can_restart
        self.restart_button.setVisible(recovery)
        self.restart_note.setVisible(recovery)
        self.restart_button.setEnabled(recovery and not self._busy and not self._saving)
        self.back_button.setEnabled(not self._busy and not self._saving)
        for field in (
            self.title,
            self.subtitle,
            self.mode,
            self.duration,
            self.show_scores,
            self.include_questions,
            self.sections,
        ):
            field.setEnabled(enabled and (not self._title_recovered_needs_save or field in (self.title, self.subtitle)))
        self.preview_button.setEnabled(enabled and bool(self.model.order))
        self.export_button.setEnabled(
            enabled and self._approved and self._preview is not None
        )
        row = self.sections.currentRow()
        self.up_button.setEnabled(enabled and row > 0)
        self.down_button.setEnabled(enabled and 0 <= row < len(self.model.order) - 1)
        self.remove_button.setEnabled(enabled and row >= 0)
        self.restore_button.setEnabled(enabled and bool(self.model.excluded))
        self.replace_button.setEnabled(enabled and row >= 0 and self._independent
            and bool(getattr(self.facade, "paper_id", None))
            and all(callable(getattr(self.facade, method, None)) for method in (
                "search_unified_questions", "prepare_question_replacement", "commit_question_replacement")))
        key = self._current_key()
        kind = self.model.items.get(key, {}).get("kind")
        self.points.setEnabled(enabled and bool(key) and kind != "personal_visual_theme")
        self.space.setEnabled(enabled and bool(key) and kind == "core_theme")
        self.action_state_changed.emit()

    def _preview_request(self):
        if not self._flush_pending_title():
            return
        if self._busy or self._restore_failed or not self.model.order:
            return
        self._invalidate_preview()
        if not self._save(remember=False):
            return
        try:
            request, generation = self.request(), self._generation
        except Exception:
            self._draft_failed("草稿或来源已变化，请重新读取后再预览。")
            return
        self._busy = True
        self.status.setText('正在准备试卷预览，原题不会改变…')
        self._update_actions()

        def ready(value):
            if self._closed or generation != self._generation:
                return
            self._busy = False
            data = getattr(value, "preview_model", None)
            if (
                not isinstance(data, Mapping)
                or data.get("schema_version") != "shchem.desktop-mixed-paper-preview.v1"
            ):
                failed('未收到混合图文预览，暂不能导出。')
                return
            if [
                section.get("key")
                for section in data.get("sections", [])
                if isinstance(section, Mapping)
            ] != request["section_order"]:
                failed("预览题目顺序与当前选择不一致，请重新预览。")
                return
            self._preview = value
            dialog = MixedPaperPaginationDialog(
                data,
                self.tasks,
                lambda key: self.facade.paper_preview_image(value.preview_id, key),
                self,
            )
            self._preview_dialog = dialog
            self.status.setText("两版分页已生成，请逐页核对并确认；尚未导出。")
            dialog.preview_confirmed.connect(
                lambda: self._approve(dialog, generation, value)
            )
            dialog.show()
            self._update_actions()

        def failed(message):
            if self._closed or generation != self._generation:
                return
            self._busy = False
            self.status.setText(str(message))
            self._update_actions()

        try:
            def prepare():
                if self._closed or generation != self._generation:
                    raise RuntimeError("编排已改变，本次分页任务已取消。")
                content = self.facade.create_paper_preview(request)
                if self._closed or generation != self._generation:
                    raise RuntimeError("编排已改变，本次分页任务已取消。")
                paginate = getattr(self.facade, "prepare_mixed_paper_pagination", None)
                if not callable(paginate):
                    raise RuntimeError("真实分页服务尚未接入，不能用内容块代替分页确认。")
                result = paginate(content.preview_id, content.preview_hash)
                if result.preview_id != content.preview_id or result.preview_hash == content.preview_hash:
                    raise RuntimeError("真实分页未绑定本次新版本，不能确认。")
                return result

            self._operation_task = self.tasks.submit(
                "生成学生与教师版真实分页",
                prepare,
                on_success=ready,
                on_failure=failed,
            )
            self._update_actions()
        except Exception:
            failed("预览任务未启动，请重试。")

    def _approve(self, dialog, generation, preview):
        if (
            self._closed or dialog._closed or generation != self._generation
            or self._preview_dialog is not dialog or not dialog.review
            or not dialog.review.can_confirm
        ):
            return
        def ready(result):
            if (
                self._closed
                or dialog._closed
                or generation != self._generation
                or self._preview_dialog is not dialog
            ):
                return
            if not isinstance(result, Mapping) or result.get("status") != "approved":
                failed("本次预览确认未被接受，请重试。")
                return
            self._approved = True
            dialog.mark_confirmed()
            self.status.setText("已确认本次两版全部分页，可导出学生与教师版 DOCX、PDF。")
            self._update_actions()

        def failed(message):
            if not self._closed and generation == self._generation:
                dialog.mark_confirmation_failed(message)

        try:
            self.tasks.submit(
                "确认混合整卷预览",
                lambda: self.facade.approve_paper_preview(
                    preview.preview_id, preview.preview_hash
                ),
                on_success=ready,
                on_failure=failed,
            )
        except Exception:
            failed("预览确认未保存，请重试。")

    def _export_request(self):
        if not self._flush_pending_title():
            return
        if self._busy or not self._approved or self._preview is None:
            return
        value, generation, draft = (
            self._preview,
            self._generation,
            deepcopy(self.model.draft()),
        )
        self._busy = True
        self._update_actions()
        self.status.setText("正在保存已核对的学生、教师版 DOCX 和 PDF…")

        def ready(result):
            if self._closed or generation != self._generation:
                return
            self._busy = False
            artifacts = (
                result.get("artifacts", []) if isinstance(result, Mapping) else []
            )
            paths = {
                item.get("artifact_id"): item.get("path")
                for item in artifacts
                if isinstance(item, Mapping)
            }
            if not all(
                isinstance(paths.get(key), str)
                and Path(paths[key]).suffix.lower() == (".pdf" if key.endswith("_pdf") else ".docx")
                for key in self.artifact_buttons
            ) or result.get("pdf_status") != "generated":
                failed("学生、教师 DOCX/PDF 四个文件的导出结果不完整，请重试；未提供打开按钮。")
                return
            self._artifact_paths = paths
            for button in self.artifact_buttons.values():
                button.show()
            self.status.setText(
                str(result.get("message_zh") or "已保存学生、教师版 DOCX 和 PDF。")
                + '\n四个文件沿用已确认分页；编辑 DOCX 后请重新核对分页。'
            )
            self._update_actions()

        def failed(message):
            if not self._closed and generation == self._generation:
                self._busy = False
                self.status.setText(str(message))
                self._update_actions()

        try:
            self._operation_task = self.tasks.submit(
                "导出混合组卷 DOCX 和 PDF",
                lambda: self.facade.export_paper_preview(
                    value.preview_id, value.preview_hash, draft
                ),
                on_success=ready,
                on_failure=failed,
            )
            self._update_actions()
        except Exception:
            failed("导出任务未启动，请重试。")

    def _open_artifact(self, key):
        path = self._artifact_paths.get(key)
        if not path or not Path(path).is_file():
            self.status.setText("该文档暂时不可用，请重新导出。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))

    def closeEvent(self, event):
        if not self.prepare_leave():
            event.ignore()
            return
        self._cancel_operation()
        self._closed = True
        self._load_epoch += 1
        self._generation += 1
        if self._details_dialog is not None:
            self._details_dialog.reject()
        if self._draft_session is not None:
            self._draft_session.close()
        if self._preview_dialog is not None:
            self._preview_dialog.reject()
        super().closeEvent(event)
