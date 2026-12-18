"""Paper assembly coordination and backwards-compatible native exports."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any, Mapping

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..desktop_facade import DesktopFacadeError, PaperPreview
from .components import CardFrame, section_title
from .mixed_paper_panel import MixedPaperPanel
from .paper_composer import PaperComposerModel
from .paper_preview_dialogs import (
    MixedPaperPaginationDialog as MixedPaperPaginationDialog,
)
from .paper_preview_dialogs import MixedPaperPreviewDialog as MixedPaperPreviewDialog
from .paper_preview_dialogs import PaperPreviewDialog
from .paper_projection import normalize_preview_projection
from .paper_widgets import (
    ContinuousPaperPreview,
    PaperInspector,
    QuestionRowWidget,
    ThemeCardWidget,
    ThemeDirectory,
    _label,
    _metric,
    _quiet_button,
)
from .tasks import DesktopTaskBridge


class PaperPage(QWidget):
    """Three-pane native assembly page used by ``TeacherWorkbenchWindow``."""

    preparation_requested = Signal(dict)

    def prepare_leave(self):
        return self._mixed_panel is None or self._mixed_panel.prepare_leave()

    def __init__(
        self,
        facade: Any,
        tasks: DesktopTaskBridge,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.facade = facade
        self.tasks = tasks
        self._export_task = None
        self._export_stopping = False
        self._legacy_closed = False
        if hasattr(tasks, "task_cancelled_detail"):
            tasks.task_cancelled_detail.connect(self._legacy_cancelled)
        if hasattr(tasks, "task_finished"):
            tasks.task_finished.connect(self._legacy_finished)
        basket = facade.basket()
        self._mixed_panel = None
        self._mixed_basket = None
        self._details_pending = False
        legacy_basket = tuple(row for row in basket if row.get("item_kind") not in {"word_question", "personal_visual_theme"})
        self._basket_signature = PaperComposerModel.basket_signature(basket)
        self.model = PaperComposerModel.from_basket(legacy_basket, mode="mock_exam")
        self._restored_draft = False
        state_store = getattr(facade, "state_store", None)
        if state_store is not None and callable(getattr(state_store, "snapshot", None)):
            try:
                snapshot = state_store.snapshot()
                draft = snapshot.get("drafts", {}).get("paper-current") if isinstance(snapshot, Mapping) else None
                payload = draft.get("payload") if isinstance(draft, Mapping) else None
                restored = PaperComposerModel.from_draft_payload(payload, legacy_basket) if isinstance(payload, Mapping) else None
                if restored is not None:
                    self.model = restored
                    self._restored_draft = True
            except Exception:
                # A corrupt/legacy personal draft must not prevent the current
                # basket from opening; the state store remains the source of
                # truth for recovery diagnostics.
                self._restored_draft = False
        self._last_preview: PaperPreview | None = None
        self._preview_dialog: PaperPreviewDialog | None = None
        self._catalog_loading = False
        self._catalog_request_signature: list[str] | None = None
        self._compact_splitter = False
        self._rendering = False
        self._mobile_panel = 1
        self.setObjectName("PaperPage")
        self.setMinimumWidth(0)
        self._build_ui()
        if self._activate_mixed(basket):
            return
        self._render_all()
        if self._restored_draft:
            self.preview_state.setText("已恢复上次编排；请重新打开整卷预览后导出")
        self._load_catalog_if_available()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._legacy_body = QWidget()
        outer.addWidget(self._legacy_body)
        root = QVBoxLayout(self._legacy_body)
        root.setContentsMargins(20, 16, 20, 18)
        root.setSpacing(10)
        root.addWidget(
            section_title(
                "组卷工作台",
                "整道大题是一级单位：左侧排顺序，中间看连续整卷，右侧只编辑当前大题或小问。",
            )
        )

        controls = CardFrame()
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(12, 10, 12, 10)
        mode_row = QHBoxLayout()
        mode_row.addWidget(_label("组卷模式", "CardTitle"))
        self.mock_mode = QRadioButton("模拟考试")
        self.practice_mode = QRadioButton("平时练习")
        self.mock_mode.setChecked(self.model.mode == "mock_exam")
        self.practice_mode.setChecked(self.model.mode == "daily_practice")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.mock_mode)
        self.mode_group.addButton(self.practice_mode)
        mode_row.addWidget(self.mock_mode)
        mode_row.addWidget(self.practice_mode)
        mode_row.addStretch(1)
        controls_layout.addLayout(mode_row)
        fields = QHBoxLayout()
        self.fields_layout = fields
        self.title = QLineEdit()
        self.title.setPlaceholderText("例如：电化学阶段测试")
        self.title.setClearButtonEnabled(True)
        self.subtitle = QLineEdit()
        self.subtitle.setPlaceholderText("可选：本次练习范围或班级说明")
        self.subtitle.setClearButtonEnabled(True)
        self.keywords = QLineEdit()
        self.keywords.setPlaceholderText("可选：教材章节、知识点或题型")
        self.duration_label = _label("时长", "MutedLabel")
        self.duration = QSpinBox()
        self.duration.setRange(1, 300)
        self.duration.setSuffix(" 分钟")
        self.duration.setFixedWidth(110)
        self.hot_topic = QCheckBox("已核验热点情境")
        self.duration_label.setText("考试时长" if self.model.mode == "mock_exam" else "练习时长")
        fields.addWidget(_label("名称", "MutedLabel"))
        fields.addWidget(self.title, 2)
        fields.addWidget(_label("副标题", "MutedLabel"))
        fields.addWidget(self.subtitle, 2)
        fields.addWidget(_label("筛选关键词", "MutedLabel"))
        fields.addWidget(self.keywords, 2)
        fields.addWidget(self.duration_label)
        fields.addWidget(self.duration)
        fields.addWidget(self.hot_topic)
        controls_layout.addLayout(fields)
        self.summary_label = _label("", "MutedLabel")
        controls_layout.addWidget(self.summary_label)
        self.current_details_button = _quiet_button("查看当前卷细目表")
        self.current_details_button.setAccessibleName("进入统一草稿并查看当前卷细目表")
        self.current_details_button.clicked.connect(self.request_current_details)
        controls_layout.addWidget(self.current_details_button)
        self.prompt_blueprint_button = _quiet_button("教材命题提示")
        self.prompt_blueprint_button.setToolTip("选择教材章节和学习目标，离线编译资料提示，不调用模型")
        self.prompt_blueprint_button.clicked.connect(self._open_prompt_blueprint)
        controls_layout.addWidget(self.prompt_blueprint_button)
        self.preparation_button = _quiet_button("将当前组卷带入备课…")
        self.preparation_button.setAccessibleName("预览当前编排文字并追加备课，不调用模型")
        self.preparation_button.clicked.connect(self._prepare_lesson)
        controls_layout.addWidget(self.preparation_button)
        self.title.setText(self.model.title)
        self.subtitle.setText(self.model.subtitle)
        self.keywords.setText(self.model.keywords)
        self.duration.setValue(max(1, min(300, int(self.model.duration_minutes or 60))))
        self.hot_topic.setChecked(self.model.hot_topic)
        score_row = QHBoxLayout()
        self.show_question_scores = QCheckBox("题面显示分数")
        self.show_question_scores.setObjectName("ShowQuestionScores")
        self.show_question_scores.setToolTip(
            "默认不显示；教师版评分答案始终保留分值。原图自带的分数不会被涂改。"
        )
        self.show_question_scores.setChecked(self.model.show_question_scores)
        score_row.addWidget(self.show_question_scores)
        score_row.addStretch(1)
        controls_layout.addLayout(score_row)
        root.addWidget(controls)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("PaperComposerSplitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setMinimumWidth(0)
        self.splitter.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)

        self.directory_card = CardFrame()
        directory_card = self.directory_card
        directory_layout = QVBoxLayout(directory_card)
        directory_layout.setContentsMargins(10, 10, 10, 10)
        directory_layout.addWidget(_label("大题目录", "CardTitle"))
        directory_layout.addWidget(_label("拖动手柄或按 Ctrl+↑/↓ 调整顺序；编号自动重排。", "MutedLabel"))
        self.directory = ThemeDirectory()
        directory_layout.addWidget(self.directory, 1)
        directory_actions = QHBoxLayout()
        self.clear_button = _quiet_button("清空题篮")
        self.clear_button.clicked.connect(self._clear_basket)
        directory_actions.addWidget(self.clear_button)
        directory_actions.addStretch(1)
        directory_layout.addLayout(directory_actions)
        self.splitter.addWidget(directory_card)

        self.center_card = CardFrame()
        center_card = self.center_card
        center_layout = QVBoxLayout(center_card)
        center_layout.setContentsMargins(10, 10, 10, 10)
        center_head = QHBoxLayout()
        center_head.addWidget(_label("连续整卷预览", "CardTitle"))
        center_head.addStretch(1)
        center_head.addWidget(_label("共享材料每道大题只显示一次", "MutedLabel"))
        center_layout.addLayout(center_head)
        self.continuous_preview = ContinuousPaperPreview()
        center_layout.addWidget(self.continuous_preview, 1)
        self.splitter.addWidget(center_card)

        self.inspector_card = CardFrame()
        inspector_card = self.inspector_card
        inspector_layout = QVBoxLayout(inspector_card)
        inspector_layout.setContentsMargins(8, 8, 8, 8)
        inspector_layout.addWidget(_label("当前编辑", "CardTitle"))
        self.inspector = PaperInspector()
        self.inspector.setMinimumHeight(0)
        self.inspector.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.inspector_scroll = QScrollArea()
        self.inspector_scroll.setObjectName("InspectorScroll")
        # Keep the inspector's natural form height so the scroll area can
        # expose the save button on narrow/mobile panes.  Width is fitted to
        # the viewport in ``_fit_inspector`` below.
        self.inspector_scroll.setWidgetResizable(False)
        self.inspector_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inspector_scroll.setMinimumSize(0, 0)
        self.inspector_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.inspector_scroll.setWidget(self.inspector)
        self.inspector.stack.currentChanged.connect(lambda _index: self._fit_inspector())
        inspector_layout.addWidget(self.inspector_scroll, 1)
        self.splitter.addWidget(inspector_card)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 2)
        self.splitter.setSizes([220, 520, 320])
        self._splitter_cards = [self.directory_card, self.center_card, self.inspector_card]
        self.mobile_tabs = QWidget()
        mobile_layout = QHBoxLayout(self.mobile_tabs)
        mobile_layout.setContentsMargins(0, 0, 0, 0)
        mobile_layout.setSpacing(5)
        self.mobile_tab_buttons: list[QPushButton] = []
        for index, text in enumerate(("大题目录", "整卷预览", "当前编辑")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setObjectName("QuietButton")
            button.clicked.connect(
                lambda _checked=False, panel=index: self._show_mobile_panel(panel)
            )
            mobile_layout.addWidget(button, 1)
            self.mobile_tab_buttons.append(button)
        self.mobile_tabs.setVisible(False)
        root.addWidget(self.mobile_tabs)
        root.addWidget(self.splitter, 1)

        actions = QHBoxLayout()
        self.preview_button = QPushButton("整卷预览")
        self.preview_button.setToolTip('按当前顺序、分值和答题空间预览整卷')
        self.preview_button.clicked.connect(self._preview)
        self.export_button = QPushButton("导出")
        self.export_button.setEnabled(False)
        self.export_button.setToolTip("请先打开整卷预览并确认本次预览")
        self.export_button.clicked.connect(self._export)
        self.preview_state = _label("修改后需重新预览", "MutedLabel")
        self.preview_state.setObjectName("PreviewState")
        actions.addWidget(self.preview_button)
        actions.addWidget(self.export_button)
        actions.addWidget(self.preview_state, 1)
        root.addLayout(actions)

        self.cancel_export_button = _quiet_button("停止本次导出")
        self.cancel_export_button.clicked.connect(self._cancel_export)
        self.cancel_export_button.hide()
        root.addWidget(self.cancel_export_button)

        self.mock_mode.toggled.connect(self._mode_changed)
        self.practice_mode.toggled.connect(self._mode_changed)
        self.title.editingFinished.connect(self._title_changed)
        self.subtitle.editingFinished.connect(self._settings_changed)
        self.keywords.editingFinished.connect(self._settings_changed)
        self.duration.valueChanged.connect(lambda _value: self._settings_changed())
        self.hot_topic.toggled.connect(lambda _checked: self._settings_changed())
        self.show_question_scores.toggled.connect(self._score_visibility_changed)
        self.directory.theme_selected.connect(self._select_theme)
        self.directory.order_changed.connect(self._order_changed)
        self.continuous_preview.theme_selected.connect(self._select_theme)
        self.continuous_preview.question_selected.connect(self._select_question)
        self.continuous_preview.edit_requested.connect(self._edit_requested)
        self.continuous_preview.action_requested.connect(self._action_requested)
        self.continuous_preview.theme_expanded_changed.connect(self._theme_expanded)
        self.continuous_preview.question_expanded_changed.connect(self._question_expanded)
        self.inspector.changed.connect(self._inspector_changed)
        self.setTabOrder(self.title, self.keywords)
        self.setTabOrder(self.keywords, self.directory)
        self.setTabOrder(self.directory, self.continuous_preview)
        self.setTabOrder(self.continuous_preview, self.inspector)

    def _activate_mixed(self, basket, *, force=False, details_expectation=None):
        scopes = {row.get("scope", "master") for row in basket if row.get("item_kind") not in {"word_question", "personal_visual_theme"}}
        required = any(row.get("item_kind") in {"word_question", "personal_visual_theme"} for row in basket) or len(scopes) > 1
        required = required or (self._mixed_panel is not None and bool(basket)) or (force and bool(basket))
        if not required or not callable(getattr(self.facade, "paper_basket_projection", None)):
            return False
        if self._mixed_panel is None:
            self._mixed_panel = MixedPaperPanel(self.facade, self.tasks, self.model, self)
            self._mixed_panel._legacy_details_expectation = details_expectation
            self._mixed_panel.load_finished.connect(self._basket_preview_loaded)
            self._mixed_panel.load_finished.connect(self._details_loaded)
            self.layout().addWidget(self._mixed_panel)
        self._legacy_body.hide()
        self._mixed_panel.show()
        if self._mixed_basket != basket:
            self._mixed_basket = deepcopy(basket)
            self._mixed_panel.load()
        return True

    def request_current_details(self):
        # Reuse the saved mixed draft, including its exclusions and overrides.
        # This explicit entry does not request a document/Office preview.
        try:
            basket = self.facade.basket()
        except Exception:
            self.preview_state.setText("题篮暂不能读取，请重新读取后查看细目。")
            return
        if not basket:
            self.preview_state.setText("选题篮为空，请先选题后查看当前卷细目。")
            return
        expectation = None
        if self._mixed_panel is None:
            from ..desktop_mixed_paper_drafts import DRAFT_ID
            try:
                snapshot = self.facade.state_store.draft_snapshot(DRAFT_ID)
            except Exception:
                self.preview_state.setText("草稿状态暂不能读取；原编排保留，请重试。")
                return
            if snapshot.record is not None and not self._confirm_open_saved_mixed_details():
                return
            expectation = (snapshot.revision, snapshot.content_sha256)
        self._details_pending = True
        if not self._activate_mixed(basket, force=True, details_expectation=expectation):
            self._details_pending = False
            self.preview_state.setText("当前资料服务不能读取细目，请重新打开工作台。")
        elif self._mixed_panel._loaded_once and not self._mixed_panel._busy:
            self._details_loaded(not self._mixed_panel._restore_failed)

    def _confirm_open_saved_mixed_details(self):
        return QMessageBox.question(
            self, "已有统一草稿", "已有保存的统一组卷草稿。\n是否打开它的细目表？\n当前旧版编排保留，不覆盖统一草稿。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _details_loaded(self, success):
        if not self._details_pending:
            return
        self._details_pending = False
        if self._mixed_panel is not None:
            if not success and self._mixed_panel._legacy_details_conflict:
                panel, self._mixed_panel = self._mixed_panel, None
                self._mixed_basket = None
                panel.close()
                panel.hide()
                panel.deleteLater()
                self._legacy_body.show()
                self.preview_state.setText("旧版小问编排或草稿版本不能直接沿用；原编排保留，未保存新稿。细目表当前支持完整主题。")
                return
            self._mixed_panel._open_details()

    def request_layout_preview(self):
        """Preview the current basket through the existing frozen DOCX/PDF pipeline."""
        basket = self.facade.basket()
        if not basket:
            self.preview_state.setText("选题篮为空，请先选题。")
            return
        self._basket_preview_pending = True
        if not self._activate_mixed(basket, force=True):
            self._basket_preview_pending = False
            self.preview_state.setText("当前资料服务不支持混合题篮分页，请重新打开工作台。")
            return
        if self._mixed_panel._loaded_once and not self._mixed_panel._busy:
            QTimer.singleShot(0, lambda: self._basket_preview_loaded(True))

    def _basket_preview_loaded(self, success):
        if not getattr(self, "_basket_preview_pending", False):
            return
        self._basket_preview_pending = False
        panel = self._mixed_panel
        if not success or panel is None or panel._busy or panel._restore_failed:
            return
        # This explicit entry previews everything currently selected, in basket
        # order; title/points remain editable in the same composer, not a copy.
        order = [row["key"] for row in self.facade.basket() if row["key"] in panel.model.items]
        if not order:
            panel.status.setText("选题篮暂无可排版的完整题目，请核对来源。")
            return
        panel.model.order = order
        panel.model.excluded = set()
        panel._render()
        panel._save(action="按题篮重排本卷")
        panel._preview_request()

    def _load_catalog_if_available(self) -> None:
        loader = getattr(self.facade, "paper_theme_catalog", None)
        basket = self.facade.basket()
        if not callable(loader) or not basket or self._catalog_loading:
            return
        scopes = {str(item.get("scope") or "master") for item in basket if isinstance(item, Mapping)}
        if len(scopes) != 1:
            self.preview_state.setText("题篮含多个题库范围；请分开组卷后再读取完整大题。")
            return
        scope = next(iter(scopes))
        request_signature = PaperComposerModel.basket_signature(basket)
        self._catalog_request_signature = request_signature
        self._catalog_loading = True
        self.tasks.submit(
            "读取组卷大题详情",
            lambda: {
                "signature": request_signature,
                "scope": scope,
                "catalog": loader(scope),
            },
            on_success=self._catalog_loaded,
            on_failure=lambda _message: self._catalog_failed(),
        )

    def _show_mobile_panel(self, panel: int) -> None:
        if not 0 <= panel < len(self._splitter_cards):
            return
        for index, card in enumerate(self._splitter_cards):
            card.setVisible(index == panel)
        for index, button in enumerate(self.mobile_tab_buttons):
            button.setChecked(index == panel)
        self.splitter.setSizes([max(1, self.splitter.height()), 0, 0] if panel == 0 else [0, max(1, self.splitter.height()), 0] if panel == 1 else [0, 0, max(1, self.splitter.height())])
        self._mobile_panel = panel

    def _catalog_loaded(self, catalog: Any) -> None:
        self._catalog_loading = False
        if self._mixed_panel is not None and self._mixed_panel.isVisible():
            return
        if isinstance(catalog, Mapping) and "catalog" in catalog:
            if catalog.get("signature") != PaperComposerModel.basket_signature(self.facade.basket()):
                # The basket changed while the reader was running; discard the
                # stale result and let the next navigation request refresh it.
                self._catalog_request_signature = None
                return
            catalog = catalog.get("catalog")
        rebuilt = PaperComposerModel.from_basket(
            self.facade.basket(),
            catalog=catalog if isinstance(catalog, Mapping) else None,
            mode=self.model.mode,
            title=self.model.title,
            keywords=self.model.keywords,
            hot_topic=self.model.hot_topic,
            show_question_scores=self.model.show_question_scores,
        )
        rebuilt.subtitle = self.model.subtitle
        rebuilt.duration_minutes = self.model.duration_minutes
        if not rebuilt.themes:
            return
        self.model, unmatched = self.model.preserve_into(rebuilt)
        self._render_all()
        if unmatched:
            self.preview_state.setText("部分旧编排无法精确对应当前来源，未按同名题替换；请核对后重新设置。")

    def _catalog_failed(self) -> None:
        self._catalog_loading = False
        self.preview_state.setText("题面详情仍待读取；可先调整顺序，预览会保留缺口提示。")

    def _open_prompt_blueprint(self) -> None:
        from .prompt_blueprint_dialog import PromptBlueprintDialog

        dialog = PromptBlueprintDialog(self.facade, self.tasks, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()

    def _mode_changed(self, checked: bool) -> None:
        if not checked:
            return
        self.model.set_mode("mock_exam" if self.mock_mode.isChecked() else "daily_practice")
        self.duration_label.setText("考试时长" if self.model.mode == "mock_exam" else "练习时长")
        self._mark_dirty()
        self._render_all()

    def _prepare_lesson(self) -> None:
        # Snapshot only. Do not freeze/approve a paper export, save a draft, or
        # reload the basket (which would discard the teacher's current edits).
        if self._catalog_loading:
            self.preview_state.setText("正在读取所选题目，请待题面加载完成后带入备课。")
            return
        if not self.model.themes:
            self.preview_state.setText("请先从题库加入大题，再带入备课。")
            return
        snapshot = self.model.draft_payload()
        snapshot.update(
            title=self.title.text(),
            subtitle=self.subtitle.text(),
            keywords=self.keywords.text(),
        )
        self.preparation_requested.emit(snapshot)

    def _title_changed(self) -> None:
        value = self.title.text().strip()
        if value != self.model.title:
            self.model.title = value
            self._mark_dirty()
            self._render_all()

    def _settings_changed(self) -> None:
        self.model.subtitle = self.subtitle.text().strip()
        self.model.keywords = self.keywords.text().strip()
        self.model.hot_topic = self.hot_topic.isChecked()
        self.model.duration_minutes = max(1, min(300, int(self.duration.value())))
        self._mark_dirty()

    def _score_visibility_changed(self, checked: bool) -> None:
        self.model.set_show_question_scores(checked)
        self._mark_dirty()
        self._render_all()

    def _mark_dirty(self) -> None:
        self.model.invalidate_preview()
        self._last_preview = None
        self.export_button.setEnabled(False)
        self.preview_state.setText("修改后需重新预览")
        self._save_draft()

    def _theme_expanded(self, theme_key: str, expanded: bool) -> None:
        if expanded:
            self.model.expanded_theme_keys.add(theme_key)
        else:
            self.model.expanded_theme_keys.discard(theme_key)
        # Expansion is view state, not paper content; it should survive a
        # redraw without invalidating a confirmed content snapshot.
        self._save_draft()

    def _question_expanded(
        self, theme_key: str, question_key: str, expanded: bool
    ) -> None:
        token = f"{theme_key}:{question_key}"
        if expanded:
            self.model.expanded_question_keys.add(token)
        else:
            self.model.expanded_question_keys.discard(token)
        self._save_draft()

    def _save_draft(self) -> None:
        store = getattr(self.facade, "state_store", None)
        if store is None:
            return
        try:
            store.save_draft(
                "paper-current",
                {
                    "kind": "paper",
                    "payload": self.model.draft_payload(),
                    "status": "draft",
                },
            )
        except Exception:
            # A transient personal-state failure should not make the visible
            # editor unusable; the next explicit save/preview reports it.
            return

    def _render_all(self) -> None:
        if self._rendering:
            return
        self._rendering = True
        try:
            self.summary_label.setText(
            f"当前 {len(self.model.themes)} 道大题 · {self.model.total_questions} 个小问 · "
            f"{_metric(self.model.total_score, ' 分')} · 预计 {_metric(self.model.total_time, ' 分钟')}"
            )
            self.directory.set_themes(self.model.themes, self.model.selected_theme_key)
            self.continuous_preview.render(self.model)
            selected = self.model.selected_theme()
            if selected is not None:
                if self.model.selected_question_key:
                    question = self.model.selected_question()
                    if question is not None:
                        number = self.model.question_numbers().get(question.key, "第?问")
                        self.inspector.show_question(selected, question, number)
                    else:
                        self.inspector.show_theme(selected, self.model.theme_number(selected.key) or 1)
                else:
                    self.inspector.show_theme(selected, self.model.theme_number(selected.key) or 1)
            else:
                self.inspector.stack.setCurrentWidget(self.inspector.empty)
            self._fit_inspector()
        finally:
            self._rendering = False

    def _select_theme(self, key: str) -> None:
        if key == self.model.selected_theme_key and self.model.selected_question_key is None:
            return
        self.model.select_theme(key)
        self._render_all()

    def _select_question(self, theme_key: str, question_key: str) -> None:
        if (
            theme_key == self.model.selected_theme_key
            and question_key == self.model.selected_question_key
        ):
            return
        self.model.select_question(theme_key, question_key)
        self._render_all()

    def _edit_requested(self, kind: str, key: str) -> None:
        if kind == "theme":
            self.model.select_theme(key)
            self.model.selected_question_key = None
        elif kind == "question" and ":" in key:
            theme_key, question_key = key.split(":", 1)
            self.model.select_question(theme_key, question_key)
        self._render_all()

    def _inspector_changed(self, kind: str, key: str, changes: dict) -> None:
        if kind == "theme":
            self.model.update_theme(key, **changes)
        else:
            if ":" not in key:
                return
            theme_key, question_key = key.split(":", 1)
            self.model.update_question(theme_key, question_key, **changes)
        self._mark_dirty()
        self._render_all()

    def _order_changed(self, keys: list) -> None:
        normalized = [key for key in keys if isinstance(key, str)]
        by_key = {theme.key: theme for theme in self.model.themes}
        if set(normalized) != set(by_key) or len(normalized) != len(by_key):
            return
        self.model.themes = [by_key[key] for key in normalized]
        self._mark_dirty()
        self._render_all()

    def _action_requested(self, key: str, action: str) -> None:
        if ":" in key:
            theme_key, question_key = key.split(":", 1)
            if action == "move_up":
                changed = self.model.move_question(theme_key, question_key, -1)
            elif action == "move_down":
                changed = self.model.move_question(theme_key, question_key, 1)
            elif action == "delete":
                changed = self._confirm_delete("小问") and self.model.remove_question(theme_key, question_key)
            elif action == "replace":
                changed = self._replace_question(theme_key, question_key)
            else:
                changed = False
        else:
            theme_key = key
            if action == "move_up":
                changed = self.model.move_theme(theme_key, -1)
            elif action == "move_down":
                changed = self.model.move_theme(theme_key, 1)
            elif action == "delete":
                changed = self._confirm_delete("大题") and self.model.remove_theme(theme_key)
            elif action == "replace":
                changed = self._replace_theme(theme_key)
            else:
                changed = False
        if changed:
            self._mark_dirty()
            self._render_all()

    def _replace_theme(self, theme_key: str) -> bool:
        choices = [theme for theme in self.model.themes if theme.key != theme_key]
        if not choices:
            self.preview_state.setText("题篮中没有可替换大题；请先到题库加入另一道完整大题。")
            return False
        labels = [f"{theme.title}（{_metric(theme.score, ' 分')}）" for theme in choices]
        value, ok = QInputDialog.getItem(
            self,
            "换一道大题",
            "选择题篮中用于替换的大题：",
            labels,
            0,
            False,
        )
        if not ok:
            return False
        selected = choices[labels.index(value)]
        target_index = next(
            (index for index, theme in enumerate(self.model.themes) if theme.key == theme_key),
            -1,
        )
        if target_index < 0:
            return False
        replacement = deepcopy(selected)
        replacement.key = f"{selected.key}-copy-{self.model.revision + 1}"
        self.model.themes[target_index] = replacement
        self.model.selected_theme_key = replacement.key
        self.model.selected_question_key = None
        return True

    def _replace_question(self, theme_key: str, question_key: str) -> bool:
        candidates = [
            (theme, question)
            for theme in self.model.themes
            for question in theme.questions
            if not (theme.key == theme_key and question.key == question_key)
        ]
        if not candidates:
            self.preview_state.setText("题篮中没有可替换小问；请先加入更多大题。")
            return False
        labels = [f"{theme.title} · {question.response_type}" for theme, question in candidates]
        value, ok = QInputDialog.getItem(
            self,
            "换一个小问",
            "选择题篮中用于替换的小问：",
            labels,
            0,
            False,
        )
        if not ok:
            return False
        _source_theme, source_question = candidates[labels.index(value)]
        target_theme = next((theme for theme in self.model.themes if theme.key == theme_key), None)
        target_index = next(
            (
                index
                for index, question in enumerate(target_theme.questions if target_theme else [])
                if question.key == question_key
            ),
            -1,
        )
        if target_theme is None or target_index < 0:
            return False
        replacement = deepcopy(source_question)
        replacement.key = f"{source_question.key}-copy-{self.model.revision + 1}"
        target_theme.questions[target_index] = replacement
        self.model.selected_question_key = replacement.key
        return True

    def _confirm_delete(self, label: str) -> bool:
        answer = QMessageBox.question(
            self,
            f"删除{label}",
            f"确定从本次组卷中删除这道{label}吗？源题库内容不会被删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _clear_basket(self) -> None:
        if not self.model.themes:
            return
        if not self._confirm_delete("全部大题"):
            return
        clear = getattr(self.facade, "clear_basket", None)
        if callable(clear):
            clear()
        self.model = PaperComposerModel.from_basket(
            [],
            mode=self.model.mode,
            title=self.model.title,
            keywords=self.model.keywords,
            hot_topic=self.model.hot_topic,
            show_question_scores=self.model.show_question_scores,
        )
        self.model.subtitle = self.subtitle.text().strip()
        self.model.duration_minutes = int(self.duration.value())
        self._basket_signature = []
        self._mark_dirty()
        self._render_all()

    def _preview_payload(self) -> dict[str, Any]:
        assembly = deepcopy(self.model.preview or self.model.make_preview())
        return {
            "mode": self.model.mode,
            "title": self.title.text().strip(),
            "subtitle": self.subtitle.text().strip(),
            "keywords": self.keywords.text().strip(),
            "hot_topic": self.hot_topic.isChecked(),
            "show_question_scores": self.model.show_question_scores,
            "duration_minutes": int(self.duration.value()),
            # Send the exact frozen projection (including its snapshot hash)
            # to the facade; rebuilding a second projection here would make
            # approval fail closed because the two hashes differ.
            "assembly": assembly,
        }

    @staticmethod
    def _with_projection(value: Any, projection: dict[str, Any]) -> PaperPreview:
        if isinstance(value, PaperPreview):
            supplied = getattr(value, "preview_model", None)
            source_projection = (
                normalize_preview_projection(supplied)
                if isinstance(supplied, Mapping) and supplied
                else normalize_preview_projection(projection)
            )
            # Keep the formal service snapshot when one is supplied.  The
            # local model remains responsible for edit invalidation, while the
            # dialog renders the authoritative hierarchy unchanged.
            supplied_hash = str(getattr(value, "preview_hash", "") or "")
            if supplied_hash:
                source_projection["preview_snapshot_sha256"] = supplied_hash
            blockers = tuple(
                item
                for item in value.blockers
                if "桌面导出适配仍在迁移" not in str(item)
            )
            return replace(
                value,
                title_zh=str(source_projection.get("title") or value.title_zh),
                mode_zh=str(source_projection.get("mode_label") or value.mode_zh),
                theme_count=len(source_projection.get("themes", [])) or value.theme_count,
                theme_titles=tuple(
                    str(theme.get("title") or "未命名大题")
                    for theme in source_projection.get("themes", [])
                    if isinstance(theme, Mapping)
                ),
                export_ready=False,
                blockers=blockers,
                preview_model=source_projection,
                preview_hash=str(
                    source_projection.get("preview_snapshot_sha256")
                    or projection.get("preview_snapshot_sha256")
                    or ""
                ),
            )
        return PaperPreview(
            preview_id="desktop-preview",
            title_zh=str(projection.get("title") or "未命名组卷"),
            mode_zh=str(projection.get("mode_label") or "组卷"),
            theme_count=len(projection.get("themes", [])),
            theme_titles=tuple(
                str(theme.get("title") or "未命名大题")
                for theme in projection.get("themes", [])
                if isinstance(theme, Mapping)
            ),
            export_ready=False,
            blockers=(),
            preview_model=projection,
            preview_hash=str(projection.get("preview_snapshot_sha256") or ""),
        )

    def _preview(self) -> None:
        if not self.title.text().strip():
            QMessageBox.warning(self, "无法预览", "请先填写试卷或练习名称。")
            self.title.setFocus()
            return
        self.model.keywords = self.keywords.text().strip()
        self.model.hot_topic = self.hot_topic.isChecked()
        projection = self.model.make_preview()
        try:
            value = self.facade.create_paper_preview(self._preview_payload())
        except DesktopFacadeError as exc:
            QMessageBox.warning(self, "无法预览", exc.message_zh)
            return
        except Exception as exc:
            message = getattr(exc, "message_zh", "整卷预览暂时无法生成，请稍后重试。")
            QMessageBox.warning(self, "无法预览", str(message))
            return
        self._last_preview = self._with_projection(value, projection)
        if self._last_preview.preview_hash:
            self.model.preview_hash = self._last_preview.preview_hash
            self.model.preview = normalize_preview_projection(
                self._last_preview.preview_model
            )
        dialog = PaperPreviewDialog(self._last_preview, self)
        self._preview_dialog = dialog
        dialog.preview_confirmed.connect(lambda: self._approve_preview(dialog))
        dialog.exec()
        self._preview_dialog = None

    def _approve_preview(self, dialog: PaperPreviewDialog | None = None) -> None:
        if self._last_preview is None or not self.model.preview_hash:
            return
        approver = getattr(self.facade, "approve_paper_preview", None)
        if callable(approver):
            try:
                result = approver(self._last_preview.preview_id, self.model.preview_hash)
                if isinstance(result, Mapping) and result.get("status") not in {
                    None,
                    "approved",
                }:
                    raise RuntimeError("本次预览确认未被接受")
            except Exception as exc:
                message = getattr(exc, "message_zh", "本次预览确认未保存，请重新打开预览。")
                self.preview_state.setText(str(message))
                self.export_button.setEnabled(False)
                if dialog is not None:
                    dialog.mark_confirmation_failed(str(message))
                return
        self.model.approve(self.model.preview_hash)
        self.preview_state.setText("已确认本次预览，可导出")
        self.export_button.setEnabled(self.model.can_export)
        self._save_draft()
        if dialog is not None:
            dialog.mark_confirmed()

    def _export(self) -> None:
        if self._export_task is not None:
            return
        if not self.model.can_export or self._last_preview is None:
            QMessageBox.information(self, "需要先预览", "请先生成并确认整卷预览，再导出。")
            return
        exporter = getattr(self.facade, "export_paper_preview", None)
        if not callable(exporter):
            self.preview_state.setText("当前桌面导出服务未接入；预览确认已保留在草稿中。")
            return
        self.export_button.setEnabled(False)
        self.preview_state.setText("正在保存导出稿…")
        identity, fingerprint = self._last_preview.preview_id, self.model.preview_hash or ""
        payload = deepcopy(self.model.draft_payload())
        self._export_task = self.tasks.submit(
            "导出整卷预览稿",
            lambda: exporter(identity, fingerprint, payload),
            on_success=self._exported,
            on_failure=self._export_failed,
        )
        self.cancel_export_button.show()

    def _cancel_export(self):
        if self._export_task is not None and not self._export_stopping:
            if self.tasks.cancel(self._export_task) is False:
                return
            self._export_stopping = True
            self.cancel_export_button.setEnabled(False)
            self.preview_state.setText("正在停止本次导出；已有文件保留…")

    def _legacy_cancelled(self, identity, _label, message):
        if identity == self._export_task and not self._legacy_closed:
            self.preview_state.setText(message)

    def _legacy_finished(self, identity):
        if identity == self._export_task:
            self._export_task = None
            self._export_stopping = False
            if not self._legacy_closed:
                self.cancel_export_button.hide()
                self.cancel_export_button.setEnabled(True)
                self.export_button.setEnabled(self.model.can_export)

    def closeEvent(self, event):
        self._cancel_export()
        self._legacy_closed = True
        super().closeEvent(event)

    def _exported(self, value: Any) -> None:
        if self._legacy_closed or self._export_stopping:
            return
        self.export_button.setEnabled(True)
        if isinstance(value, Mapping):
            self.preview_state.setText(str(value.get("message_zh") or "导出稿已保存，可在个人草稿中查看。"))
        else:
            self.preview_state.setText("导出稿已保存，可在个人草稿中查看。")

    def _export_failed(self, message: str) -> None:
        if self._legacy_closed:
            return
        self.export_button.setEnabled(True)
        self.preview_state.setText(message)

    def update_basket_count(self, _count: int | None = None) -> None:
        basket = self.facade.basket()
        if self._activate_mixed(basket):
            return
        if self._mixed_panel is not None and not basket:
            self._mixed_panel._load_epoch += 1
            self._mixed_panel._edited()
            self._mixed_panel.hide()
            self._mixed_basket = None
            self._legacy_body.show()
        incoming_signature = PaperComposerModel.basket_signature(basket)
        current_signature = list(self._basket_signature)
        if not basket:
            if self.model.themes:
                self.model = PaperComposerModel.from_basket(
                    [],
                    mode=self.model.mode,
                    title=self.model.title,
                    keywords=self.model.keywords,
                    hot_topic=self.model.hot_topic,
                    show_question_scores=self.model.show_question_scores,
                )
                self.model.subtitle = self.subtitle.text().strip()
                self.model.duration_minutes = int(self.duration.value())
                self._basket_signature = []
                self._mark_dirty()
                self._render_all()
            return
        if incoming_signature != current_signature:
            rebuilt = PaperComposerModel.from_basket(
                basket,
                mode=self.model.mode,
                title=self.model.title,
                keywords=self.model.keywords,
                hot_topic=self.model.hot_topic,
                show_question_scores=self.model.show_question_scores,
            )
            rebuilt.subtitle = self.subtitle.text().strip()
            rebuilt.duration_minutes = int(self.duration.value())
            self.model, unmatched = self.model.preserve_into(rebuilt)
            self._basket_signature = incoming_signature
            self._mark_dirty()
            self._render_all()
            self._load_catalog_if_available()
            if unmatched:
                self.preview_state.setText("部分旧编排无法精确对应当前来源，未按同名题替换；请重新核对。")

    def resizeEvent(self, event: QResizeEvent) -> None:
        width = event.size().width()
        compact = width < 920
        mobile = width < 700
        if mobile:
            self.fields_layout.setDirection(QBoxLayout.Direction.TopToBottom)
        else:
            self.fields_layout.setDirection(QBoxLayout.Direction.LeftToRight)
        if compact != self._compact_splitter:
            self._compact_splitter = compact
            self.splitter.setOrientation(
                Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
            )
            if compact:
                self.splitter.setSizes([150, 480, 250])
            else:
                self.splitter.setSizes([220, 520, 320])
        if mobile:
            self.mobile_tabs.setVisible(True)
            self._show_mobile_panel(getattr(self, "_mobile_panel", 1))
        else:
            self.mobile_tabs.setVisible(False)
            for card in self._splitter_cards:
                card.setVisible(True)
        super().resizeEvent(event)
        self._fit_inspector()

    def _fit_inspector(self) -> None:
        """Give the nested inspector scroll area a real content rectangle."""

        scroll = getattr(self, "inspector_scroll", None)
        inspector = getattr(self, "inspector", None)
        if scroll is None or inspector is None:
            return
        viewport = scroll.viewport()
        width = max(0, viewport.width())
        if width <= 0:
            return
        hint = inspector.sizeHint()
        height = max(viewport.height(), hint.height())
        inspector.setMinimumWidth(0)
        inspector.setMaximumWidth(16777215)
        inspector.resize(width, height)

    def minimumSizeHint(self) -> QSize:
        # The parent window owns the narrow layout.  Returning a zero-width
        # hint lets the vertical compact splitter fit a 375px viewport instead
        # of expanding the whole window to a child form's long-text width.
        return QSize(0, 0)


__all__ = [
    "ContinuousPaperPreview",
    "PaperInspector",
    "PaperPage",
    "PaperPreviewDialog",
    "QuestionRowWidget",
    "ThemeCardWidget",
    "ThemeDirectory",
]
