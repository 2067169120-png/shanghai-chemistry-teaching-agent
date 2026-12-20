from __future__ import annotations
from pathlib import Path

import threading
from contextlib import suppress

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QIntValidator, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..desktop_facade import (
    DesktopFacadeError,
    DesktopVisualImportReceipt,
    DesktopWorkbenchFacade,
    ProviderProfileInput,
    ProviderProfileSummary,
)
from ..desktop_provider_probe import ProviderConnectionResult
from ..desktop_visual_schema import visual_import_request_policy
from ..model_provider_probe import FIXED_SYNTHETIC_PROMPT
from .components import (
    VISUAL_IMPORT_SOURCE_SUFFIXES,
    CardFrame,
    CollapsibleSection,
    FileSelectionPanel,
    page_scroll,
    section_title,
    set_status,
)
from .tasks import DesktopTaskBridge
from .local_time import local_timestamp


class ImportDialog(QDialog):
    basket_changed = Signal(int)

    def __init__(
        self,
        facade: DesktopWorkbenchFacade,
        tasks: DesktopTaskBridge,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.facade = facade
        self.tasks = tasks
        self._corpus_task_id: str | None = None
        # Keep the dialog alive while a worker can still invoke one of its
        # callbacks.  Closing a dialog with an in-flight worker would leave a
        # queued lambda pointing at a deleted QWidget.
        self._active_task_id: str | None = None
        self._active_task_kind: str | None = None
        self._saved_visual_receipt: DesktopVisualImportReceipt | None = None
        self.preparation_reference: dict | None = None
        self.open_textbooks_requested = False
        self.open_word_library_requested = False
        self._word_receipts: dict[str, DesktopVisualImportReceipt] = {}
        self._pending_word_annotation: str | None = None
        self._word_annotation_messages: dict[str, str] = {}
        self._import_preview_session: dict | None = None
        self._import_preview_epoch = 0
        self._pending_visual_egress: tuple | None = None
        self._visual_egress_id: str | None = None
        self._visual_preview_cancel_requested = False
        self._resumable_receipts: tuple[DesktopVisualImportReceipt, ...] = ()
        self.setWindowTitle("导入资料")
        self.resize(720, 680)
        self.setMinimumSize(320, 440)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(12)
        root.addWidget(
            section_title(
                "导入资料",
                "先在本机预览并选择文件，确认后再保存。视觉识别另行选择模型并确认。",
            )
        )

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(12)
        state_card = CardFrame()
        state_layout = QVBoxLayout(state_card)
        state_layout.setContentsMargins(16, 13, 16, 13)
        state_title = QLabel("资料处理状态")
        state_title.setObjectName("CardTitle")
        state_layout.addWidget(state_title)
        for text in (
            "文字内容完整：Word 文字可直接读取，仍需核对题号与页面。",
            "文字已读，图片待识别：图片、公式或版面关系交给视觉模型核对。",
            "图片资料：扫描页面需要视觉模型识别。",
        ):
            label = QLabel("• " + text)
            label.setWordWrap(True)
            label.setObjectName("MutedLabel")
            state_layout.addWidget(label)
        self.corpus_button = QPushButton("打开旧版一轮复习资料包…")
        self.corpus_button.setToolTip("仅适用于本机已有的指定98份解析版资料；普通Word请从上方添加。")
        self.corpus_button.setAccessibleName("预览指定上好课资料包的 98 份解析版 Word，再选择导入")
        self.corpus_button.clicked.connect(self._run_one_round_corpus)
        state_layout.addWidget(self.corpus_button)
        self.source_help_card = state_card

        self.resume_card = CardFrame()
        resume_layout = QVBoxLayout(self.resume_card)
        resume_layout.setContentsMargins(16, 13, 16, 13)
        resume_title = QLabel("已保存的导入批次")
        resume_title.setObjectName("CardTitle")
        resume_layout.addWidget(resume_title)
        self.resume_summary = QLabel()
        self.resume_summary.setObjectName("MutedLabel")
        self.resume_summary.setWordWrap(True)
        resume_layout.addWidget(self.resume_summary)
        self.resume_combo = QComboBox()
        self.resume_combo.setAccessibleName("选择已保存的导入批次")
        self.resume_combo.setMinimumContentsLength(10)
        self.resume_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.resume_combo.currentIndexChanged.connect(self._show_batch_summary)
        resume_layout.addWidget(self.resume_combo)
        self.batch_details_button = QPushButton("查看文件结果／重试失败 Word…")
        self.batch_details_button.setObjectName("QuietButton")
        self.batch_details_button.clicked.connect(self._open_batch_details)
        self.batch_details_button.setVisible(callable(getattr(self.facade, "import_batch_details", None)))
        resume_layout.addWidget(self.batch_details_button)
        self.resume_button = QPushButton("继续所选批次的图片识别")
        self.resume_button.setObjectName("QuietButton")
        self.resume_button.setAccessibleName("继续所选批次的视觉导入；发送前需预览并确认")
        self.resume_button.clicked.connect(self._resume_latest)
        resume_layout.addWidget(
            self.resume_button, alignment=Qt.AlignmentFlag.AlignLeft
        )
        self.resume_card.setVisible(False)
        content_layout.addWidget(self.resume_card)

        type_card = CardFrame()
        form = QFormLayout(type_card)
        form.setContentsMargins(16, 14, 16, 14)
        self.source_type = QComboBox()
        self.source_type.setAccessibleName("资料类型")
        for value in (
            "试卷与答案",
            "教材与课程文件",
            "教师讲义",
            "学生作答",
            "热点资料",
        ):
            self.source_type.addItem(value)
        form.addRow("资料类型", self.source_type)
        format_note = QLabel(
            "支持 PNG、JPEG、WebP、PDF、DOCX；列表顺序就是页面处理顺序。"
        )
        format_note.setObjectName("MutedLabel")
        format_note.setWordWrap(True)
        form.addRow("", format_note)
        self.textbook_note = QLabel("整本教材PDF请用下方专用入口保存，再核对章节页范围和手工笔记。当前题目／讲义导入仍按页处理；按页识别不等于整本教材已经接入。")
        self.textbook_note.setWordWrap(True)
        self.textbook_note.setObjectName("MutedLabel")
        self.textbook_note.setTextFormat(Qt.TextFormat.PlainText)
        self.textbook_button = QPushButton("打开教材，按章节阅读与选材")
        self.textbook_button.setObjectName("QuietButton")
        self.textbook_button.clicked.connect(self._open_textbooks)
        self.textbook_import_button = QPushButton("保存整本教材PDF…")
        self.textbook_import_button.setObjectName("QuietButton")
        self.textbook_import_button.clicked.connect(self._import_whole_textbooks)
        form.addRow("", self.textbook_note)
        form.addRow("", self.textbook_button)
        form.addRow("", self.textbook_import_button)
        def textbook_context(text):
            visible = text == "教材与课程文件"
            self.textbook_note.setVisible(visible)
            self.textbook_button.setVisible(visible)
            self.textbook_import_button.setVisible(visible)
        self.source_type.currentTextChanged.connect(textbook_context)
        textbook_context(self.source_type.currentText())
        content_layout.addWidget(type_card)

        self.question_files = FileSelectionPanel(
            "添加题目页或整份试卷；共享材料与主题内小问请保持原顺序。",
            title="题目页 / 试卷",
            supported_suffixes=VISUAL_IMPORT_SOURCE_SUFFIXES,
            allow_reordering=True,
            accessible_name="题目页或试卷",
        )
        self.answer_files = FileSelectionPanel(
            "只放参考答案页；答案会与题目分开保存，且不会被标成官方答案。",
            title="参考答案页",
            supported_suffixes=VISUAL_IMPORT_SOURCE_SUFFIXES,
            allow_reordering=True,
            accessible_name="参考答案页",
        )
        self.handout_files = FileSelectionPanel(
            "添加教师讲义；Word正文直接提取，嵌入图片保留原图；不能读取的图像另行识别。",
            title="教师讲义",
            supported_suffixes=VISUAL_IMPORT_SOURCE_SUFFIXES,
            allow_reordering=True,
            accessible_name="教师讲义",
        )
        # Preserve the public attribute used by older shell tests and callers;
        # it now refers to the question/试卷 role rather than a mixed pool.
        self.files = self.question_files
        for panel in self._role_panels():
            content_layout.addWidget(panel)
            panel.files_changed.connect(self._preview_inputs_changed)
        # General files first; a historical corpus is not the main import path.
        content_layout.addWidget(state_card)
        self.source_type.currentTextChanged.connect(self._preview_inputs_changed)

        self.provider_card = CardFrame()
        provider_layout = QVBoxLayout(self.provider_card)
        provider_layout.setContentsMargins(16, 14, 16, 14)
        provider_layout.setSpacing(9)
        provider_title = QLabel('第二步：识别扫描件与图片')
        provider_title.setObjectName("CardTitle")
        provider_layout.addWidget(provider_title)
        provider_explanation = QLabel(
            '识别上一步保存的扫描件和图片。完成后请核对题目、答案和截取范围。'
        )
        provider_explanation.setObjectName("MutedLabel")
        provider_explanation.setWordWrap(True)
        provider_layout.addWidget(provider_explanation)
        provider_form = QFormLayout()
        self.provider_combo = QComboBox()
        self.provider_combo.setAccessibleName("用于生成视觉候选的模型")
        provider_form.addRow("视觉模型", self.provider_combo)
        provider_layout.addLayout(provider_form)
        self.provider_note = QLabel()
        self.provider_note.setObjectName("MutedLabel")
        self.provider_note.setWordWrap(True)
        provider_layout.addWidget(self.provider_note)
        self.generate_button = QPushButton("预览发送页面，再识别")
        self.generate_button.setAccessibleName("先查看实际发送页面，确认后生成视觉候选")
        self.generate_button.clicked.connect(self._run_visual)
        provider_layout.addWidget(
            self.generate_button, alignment=Qt.AlignmentFlag.AlignLeft
        )
        self.provider_card.setVisible(False)
        content_layout.addWidget(self.provider_card)
        self.word_history_card = CardFrame()
        word_history_layout = QVBoxLayout(self.word_history_card)
        word_history_layout.setContentsMargins(16, 13, 16, 13)
        word_history_title = QLabel("已导入 Word")
        word_history_title.setObjectName("CardTitle")
        word_history_layout.addWidget(word_history_title)
        self.import_identity_summary = QLabel()
        self.import_identity_summary.setWordWrap(True)
        self.import_identity_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.import_identity_summary.hide()
        word_history_layout.addWidget(self.import_identity_summary)
        self.word_batch_combo = QComboBox()
        self.word_batch_combo.setAccessibleName("选择已保存的 Word 导入批次")
        self.word_batch_combo.setMinimumContentsLength(12)
        self.word_batch_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        word_history_layout.addWidget(self.word_batch_combo)
        self.word_questions_button = QPushButton("逐题预览与挑选…")
        self.word_questions_button.setObjectName("PrimaryButton")
        self.word_questions_button.clicked.connect(self._open_word_questions)
        word_history_layout.addWidget(self.word_questions_button)
        self.word_annotation_status = QLabel()
        self.word_annotation_status.setObjectName("MutedLabel")
        self.word_annotation_status.setTextFormat(Qt.TextFormat.PlainText)
        self.word_annotation_status.setWordWrap(True)
        word_history_layout.addWidget(self.word_annotation_status)
        self.word_annotation_button = QPushButton("补全／重试本批题目标签")
        self.word_annotation_button.setAccessibleName("为当前已保存Word批次补全本地标签建议")
        self.word_annotation_button.setVisible(
            callable(getattr(self.facade, "annotate_imported_word_batch", None))
        )
        self.word_annotation_button.clicked.connect(self._retry_word_annotation)
        word_history_layout.addWidget(self.word_annotation_button)
        self.word_batch_combo.currentIndexChanged.connect(self._show_word_annotation)
        self.word_reference_button = QPushButton("查看 Word 内容并带入备课…")
        self.word_reference_button.setAccessibleName("查看已保存的 Word 内容并带入备课")
        self.word_reference_button.clicked.connect(self._open_word_reference)
        self.word_reference_button.setVisible(False)
        word_history_layout.addWidget(self.word_reference_button)
        self.word_continuation = QWidget()
        continuation_layout = QVBoxLayout(self.word_continuation)
        continuation_layout.setContentsMargins(0, 6, 0, 0)
        note = QLabel("本次相同内容沿用已有来源。选择一份，继续原题目或查看原批次。")
        note.setWordWrap(True)
        continuation_layout.addWidget(note)
        self.continued_source_combo = QComboBox()
        self.continued_source_combo.setAccessibleName("本次继续的已有 Word 来源")
        self.continued_source_combo.setMinimumContentsLength(8)
        self.continued_source_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        continuation_layout.addWidget(self.continued_source_combo)
        self.continue_questions_button = QPushButton("继续所选已有题目…")
        self.continue_original_button = QPushButton("查看所选已有原文…")
        self.continue_progress_button = QPushButton("查看所选原批次进度…")
        for button, mode in ((self.continue_questions_button, "questions"), (self.continue_original_button, "original"), (self.continue_progress_button, "progress")):
            button.clicked.connect(lambda _checked=False, value=mode: self._continue_word_source(value))
            continuation_layout.addWidget(button)
        self.word_continuation.hide()
        word_history_layout.addWidget(self.word_continuation)
        self.word_history_card.setVisible(False)
        content_layout.addWidget(self.word_history_card)
        self.personal_visual_questions_button = QPushButton("已识别图片题 · 逐题预览与挑选…")
        self.personal_visual_questions_button.setObjectName("QuietButton")
        self.personal_visual_questions_button.setVisible(
            callable(getattr(self.facade, "personal_visual_questions", None))
        )
        self.personal_visual_questions_button.clicked.connect(self._open_personal_visual_questions)
        content_layout.addWidget(self.personal_visual_questions_button)
        content_layout.addStretch(1)

        self.scroll = page_scroll(content)
        self.scroll.setObjectName("ImportScroll")
        self._provider_reveal_timer = QTimer(self)
        self._provider_reveal_timer.setSingleShot(True)
        self._provider_reveal_timer.timeout.connect(self._reveal_provider)
        root.addWidget(self.scroll, 1)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setTextVisible(True)
        self.progress.setAccessibleName("资料导入进度")
        root.addWidget(self.progress)
        self.cancel_button = QPushButton("停止当前任务")
        self.cancel_button.setObjectName("QuietButton")
        self.cancel_button.setAccessibleName("停止当前导入任务")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self._cancel_active)
        root.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.status = QLabel("请按题目、答案、讲义分别添加资料；参考答案不能单独保存。")
        self.status.setObjectName("StatusInfo")
        self.status.setWordWrap(True)
        self.status.setAccessibleName("导入状态")
        root.addWidget(self.status)
        self.word_library_button = QPushButton("去本地 Word 题库")
        self.word_library_button.setObjectName("PrimaryAction")
        self.word_library_button.setAccessibleName("去选题中心的本地 Word 题库")
        self.word_library_button.setToolTip("关闭导入窗口，在选题中心查看当前本地资料库全部 Word 题；清空上次检索条件。")
        self.word_library_button.clicked.connect(self._open_word_library)
        self.word_library_button.hide()
        root.addWidget(self.word_library_button, alignment=Qt.AlignmentFlag.AlignLeft)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("QuietButton")
        self.close_button.setAccessibleName("关闭导入窗口")
        self.close_button.clicked.connect(self.reject)
        self.save_button = QPushButton("预览并选择导入")
        self.save_button.setAccessibleName("先在本机预览来源，再选择整份文件导入")
        self.save_button.clicked.connect(self._save)
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.save_button)
        root.addLayout(buttons)
        self.tasks.task_finished.connect(self._task_finished)
        self.tasks.task_cancelled.connect(self._task_cancelled)
        self._load_resumable_batches()
        self._load_word_batches()

    def _role_panels(self) -> tuple[FileSelectionPanel, ...]:
        return (self.question_files, self.answer_files, self.handout_files)

    def _load_resumable_batches(self) -> None:
        try:
            loader = getattr(self.facade, "list_import_batches", None)
            receipts = tuple(loader() if callable(loader) else self.facade.list_resumable_visual_import_batches())
        except (
            AttributeError,
            DesktopFacadeError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ):
            receipts = ()
            set_status(
                self.status,
                "attention",
                "上次保存的视觉导入暂时无法读取；仍可开始新的离线保存。",
            )
        self._resumable_receipts = receipts
        selected = self.resume_combo.currentData()
        self.resume_combo.blockSignals(True)
        self.resume_combo.clear()
        for receipt in receipts:
            names = "、".join(source.filename for source in receipt.sources[:2])
            state = "有失败文件" if receipt.native_failed_count else {
                "failed": "图片待重试", "pending": "图片待处理", "candidate_ready_for_review": "候选待核对",
            }.get(receipt.status, "待核对")
            self.resume_combo.addItem(f"{local_timestamp(receipt.created_at)} · {state} · {names}", receipt.batch_id)
        current = self.resume_combo.findData(selected)
        self.resume_combo.setCurrentIndex(current if current >= 0 else len(receipts) - 1)
        self.resume_combo.blockSignals(False)
        if not receipts:
            self.resume_card.setVisible(False)
            return
        self._show_batch_summary()
        self.resume_card.setVisible(True)

    def _selected_batch(self):
        batch_id = self.resume_combo.currentData()
        return next((receipt for receipt in self._resumable_receipts if receipt.batch_id == batch_id), None)

    def focus_pending_images(self) -> None:
        """Recheck the current receipts and reveal the picker, without sending or resuming."""
        pending = [r for r in self._resumable_receipts if r.visual_queue_count > 0
                   and r.visual_status in ("awaiting_visual_provider", "awaiting_teacher_confirmation", "failed")]
        if not pending:
            if self._resumable_receipts:
                set_status(self.status, "info", "当前没有待识别的图片批次，请返回题库刷新。")
            return
        self.resume_combo.setCurrentIndex(self.resume_combo.findData(pending[-1].batch_id))
        self.resume_combo.setFocus()
        QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(self.resume_combo))

    def _show_batch_summary(self, *_args):
        latest = self._selected_batch()
        if latest is None:
            self.resume_summary.clear()
            return
        self.resume_summary.setText(
            f"{latest.source_type} · {latest.source_count} 份来源。"
            f"Word读取成功 {latest.native_completed_count} 份、失败 {latest.native_failed_count} 份。"
            + ("上次生成未完成；" if latest.visual_status == "failed" else "")
            + ("图片候选已生成，仍待核对。" if latest.visual_status == "completed" else
               f"{latest.visual_queue_count} 份图片资料待处理。")
        )
        self.resume_button.setEnabled(not self._active_task_id and latest.visual_queue_count > 0 and latest.visual_status != "completed")

    def _open_batch_details(self):
        from .import_batch_dialog import ImportBatchDialog

        receipt = self._selected_batch()
        if self._active_task_id or receipt is None:
            return
        dialog = ImportBatchDialog(self.facade, self.tasks, receipt.batch_id, self)
        dialog.exec()
        updated = dialog.receipt
        dialog.deleteLater()
        self._load_resumable_batches()
        self._load_word_batches()
        if updated is not None and self._saved_visual_receipt is not None and self._saved_visual_receipt.batch_id == updated.batch_id:
            self._saved_visual_receipt = updated
            self._show_saved_receipt(updated)

    def _resume_latest(self) -> None:
        if self._active_task_id or not self._resumable_receipts:
            return
        self._saved_visual_receipt = self._selected_batch()
        if self._saved_visual_receipt is None:
            return
        self._show_saved_receipt(self._saved_visual_receipt, resumed=True)
        self._provider_reveal_timer.start(0)

    def _reveal_provider(self) -> None:
        if self.provider_card.isVisible():
            self.scroll.ensureWidgetVisible(self.provider_card)

    def _save(self) -> None:
        if self._active_task_id:
            return
        arguments = {
            "question_files": tuple(self.question_files.paths()),
            "answer_files": tuple(self.answer_files.paths()),
            "handout_files": tuple(self.handout_files.paths()),
            "source_type": self.source_type.currentText().strip(),
        }
        self._start_import_preview(lambda: self.facade.preview_import_files(**arguments))

    def _preview_inputs_changed(self, *_args) -> None:
        self._import_preview_epoch += 1
        self._discard_import_preview()

    def _discard_import_preview(self) -> None:
        preview, self._import_preview_session = self._import_preview_session, None
        if preview:
            try:
                self.facade.discard_import_preview(preview["preview_id"])
            except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
                pass

    def _start_import_preview(self, loader) -> None:
        self._discard_import_preview()
        self._import_preview_epoch += 1
        epoch = self._import_preview_epoch
        self._begin_task("preview", "正在核对文件清单，随后打开原文预览；尚未保存，不调用模型。")
        def operation(_report, cancelled):
            value = loader()
            if cancelled():
                self.facade.discard_import_preview(value["preview_id"])
            return value
        def ready(value):
            if epoch != self._import_preview_epoch:
                if isinstance(value, dict) and value.get("preview_id"):
                    self.facade.discard_import_preview(value["preview_id"])
                return
            self._open_import_preview(value, epoch)
        try:
            self._active_task_id = self.tasks.submit_progress(
                "准备导入前预览", operation, on_success=ready,
                on_failure=self._import_failed,
            )
        except RuntimeError:
            self._active_task_id = None
            self._active_task_kind = None
            self._set_busy(False)
            set_status(self.status, "error", "预览暂时无法启动，尚未保存任何来源。")

    def _open_import_preview(self, preview, epoch) -> None:
        from .import_preview_dialog import ImportPreviewDialog

        if (
            not isinstance(preview, dict)
            or not isinstance(preview.get("preview_id"), str)
            or not isinstance(preview.get("revision"), str)
            or not isinstance(preview.get("sources"), list)
            or not preview["sources"]
        ):
            set_status(self.status, "error", "没有可预览的来源文件，尚未保存。")
            return
        self._import_preview_session = preview
        self._active_task_id = None
        self._active_task_kind = None
        self.cancel_button.hide()
        self._set_busy(False)
        dialog = ImportPreviewDialog(self.facade, self.tasks, preview, self)
        result = dialog.exec()
        selected = list(dialog.selected_source_ids)
        dialog.deleteLater()
        if result != QDialog.DialogCode.Accepted or epoch != self._import_preview_epoch:
            self._discard_import_preview()
            set_status(self.status, "info", "已取消本次导入预览，未保存到个人题库。")
            return
        if not selected:
            self._discard_import_preview()
            set_status(self.status, "attention", "未选择文件，未保存。")
            return
        self._begin_task("commit", f"正在核对并保存所选 {len(selected)} 份完整文件，请稍候。此阶段不能撤销，不调用模型。")
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        try:
            self._active_task_id = self.tasks.submit_progress(
                "保存已预览的所选文件",
                lambda report, cancelled: self.facade.commit_import_preview(
                    preview["preview_id"], preview["revision"], selected,
                    progress_callback=report, should_cancel=cancelled,
                ),
                on_progress=self._import_progress,
                on_success=self._visual_batch_saved,
                on_failure=self._import_failed,
            )
        except RuntimeError:
            self._discard_import_preview()
            self._active_task_id = None
            self._active_task_kind = None
            self._set_busy(False)
            set_status(self.status, "error", "所选文件暂未保存，请重新预览后重试。")

    def _begin_task(self, kind: str, message: str) -> None:
        self._active_task_kind = kind
        self.progress.setRange(0, 3)
        self.progress.setValue(0)
        self.progress.setFormat("正在准备…")
        self.progress.setVisible(True)
        self.cancel_button.setText(
            "停止批量读取" if kind == "corpus" else "停止当前任务"
        )
        self.cancel_button.setVisible(True)
        self.cancel_button.setEnabled(kind != "visual_repair")
        self._set_busy(True)
        set_status(self.status, "info", message)

    def _open_textbooks(self) -> None:
        if self._active_task_id:
            set_status(self.status, "attention", "请等待当前导入结束，再打开教材。")
            return
        self.open_textbooks_requested = True
        self.reject()

    def _import_whole_textbooks(self) -> None:
        if self._active_task_id:
            return
        from .textbook_import_dialog import TextbookImportDialog
        dialog = TextbookImportDialog(self.facade, self.tasks, self)
        files = [path for path in self.question_files.paths() if Path(path).suffix.casefold() == '.pdf']
        if files:
            dialog.files.file_list._append_paths(files)
        imported = []
        dialog.imported.connect(lambda: imported.append(True))
        dialog.exec();dialog.deleteLater()
        if imported:
            self._open_textbooks()

    def _set_busy(self, busy: bool) -> None:
        self.textbook_button.setEnabled(not busy)
        self.textbook_import_button.setEnabled(not busy)
        self.source_type.setEnabled(not busy)
        for panel in self._role_panels():
            panel.setEnabled(not busy)
        self.corpus_button.setEnabled(not busy)
        self.save_button.setEnabled(not busy)
        self.close_button.setEnabled(not busy)
        self.resume_button.setEnabled(not busy)
        self.resume_combo.setEnabled(not busy)
        self.batch_details_button.setEnabled(not busy)
        self.word_batch_combo.setEnabled(not busy)
        self.word_reference_button.setEnabled(
            not busy and self.word_batch_combo.count() > 0
        )
        self.word_questions_button.setEnabled(not busy)
        self.word_library_button.setEnabled(not busy and self.word_batch_combo.count() > 0)
        self.word_continuation.setEnabled(not busy)
        self.personal_visual_questions_button.setEnabled(not busy)
        self.word_annotation_button.setEnabled(not busy and self.word_batch_combo.count() > 0)
        if busy:
            self.generate_button.setEnabled(False)
        else:
            self._update_generate_enabled()
            self._show_batch_summary()

    def _import_progress(self, value: object) -> None:
        payload = value.as_dict() if hasattr(value, "as_dict") else value
        if not isinstance(payload, dict):
            return
        stage = payload.get("stage")
        kind = self._active_task_kind
        if kind == "visual_preview":
            if stage == "completed":
                self.progress.setValue(3)
                text = "本地页面已准备好，等待看图核对；尚未调用模型。"
            elif stage == "planned":
                self.progress.setValue(1)
                text = "正在本机准备发送页面；尚未调用模型。"
            else:
                self.progress.setValue(2)
                text = "正在本机逐份整理发送页面；尚未调用模型。"
            self.progress.setFormat(text)
            set_status(self.status, "info", text)
            return
        if stage == "planned":
            self.progress.setValue(1)
            if kind == "visual":
                text = "第 2/2 步：已核对保存批次"
            else:
                text = "第 1/2 步：正在核对来源（离线）"
        elif stage == "visual_pages":
            self.progress.setValue(2)
            if kind == "visual":
                text = "第 2/2 步：正在逐页生成视觉候选"
            else:
                text = "第 1/2 步：正在整理待视觉资料（不会发送给模型）"
        elif stage == "visual_shard_completed":
            complete, total = payload.get("completed_shards"), payload.get("total_shards")
            if type(complete) is not int or type(total) is not int or not 1 <= complete <= total:
                return
            self.progress.setValue(2)
            action = "已复用本机结果" if payload.get("reused") is True else "提取与裁片复核通过，已保存"
            text = f"图片分片 {complete}/{total}：{action}"
        elif stage == "completed":
            self.progress.setValue(3)
            text = (
                "第 2/2 步：候选已生成"
                if kind == "visual"
                else "第 1/2 步：已保存并分流"
            )
        else:
            return
        self.progress.setFormat(text)
        set_status(self.status, "info", text + "…")

    @staticmethod
    def _source_role_counts(
        receipt: DesktopVisualImportReceipt,
    ) -> tuple[int, int, int]:
        roles = [getattr(item, "role", "") for item in receipt.sources]
        return roles.count("question"), roles.count("answer"), roles.count("handout")

    def _show_saved_receipt(
        self, receipt: DesktopVisualImportReceipt, *, resumed: bool = False
    ) -> None:
        self._remember_word_receipt(receipt, select=True)
        question_count, answer_count, handout_count = self._source_role_counts(receipt)
        word_hint = (" 已保存 Word 可去本地 Word 题库查看实际题目。"
                     if receipt.batch_id in self._word_receipts else "")
        summary = (
            f"来源 {receipt.source_count} 份（题目 {question_count}、答案 {answer_count}、"
            f"讲义 {handout_count}）；当次快速导入统计：完整读取 Word 来源 {receipt.native_quick_count} 份；"
            f"待视觉资料 {receipt.visual_queue_count} 份。"
        ) + word_hint
        if receipt.native_failed_count:
            self.provider_card.setVisible(receipt.visual_queue_count > 0 and receipt.visual_status != "completed")
            if self.provider_card.isVisible():
                self._refresh_visual_profiles()
            set_status(self.status, "attention", receipt.message_zh + word_hint)
            return
        if receipt.visual_status == "completed" or receipt.visual_queue_count <= 0:
            self.provider_card.setVisible(False)
            set_status(
                self.status,
                "success",
                summary + " 候选已保存，待教师复核；本批无需生成视觉候选。",
            )
            return
        self.provider_card.setVisible(True)
        self._refresh_visual_profiles()
        if receipt.visual_status == "failed":
            self.progress.setFormat("视觉候选未生成")
            set_status(
                self.status,
                "error",
                ("已恢复未完成批次。" if resumed else "") + receipt.message_zh + word_hint,
            )
            return
        lead = "已恢复最近一批。" if resumed else "离线保存完成。"
        set_status(
            self.status,
            "success",
            lead + summary + " 可在第二步选择模型生成视觉候选。",
        )

    def _load_word_batches(self) -> None:
        loader = getattr(self.facade, "list_imported_word_batches", None)
        if not callable(loader):
            return
        try:
            for receipt in loader():
                self._remember_word_receipt(receipt, select=True)
        except (DesktopFacadeError, OSError, RuntimeError, TypeError, ValueError):
            set_status(
                self.status,
                "attention",
                "已保存的 Word 列表暂时无法读取；仍可选择新资料并在本机保存。",
            )

    def _remember_word_receipt(
        self, receipt: DesktopVisualImportReceipt, *, select: bool = False
    ) -> None:
        names = [
            item.filename.replace("\\", "/").rsplit("/", 1)[-1]
            for item in receipt.sources
            if item.filename.lower().endswith(".docx")
        ]
        if not receipt.batch_id or not names:
            return
        self._word_receipts[receipt.batch_id] = receipt
        index = self.word_batch_combo.findData(receipt.batch_id)
        label = "、".join(names[:2]) + ("等" if len(names) > 2 else "")
        label += f" · {len(names)} 份 Word"
        if index < 0:
            self.word_batch_combo.addItem(label, receipt.batch_id)
            index = self.word_batch_combo.count() - 1
        else:
            self.word_batch_combo.setItemText(index, label)
        # Same-name, different-byte imports remain independently selectable.
        # A save-record ordinal describes local history, not an inferred edition.
        labels = {}
        for saved_id, saved in self._word_receipts.items():
            word_names = [item.filename.replace("\\", "/").rsplit("/", 1)[-1]
                          for item in saved.sources if item.filename.lower().endswith(".docx")]
            base = "、".join(word_names[:2]) + ("等" if len(word_names) > 2 else "") + f" · {len(word_names)} 份 Word"
            labels.setdefault(base, []).append(saved_id)
        for base, saved_ids in labels.items():
            for ordinal, saved_id in enumerate(saved_ids, 1):
                position = self.word_batch_combo.findData(saved_id)
                if position >= 0:
                    self.word_batch_combo.setItemText(position, (f"保存记录 {ordinal} · " if len(saved_ids) > 1 else "") + base)
        if select:
            self.word_batch_combo.setCurrentIndex(index)
        self.word_history_card.setVisible(True)
        self.word_reference_button.setVisible(True)
        self.word_reference_button.setEnabled(self._active_task_id is None)
        self.word_library_button.setVisible(True)
        self.word_library_button.setEnabled(self._active_task_id is None)

    def _open_word_library(self) -> None:
        if self._active_task_id or self.word_batch_combo.currentData() not in self._word_receipts:
            return
        self._import_preview_epoch += 1
        self._discard_import_preview()
        self.open_word_library_requested = True
        self.accept()

    def _open_word_reference(self) -> None:
        from .import_word_dialog import ImportWordDialog

        batch_id = self.word_batch_combo.currentData()
        if self._active_task_id or batch_id not in self._word_receipts:
            return
        dialog = ImportWordDialog(self.facade, batch_id, self)
        if dialog.exec() == dialog.DialogCode.Accepted and dialog.reference is not None:
            self.preparation_reference = dialog.reference
            self.accept()
        dialog.deleteLater()

    def _open_word_questions(self) -> None:
        from .word_question_dialog import WordQuestionDialog

        if self._active_task_id:
            return
        dialog = WordQuestionDialog(self.facade, self.tasks, self, batch_id=self.word_batch_combo.currentData())
        dialog.basket_changed.connect(self.basket_changed)
        if dialog.exec() == dialog.DialogCode.Accepted and dialog.preparation_reference is not None:
            self.preparation_reference = dialog.preparation_reference
            self.accept()
        dialog.deleteLater()

    def _continue_word_source(self, mode):
        target = self.continued_source_combo.currentData()
        if self._active_task_id or not isinstance(target, dict):
            return
        batch_id = target["batch_id"]
        if mode == "questions":
            from .word_question_dialog import WordQuestionDialog
            dialog = WordQuestionDialog(self.facade, self.tasks, self,
                batch_id=batch_id, initial_source_id=target["source_sha256"],
                required_source_id=target["source_sha256"])
            dialog.basket_changed.connect(self.basket_changed)
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.preparation_reference is not None:
                self.preparation_reference = dialog.preparation_reference
                self.accept()
        elif mode == "original":
            from .import_word_dialog import ImportWordDialog
            dialog = ImportWordDialog(self.facade, batch_id, self,
                initial_source_id=target["archive_source_id"])
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.reference is not None:
                self.preparation_reference = dialog.reference
                self.accept()
        else:
            from .import_batch_dialog import ImportBatchDialog
            dialog = ImportBatchDialog(self.facade, self.tasks, batch_id, self)
            dialog.exec()
        dialog.deleteLater()

    def _open_personal_visual_questions(self) -> None:
        from .personal_visual_question_dialog import PersonalVisualQuestionDialog

        if self._active_task_id:
            return
        dialog = PersonalVisualQuestionDialog(self.facade, self.tasks, self)
        if dialog.exec() == dialog.DialogCode.Accepted and dialog.preparation_reference is not None:
            self.preparation_reference = dialog.preparation_reference
            self.accept()
        dialog.deleteLater()

    def _refresh_visual_profiles(self) -> None:
        selected = self.provider_combo.currentData()
        self.provider_combo.clear()
        try:
            profiles = tuple(self.facade.list_provider_profiles())
        except (
            AttributeError,
            DesktopFacadeError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ):
            profiles = ()
        for profile in profiles:
            # Profile summaries already contain authoritative effective capabilities.
            capabilities = getattr(profile, "capabilities", ())
            if not isinstance(capabilities, (list, tuple)) or not all(
                isinstance(item, str) for item in capabilities
            ):
                continue
            if getattr(profile, "key_saved", False) is not True or not {
                "vision",
                "structured_output",
            }.issubset(capabilities):
                continue
            provider_name = str(getattr(profile, "provider_name", "未命名服务"))
            model_id = str(getattr(profile, "model_id", "未命名模型"))
            data = (
                str(getattr(profile, "profile_id", "")),
                str(getattr(profile, "revision", "")),
            )
            self.provider_combo.addItem(f"{provider_name} / {model_id}", data)
        if selected is not None:
            index = self.provider_combo.findData(selected)
            if index >= 0:
                self.provider_combo.setCurrentIndex(index)
        if self.provider_combo.count() == 0:
            self.provider_note.setText(
                '还没有可用的识图模型。请在“设置”中配置支持图片和结构化输出的模型；已导入资料仍会保留。'
            )
        else:
            self.provider_note.setText(
                "只列出已保存 Key 且同时支持图片输入、结构化输出的模型。"
            )
        self._update_generate_enabled()

    def _update_generate_enabled(self) -> None:
        receipt = self._saved_visual_receipt
        self.generate_button.setEnabled(
            self._active_task_id is None
            and receipt is not None
            and receipt.visual_queue_count > 0
            and receipt.visual_status != "completed"
            and self.provider_combo.count() > 0
        )

    def _run_visual(self) -> None:
        if self._active_task_id:
            return
        receipt = self._saved_visual_receipt
        if receipt is None or receipt.visual_queue_count <= 0:
            return
        self._refresh_visual_profiles()
        selected = self.provider_combo.currentData()
        if not (
            isinstance(selected, tuple)
            and len(selected) == 2
            and all(isinstance(value, str) and value for value in selected)
        ):
            set_status(
                self.status,
                "attention",
                '还没有可用的识图模型，请先在“设置”填写模型和密钥。已导入资料会保留。',
            )
            return
        profile_id, revision = selected
        self._pending_visual_egress = None
        self._visual_preview_cancel_requested = False
        self._begin_task(
            "visual_preview",
            "正在本机准备实际发送页面，完成后逐页核对；尚未调用模型。",
        )
        def prepared(plan):
            # Open only after the preparation worker's finished signal, so its
            # cleanup cannot clear a subsequently started provider task.
            self._pending_visual_egress = (receipt, selected, plan)
        def prepare_pages(report, cancelled):
            plan = self.facade.preview_saved_visual_import_batch(
                batch_id=receipt.batch_id, profile_id=profile_id,
                expected_profile_revision=revision,
                progress_callback=report, should_cancel=cancelled,
            )
            if cancelled() and isinstance(plan, dict):
                self._discard_visual_egress(plan.get("preview_id"))
            return plan
        try:
            self._active_task_id = self.tasks.submit_progress(
                "准备发送页面预览（本地）",
                prepare_pages,
                on_progress=self._import_progress, on_success=prepared,
                on_failure=self._import_failed,
            )
        except (AttributeError, RuntimeError, TypeError):
            self._active_task_id = self._active_task_kind = None
            self.cancel_button.hide()
            self._set_busy(False)
            set_status(self.status, "error", "发送页面预览未能启动，未调用模型；请更新软件后重试。")

    def _discard_visual_egress(self, preview_id) -> None:
        if not isinstance(preview_id, str) or not preview_id:
            return
        discard = getattr(self.facade, "discard_visual_import_egress", None)
        if callable(discard):
            discard(preview_id)

    def _open_visual_egress(self, receipt, selected, plan) -> None:
        from .visual_import_egress_dialog import VisualImportEgressDialog

        preview_id = plan.get("preview_id") if isinstance(plan, dict) else None
        if self._visual_preview_cancel_requested:
            self._discard_visual_egress(preview_id)
            set_status(self.status, "info", "已取消页面准备，未调用模型；已保存来源保留。")
            return
        if (
            not isinstance(plan, dict) or plan.get("batch_id") != receipt.batch_id
            or not isinstance(preview_id, str) or not preview_id
            or not isinstance(plan.get("revision"), str) or not plan["revision"]
        ):
            self._discard_visual_egress(preview_id)
            set_status(self.status, "error", "发送页面清单不完整，未调用模型；请重新预览。")
            return
        dialog = None
        try:
            dialog = VisualImportEgressDialog(
                plan,
                lambda page_id: self.facade.visual_import_egress_image(
                    preview_id, plan["revision"], page_id,
                ),
                self,
            )
            result = dialog.exec()
            reprocess = dialog.selected_reprocess_shards() if result == VisualImportEgressDialog.REVISE_PREVIEW else ()
            repair_options = dialog.selected_repair_records() if result == getattr(VisualImportEgressDialog, "REVISE_REPAIR", 3) else ()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError):
            self._discard_visual_egress(preview_id)
            set_status(self.status, "error", "图片核对窗口未能打开，未调用模型；请重新预览。")
            return
        finally:
            if dialog is not None:
                with suppress(RuntimeError):
                    dialog.deleteLater()
        if result in {VisualImportEgressDialog.REVISE_PREVIEW, getattr(VisualImportEgressDialog, "REVISE_REPAIR", 3)}:
            repair_selection = result == getattr(VisualImportEgressDialog, "REVISE_REPAIR", 3)
            self._begin_task("visual_preview", "正在本机核对恢复范围；未写入、未调用模型。" if repair_selection else
                             "正在本机更新重做范围；尚未调用模型。")
            def revise_pages(report, cancelled):
                try:
                    if cancelled():
                        return None
                    updated = (self.facade.revise_visual_import_repair(preview_id, plan["revision"], repair_options)
                               if repair_selection else
                               self.facade.revise_visual_import_egress(preview_id, plan["revision"], reprocess))
                    if cancelled():
                        self._discard_visual_egress(updated.get("preview_id"))
                    return updated
                finally:
                    self._discard_visual_egress(preview_id)
            def revised(updated):
                self._pending_visual_egress = (receipt, selected, updated)
            try:
                self._active_task_id = self.tasks.submit_progress(
                    "更新发送预览（本地）", revise_pages,
                    on_progress=self._import_progress, on_success=revised, on_failure=self._import_failed,
                )
            except (AttributeError, RuntimeError, TypeError):
                self._discard_visual_egress(preview_id)
                self._active_task_id = self._active_task_kind = None
                self.cancel_button.hide()
                self._set_busy(False)
                set_status(self.status, "error", "发送预览未能更新，未调用模型；请重新预览。")
            return
        if result != QDialog.DialogCode.Accepted:
            self._discard_visual_egress(preview_id)
            set_status(self.status, "info", "已返回，未发送图片、未调用模型；已保存来源保留。")
            return
        if "repair" in plan:
            self._begin_task("visual_repair", "正在保留旧记录并修复本机目录；不调用模型，请等待完成。")
            def repair_directory(report, cancelled):
                try:
                    return self.facade.repair_visual_import_egress(
                        batch_id=receipt.batch_id, preview_id=preview_id, revision=plan["revision"],
                        teacher_confirmed=True, should_cancel=cancelled,
                    )
                finally:
                    self._discard_visual_egress(preview_id)
            def repaired(updated):
                self.progress.setValue(3)
                self.progress.setFormat("本机目录已修复，返回普通预览")
                set_status(self.status, "info", "本机目录已修复，旧记录保留；尚未调用模型。接下来核对普通预览。")
                self._pending_visual_egress = (receipt, selected, updated)
            try:
                self._active_task_id = self.tasks.submit_progress(
                    "修复本机处理目录", repair_directory,
                    on_progress=self._import_progress, on_success=repaired, on_failure=self._import_failed,
                )
            except (AttributeError, RuntimeError, TypeError):
                self._discard_visual_egress(preview_id)
                self._active_task_id = self._active_task_kind = None
                self.cancel_button.hide()
                self._set_busy(False)
                set_status(self.status, "error", "本机修复未启动，未调用模型；可重新打开图片预览。")
            return
        profile_id, revision = selected
        self._visual_egress_id = preview_id
        self._begin_task(
            "visual",
            "正在生成视觉候选；如停止，将在当前页处理结束后停止。",
        )
        try:
            self._active_task_id = self.tasks.submit_progress(
                "生成视觉候选",
                lambda report, cancelled: self.facade.run_saved_visual_import_batch(
                    batch_id=receipt.batch_id,
                    profile_id=profile_id,
                    expected_profile_revision=revision,
                    teacher_confirmed=True,
                    egress_preview_id=preview_id,
                    egress_revision=plan["revision"],
                    progress_callback=report,
                    should_cancel=cancelled,
                ),
                on_progress=self._import_progress,
                on_success=self._visual_completed,
                on_failure=self._import_failed,
            )
        except (RuntimeError, TypeError):
            self._discard_visual_egress(preview_id)
            self._visual_egress_id = None
            self._active_task_id = self._active_task_kind = None
            self.cancel_button.hide()
            self._set_busy(False)
            set_status(self.status, "error", "识别任务未能启动，未调用模型；请重新预览后重试。")

    def _visual_batch_saved(self, receipt: DesktopVisualImportReceipt) -> None:
        self._saved_visual_receipt = receipt
        self.progress.setValue(3)
        self.progress.setFormat("第一步已完成：已保存并分流")
        self._show_saved_receipt(receipt)
        self._load_resumable_batches()
        review = getattr(receipt, "import_review", None)
        self.continued_source_combo.clear()
        self.word_continuation.hide()
        self.import_identity_summary.hide()
        if review is not None:
            for old_receipt in review["reused_receipts"]:
                self._remember_word_receipt(old_receipt)
            for target in review["reused"]:
                self.continued_source_combo.addItem(target["source_name"], target)
            self.word_continuation.setVisible(bool(review["reused"]))
            summary = f"本次新保存 {review['new_count']} 份，继续已有 {len(review['reused'])} 份。"
            if review["version_count"]:
                summary += f"其中 {review['version_count']} 份为同名新版本；旧来源和标签保留，未迁移教师修订。"
            if review["repeated_count"]:
                summary += f"相同内容的 {review['repeated_count']} 个重复选择仅处理一次。"
            self.import_identity_summary.setText(summary)
            self.import_identity_summary.show()
            if not review["new_count"]:
                self.progress.setFormat("已找到原来源，可继续")
                set_status(self.status, "attention" if receipt.native_failed_count else "info",
                    "已找到原来源；原批次仍有读取失败，可在进度中重试。" if receipt.native_failed_count
                    else "已回到已有资料；没有重新导入或补标签。")
                QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(self.word_continuation))
                return
            set_status(self.status, "attention" if receipt.native_failed_count else "success",
                "原件已保存，Word读取仍有失败；请在批次进度中重试。" if receipt.native_failed_count
                else "本次新资料已保存，候选仍待教师核对；旧来源与标签保留。")
        if (
            callable(getattr(self.facade, "annotate_imported_word_batch", None))
            and receipt.batch_id in self._word_receipts
            and not receipt.native_failed_count
        ):
            # Start only after the save worker's finished signal. Its cleanup
            # must not clear the newly started annotation task or preview.
            if self._active_task_id:
                self._pending_word_annotation = receipt.batch_id
            else:
                self._start_word_annotation(receipt.batch_id)

    def _show_word_annotation(self, *_args) -> None:
        batch_id = self.word_batch_combo.currentData()
        self.word_annotation_status.setText(
            self._word_annotation_messages.get(
                batch_id,
                "原Word可逐题查看；本地规则建议与教师标签分开，未确认的属性可在单题中修改。",
            ) if batch_id else ""
        )

    def _retry_word_annotation(self) -> None:
        batch_id = self.word_batch_combo.currentData()
        if not self._active_task_id and batch_id in self._word_receipts:
            self._start_word_annotation(batch_id)

    def _start_word_annotation(self, batch_id: str) -> None:
        annotate = getattr(self.facade, "annotate_imported_word_batch", None)
        if self._active_task_id or not callable(annotate):
            return
        self._word_annotation_messages[batch_id] = "原件已保存，正在整理本批题目及本地标签建议；不调用模型。"
        self._show_word_annotation()
        self._begin_task("word_labels", self._word_annotation_messages[batch_id])
        self.cancel_button.hide()
        self.cancel_button.setEnabled(False)
        try:
            self._active_task_id = self.tasks.submit_progress(
                "整理已导入Word的题目标签",
                lambda _report, _cancelled: annotate(batch_id),
                on_success=lambda result: self._word_annotation_completed(batch_id, result),
                on_failure=lambda _message: self._word_annotation_failed(batch_id),
            )
        except RuntimeError:
            self._active_task_id = None
            self._active_task_kind = None
            self._set_busy(False)
            self._word_annotation_failed(batch_id)

    def _word_annotation_completed(self, batch_id: str, result: object) -> None:
        if (
            not isinstance(result, dict)
            or result.get("batch_id") != batch_id
            or result.get("method") != "local_rules"
            or result.get("model_invoked") is not False
            or result.get("status") not in {"completed", "completed_with_warnings", "no_questions"}
            or type(result.get("question_count")) is not int
            or result["question_count"] < 0
        ):
            self._word_annotation_failed(batch_id)
            return
        total = result["question_count"]
        counts = result.get("valid_label_counts", {})
        valid = counts.get("source_bound_questions") if isinstance(counts, dict) else None
        if type(valid) is not int or not 0 <= valid <= total:
            self._word_annotation_failed(batch_id)
            return
        message = (
            f"本批 {total} 道题可逐题查看，{valid} 道有当前来源绑定的标签记录。"
            "这是本地规则建议，不表示所有属性已确定；教师修改保留，未知信息待核对。"
            if total else "原件已保存，本批未识别到独立题目；可查看原Word核对题号及分界。"
        )
        if result["status"] == "completed_with_warnings":
            message += " 部分标签或来源需核对，请在逐题预览中查看提示。"
        self._word_annotation_messages[batch_id] = message
        self._show_word_annotation()
        self.progress.setValue(3)
        self.progress.setFormat("Word题目与标签整理完成")
        set_status(self.status, "success" if result["status"] == "completed" else "attention", message)

    def _word_annotation_failed(self, batch_id: str) -> None:
        message = "原件已保存，但本批标签未完成；仍可逐题查看原文，稍后点击“补全／重试本批题目标签”。"
        self._word_annotation_messages[batch_id] = message
        self._show_word_annotation()
        self.progress.setFormat("原件已保存，标签可重试")
        set_status(self.status, "attention", message)

    def _visual_completed(self, receipt: DesktopVisualImportReceipt) -> None:
        self._saved_visual_receipt = receipt
        self.progress.setValue(3)
        if receipt.visual_status == "completed":
            self.progress.setFormat("第二步已完成：候选待复核")
            self.provider_card.setVisible(False)
            self.resume_card.setVisible(False)
            set_status(
                self.status,
                "success",
                "候选已生成，待教师逐页复核；可从“已识别图片题”逐题查看、筛选并带入备课。"
                "请对照原页核对内容；这些个人题目没有写入正式题库。",
            )
            return
        self.progress.setFormat("视觉候选未生成")
        self.provider_card.setVisible(True)
        self._refresh_visual_profiles()
        set_status(
            self.status,
            "error",
            receipt.message_zh,
        )

    def _import_failed(self, message: str) -> None:
        self.progress.setFormat("任务未完成")
        if self._active_task_kind == "visual":
            text = f"视觉候选未生成；离线来源仍已保存，可重试。{message}"
        elif self._active_task_kind == "visual_repair":
            text = f"本机目录修复未完成，未调用模型；旧记录保留。请重新打开图片预览核对并恢复。{message}"
        elif self._active_task_kind == "visual_preview":
            text = f"发送页面预览未完成，未调用模型；已保存来源保留。{message}"
        elif self._active_task_kind == "preview":
            text = f"导入预览未完成，尚未保存。{message}"
        else:
            text = f"离线保存未完成。{message}"
        set_status(self.status, "error", text)

    def _run_one_round_corpus(self) -> None:
        if self._active_task_id:
            return
        self._start_import_preview(lambda: self.facade.preview_import_files(
            question_files=(), answer_files=(),
            handout_files=self.facade.teaching_pack_analysis_files(),
            source_type="教师讲义",
        ))

    def _corpus_progress(self, value: object) -> None:
        payload = value.as_dict() if hasattr(value, "as_dict") else value
        if not isinstance(payload, dict):
            return
        total = payload.get("total_documents")
        processed = payload.get("processed_documents")
        failed = payload.get("failed_documents")
        if type(total) is int and total > 0:
            self.progress.setMaximum(total)
        if type(processed) is int:
            self.progress.setValue(processed)
        self.progress.setFormat(f"{processed or 0}/{total or 196} 份")
        self.status.setText(
            f"已处理 {processed or 0} 份，失败 {failed or 0} 份；含图片和公式的题会进入待图片识别列表。"
        )

    def _corpus_saved(self, result: object) -> None:
        payload = result if isinstance(result, dict) else {}
        completed = payload.get("documents_completed", 0)
        quick = payload.get("quick_import_candidates", 0)
        visual = payload.get("visual_completion_candidates", 0)
        paired = payload.get("paired_question_candidates", 0)
        failed = payload.get("documents_failed", 0)
        self.progress.setValue(self.progress.maximum())
        self.progress.setFormat("讲义候选已保存")
        set_status(self.status, "success")
        self.corpus_button.setText("重新预览旧版一轮复习资料包…")
        self.status.setText(
            f"已处理 {completed} 份 Word：{quick} 项原生文字候选，{visual} 项待视觉处理，"
            f"{paired} 项已匹配参考解析，失败 {failed} 个文件；全部仍待教师复核。"
        )

    def _corpus_failed(self, message: str) -> None:
        self.progress.setFormat("批量导入未完成")
        set_status(self.status, "error")
        self.corpus_button.setText("重试旧版一轮复习资料包")
        self.status.setText(message)

    def _cancel_active(self) -> None:
        if self._active_task_kind == "visual_repair":
            set_status(self.status, "info", "正在保留旧记录并完整提交本机修复；请等待完成后返回。")
            return
        if self._active_task_kind == "word_labels":
            set_status(self.status, "info", "原件已保存，正在核对并原子保存本批标签；请等待完成后关闭。")
            return
        if self._active_task_kind == "commit":
            set_status(self.status, "info", "正在完整保存所选文件，请稍候；本阶段不能撤销。")
            return
        if self._active_task_id:
            if self._active_task_kind == "visual_preview":
                self._visual_preview_cancel_requested = True
            self.tasks.cancel(self._active_task_id)
            self.cancel_button.setEnabled(False)
            set_status(self.status, "attention")
            if self._active_task_kind == "visual":
                self.status.setText("已请求停止，将在当前页处理结束后停止。")
            elif self._active_task_kind == "visual_preview":
                self.status.setText("正在停止本地页面准备，当前文件处理结束后停止；未调用模型。")
            elif self._active_task_kind == "corpus":
                self.status.setText("已请求停止批量读取；正在完成当前文件。")
            else:
                self.status.setText("已请求停止；正在完成当前文件的本地处理。")

    def _cancel_corpus(self) -> None:
        # Kept for compatibility with older callers and tests.
        self._cancel_active()

    def _task_cancelled(self, task_id: str, _label: str) -> None:
        if task_id != self._active_task_id:
            return
        self.progress.setFormat("任务已停止")
        set_status(
            self.status,
            "attention",
            "任务已停止；已完成的本地保存不会被改成正式题库记录。",
        )

    def _task_finished(self, task_id: str) -> None:
        if task_id != self._active_task_id:
            return
        if self._active_task_kind == "commit":
            self._discard_import_preview()
        kind = self._active_task_kind
        self._active_task_id = None
        if task_id == self._corpus_task_id:
            self._corpus_task_id = None
        self._active_task_kind = None
        self.cancel_button.setVisible(False)
        self._set_busy(False)
        if kind == "visual":
            preview_id, self._visual_egress_id = self._visual_egress_id, None
            self._discard_visual_egress(preview_id)
        if kind in {"visual_preview", "visual_repair"}:
            pending, self._pending_visual_egress = self._pending_visual_egress, None
            if pending:
                self._open_visual_egress(*pending)
            return
        batch_id, self._pending_word_annotation = self._pending_word_annotation, None
        if batch_id:
            self._start_word_annotation(batch_id)

    def reject(self) -> None:
        if self._active_task_id:
            set_status(self.status, "attention")
            if self._active_task_kind == "visual":
                self.status.setText(
                    '图片仍在识别。可以停止，当前页处理结束后即可关闭。'
                )
            elif self._active_task_kind == "visual_preview":
                self.status.setText("正在本机准备发送页面，未调用模型；可停止，等待当前文件处理结束后关闭。")
            elif self._corpus_task_id:
                self.status.setText("批量读取仍在进行；请先停止并等待任务结束。")
            else:
                self.status.setText("导入内容仍在本机保存；请等待任务结束后再关闭。")
            return
        self._import_preview_epoch += 1
        self._discard_import_preview()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._active_task_id:
            set_status(self.status, "attention")
            if self._active_task_kind == "visual":
                self.status.setText(
                    '图片仍在识别，请先停止，待当前页处理结束后再关闭。'
                )
            elif self._active_task_kind == "visual_preview":
                self.status.setText("正在本机准备发送页面，未调用模型；请先停止并等待当前文件处理结束。")
            elif self._corpus_task_id:
                self.status.setText("批量读取仍在进行；请先停止并等待任务结束。")
            else:
                self.status.setText("导入内容仍在本机保存；请等待任务结束后再关闭。")
            if hasattr(event, "ignore"):
                event.ignore()
            return
        event.accept()
        self._import_preview_epoch += 1
        self._discard_import_preview()


class SettingsDialog(QDialog):
    def __init__(
        self,
        facade: DesktopWorkbenchFacade,
        tasks: DesktopTaskBridge,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.facade = facade
        self.tasks = tasks
        self._active_task_id: str | None = None
        self._profile: ProviderProfileSummary | None = None
        self._testing = False
        self._probe_cancel = threading.Event()
        self.setWindowTitle("设置 · 连接与能力")
        self.resize(760, 700)
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(16)
        root.addWidget(
            section_title(
                "AI 模型设置",
                "先填写连接信息；预算按需展开。保存和本机检查不会调用模型，测试连接会另行确认。",
            )
        )

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(16)
        form_card = CardFrame()
        form = QFormLayout(form_card)
        self._settings_form = form
        form.setContentsMargins(18, 16, 18, 16)
        form.setSpacing(12)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.provider_name = QLineEdit()
        self.provider_name.setPlaceholderText("例如：DeepSeek 或学校模型服务")
        self.provider_name.setAccessibleName("服务商名称")
        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("粘贴服务商提供的接口地址")
        self.base_url.setAccessibleName("模型接口地址")
        self.model_id = QLineEdit()
        self.model_id.setPlaceholderText("直接填写模型名称，包括实验版模型")
        self.model_id.setAccessibleName("模型名称")
        self.max_input_tokens = QLineEdit()
        self.max_input_tokens.setAccessibleName("输入预算，估算 tokens；留空未设置")
        self.max_input_tokens.setValidator(QIntValidator(1, 1_000_000, self.max_input_tokens))
        self.max_input_tokens.setClearButtonEnabled(True)
        self.max_output_tokens = QLineEdit()
        self.max_output_tokens.setAccessibleName("输出上限，tokens；留空未设置")
        self.max_output_tokens.setValidator(QIntValidator(1, 1_000_000, self.max_output_tokens))
        self.max_output_tokens.setClearButtonEnabled(True)
        self.budget_reference = QLabel()
        self.budget_reference.setWordWrap(True)
        self.budget_reference.setObjectName("MutedLabel")
        self.use_reference_button = QPushButton("采用参考值")
        self.use_reference_button.setAccessibleName("填写输入预算和视觉导入输出参考值，仍可修改")
        self.use_reference_button.setAutoDefault(False)
        self.use_reference_button.clicked.connect(self._use_reference_budgets)
        budget_note = QLabel(
            "留空表示未设置，采用各功能默认值；也可填写 1–1,000,000 的整数。"
            "输入预算包含图片的本地估算，不等同于服务端真实 token 计数或计费；"
            "输出上限仍受服务商限制。参考值不是服务商容量保证。"
        )
        budget_note.setWordWrap(True)
        budget_note.setObjectName("MutedLabel")
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText("留空则保持当前保存状态")
        self.key_input.setClearButtonEnabled(True)
        self.key_input.setAccessibleName("API 密钥，输入内容不显示")
        self.key_state = QLabel("密钥状态：正在读取…")
        self.key_state.setObjectName("MutedLabel")
        form.addRow("服务商名称", self.provider_name)
        form.addRow("接口地址（Base URL）", self.base_url)
        form.addRow("模型名称（Model ID）", self.model_id)
        form.addRow("API 密钥（API Key）", self.key_input)
        form.addRow("", self.key_state)
        content_layout.addWidget(form_card)

        self.advanced = CollapsibleSection("高级预算（可留空，沿用各功能默认值）")
        advanced_form = QFormLayout()
        self._budget_form = advanced_form
        advanced_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.api_style = QComboBox()
        self.api_style.setAccessibleName("接口格式")
        self.api_style.addItem("新式响应接口（Responses）", "responses")
        self.api_style.addItem("聊天补全接口（Chat Completions）", "chat_completions")
        self.vision = QCheckBox("允许逐次确认后发送图片")
        self.vision.setAccessibleName("允许逐次确认后发送图片；不代表模型已通过识图测试")
        self.vision.setChecked(True)
        form.addRow("接口格式", self.api_style)
        capability_card = CardFrame()
        capability_layout = QVBoxLayout(capability_card)
        capability_layout.setContentsMargins(18, 14, 18, 14)
        capability_title = QLabel("使用范围与已知能力")
        capability_title.setObjectName("CardTitle")
        capability_layout.addWidget(capability_title)
        capability_layout.addWidget(self.vision)
        self.capability_note = QLabel()
        self.capability_note.setWordWrap(True)
        self.capability_note.setTextFormat(Qt.TextFormat.PlainText)
        self.capability_note.setObjectName("MutedLabel")
        capability_layout.addWidget(self.capability_note)
        content_layout.addWidget(capability_card)
        advanced_form.addRow("输入预算（估算 tokens）", self.max_input_tokens)
        advanced_form.addRow("输出上限（tokens）", self.max_output_tokens)
        advanced_form.addRow("", self.budget_reference)
        advanced_form.addRow("", self.use_reference_button)
        advanced_form.addRow("", budget_note)
        self.advanced.content_layout.addLayout(advanced_form)
        content_layout.addWidget(self.advanced)
        self.scroll = page_scroll(content)
        self.scroll.setObjectName("SettingsScroll")
        root.addWidget(self.scroll, 1)

        self.status = QLabel('保存后可测试连接；发送前会显示测试内容与费用提示。')
        self.status.setObjectName("StatusInfo")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        actions.rejected.connect(self.reject)
        self.environment_button = QPushButton("本机检查")
        self.environment_button.setAutoDefault(False)
        self.environment_button.setAccessibleName("检查运行版本、依赖、图标和本机排版工具；不调用模型")
        self.environment_button.setEnabled(getattr(self.facade, "paths", None) is not None)
        self.environment_button.clicked.connect(self._open_environment)
        actions.addButton(self.environment_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.model_usage_button = QPushButton("用量与费用")
        self.model_usage_button.setAutoDefault(False)
        self.model_usage_button.setAccessibleName("查看本机模型用量、按配置价估算费用和配置价格；不调用模型")
        self.model_usage_button.clicked.connect(self._open_model_usage)
        actions.addButton(self.model_usage_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.cache_maintenance_button = QPushButton("缓存维护")
        self.cache_maintenance_button.setAutoDefault(False)
        self.cache_maintenance_button.setAccessibleName("查看与选择清理可重建本机缓存；原资料与个人记录保留")
        self.cache_maintenance_button.setEnabled(callable(getattr(self.facade, "plan_desktop_cache_cleanup", None)))
        self.cache_maintenance_button.clicked.connect(self._open_cache_maintenance)
        actions.addButton(self.cache_maintenance_button, QDialogButtonBox.ButtonRole.ActionRole)
        close_action = actions.button(QDialogButtonBox.StandardButton.Close)
        if close_action is not None:
            close_action.setText("关闭")
            close_action.setAccessibleName("关闭设置窗口")
            self.close_button = close_action
        else:
            self.close_button = None
        self.save_button = QPushButton("保存设置")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        actions.addButton(self.save_button, QDialogButtonBox.ButtonRole.AcceptRole)
        self.test_button = QPushButton("测试连接")
        self.test_button.setAccessibleName("测试已保存的模型连接")
        self.test_button.setEnabled(False)
        self.test_button.clicked.connect(self._test_connection)
        actions.addButton(self.test_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.stop_test_button = QPushButton("停止测试")
        self.stop_test_button.setVisible(False)
        self.stop_test_button.clicked.connect(self._stop_test)
        actions.addButton(self.stop_test_button, QDialogButtonBox.ButtonRole.ActionRole)
        root.addWidget(actions)
        for field in (
            self.provider_name, self.base_url, self.model_id, self.key_input,
            self.max_input_tokens, self.max_output_tokens,
        ):
            field.textChanged.connect(self._refresh_test_enabled)
        self.base_url.textChanged.connect(self._refresh_budget_reference)
        self.model_id.textChanged.connect(self._refresh_budget_reference)
        self.api_style.currentIndexChanged.connect(self._refresh_budget_reference)
        self.api_style.currentIndexChanged.connect(self._refresh_test_enabled)
        self.vision.toggled.connect(self._refresh_test_enabled)
        self.tasks.task_finished.connect(self._task_finished)
        self._refresh_budget_reference()
        self._refresh_test_enabled()
        self._load()

    def _open_environment(self) -> None:
        from .environment_dialog import EnvironmentDialog
        paths = getattr(self.facade, "paths", None)
        if paths is not None:
            dialog = EnvironmentDialog(paths, self.tasks, self)
            dialog.exec()
            dialog.deleteLater()

    def _open_model_usage(self) -> None:
        from .model_usage_dialog import ModelUsageDialog
        dialog = ModelUsageDialog(self.facade, self.tasks, self)
        dialog.exec()
        dialog.deleteLater()

    def _open_cache_maintenance(self) -> None:
        from .cache_maintenance_dialog import CacheMaintenanceDialog
        dialog = CacheMaintenanceDialog(self.facade, self.tasks, self)
        dialog.cache_cleared.connect(self._cache_maintenance_finished)
        dialog.exec()
        dialog.deleteLater()

    def _cache_maintenance_finished(self, result) -> None:
        if set(result.get("affected_categories", ())).intersection({"word_previews", "word_catalog"}):
            from PySide6.QtWidgets import QApplication
            from .word_question_dialog import WordQuestionDialog
            from .question_explorer_page import QuestionExplorerPage
            for page in QApplication.allWidgets():
                if (isinstance(page, (WordQuestionDialog, QuestionExplorerPage))
                        and getattr(getattr(page.facade, "paths", None), "state_root", None)
                        == getattr(getattr(self.facade, "paths", None), "state_root", None)):
                    page.invalidate_cache_projection()
        if any(item["category"] == "registry" and item["status"] == "cleared" for item in result["items"]):
            from .home_page import HomePage
            from PySide6.QtWidgets import QApplication
            for page in QApplication.allWidgets():
                if not isinstance(page, HomePage) or page.facade.paths.state_root != self.facade.paths.state_root:
                    continue
                page.invalidate_cache_projection()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        for name in ("_settings_form", "_budget_form"):
            form = getattr(self, name, None)
            if form is not None:
                form.setRowWrapPolicy(
                    QFormLayout.RowWrapPolicy.WrapAllRows if self.width() < 580
                    else QFormLayout.RowWrapPolicy.WrapLongRows
                )

    def _matches_saved(self) -> bool:
        profile = self._profile
        try:
            input_tokens, output_tokens = self._token_limits()
        except ValueError:
            return False
        return bool(
            profile
            and not self.key_input.text()
            and self.provider_name.text().strip() == profile.provider_name
            and self.base_url.text().strip() == profile.base_url
            and self.model_id.text().strip() == profile.model_id
            and self.api_style.currentData() == profile.api_style
            and self.vision.isChecked() == ("vision" in profile.capabilities)
            and input_tokens == profile.max_input_tokens
            and output_tokens == profile.max_output_tokens
        )

    @staticmethod
    def _token_limit(field: QLineEdit, label: str) -> int | None:
        text = field.text().strip()
        if not text:
            return None
        if not text.isascii() or not text.isdecimal() or not 1 <= int(text) <= 1_000_000:
            raise ValueError(f"{label}请留空，或填写 1–1,000,000 的整数。")
        return int(text)

    def _token_limits(self) -> tuple[int | None, int | None]:
        return (
            self._token_limit(self.max_input_tokens, "输入预算"),
            self._token_limit(self.max_output_tokens, "输出上限"),
        )

    def _reference_budgets(self) -> tuple[int, int]:
        policy = visual_import_request_policy(
            self.base_url.text().strip(), self.model_id.text().strip(),
            str(self.api_style.currentData()),
        )
        return 64000, int(policy["max_output_tokens"])

    def _refresh_budget_reference(self) -> None:
        input_tokens, output_tokens = self._reference_budgets()
        self.max_input_tokens.setPlaceholderText(f"未设置；输入参考 {input_tokens:,}")
        self.max_output_tokens.setPlaceholderText(f"未设置；视觉导入参考 {output_tokens:,}")
        self.budget_reference.setText(
            f"可选参考：输入预算 {input_tokens:,}；视觉导入输出 {output_tokens:,} tokens。"
            "仅供参考，填写后仍可自行调整。"
        )

    def _use_reference_budgets(self) -> None:
        input_tokens, output_tokens = self._reference_budgets()
        self.max_input_tokens.setText(str(input_tokens))
        self.max_output_tokens.setText(str(output_tokens))

    def _refresh_test_enabled(self) -> None:
        from ..desktop_settings_view import capability_summary
        matches_saved = self._matches_saved()
        self.capability_note.setText(capability_summary(
            self._profile, matches_saved=matches_saved, vision_enabled=self.vision.isChecked()
        ))
        ready = bool(self._profile and self._profile.key_saved and matches_saved)
        self.test_button.setEnabled(ready and not self._active_task_id and not self._testing)
        self.test_button.setToolTip(
            "发送固定短文本，检查已保存的模型配置" if ready else "请先保存模型配置和密钥；修改后需重新保存"
        )

    def _set_form_enabled(self, enabled: bool) -> None:
        for field in (
            self.provider_name, self.base_url, self.model_id, self.key_input,
            self.api_style, self.vision, self.max_input_tokens,
            self.max_output_tokens, self.use_reference_button,
        ):
            field.setEnabled(enabled)
        self.save_button.setEnabled(enabled)
        self.test_button.setEnabled(False)
        if self.close_button is not None:
            self.close_button.setEnabled(enabled)

    def _load(self) -> None:
        self._set_form_enabled(False)
        self._active_task_id = self.tasks.submit(
            "读取模型设置",
            self.facade.list_provider_profiles,
            on_success=self._profiles_loaded,
            on_failure=self._load_failed,
        )

    def _profiles_loaded(self, profiles: tuple[ProviderProfileSummary, ...]) -> None:
        profile = next(
            (item for item in profiles if item.profile_id == "desktop-default"),
            profiles[0] if profiles else None,
        )
        self._profile = profile
        if profile is None:
            self.key_state.setText("密钥状态：未保存")
            return
        self.provider_name.setText(profile.provider_name)
        self.base_url.setText(profile.base_url)
        self.model_id.setText(profile.model_id)
        self.max_input_tokens.setText(
            "" if profile.max_input_tokens is None else str(profile.max_input_tokens)
        )
        self.max_output_tokens.setText(
            "" if profile.max_output_tokens is None else str(profile.max_output_tokens)
        )
        index = self.api_style.findData(profile.api_style)
        if index >= 0:
            self.api_style.setCurrentIndex(index)
        self.vision.setChecked("vision" in profile.capabilities)
        self.key_state.setText(
            "密钥状态：已保存" if profile.key_saved else "密钥状态：未保存"
        )
        if profile.last_connection_test is not None:
            self._show_connection_result(profile.last_connection_test, previous=True)

    def _load_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        self.key_state.setText("密钥状态：无法读取")
        set_status(self.status, "error", message)

    def _save(self) -> None:
        if self._active_task_id:
            return
        try:
            input_tokens, output_tokens = self._token_limits()
        except ValueError as exc:
            self.advanced.toggle.setChecked(True)
            self.advanced._set_expanded(True)
            self.scroll.ensureWidgetVisible(self.max_input_tokens)
            set_status(self.status, "error", str(exc))
            return
        request = ProviderProfileInput(
            provider_name=self.provider_name.text().strip(),
            base_url=self.base_url.text().strip(),
            model_id=self.model_id.text().strip(),
            api_style=str(self.api_style.currentData()),
            vision_enabled=self.vision.isChecked(),
            key_value=self.key_input.text(),
            profile_id=self._profile.profile_id if self._profile else "desktop-default",
            max_input_tokens=input_tokens,
            max_output_tokens=output_tokens,
        )
        self.key_input.clear()
        self._set_form_enabled(False)
        set_status(self.status, "info", "正在保存模型设置…")
        self._active_task_id = self.tasks.submit(
            "保存模型设置",
            lambda: self.facade.save_provider_profile(request),
            on_success=self._saved,
            on_failure=self._save_failed,
        )

    def _saved(self, profile: ProviderProfileSummary) -> None:
        self._profiles_loaded((profile,))
        set_status(self.status, "success", "模型设置已保存；可以点击“测试连接”验证。保存不代表连接成功。")

    def _confirm_connection_test(self, profile: ProviderProfileSummary) -> bool:
        message = QMessageBox(self)
        message.setWindowTitle("确认连接测试")
        message.setIcon(QMessageBox.Icon.Question)
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(
            f"向 {profile.provider_name} 发送一次固定短文本测试？\n\n"
            f"接口：{profile.base_url}\n模型：{profile.model_id}\n"
            f"格式：{profile.api_style}\n\n"
            "将使用本机已保存的密钥，可能产生少量 API 费用。\n"
            "不发送题目、教材、学生资料或图片；不会自动重试。\n"
            "服务商的数据留存政策仍适用。\n\n"
            f"本次发送的完整测试文本：\n{FIXED_SYNTHETIC_PROMPT}"
        )
        send = message.addButton("发送一次测试", QMessageBox.ButtonRole.AcceptRole)
        cancel = message.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        message.setDefaultButton(cancel)
        message.exec()
        return message.clickedButton() is send

    def _test_connection(self) -> None:
        profile = self._profile
        if self._active_task_id or self._testing or not profile:
            return
        if not profile.key_saved or not self._matches_saved():
            set_status(self.status, "attention", "请先保存当前配置和密钥，再测试连接。")
            return
        if not self._confirm_connection_test(profile):
            return
        self._testing = True
        self._probe_cancel.clear()
        self._set_form_enabled(False)
        self.stop_test_button.setVisible(True)
        self.stop_test_button.setEnabled(True)
        set_status(self.status, "info", "正在测试已保存的模型连接…仅发送固定短文本，可点击“停止测试”。")
        self._active_task_id = self.tasks.submit(
            "测试模型连接",
            lambda: self.facade.test_provider_connection(
                profile.profile_id,
                expected_revision=profile.revision,
                confirmed=True,
                is_cancelled=self._probe_cancel.is_set,
            ),
            on_success=self._connection_tested,
            on_failure=self._save_failed,
        )

    def _stop_test(self) -> None:
        if self._testing:
            self._probe_cancel.set()
            self.stop_test_button.setEnabled(False)
            set_status(self.status, "attention", "正在停止测试…已经发出的请求仍可能计费。")

    def _connection_tested(
        self, value: tuple[ProviderConnectionResult, ProviderProfileSummary | None]
    ) -> None:
        result, refreshed = value
        self._profiles_loaded((refreshed,) if refreshed else ())
        self._show_connection_result(result)

    def _show_connection_result(self, result: ProviderConnectionResult, *, previous: bool = False) -> None:
        detail = ("上次测试结果（非实时检测）：" if previous else "") + result.message_zh
        if result.latency_ms is not None:
            detail += f"\n耗时：{result.latency_ms} 毫秒。"
        if result.total_tokens is not None:
            detail += f" 用量：{result.total_tokens} tokens；费用以服务商账单为准。"
        set_status(self.status, "success" if result.status == "succeeded" else "attention", detail)

    def _save_failed(self, message: str) -> None:
        self.save_button.setEnabled(True)
        set_status(self.status, "error", message)

    def _task_finished(self, task_id: str) -> None:
        if task_id != self._active_task_id:
            return
        self._active_task_id = None
        self._testing = False
        self.stop_test_button.setVisible(False)
        self._set_form_enabled(True)
        self._refresh_test_enabled()

    def reject(self) -> None:
        if self._active_task_id:
            set_status(self.status, "attention")
            self.status.setText("设置仍在读取、保存或测试；可先停止测试，等待结束后再关闭。")
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._active_task_id:
            set_status(self.status, "attention")
            self.status.setText("设置仍在读取、保存或测试；可先停止测试，等待结束后再关闭。")
            event.ignore()
            return
        event.accept()


__all__ = ["ImportDialog", "SettingsDialog"]
