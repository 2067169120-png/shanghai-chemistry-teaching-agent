"""Native, searchable teaching starters with previews and persistent favorites."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..desktop_studio import TEMPLATES, get_template, search_templates
from .components import CardFrame, page_scroll, section_title, set_status

_PREFERENCE_ERRORS = (OSError, RuntimeError, ValueError, TypeError, AttributeError)


def text_label(text, role="MutedLabel"):
    label = QLabel(text)
    label.setObjectName(role)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def bind_search(query, focus_results, scroll=None):
    """Keep find local to the visible page even when the side rail still has focus."""
    def find():
        if scroll is not None:
            scroll.verticalScrollBar().setValue(0)
        query.setFocus(Qt.FocusReason.ShortcutFocusReason)
        query.selectAll()

    QShortcut(QKeySequence.StandardKey.Find, query, activated=find)
    clear = QShortcut(QKeySequence(Qt.Key.Key_Escape), query, activated=query.clear)
    clear.setContext(Qt.ShortcutContext.WidgetShortcut)
    down = QShortcut(QKeySequence(Qt.Key.Key_Down), query, activated=focus_results)
    down.setContext(Qt.ShortcutContext.WidgetShortcut)
    query.returnPressed.connect(focus_results)


class TemplatePreviewDialog(QDialog):
    def __init__(self, key, parent=None, *, topic=""):
        super().__init__(parent)
        self.template = get_template(key)
        self._editor = getattr(parent.window(), "preparation_page", None) if parent is not None else None
        self._target = self._editor_target()
        self.setWindowTitle("教学模板 · " + self.template.title)
        if parent is not None and parent.isVisible():
            self.resize(min(720, parent.width()), min(580, parent.height()))
        else:
            self.resize(720, 580)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)
        root.addWidget(section_title(self.template.title, self.template.subtitle))
        # template_brief fills empty fields only. Show existing values as such
        # instead of accepting edits that the editor would silently ignore.
        current = self._target[1] if self._target else {}
        self.topic = QLineEdit(current.get("topic") or topic)
        self.topic.setPlaceholderText("课题（已有课题会保留）")
        self.topic.setAccessibleName("模板课题")
        self.audience = QLineEdit(current.get("audience", ""))
        self.audience.setPlaceholderText("授课对象（可留空）")
        self.audience.setAccessibleName("模板授课对象")
        retained = []
        for field, name, label in ((self.topic, "topic", "课题"), (self.audience, "audience", "授课对象")):
            if current.get(name):
                field.setReadOnly(True)
                field.setToolTip("沿用当前备课的" + label + "，可在备课页修改。")
                field.setAccessibleDescription(field.toolTip())
                retained.append(label)
            root.addWidget(field)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setAccessibleName("学习目标与教学安排预览")
        preview.setPlainText("建议学习目标\n" + self.template.objective +
                             "\n\n教学推进\n" + self.template.sequence +
                             f"\n\n空白备课默认：{self.template.periods}课时，每课时40分钟，可修改。")
        root.addWidget(preview, 1)
        hint = "应用时会保留已有课题、资料和原图，补充目标与授课结构。不会自动调用 AI。"
        if retained:
            hint = "、".join(retained) + "沿用当前备课，可在备课页修改。保留资料和原图，不会自动调用 AI。"
        self.status = text_label(hint)
        root.addWidget(self.status)
        row = QHBoxLayout()
        cancel = QPushButton("返回")
        cancel.setObjectName("QuietButton")
        cancel.clicked.connect(self.reject)
        self.apply_button = QPushButton("应用到备课 →")
        self.apply_button.setObjectName("PrimaryAction")
        self.apply_button.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.apply_button)
        root.addLayout(row)

    def keyPressEvent(self, event):
        # QDialog would otherwise activate its first button (返回) while typing.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.topic.hasFocus():
                self.audience.setFocus()
                return
            if self.audience.hasFocus():
                self.apply_button.setFocus()
                return
        super().keyPressEvent(event)

    def _editor_target(self):
        if self._editor is not None:
            return self._editor._editor_draft_id, self._editor._payload()

    def accept(self):
        if self._editor is not None and self._editor.studio_busy():
            set_status(self.status, "attention", "请等待保存、导入或生成结束，再应用模板。")
            return
        if self._target != self._editor_target():
            set_status(self.status, "attention", "备课内容已变化，请返回核对后重新预览。")
            return
        super().accept()


class TemplatePage(QWidget):
    template_requested = Signal(str)

    def __init__(self, facade, parent=None):
        super().__init__(parent)
        self.facade = facade
        self.cards = []
        self._cards = {}
        self._favorites = set()
        self._favorite_error = ""
        self._retry_favorite_key = None
        self._columns = 1
        content = QWidget()
        self.root = QVBoxLayout(content)
        heading = QHBoxLayout()
        heading.addWidget(section_title("教学模板"), 1)
        self.my_templates = QPushButton("我的模板")
        self.my_templates.setObjectName("QuietButton")
        self.my_templates.setAccessibleName("我的教学结构模板")
        self.my_templates.setToolTip("搜索、管理和预览应用我的教学结构模板")
        self.my_templates.clicked.connect(self.open_my_templates)
        heading.addWidget(self.my_templates)
        self.root.addLayout(heading)

        self.filters = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索模板、场景或课时")
        self.query.setToolTip("Ctrl+F 搜索，例如“实验”“错因”或“2课时”。按 Enter 定位模板，Esc 清空搜索。")
        self.query.setClearButtonEnabled(True)
        self.query.setAccessibleName("搜索教学模板")
        self.filters.addWidget(self.query, 1)
        self.category = QComboBox()
        self.category.addItems(["全部", "新授", "实验", "复习", "讲评", "探究", "单元"])
        self.category.setAccessibleName("教学模板分类")
        self.order = QComboBox()
        for label, key in (("默认排序", "default"), ("收藏优先", "favorite"),
                           ("课时升序", "short"), ("课时降序", "long")):
            self.order.addItem(label, key)
        self.order.setAccessibleName("教学模板排序")
        choices = QHBoxLayout()
        choices.setSpacing(6)
        choices.addWidget(self.category)
        choices.addWidget(self.order)
        self.filters.addLayout(choices)
        self.root.addLayout(self.filters)
        options = QHBoxLayout()
        self.only_favorites = QCheckBox("只看收藏")
        self.only_favorites.setAccessibleName("只看已收藏教学模板")
        options.addWidget(self.only_favorites)
        options.addStretch()
        self.reset_button = QPushButton("重置筛选")
        self.reset_button.setObjectName("Chip")
        self.reset_button.clicked.connect(self._reset)
        options.addWidget(self.reset_button)
        self.root.addLayout(options)
        self.status = text_label("")
        self.retry_button = QPushButton("重读收藏")
        self.retry_button.setObjectName("Chip")
        self.retry_button.clicked.connect(self._reload_favorites)
        feedback = QHBoxLayout()
        feedback.addWidget(self.status, 1)
        feedback.addWidget(self.retry_button)
        self.root.addLayout(feedback)
        self.grid = QGridLayout()
        self.root.addLayout(self.grid)
        self.empty_panel = CardFrame()
        empty = QVBoxLayout(self.empty_panel)
        empty.setContentsMargins(16, 24, 16, 24)
        self.empty_title = text_label("", "DeskEmptyTitle")
        self.empty = text_label("")
        for label in (self.empty_title, self.empty):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.addWidget(label)
        self.root.addWidget(self.empty_panel)
        self.root.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = page_scroll(content)
        outer.addWidget(self.scroll)

        bind_search(self.query, self._focus_first, self.scroll)
        self.query.textChanged.connect(self._filter)
        self.category.currentIndexChanged.connect(self._filter)
        self.order.currentIndexChanged.connect(self._filter)
        self.only_favorites.toggled.connect(self._filter)
        self.rebuild()

    def open_my_templates(self):
        from .teaching_template_dialogs import TeachingTemplateLibraryDialog
        window = self.window()
        preparation = getattr(window, "preparation_page", None)
        apply = getattr(preparation, "apply_personal_teaching_template", None)

        def apply_current(record):
            prepare = getattr(window, "_prepare_paper_navigation", None)
            if callable(prepare) and not prepare("preparation"):
                return False
            if apply is not None and apply(record):
                navigate = getattr(window, "navigate", None)
                if callable(navigate):
                    navigate("preparation")
                return True
            return False

        dialog = TeachingTemplateLibraryDialog(
            self.facade, self, apply_callback=apply_current if callable(apply) else None
        )
        dialog.exec()
        dialog.deleteLater()

    @staticmethod
    def _favorite_keys(snapshot):
        # Keep only the preference, never the rest of the personal document.
        values = snapshot.get("studio", {}).get("favorites", [])
        if not isinstance(values, list) or any(not isinstance(key, str) or len(key) > 60 for key in values):
            raise ValueError("收藏记录格式有误")
        return set(values)

    def _reload_favorites(self):
        retry = self.retry_button.hasFocus()
        target = self._cards.get(self._retry_favorite_key)
        try:
            self._favorites = self._favorite_keys(self.facade.state_store.snapshot())
            self._favorite_error = ""
            self._retry_favorite_key = None
        except _PREFERENCE_ERRORS:
            self._favorite_error = "收藏读取失败，仍可预览模板。"
        self._filter()
        if retry and not self._favorite_error:
            self._reveal(target.favorite if target in self.cards else self.query)

    def showEvent(self, event):
        super().showEvent(event)
        self._reload_favorites()

    def _favorite(self, key, checked):
        # Change only this key against the document held under the store's write
        # lock. Another window may have added or removed keys since our last read.
        previous = None

        def merge(document):
            nonlocal previous
            previous = self._favorite_keys(document)
            if (key in previous) == checked:
                return False
            updated = previous | {key} if checked else previous - {key}
            document.setdefault("studio", {})["favorites"] = sorted(updated)
            return True

        notice = ""
        try:
            store = self.facade.state_store
            update = getattr(store, "_update", None)
            if callable(update):
                result = update(merge)
            else:
                # Small preference-only clients expose just snapshot and save.
                result = store.snapshot()
                if merge(result):
                    store.save_studio_favorites(result["studio"]["favorites"])
            self._favorites = self._favorite_keys(result)
        except _PREFERENCE_ERRORS:
            self._retry_favorite_key = key
            if previous is None:
                self._favorite_error = "收藏读取失败，未写入更改。"
            else:
                self._favorites = previous
                self._favorite_error = "收藏未保存，请检查本机数据目录后重试。"
        else:
            self._favorite_error = ""
            self._retry_favorite_key = None
            notice = ("已收藏" if checked else "已取消收藏") + "“" + get_template(key).title + "”"
        card = self._cards[key]
        focused = card.favorite.hasFocus()
        self._filter(notice=notice)
        if focused:
            if self._favorite_error:
                self._reveal(self.retry_button)
            elif card in self.cards:
                self._reveal(card.favorite)
            else:
                # A second Space must not remove an unrelated favorite.
                self._reveal(self.only_favorites)

    def _reset(self):
        with QSignalBlocker(self.category), QSignalBlocker(self.only_favorites), QSignalBlocker(self.order):
            self.category.setCurrentIndex(0)
            self.only_favorites.setChecked(False)
            self.order.setCurrentIndex(0)
        self.query.setFocus()
        if self.query.text():
            self.query.clear()
        else:
            self._filter()

    def _focus_first(self):
        if self.cards:
            self._reveal(self.cards[0].preview)
        else:
            self._reveal(self.reset_button)

    def _reveal(self, widget):
        self.root.activate()
        widget.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.scroll.ensureWidgetVisible(widget, 8, 14)

    def rebuild(self):
        for card in self._cards.values():
            card.hide()
            self.grid.removeWidget(card)
            card.deleteLater()
        self._cards = {}
        for item in TEMPLATES:
            card = CardFrame()
            card.setObjectName("TemplateCard")
            layout = QVBoxLayout(card)
            row = QHBoxLayout()
            badge = text_label(f"{item.category} / {item.periods}课时", "Badge")
            badge.setWordWrap(False)
            row.addWidget(badge)
            row.addStretch(1)
            card.favorite = QPushButton("收藏")
            card.favorite.setObjectName("Chip")
            card.favorite.setCheckable(True)
            card.favorite.setAccessibleName("收藏模板：" + item.title)
            card.favorite.clicked.connect(lambda checked, key=item.key: self._favorite(key, checked))
            row.addWidget(card.favorite)
            layout.addLayout(row)
            layout.addWidget(text_label(item.title, "CardTitle"))
            layout.addWidget(text_label(item.subtitle))
            layout.addWidget(text_label(" · ".join(item.tags)))
            layout.addStretch()
            card.preview = QPushButton("预览并选用 →")
            card.preview.setObjectName("QuietButton")
            card.preview.setAccessibleName("预览模板：" + item.title)
            card.preview.clicked.connect(lambda _=False, key=item.key: self.template_requested.emit(key))
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                shortcut = QShortcut(QKeySequence(key), card.preview, activated=card.preview.click)
                shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            layout.addWidget(card.preview)
            self._cards[item.key] = card
        self._filter()

    def _matching_templates(self):
        # Numeric period badges and category names are searchable alongside the
        # title, subtitle and tags handled by the shared gallery search.
        items = search_templates(category=self.category.currentText())
        for word in self.query.text().split():
            matches = search_templates(word)
            items = [item for item in items if item in matches or word in (item.category, f"{item.periods}课时")]
        return items

    def _filter(self, *_, notice=""):
        items = self._matching_templates()
        if self.only_favorites.isChecked():
            items = [item for item in items if item.key in self._favorites]
        order = self.order.currentData()
        if order == "favorite":
            items = sorted(items, key=lambda item: item.key not in self._favorites)
        elif order in ("short", "long"):
            items = sorted(items, key=lambda item: item.periods, reverse=order == "long")
        self.cards = [self._cards[item.key] for item in items]
        for key, card in self._cards.items():
            checked = key in self._favorites
            card.favorite.setChecked(checked)
            card.favorite.setText("已收藏" if checked else "收藏")
            card.favorite.setToolTip("取消收藏" if checked else "收藏此模板")
            card.setVisible(card in self.cards)
        self._place_cards()
        self.reset_button.setEnabled(bool(self.query.text() or self.category.currentIndex()
                                          or self.order.currentIndex() or self.only_favorites.isChecked()))
        self.empty_panel.setVisible(not items)
        count = len(self._favorites.intersection(self._cards))
        if self.only_favorites.isChecked() and self._favorite_error:
            self.empty_title.setText("暂时无法显示收藏")
            self.empty.setText("请重读收藏，或重置筛选查看全部内置模板。")
        elif self.only_favorites.isChecked() and not count:
            self.empty_title.setText("还没有收藏的模板")
            self.empty.setText("取消“只看收藏”，再点模板上的“收藏”。")
        else:
            self.empty_title.setText("没有匹配的模板")
            self.empty.setText("请更换关键词，或重置筛选。")
        self.retry_button.setVisible(bool(self._favorite_error))
        if self._favorite_error:
            set_status(self.status, "attention", self._favorite_error)
        elif notice:
            set_status(self.status, "success", f"{notice} · 收藏 {count} 个")
        else:
            set_status(self.status, "info", f"内置模板 {len(items)} / {len(TEMPLATES)}  ·  已收藏 {count}")

    def _place_cards(self):
        # Reuse the six cards while typing. A hidden grid cell must not keep a row
        # or column open when a filter, sort or change of width moves the cards.
        for card in self._cards.values():
            self.grid.removeWidget(card)
        previous = self.reset_button
        for index, card in enumerate(self.cards):
            self.grid.addWidget(card, index // self._columns, index % self._columns)
            QWidget.setTabOrder(previous, card.favorite)
            QWidget.setTabOrder(card.favorite, card.preview)
            previous = card.preview
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, int(self._columns == 2 and len(self.cards) > 1))

    def resizeEvent(self, event):
        width = event.size().width()
        compact = width < 460
        margin = 10 if compact else 20
        gap = 8 if compact else 12
        self.root.setContentsMargins(margin, margin, margin, margin)
        self.root.setSpacing(gap)
        self.grid.setSpacing(gap)
        self.filters.setDirection(QBoxLayout.Direction.TopToBottom if width < 510 else QBoxLayout.Direction.LeftToRight)
        for card in self._cards.values():
            card.layout().setContentsMargins(margin, gap + 4, margin, gap + 4)
            card.layout().setSpacing(gap)
        columns = 2 if width >= 730 else 1
        if self._columns != columns:
            self._columns = columns
            self._place_cards()
        super().resizeEvent(event)
