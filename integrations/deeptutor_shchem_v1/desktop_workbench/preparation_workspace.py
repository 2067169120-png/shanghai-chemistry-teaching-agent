"""Pin the existing actions, not copies, around the existing preparation editor."""
from __future__ import annotations

from itertools import pairwise

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QFrame,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionToolButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class WrappingControlLayout(QLayout):
    """Wrap the actual controls at their styled, fully readable widths."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self):
        return True

    @staticmethod
    def _readable_size(item):
        widget = item.widget()
        size = item.sizeHint().expandedTo(item.minimumSize())
        if isinstance(widget, (QPushButton, QToolButton)):
            # sizeHint alone is insufficient under QSS: the style's label
            # rectangle must still contain the full text after its padding.
            widget.ensurePolished()
            option = QStyleOptionButton() if isinstance(widget, QPushButton) else QStyleOptionToolButton()
            widget.initStyleOption(option)
            option.rect = QRect(QPoint(), size)
            width = widget.fontMetrics().horizontalAdvance(widget.text())
            if isinstance(widget, QPushButton):
                contents = widget.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, widget)
                size.setWidth(size.width() + max(0, width - contents.width()))
            else:
                contents = QSize(width, widget.fontMetrics().height())
                size = size.expandedTo(widget.style().sizeFromContents(
                    QStyle.ContentsType.CT_ToolButton, option, contents, widget))
        return size

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(self._readable_size(item))
        left, top, right, bottom = self.getContentsMargins()
        return size + QSize(left + right, top + bottom)

    def sizeHint(self):
        return self.minimumSize()

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def _arrange(self, rect, *, apply):
        left, top, right, bottom = self.getContentsMargins()
        available = max(0, rect.width() - left - right)
        lines = []
        line = []
        used = 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = self._readable_size(item)
            following = used + (self.spacing() if line else 0) + size.width()
            if line and following > available:
                lines.append(line)
                line, used = [], 0
            line.append((item, size))
            used += (self.spacing() if len(line) > 1 else 0) + size.width()
        if line:
            lines.append(line)
        y = rect.y() + top
        for line in lines:
            height = max(size.height() for _, size in line)
            used = sum(size.width() for _, size in line) + self.spacing() * (len(line) - 1)
            expanding = [item for item, _ in line
                         if item.expandingDirections() & Qt.Orientation.Horizontal]
            extra = max(0, available - used)
            x = rect.x() + left
            for item, size in line:
                width = size.width()
                if item in expanding:
                    share = extra // len(expanding)
                    width += share
                    extra -= share
                    expanding.remove(item)
                if apply:
                    item.setGeometry(QRect(x, y, width, height))
                x += width + self.spacing()
            y += height + self.spacing()
        return y - rect.y() + bottom - (self.spacing() if lines else 0)


class _StatusArea(QScrollArea):
    """Keep long feedback scrollable without squeezing the lesson editor."""

    def __init__(self, label):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.setAccessibleName(label.accessibleName())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verticalScrollBar().rangeChanged.connect(self._update_focus)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        label.setTextFormat(Qt.TextFormat.PlainText)
        self.setWidget(label)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _update_focus(self, minimum, maximum):
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if maximum > minimum else Qt.FocusPolicy.NoFocus)

    def minimumSizeHint(self):
        return QSize(0, self.widget().fontMetrics().height())

    def sizeHint(self):
        return QSize(0, self.heightForWidth(self.width()))

    def heightForWidth(self, width):
        line = self.widget().fontMetrics().height()
        return max(line, min(self.widget().heightForWidth(width), 2 * line))

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.LayoutRequest:
            self.verticalScrollBar().setValue(0)
            self.updateGeometry()
        return super().viewportEvent(event)


class PreparationWorkspace(QObject):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.scroll = page.editor_scroll
        self.condensed = False
        self._draft_index = page.content_layout.indexOf(page.open_draft_button)
        self._outer_spacing = page.layout().spacing()
        self._after_resize = QTimer(self)
        self._after_resize.setSingleShot(True)
        self._after_resize.timeout.connect(self._reveal_editor)
        self.toolbar = QWidget(page)
        self.toolbar.setObjectName('PreparationToolbar')
        self.toolbar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row = QVBoxLayout(self.toolbar)
        row.setContentsMargins(12, 10, 12, 6)
        row.setSpacing(6)
        self.primary_controls = QWidget(self.toolbar)
        self.primary_controls.setAccessibleName('选材与教学设计')
        self.primary_layout = WrappingControlLayout(self.primary_controls)
        self.primary_controls.hide()
        row.addWidget(self.primary_controls)
        self.secondary_controls = QWidget(self.toolbar)
        self.secondary_controls.setAccessibleName('备课定位与管理')
        self.secondary_layout = WrappingControlLayout(self.secondary_controls)
        row.addWidget(self.secondary_controls)
        self.requirements = QPushButton('教学要求')
        self.materials = QPushButton('备课资料')
        self.results = QPushButton('进度与结果')
        for button in (self.requirements, self.materials, self.results):
            button.setObjectName('QuietButton')
            self.secondary_layout.addWidget(button)
        self.requirements.setToolTip('定位当前课题、授课对象和教学目标，保留已填写内容。')
        self.materials.setToolTip('定位当前备课资料与说明，保留已选材料。')
        self.requirements.clicked.connect(lambda: self.locate(page.topic))
        self.materials.clicked.connect(lambda: self.locate(page.materials))
        self.results.clicked.connect(self.show_results)
        page.layout().insertWidget(0, self.toolbar)

        self.switches = QWidget(page)
        self.switches.setObjectName('PreparationToolbar')
        switches = QHBoxLayout(self.switches)
        switches.setContentsMargins(6, 4, 6, 4)
        switches.setSpacing(4)
        self.position_toggle = self._disclosure('加入位置', '设置教材、讲义选材的加入位置和目标素材')
        self.tools_toggle = self._disclosure('定位与工具', '定位教学要求、资料与结果，管理备课和模板')
        for button in (self.position_toggle, self.tools_toggle):
            switches.addWidget(button, 1)
            button.clicked.connect(self._choose_panel)
        self.switches.hide()
        page.layout().insertWidget(0, self.switches)

        self.footer = QWidget(page)
        self.footer.setObjectName('PreparationActionBar')
        # A previous, wider footer must not constrain the next resize before
        # the new compact labels and spacing can take effect.
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.footer.setStyleSheet(
            'QWidget#PreparationActionBar {border-top: 1px solid #D9E0DA; background:#FFFFFF;}'
            'QWidget#PreparationActionBar[compact="true"] QPushButton {padding-left:7px; padding-right:7px;}'
        )
        layout = QVBoxLayout(self.footer)
        layout.setContentsMargins(28, 8, 28, 10)
        layout.setSpacing(5)
        # Reparent the real controls so all existing enabled/disabled updates,
        # confirmation, cancellation and failure behavior remain authoritative.
        owner = page.actions.parent()
        if owner:
            owner.removeItem(page.actions)
        page.actions.setParent(None)
        layout.addLayout(page.actions)
        self.status_area = _StatusArea(page.status)
        layout.addWidget(self.status_area)
        self.task_controls = QHBoxLayout()
        for button in (page.stop_button, page.task_action_button,
                       page.revise_content_button, page.recover_returned_button):
            self._move_widget(button, self.task_controls)
            button.hide()
        self.task_controls.addStretch(1)
        layout.addLayout(self.task_controls)
        page.layout().addWidget(self.footer)
        for button, key, description in (
            (page.open_draft_button, QKeySequence.StandardKey.Open, '预览并打开已有备课'),
            (page.save_button, QKeySequence.StandardKey.Save, '在本机另存一份草稿，保留原版本'),
        ):
            shortcut = QShortcut(QKeySequence(key), page)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(button.click)
            button.setToolTip(f'{description}（{shortcut.key().toString()}）')
        for card in (page.progress_card, page.result_card):
            card.installEventFilter(self)
        self.refresh()

        recovery = getattr(page, 'recovery', None)
        if recovery:
            # A single primary Save action remains. Recovery is an automatic
            # status plus an explicitly named secondary action, not a rival Save.
            recovery.save_now.hide()
            self.more = QToolButton()
            self.more.setText('恢复选项')
            self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(self.more)
            action = menu.addAction('立即更新自动恢复副本')
            action.triggered.connect(recovery.flush)
            self.more.setMenu(menu)
            # Move the actual New control to the top navigation.
            self._move_widget(recovery.new_button, self.secondary_layout)
            recovery.new_button.setText('新建备课')
            self.more.setToolTip('立即更新本机自动恢复副本；正式保存仍使用“保存草稿”。')
            self.secondary_layout.addWidget(self.more)

    def register_studio_controls(self, *, textbook, handout, lesson_design, personal_template):
        """Register the existing studio controls once, without forwarding actions."""
        for button in (textbook, handout, lesson_design):
            self.primary_layout.addWidget(button)
        self.secondary_layout.addWidget(personal_template)
        self.primary_controls.show()
        controls = [self.position_toggle, self.tools_toggle, textbook, handout, lesson_design,
                    self.requirements, self.materials, self.results]
        if self.page.recovery:
            controls.extend([self.page.recovery.new_button, self.more])
        controls.append(personal_template)
        for current, following in pairwise(controls):
            QWidget.setTabOrder(current, following)

    @staticmethod
    def _disclosure(title, description):
        button = QToolButton()
        button.setText(title)
        button.setAccessibleName(title)
        button.setToolTip(description)
        button.setCheckable(True)
        button.setArrowType(Qt.ArrowType.RightArrow)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return button

    def _choose_panel(self, checked):
        if checked:
            other = self.tools_toggle if self.sender() is self.position_toggle else self.position_toggle
            other.setChecked(False)
        self._show_panels()

    def focus_position(self):
        if self.condensed and not self.position_toggle.isChecked():
            self.position_toggle.click()
        self.page.material_insertion_target.setFocus()

    def _show_panels(self):
        for button in (self.position_toggle, self.tools_toggle):
            button.setArrowType(Qt.ArrowType.DownArrow if button.isChecked() else Qt.ArrowType.RightArrow)
        self.primary_controls.setVisible(not self.condensed or not self.tools_toggle.isChecked())
        self.secondary_controls.setVisible(not self.condensed or self.tools_toggle.isChecked())
        self.page.material_insertion_bar.setVisible(not self.condensed or self.position_toggle.isChecked())

    def fit(self, size):
        """Reserve space for editing even when the rail leaves only a short, narrow pane."""
        page = self.page
        narrow = page._narrow_form
        condensed = narrow or size.height() < (580 if size.width() < 640 else 480)
        page.open_draft_button.setText('打开草稿' if narrow else '打开已有备课…')
        page.textbook_button.setText('选教材' if narrow else '从教材选材')
        page.handout_button.setText('选讲义' if narrow else '从讲义选材')
        page.recover_returned_button.setText('修复返回稿…' if size.width() < 400 else '查看已返回内容并修复…')
        if bool(self.footer.property('compact')) != narrow:
            self.footer.setProperty('compact', narrow)
            for button in self.footer.findChildren(QPushButton):
                button.style().unpolish(button)
                button.style().polish(button)
        if condensed != self.condensed:
            self.condensed = condensed
            self.switches.setVisible(condensed)
            self._show_panels()
            page.layout().setSpacing(0 if condensed else self._outer_spacing)
            self.primary_layout.setSpacing(4 if condensed else 6)
            self.toolbar.layout().setContentsMargins(*((6, 0, 6, 6) if condensed else (12, 10, 12, 6)))
            self.footer.layout().setContentsMargins(*((6, 6, 6, 6) if condensed else (28, 8, 28, 10)))
            page.actions.setSpacing(4 if condensed else 8)
            page.heading.setVisible(not condensed)
            # Keep the same open action, shortcut, dirty-form check and task guards.
            button = page.open_draft_button
            focused = button.hasFocus()
            if condensed:
                page.actions.insertWidget(0, button)
            else:
                page.content_layout.insertWidget(self._draft_index, button)
            button.show()
            if focused:
                button.setFocus()
        self._after_resize.start(0)

    def _reveal_editor(self):
        # Reflow above a focused field can move it out of the viewport even
        # though the scroll position itself did not change.
        field = self.page.focusWidget()
        if not isinstance(field, (QLineEdit, QPlainTextEdit, QAbstractSpinBox)):
            return
        if not field.hasFocus() or not self.scroll.widget().isAncestorOf(field):
            return
        viewport = self.scroll.viewport()
        top = field.mapTo(viewport, QPoint()).y()
        if top < 0 or top + field.height() > viewport.height():
            self.locate(field)

    @staticmethod
    def _move_widget(widget, layout):
        parent = widget.parentWidget()
        if parent and parent.layout():
            parent.layout().removeWidget(widget)
        layout.addWidget(widget)

    def locate(self, widget):
        # Only the outer scroll position changes. Inner text cursors, selection
        # and editing scroll positions remain where the teacher left them.
        if self.condensed and self.tools_toggle.isChecked():
            self.tools_toggle.setChecked(False)
            self._show_panels()
        if widget in (self.page.topic, self.page.materials):
            widget = widget.parentWidget()
        position = widget.mapTo(self.scroll.widget(), QPoint(0, 0)).y()
        self.scroll.verticalScrollBar().setValue(max(0, position - 16))

    def show_results(self):
        if not self.page.result_card.isHidden():
            self.locate(self.page.result_card)
        elif not self.page.progress_card.isHidden():
            self.locate(self.page.progress_card)

    def refresh(self):
        self.results.setEnabled(not self.page.result_card.isHidden() or not self.page.progress_card.isHidden())
        self.results.setToolTip('定位本次任务进度或已有结果，不会重新生成。')

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.refresh()
        return super().eventFilter(watched, event)
