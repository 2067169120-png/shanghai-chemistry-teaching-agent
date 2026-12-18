"""Native paper labels, theme directory, question cards and inspector."""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QKeyEvent, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .components import CardFrame
from .paper_composer import (
    ANSWER_STATUS_LABELS,
    ComposerQuestion,
    ComposerTheme,
    PaperComposerModel,
    answer_status,
)


def _label(text: str, object_name: str | None = None) -> QLabel:
    value = QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    if object_name:
        value.setObjectName(object_name)
    value.setWordWrap(True)
    value.setMinimumWidth(0)
    # Ignore unwrapped text width when calculating the page minimum.  Labels
    # still expand to available space and word-wrap, but cannot push a 375px
    # native window into a hidden horizontal canvas.
    value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return value


def _metric(value: Any, unit: str = "") -> str:
    if value is None:
        return "待确认"
    return f"{value}{unit}"


def _quiet_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName("QuietButton")
    button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    return button


def _menu_button(parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setText("⋯")
    button.setToolTip("更多操作")
    button.setAccessibleName("更多操作")
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return button


class ThemeDirectory(QListWidget):
    """A natural-numbered, keyboard-operable theme directory."""

    theme_selected = Signal(str)
    order_changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ThemeDirectory")
        self.setAccessibleName("大题目录")
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setWordWrap(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMinimumWidth(0)
        self.currentItemChanged.connect(self._selection_changed)

    def set_themes(self, themes: list[ComposerTheme], selected_key: str | None) -> None:
        current = selected_key
        self.blockSignals(True)
        self.clear()
        for index, theme in enumerate(themes, start=1):
            item = QListWidgetItem(
                f"第{index}题  {theme.title}\n{_metric(theme.score, ' 分')} · "
                f"{theme.question_count} 小问"
            )
            item.setData(Qt.ItemDataRole.UserRole, theme.key)
            item.setToolTip("拖动整道大题调整顺序；编号会自动更新。")
            self.addItem(item)
        if self.count():
            row = next(
                (
                    index
                    for index in range(self.count())
                    if self.item(index).data(Qt.ItemDataRole.UserRole) == current
                ),
                0,
            )
            self.setCurrentRow(row)
        self.blockSignals(False)

    def _selection_changed(self, item: QListWidgetItem | None, _old: QListWidgetItem | None) -> None:
        if item is not None:
            key = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(key, str):
                self.theme_selected.emit(key)

    def _emit_order(self) -> None:
        keys = [
            self.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.count())
        ]
        self.order_changed.emit([key for key in keys if isinstance(key, str)])

    def dropEvent(self, event: Any) -> None:  # QDropEvent varies between Qt builds
        self.blockSignals(True)
        super().dropEvent(event)
        self.blockSignals(False)
        self._emit_order()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                row = self.currentRow()
                target = row - 1 if event.key() == Qt.Key.Key_Up else row + 1
                if row >= 0 and 0 <= target < self.count():
                    selected_key = self.item(row).data(Qt.ItemDataRole.UserRole)
                    self.blockSignals(True)
                    item = self.takeItem(row)
                    self.insertItem(target, item)
                    self.setCurrentRow(target)
                    self.blockSignals(False)
                    # Restoring the item explicitly avoids Qt's transient
                    # currentItemChanged emission selecting the last row while
                    # QListWidget is being rearranged.
                    if isinstance(selected_key, str):
                        for index in range(self.count()):
                            if self.item(index).data(Qt.ItemDataRole.UserRole) == selected_key:
                                self.blockSignals(True)
                                self.setCurrentRow(index)
                                self.blockSignals(False)
                                break
                    self._emit_order()
                    event.accept()
                    return
        super().keyPressEvent(event)


class QuestionRowWidget(QFrame):
    """Compact one-line question row with an opt-in detail disclosure."""

    selected = Signal(str, str)
    edit_requested = Signal(str, str)
    action_requested = Signal(str, str, str)
    expanded_changed = Signal(str, bool)

    def __init__(
        self,
        theme_key: str,
        question: ComposerQuestion,
        number: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.theme_key = theme_key
        self.question = question
        self.number = number
        self.setObjectName("QuestionRow")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        self.setMinimumWidth(0)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 7, 8, 7)
        root.setSpacing(6)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.disclosure = QToolButton()
        self.disclosure.setCheckable(True)
        self.disclosure.setChecked(False)
        self.disclosure.setArrowType(Qt.ArrowType.RightArrow)
        self.disclosure.setToolTip("展开题面与答案")
        self.disclosure.setAccessibleName(f"{number} 题面展开")
        self.disclosure.clicked.connect(self._toggle)
        header.addWidget(self.disclosure)
        self.number_label = _label(number)
        self.number_label.setObjectName("QuestionNumber")
        self.number_label.setMinimumWidth(0)
        header.addWidget(self.number_label)
        self.response_label = _label(question.response_type)
        self.response_label.setObjectName("QuestionResponse")
        self.response_label.setMinimumWidth(0)
        header.addWidget(self.response_label)
        self.dependency_label = _label(question.dependency)
        self.dependency_label.setObjectName("MutedLabel")
        header.addWidget(self.dependency_label, 1)
        self.meta_label = _label("")
        self.meta_label.setObjectName("QuestionMeta")
        self.meta_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.meta_label)
        self.menu_button = _menu_button(self)
        self._build_menu()
        header.addWidget(self.menu_button)
        root.addLayout(header)

        self.details = QFrame()
        self.details.setObjectName("QuestionDetails")
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(30, 4, 8, 4)
        detail_layout.setSpacing(6)
        self.stem_label = _label("", "QuestionStem")
        detail_layout.addWidget(self.stem_label)
        self.options_label = _label("")
        self.options_label.setObjectName("QuestionOptions")
        detail_layout.addWidget(self.options_label)
        answer_row = QHBoxLayout()
        self.space_label = _label("")
        self.space_label.setObjectName("MutedLabel")
        answer_row.addWidget(self.space_label, 1)
        self.crop_label = _label("")
        self.crop_label.setObjectName("MutedLabel")
        answer_row.addWidget(self.crop_label)
        detail_layout.addLayout(answer_row)
        self.answer_label = _label("")
        self.answer_label.setObjectName("QuestionAnswer")
        detail_layout.addWidget(self.answer_label)
        self.analysis_label = _label("")
        self.analysis_label.setObjectName("MutedLabel")
        detail_layout.addWidget(self.analysis_label)
        self.details.setVisible(False)
        root.addWidget(self.details)
        self.refresh(question, number)

    def _build_menu(self) -> None:
        menu = QMenu(self.menu_button)
        menu.setAccessibleName("小问操作")
        edit = QAction("编辑当前小问", menu)
        edit.triggered.connect(lambda: self.edit_requested.emit(self.theme_key, self.question.key))
        up = QAction("上移小问", menu)
        up.triggered.connect(lambda: self.action_requested.emit(self.theme_key, self.question.key, "move_up"))
        down = QAction("下移小问", menu)
        down.triggered.connect(lambda: self.action_requested.emit(self.theme_key, self.question.key, "move_down"))
        score = QAction("修改分值与答题空间", menu)
        score.triggered.connect(lambda: self.edit_requested.emit(self.theme_key, self.question.key))
        replace = QAction("换一个小问", menu)
        replace.triggered.connect(lambda: self.action_requested.emit(self.theme_key, self.question.key, "replace"))
        remove = QAction("删除小问", menu)
        remove.triggered.connect(lambda: self.action_requested.emit(self.theme_key, self.question.key, "delete"))
        for action in (edit, up, down, score, replace, remove):
            menu.addAction(action)
        self.menu_button.setMenu(menu)

    def _toggle(self, expanded: bool | None = None) -> None:
        if expanded is None:
            expanded = not self.details.isVisible()
        self.details.setVisible(expanded)
        self.disclosure.setChecked(bool(expanded))
        self.disclosure.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.disclosure.setToolTip("收起题面与答案" if expanded else "展开题面与答案")
        self.expanded_changed.emit(self.question.key, bool(expanded))

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.theme_key, self.question.key)
        super().mousePressEvent(event)

    def refresh(self, question: ComposerQuestion, number: str) -> None:
        self.question = question
        self.number = number
        self.number_label.setText(number)
        self.disclosure.setAccessibleName(f"{number} 题面展开")
        self.response_label.setText(question.response_type)
        self.dependency_label.setText(question.dependency)
        answer_text = answer_status(question.answer_status)[0]
        self.meta_label.setText(
            f"{_metric(question.score, ' 分')} · {question.section} · "
            f"{question.difficulty} · {answer_text}"
        )
        self.stem_label.setText(f"题目：{question.stem}")
        self.options_label.setText(
            "选项：" + "；".join(question.options) if question.options else ""
        )
        if question.answer_space is None:
            self.space_label.setText("答题空间：待确认")
        else:
            lines = max(0, int(question.answer_space))
            self.space_label.setText(
                f"答题空间：{'—' if lines == 0 else '□ ' * min(lines, 8) + f'（{lines} 行）'}"
            )
        self.crop_label.setText("题目图片已就绪" if question.crop_available else "题目图片待识别")
        self.answer_label.setText(
            f"参考答案：{question.answer or '当前没有可展示的参考答案。'}\n状态：{answer_text}"
        )
        self.analysis_label.setText(
            f"解析提示：{question.analysis}" if question.analysis else ""
        )


class ThemeCardWidget(QFrame):
    """A first-class theme card; subquestions remain visually subordinate."""

    selected = Signal(str)
    question_selected = Signal(str, str)
    edit_requested = Signal(str, str)
    action_requested = Signal(str, str)
    expanded_changed = Signal(str, bool)
    question_expanded_changed = Signal(str, str, bool)

    def __init__(
        self,
        theme: ComposerTheme,
        theme_number: int,
        numbers: Mapping[str, str],
        *,
        expanded: bool = False,
        preview_mode: bool = False,
        expanded_questions: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.theme = theme
        self.theme_number = theme_number
        self.numbers = numbers
        self.preview_mode = preview_mode
        self.expanded_questions = set(expanded_questions or ())
        self.question_rows: dict[str, QuestionRowWidget] = {}
        self.setObjectName("ThemeCard")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        self.setMinimumWidth(0)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 13, 14, 13)
        root.setSpacing(9)

        heading = QHBoxLayout()
        heading.setSpacing(7)
        self.title_button = QPushButton(f"第{theme_number}题　{theme.title}")
        self.title_button.setObjectName("ThemeTitleButton")
        self.title_button.setFlat(True)
        self.title_button.setStyleSheet("text-align:left; font-weight:700; padding:0;")
        self.title_button.setMinimumWidth(0)
        self.title_button.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.title_button.setToolTip("编辑当前大题")
        self.title_button.clicked.connect(lambda: self.edit_requested.emit("theme", theme.key))
        heading.addWidget(self.title_button, 1)
        self.menu_button = _menu_button(self)
        self._build_menu()
        heading.addWidget(self.menu_button)
        root.addLayout(heading)

        metrics = QGridLayout()
        metrics.setHorizontalSpacing(12)
        metrics.setVerticalSpacing(4)
        self.source_label = _label("")
        self.chapter_label = _label("")
        self.score_label = _label("")
        self.difficulty_label = _label("")
        self.time_label = _label("")
        self.count_label = _label("")
        for value in (
            self.source_label,
            self.chapter_label,
            self.score_label,
            self.difficulty_label,
            self.time_label,
            self.count_label,
        ):
            value.setObjectName("ThemeMeta")
        metrics.addWidget(self.source_label, 0, 0, 1, 2)
        metrics.addWidget(self.chapter_label, 1, 0)
        metrics.addWidget(self.score_label, 1, 1)
        metrics.addWidget(self.time_label, 2, 0)
        metrics.addWidget(self.difficulty_label, 2, 1)
        metrics.addWidget(self.count_label, 3, 0, 1, 2)
        root.addLayout(metrics)
        self.shared_summary_label = _label("")
        self.shared_summary_label.setObjectName("SharedSummary")
        root.addWidget(self.shared_summary_label)

        self.disclosure = QPushButton()
        self.disclosure.setObjectName("LinkButton")
        self.disclosure.setFlat(True)
        self.disclosure.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.disclosure.clicked.connect(self._toggle)
        root.addWidget(self.disclosure, 0, Qt.AlignmentFlag.AlignLeft)

        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(8)
        shared = QFrame()
        shared.setObjectName("SharedMaterial")
        shared_layout = QVBoxLayout(shared)
        shared_layout.setContentsMargins(10, 8, 10, 8)
        shared_layout.addWidget(_label("共享材料 · 本大题仅显示一次", "CardTitle"))
        self.shared_text_label = _label("")
        shared_layout.addWidget(self.shared_text_label)
        body_layout.addWidget(shared)
        table_head = _label("小问　　题型　　分值 · 教材章节 · 难度 · 参考答案状态", "MutedLabel")
        body_layout.addWidget(table_head)
        for question in theme.questions:
            row = QuestionRowWidget(theme.key, question, numbers.get(question.key, "第?问"), self.body)
            row.selected.connect(self.question_selected)
            row.edit_requested.connect(
                lambda theme_key, question_key: self.edit_requested.emit(
                    "question", f"{theme_key}:{question_key}"
                )
            )
            row.action_requested.connect(self._question_action)
            row.expanded_changed.connect(
                lambda question_key, value, theme_key=theme.key: self.question_expanded_changed.emit(
                    theme_key, question_key, value
                )
            )
            if preview_mode:
                row._toggle(True)
            elif f"{theme.key}:{question.key}" in self.expanded_questions:
                row._toggle(True)
            body_layout.addWidget(row)
            self.question_rows[question.key] = row
        self.body.setVisible(expanded or preview_mode)
        root.addWidget(self.body)
        self._refresh()

    def _build_menu(self) -> None:
        menu = QMenu(self.menu_button)
        menu.setAccessibleName("大题操作")
        edit = QAction("编辑当前大题", menu)
        edit.triggered.connect(lambda: self.edit_requested.emit("theme", self.theme.key))
        up = QAction("上移大题", menu)
        up.triggered.connect(lambda: self.action_requested.emit(self.theme.key, "move_up"))
        down = QAction("下移大题", menu)
        down.triggered.connect(lambda: self.action_requested.emit(self.theme.key, "move_down"))
        replace = QAction("换一道大题", menu)
        replace.triggered.connect(lambda: self.action_requested.emit(self.theme.key, "replace"))
        remove = QAction("删除大题", menu)
        remove.triggered.connect(lambda: self.action_requested.emit(self.theme.key, "delete"))
        for action in (edit, up, down, replace, remove):
            menu.addAction(action)
        self.menu_button.setMenu(menu)

    def _question_action(self, theme_key: str, question_key: str, action: str) -> None:
        self.action_requested.emit(f"{theme_key}:{question_key}", action)

    def _toggle(self, _checked: bool = False) -> None:
        visible = not self.body.isVisible()
        self.body.setVisible(visible)
        self.disclosure.setChecked(visible)
        self.expanded_changed.emit(self.theme.key, visible)
        self.disclosure.setText(
            f"收起 {self.theme.question_count} 个小问" if visible else f"查看 {self.theme.question_count} 个小问"
        )

    def _refresh(self) -> None:
        theme = self.theme
        self.title_button.setText(f"第{self.theme_number}题　{theme.title}")
        self.source_label.setText(f"来源：{theme.source}")
        self.chapter_label.setText(f"教材章节：{theme.chapter}")
        self.score_label.setText(f"总分：{_metric(theme.score, ' 分')}")
        self.time_label.setText(f"预计用时：{_metric(theme.time_minutes, ' 分钟')}")
        self.difficulty_label.setText(f"难度：{theme.difficulty}")
        self.count_label.setText(f"小问：{theme.question_count} 个")
        self.shared_summary_label.setText(f"共享材料摘要：{theme.shared_summary}")
        materials = theme.shared_materials
        if materials:
            material_lines = []
            for index, material in enumerate(materials, start=1):
                if not isinstance(material, Mapping):
                    continue
                text = str(
                    material.get("text")
                    or material.get("summary")
                    or "共享材料图片待展开。"
                )
                material_lines.append(f"材料{index}：{text}")
            self.shared_text_label.setText("\n".join(material_lines) or theme.shared_text)
        else:
            self.shared_text_label.setText(theme.shared_text)
        self.disclosure.setText(
            f"收起 {theme.question_count} 个小问"
            if self.body.isVisible()
            else f"查看 {theme.question_count} 个小问"
        )

    def refresh(
        self,
        theme: ComposerTheme,
        theme_number: int,
        numbers: Mapping[str, str],
        expanded_questions: set[str] | None = None,
    ) -> None:
        self.theme = theme
        self.theme_number = theme_number
        self.numbers = numbers
        self.expanded_questions = set(expanded_questions or ()) if expanded_questions is not None else self.expanded_questions
        # Rebuilding rows keeps the projection simple and prevents stale
        # source numbering after a move/delete operation.
        parent_layout = self.body.layout()
        # Keep the shared-material block and the compact-table header.  Only
        # question rows are rebuilt after a reorder/edit.
        while parent_layout.count() > 2:
            item = parent_layout.takeAt(2)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.question_rows.clear()
        for question in theme.questions:
            row = QuestionRowWidget(theme.key, question, numbers.get(question.key, "第?问"), self.body)
            row.selected.connect(self.question_selected)
            row.edit_requested.connect(
                lambda theme_key, question_key: self.edit_requested.emit(
                    "question", f"{theme_key}:{question_key}"
                )
            )
            row.action_requested.connect(self._question_action)
            row.expanded_changed.connect(
                lambda question_key, value, theme_key=theme.key: self.question_expanded_changed.emit(
                    theme_key, question_key, value
                )
            )
            if self.preview_mode:
                row._toggle(True)
            elif f"{theme.key}:{question.key}" in self.expanded_questions:
                row._toggle(True)
            parent_layout.addWidget(row)
            self.question_rows[question.key] = row
        self._refresh()


class ContinuousPaperPreview(QScrollArea):
    """Scrollable, paper-order preview in the centre pane."""

    theme_selected = Signal(str)
    question_selected = Signal(str, str)
    edit_requested = Signal(str, str)
    action_requested = Signal(str, str)
    theme_expanded_changed = Signal(str, bool)
    question_expanded_changed = Signal(str, str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ContinuousPaperPreview")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(0)
        self.viewport_widget = QWidget()
        self.viewport_widget.setObjectName("PaperPreviewViewport")
        self.viewport_widget.setMinimumWidth(0)
        self.viewport_widget.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.layout = QVBoxLayout(self.viewport_widget)
        self.layout.setContentsMargins(7, 7, 7, 18)
        self.layout.setSpacing(12)
        self.setWidget(self.viewport_widget)
        self.theme_cards: dict[str, ThemeCardWidget] = {}

    def _theme_expanded(self, key: str, expanded: bool) -> None:
        self.theme_expanded_changed.emit(key, expanded)

    def _question_expanded(self, theme_key: str, question_key: str, expanded: bool) -> None:
        self.question_expanded_changed.emit(theme_key, question_key, expanded)

    def _fit_width(self) -> None:
        width = self.viewport().width()
        if width > 0:
            # Explicitly pin the canvas to the visible viewport.  This keeps
            # long Chinese labels wrapping inside the card instead of making a
            # hidden horizontal scrollbar appear on narrow windows.
            self.viewport_widget.setFixedWidth(width)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_width()

    def render(self, model: PaperComposerModel) -> None:
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.theme_cards.clear()
        if model.mode == "mock_exam":
            cover = CardFrame()
            cover_layout = QVBoxLayout(cover)
            cover_layout.setContentsMargins(14, 13, 14, 13)
            cover_layout.addWidget(_label(model.title.strip() or "未命名模拟考试", "PageTitle"))
            cover_layout.addWidget(_label("模拟考试 · 姓名：________　班级：________", "MutedLabel"))
            cover_layout.addWidget(
                _label(
            f"大题 {len(model.themes)} 道 · {model.total_questions} 个小问 · "
                    f"{_metric(model.total_score, ' 分')} · 预计 {_metric(model.total_time, ' 分钟')}",
                    "MutedLabel",
                )
            )
            self.layout.addWidget(cover)
        else:
            header = CardFrame()
            header_layout = QVBoxLayout(header)
            header_layout.setContentsMargins(14, 13, 14, 13)
            header_layout.addWidget(_label(model.title.strip() or "未命名平时练习", "PageTitle"))
            header_layout.addWidget(
                _label(
                    f"平时练习 · {len(model.themes)} 道大题 · {model.total_questions} 个小问 · "
                    f"预计 {_metric(model.total_time, ' 分钟')}",
                    "MutedLabel",
                )
            )
            self.layout.addWidget(header)
        numbers = model.question_numbers()
        for index, theme in enumerate(model.themes, start=1):
            card = ThemeCardWidget(
                theme,
                index,
                numbers,
                # The editor keeps the compact rows visible but leaves each
                # stem/answer disclosure closed.  The dedicated dialog is the
                # place where the complete paper is expanded for review.
                expanded=True,
                preview_mode=False,
                expanded_questions={
                    f"{theme.key}:{question.key}"
                    for question in theme.questions
                    if f"{theme.key}:{question.key}" in model.expanded_question_keys
                },
                parent=self.viewport_widget,
            )
            card.selected.connect(self.theme_selected)
            card.question_selected.connect(self.question_selected)
            card.edit_requested.connect(self.edit_requested)
            card.action_requested.connect(self.action_requested)
            card.expanded_changed.connect(self._theme_expanded)
            card.question_expanded_changed.connect(self._question_expanded)
            self.layout.addWidget(card)
            self.theme_cards[theme.key] = card
        if not model.themes:
            empty = CardFrame()
            empty_layout = QVBoxLayout(empty)
            empty_layout.addWidget(_label("还没有加入大题", "CardTitle"))
            empty_layout.addWidget(_label("请先到题库加入完整大题；这里会按最终顺序连续预览。"))
            self.layout.addWidget(empty)
        self.layout.addStretch(1)
        self._fit_width()


class PaperInspector(QWidget):
    """Edit only the selected theme or question."""

    changed = Signal(str, str, dict)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PaperInspector")
        self.setMinimumWidth(0)
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        self.context = _label("从左侧目录或中间预览选择当前项。", "MutedLabel")
        root.addWidget(self.context)
        self.stack = QStackedWidget()
        self.stack.setMinimumWidth(0)
        root.addWidget(self.stack, 1)
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addWidget(_label("当前未选择编辑项", "CardTitle"))
        empty_layout.addWidget(_label("右侧只保留一个当前编辑表单，避免全卷表单同时堆叠。"))
        empty_layout.addStretch(1)
        self.stack.addWidget(self.empty)
        self.theme_form = self._build_theme_form()
        self.question_form = self._build_question_form()
        self.stack.addWidget(self.theme_form)
        self.stack.addWidget(self.question_form)
        self._theme_key: str | None = None
        self._question_key: str | None = None
        self._loading = False

    @staticmethod
    def _add_field(layout: QVBoxLayout, title: str, widget: QWidget) -> None:
        layout.addWidget(_label(title, "MutedLabel"))
        layout.addWidget(widget)

    def _build_theme_form(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.theme_title = QLineEdit()
        self.theme_source = QPlainTextEdit()
        self.theme_source.setMaximumHeight(66)
        self.theme_chapter = QLineEdit()
        self.theme_time = QSpinBox()
        self.theme_time.setRange(1, 300)
        self.theme_difficulty = QComboBox()
        self.theme_difficulty.addItems(["难度待确认", "基础", "中档", "挑战"])
        self.theme_shared_summary = QPlainTextEdit()
        self.theme_shared_summary.setMaximumHeight(66)
        self.theme_shared_text = QPlainTextEdit()
        self.theme_shared_text.setMaximumHeight(110)
        for title, widget in (
            ("大题标题", self.theme_title),
            ("来源（教师可读）", self.theme_source),
            ("教材章节", self.theme_chapter),
            ("预计用时（分钟）", self.theme_time),
            ("难度", self.theme_difficulty),
            ("共享材料摘要", self.theme_shared_summary),
            ("共享材料正文", self.theme_shared_text),
        ):
            self._add_field(layout, title, widget)
        save = QPushButton("保存大题修改")
        save.clicked.connect(self._emit_theme)
        layout.addWidget(save)
        layout.addStretch(1)
        return page

    def _build_question_form(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.question_response = QComboBox()
        self.question_response.addItems(
            [
                "题型待确认",
                "单项选择",
                "多项选择",
                "填空",
                "方程式书写",
                "电极反应式",
                "计算",
                "原因解释",
                "实验评价",
                "流程分析",
                "结构推断",
                "同分异构体",
                "合成路线",
            ]
        )
        self.question_score = QSpinBox()
        self.question_score.setRange(1, 30)
        self.question_space = QSpinBox()
        self.question_space.setRange(0, 20)
        self.question_section = QLineEdit()
        self.question_difficulty = QComboBox()
        self.question_difficulty.addItems(["难度待确认", "基础", "中档", "挑战"])
        self.question_answer_status = QComboBox()
        for value, (text, _tone) in ANSWER_STATUS_LABELS.items():
            if self.question_answer_status.findText(text) < 0:
                self.question_answer_status.addItem(text, value)
        self.question_stem = QPlainTextEdit()
        self.question_stem.setMaximumHeight(110)
        self.question_answer = QPlainTextEdit()
        self.question_answer.setMaximumHeight(82)
        self.question_analysis = QPlainTextEdit()
        self.question_analysis.setMaximumHeight(82)
        for title, widget in (
            ("题型", self.question_response),
            ("分值", self.question_score),
            ("答题空间（行）", self.question_space),
            ("教材章节", self.question_section),
            ("难度", self.question_difficulty),
            ("参考答案状态", self.question_answer_status),
            ("题面", self.question_stem),
            ("参考答案", self.question_answer),
            ("解析提示", self.question_analysis),
        ):
            self._add_field(layout, title, widget)
        note = _label("完整题面和答案只在展开或编辑当前小问时显示。", "MutedLabel")
        layout.addWidget(note)
        save = QPushButton("保存小问修改")
        save.clicked.connect(self._emit_question)
        layout.addWidget(save)
        layout.addStretch(1)
        return page

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        index = combo.findText(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def show_theme(self, theme: ComposerTheme, number: int) -> None:
        self._loading = True
        self._theme_key = theme.key
        self._question_key = None
        self.context.setText(f"第{number}题 · 当前编辑大题")
        self.theme_title.setText(theme.title)
        self.theme_source.setPlainText(theme.source)
        self.theme_chapter.setText(theme.chapter)
        self.theme_time.setValue(max(1, theme.time_minutes or 1))
        self._set_combo(self.theme_difficulty, theme.difficulty)
        self.theme_shared_summary.setPlainText(theme.shared_summary)
        self.theme_shared_text.setPlainText(theme.shared_text)
        self.stack.setCurrentWidget(self.theme_form)
        self._loading = False

    def show_question(self, theme: ComposerTheme, question: ComposerQuestion, number: str) -> None:
        self._loading = True
        self._theme_key = theme.key
        self._question_key = question.key
        self.context.setText(f"{number} · {theme.title} · 当前编辑小问")
        self._set_combo(self.question_response, question.response_type)
        self.question_score.setValue(max(1, question.score or 1))
        self.question_space.setValue(max(0, question.answer_space or 0))
        self.question_section.setText(question.section)
        self._set_combo(self.question_difficulty, question.difficulty)
        answer_index = self.question_answer_status.findData(question.answer_status)
        if answer_index < 0:
            answer_index = self.question_answer_status.findText(question.answer_label)
        self.question_answer_status.setCurrentIndex(max(0, answer_index))
        self.question_stem.setPlainText(question.stem)
        self.question_answer.setPlainText(question.answer)
        self.question_analysis.setPlainText(question.analysis)
        self.stack.setCurrentWidget(self.question_form)
        self._loading = False

    def _emit_theme(self) -> None:
        if self._loading or not self._theme_key or self._question_key:
            return
        self.changed.emit(
            "theme",
            self._theme_key,
            {
                "title": self.theme_title.text(),
                "source": self.theme_source.toPlainText(),
                "chapter": self.theme_chapter.text(),
                "time_minutes": self.theme_time.value(),
                "difficulty": self.theme_difficulty.currentText(),
                "shared_summary": self.theme_shared_summary.toPlainText(),
                "shared_text": self.theme_shared_text.toPlainText(),
            },
        )

    def _emit_question(self) -> None:
        if self._loading or not self._theme_key or not self._question_key:
            return
        self.changed.emit(
            "question",
            f"{self._theme_key}:{self._question_key}",
            {
                "response_type": self.question_response.currentText(),
                "score": self.question_score.value(),
                "answer_space": self.question_space.value(),
                "section": self.question_section.text(),
                "difficulty": self.question_difficulty.currentText(),
                "answer_status": str(self.question_answer_status.currentData() or "review"),
                "stem": self.question_stem.toPlainText(),
                "answer": self.question_answer.toPlainText(),
                "analysis": self.question_analysis.toPlainText(),
            },
        )
