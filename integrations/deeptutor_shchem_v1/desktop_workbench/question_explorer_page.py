"""Native faceted question search: left taxonomy, right cards and a persistent cart."""
from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from time import perf_counter

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..desktop_explorer_index import PersonalCatalogSession, check_cancelled
from ..desktop_question_explorer import PERSONAL_LANES, core_results, entry_is_selected
from ..desktop_unified_question_search import LANES as UNIFIED_SOURCES
from ..reader_cancellation import publication_guard
from .components import CardFrame, page_scroll
from .explorer_basket import ExplorerBasketDialog
from .explorer_reader import PersonalQuestionReader, text_label
from .library_detail import LibraryDetailDialog
from .word_question_filter_panel import _Flow


class _FilterChip(QPushButton):
    """Keep the remove affordance in view even for very long source names."""

    def __init__(self, title):
        super().__init__()
        self.title = title
        self.setObjectName("ExplorerFilterChip")
        self.setToolTip(title)
        self.setAccessibleName("移除筛选条件 " + title)
        self.setText(title.replace("&", "&&") + "  ×")

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(self.fontMetrics().horizontalAdvance(self.title + "  ×") + 22)
        return size

    def resizeEvent(self, event):
        metrics = self.fontMetrics()
        available = max(1, event.size().width() - 22 - metrics.horizontalAdvance("  ×"))
        title = metrics.elidedText(self.title, Qt.TextElideMode.ElideRight, available)
        self.setText(title.replace("&", "&&") + "  ×")
        super().resizeEvent(event)


class QuestionCard(CardFrame):
    def __init__(self, entry, number, parent=None):
        super().__init__(parent)
        self.entry, self.ready = entry, False
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.timeout.connect(self._sync_content_height)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.setObjectName("ExplorerQuestionCard")
        self.setMinimumWidth(0)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(20, 16, 20, 16)
        self.root.setSpacing(10)
        self.root.addWidget(text_label(f"{number:02d}  /  {entry['unit']}", "ExplorerEyebrow"))
        self.root.addWidget(text_label(entry["title"], "CardTitle"))
        self.root.addWidget(text_label(entry["subtitle"], "MutedLabel"))
        # Short Word questions often use the entire stem as both heading
        # and excerpt. Compare without rewriting any source or formula text.
        excerpt = entry["excerpt"] or ""
        if excerpt.strip() == str(entry["title"]).strip():
            excerpt = ""
        self.excerpt = text_label(excerpt, "ExplorerExcerpt")
        self.excerpt.setVisible(bool(excerpt))
        self.root.addWidget(self.excerpt)
        self.reader_host = QWidget()
        self.reader_host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.reader_layout = QVBoxLayout(self.reader_host)
        self.reader_layout.setContentsMargins(0, 0, 0, 0)
        self.reader_tabs = None
        self.reader_host.hide()
        self.root.addWidget(self.reader_host)
        self.note = text_label("", "MutedLabel")
        self.note.hide()
        self.root.addWidget(self.note)
        self.actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.open = QPushButton("展开题面与答案")
        self.open.setObjectName("QuietButton")
        self.add = QPushButton("＋ 加入选题篮")
        self.add.setEnabled(False)
        self.actions.addWidget(self.open)
        self.actions.addStretch(1)
        self.actions.addWidget(self.add)
        self.root.addLayout(self.actions)

    def set_note(self, message):
        self.note.setText(message)
        self.note.setVisible(bool(message))

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, "_height_timer"):
            self._height_timer.start(0)
        return result

    def _sync_content_height(self):
        # Wrapped text and an asynchronously attached reader change the height
        # after the scroll area has laid out its children. Reserve that height
        # explicitly; never squeeze eight cards into one viewport or constrain
        # their horizontal minimum with the unwrapped source text.
        height = self.root.totalHeightForWidth(max(1, self.width()))
        height = max(height, self.root.minimumSize().height())
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)

    def resizeEvent(self, event):
        compact = event.size().width() < 400
        direction = (QBoxLayout.Direction.TopToBottom if compact
                     else QBoxLayout.Direction.LeftToRight)
        self.root.setContentsMargins(*((10, 10, 10, 10) if compact else (20, 16, 20, 16)))
        self.root.setSpacing(6 if compact else 10)
        if self.actions.direction() != direction:
            self.actions.setDirection(direction)
        self.fit_tabs()
        self._height_timer.start(0)
        super().resizeEvent(event)

    def fit_tabs(self):
        if self.reader_tabs is None:
            return
        tabs = self.reader_tabs
        personal = self.entry["lane"] in PERSONAL_LANES
        labels = ("题面", "答案") if personal else ("题面", "答案", "来源")
        compact = self.width() < 340
        for index, short in enumerate(labels):
            if not tabs.tabToolTip(index):
                tabs.setTabToolTip(index, tabs.tabText(index))
            tabs.setTabText(index, short if compact else tabs.tabToolTip(index))
        if not personal:
            # Embedded original-paper cards have another pair of margins.
            # Leave room for the source-image and answer-image actions.
            for card in tabs.findChildren(CardFrame):
                if card.property("semanticRole") in {
                    "LibrarySharedContextCard", "LibraryAtomicPartCard", "LibraryAnswerPartCard"
                }:
                    card.layout().setContentsMargins(*((6, 10, 6, 10) if compact else (16, 14, 16, 14)))


class QuestionExplorerPage(QWidget):
    basket_changed = Signal(int)
    import_requested = Signal()
    pending_images_requested = Signal()
    preparation_image_requested = Signal(dict)
    preparation_reference_requested = Signal(object)
    word_reference_requested = Signal(dict)
    word_cards_requested = Signal(dict)
    handout_materials_requested = Signal(dict)
    preview_requested = Signal()
    assembly_requested = Signal()
    PAGE_SIZE = 8

    def __init__(self, facade, tasks, parent=None):
        super().__init__(parent)
        self.facade, self.tasks = facade, tasks
        self._loading = False
        self._epoch = 0
        self._reader_epoch = 0
        self._search_task = None
        self._detail_task = None
        self._reader = None
        self._reading_restore = None
        self._reading_restore_epoch = None
        self._reading_restore_context = None
        self._active_card = None
        self._catalogs = {}
        self._sessions = {}
        self._word_maintenance_epoch = self._current_maintenance_epoch()
        self._started = False
        self._needs_reload = False
        self.load_metrics = {}
        self._base_facets = {}
        self._unified_version = None
        self._unified_request = None
        self._practice_context = None
        self.practice_context = None
        self.filters = {}
        self.curriculum = {}
        self._curriculum_catalog = None
        self._cursors = [None]
        self._page = 0
        self._next_cursor = None
        self._entries = []
        self.cards = []
        self._closed = False
        self._adding = set()
        self._basket_tasks = {}
        self._last_request = None
        self._last_summary = ""
        cancellation = getattr(tasks, "task_cancelled", None)
        if hasattr(cancellation, "connect"):
            cancellation.connect(self._cancelled_task)
        self._handout_materials_dialog = None
        self._handout_materials_source = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(160)
        self._search_timer.timeout.connect(self.search)
        self._narrow = self._mobile = False
        root = QVBoxLayout(self)
        # Let the first resize select the compact layout before Qt applies
        # the combined minimum width of the desktop header and sidebar.
        root.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        root.setContentsMargins(20, 18, 20, 12)
        root.setSpacing(12)
        heading = QHBoxLayout()
        self.page_heading = text_label("选题中心", "PageTitle")
        self.page_heading.setWordWrap(False)
        self.page_heading.setFixedHeight(40)
        heading.addWidget(self.page_heading, 1)
        self.filter_toggle = QPushButton("来源与筛选")
        self.filter_toggle.setObjectName("QuietButton")
        self.filter_toggle.setAccessibleName("切换资料来源、标签筛选与检索结果")
        self.filter_toggle.setCheckable(True)
        self.filter_toggle.hide()
        self.filter_toggle.toggled.connect(self._show_filters)
        heading.addWidget(self.filter_toggle)
        self.tools = QWidget()
        self.tool_row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.tools)
        self.tool_row.setContentsMargins(0, 0, 0, 0)
        self.handout_materials_button = QPushButton("讲义选材…")
        self.handout_materials_button.setObjectName("PrimaryAction")
        self.handout_materials_button.setAccessibleName("选一份讲义的知识、原图与完整题加入当前备课")
        self.handout_materials_button.clicked.connect(self.open_handout_materials)
        self.tool_row.addWidget(self.handout_materials_button)
        self.heading = heading
        heading.addWidget(self.tools)
        self.basket_button = QPushButton("选题篮  0")
        self.basket_button.setObjectName("ExplorerBasketButton")
        self.basket_button.clicked.connect(self.open_basket)
        self.view_basket = QPushButton("查看选题篮")
        self.view_basket.setObjectName("QuietButton")
        self.view_basket.clicked.connect(self.open_basket)
        heading.addWidget(self.view_basket)
        root.addLayout(heading)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.sidebar = QFrame()
        self.sidebar.setMinimumWidth(0)
        self.side = side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(12, 14, 12, 12)
        self.side_title = text_label("来源与筛选", "CardTitle")
        side.addWidget(self.side_title)
        self.scope = QComboBox()
        for label, lane in (("核心原卷题库", "master"), ("已细分原卷题", "wave1"),
                            ("公众号补充题", "supplemental"), ("本地 Word 题库", "word_native"),
                            ("个人图片题库", "visual_native")):
            self.scope.addItem(label, lane)
        self.scope.addItem("跨来源统一检索", "unified")
        # A public checkout has a personal library, with no separate formal
        # corpus. Avoid a failing formal read before a teacher can import files.
        paths = getattr(facade, "paths", None)
        self._personal_only = bool(
            getattr(paths, "uses_personal_library", False)
            and not (paths.shchem_root / "kb").is_dir()
        )
        self._default_sources = ("word_native", "visual_native") if self._personal_only else UNIFIED_SOURCES
        if self._personal_only:
            self.scope.setCurrentIndex(self.scope.findData("word_native"))
        saved_search = {}
        try:
            saved_search = facade.state_store.snapshot().get("question_explorer", {})
            if not isinstance(saved_search, dict):
                saved_search = {}
            saved_lane = saved_search.get("lane")
            saved_index = self.scope.findData(saved_lane)
            if saved_index >= 0:
                self.scope.setCurrentIndex(saved_index)
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
            pass  # No preference must not stop the reader opening.
        self.scope.setAccessibleName("选题来源")
        side.addWidget(self.scope)
        self.source_box = QWidget()
        source_layout = QVBoxLayout(self.source_box)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(3)
        source_layout.addWidget(text_label("同时检索的来源", "MutedLabel"))
        self.source_checks = {}
        saved_sources = saved_search.get("sources", self._default_sources)
        if not isinstance(saved_sources, (list, tuple)):
            saved_sources = self._default_sources
        for label, lane in (("正式主题主库", "master"), ("扩展主题库", "wave1"),
                            ("补充主题库", "supplemental"), ("Word 完整题段", "word_native"),
                            ("图片印刷题 · 入篮整主题", "visual_native")):
            box = QCheckBox(label)
            box.setAccessibleName("统一检索来源：" + label)
            box.setChecked(lane in saved_sources)
            box.toggled.connect(self.unified_sources_changed)
            self.source_checks[lane] = box
            source_layout.addWidget(box)
        self.knowledge_mode = QComboBox()
        self.knowledge_mode.addItem("知识点满足任意一个", "any")
        self.knowledge_mode.addItem("知识点全部满足", "all")
        if saved_search.get("knowledge_mode") == "all":
            self.knowledge_mode.setCurrentIndex(self.knowledge_mode.findData("all"))
        self.knowledge_mode.setAccessibleName("统一知识点匹配方式")
        self.knowledge_mode.currentIndexChanged.connect(self.unified_sources_changed)
        source_layout.addWidget(self.knowledge_mode)
        side.addWidget(self.source_box)
        self.filter_hint = text_label("同类标签多选取并集，不同类同时满足。", "MutedLabel")
        side.addWidget(self.filter_hint)
        self.facet_query = QLineEdit()
        self.facet_query.setPlaceholderText("查找标签或教材章节")
        self.facet_query.setAccessibleName("在当前筛选目录内查找，不改变已选条件")
        self.facet_query.setClearButtonEnabled(True)
        self.facet_query.textChanged.connect(self._filter_tree)
        side.addWidget(self.facet_query)
        self.no_facets = text_label("未找到标签或章节，试试更短的词。", "MutedLabel")
        self.no_facets.hide()
        side.addWidget(self.no_facets)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setObjectName("ExplorerFacetTree")
        self.tree.setAccessibleName("知识点与教材标签菜单")
        self.tree.setIndentation(12)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setMinimumHeight(160)
        self.tree.setWordWrap(True)
        side.addWidget(self.tree, 1)
        self.advanced_button = QPushButton("Word原文与标签管理")
        self.advanced_button.setObjectName("QuietButton")
        self.advanced_button.clicked.connect(self.open_advanced)
        side.addWidget(self.advanced_button)
        self.reload_button = QPushButton("重新读取本地目录")
        self.reload_button.setObjectName("QuietButton")
        self.reload_button.clicked.connect(self.reload)
        side.addWidget(self.reload_button)
        self.diagnostics_button = QPushButton("复制加载记录")
        self.diagnostics_button.setObjectName("QuietButton")
        self.diagnostics_button.setToolTip("仅复制最近一次目录、筛选和题图耗时，不含题面、关键词或路径。")
        self.diagnostics_button.clicked.connect(self.copy_load_metrics)
        side.addWidget(self.diagnostics_button)
        self.side_scroll = page_scroll(self.sidebar)
        self.side_scroll.setObjectName("ExplorerFilterScroll")
        self.sidebar.setObjectName("ExplorerSidebar")
        self.sidebar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.side_scroll.setAccessibleName("资料来源、筛选目录与选题工具")
        self.splitter.addWidget(self.side_scroll)
        self.results = right = QWidget()
        right.setMinimumWidth(0)
        work = QVBoxLayout(right)
        work.setContentsMargins(8, 0, 0, 0)
        work.setSpacing(10)
        self.search_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        keywords = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("检索知识点、题面内容或来源；答案不参与匹配")
        self.query.setClearButtonEnabled(True)
        self.query.setAccessibleName("题目关键词")
        self.query.setToolTip(self.query.placeholderText())
        self.query.returnPressed.connect(self.search)
        self.query.textChanged.connect(self._query_changed)
        self.search_button = QPushButton("搜索题目")
        self.search_button.clicked.connect(self.search)
        self.word_composition_button = QPushButton("选完整题加入课件…")
        self.word_composition_button.setObjectName("PrimaryAction")
        self.word_composition_button.setAccessibleName("从本地Word题库选完整题加入当前课件")
        self.word_composition_button.setToolTip("阅读并勾选完整题，预览后把题面、原图与教师答案加入当前课件素材。")
        self.word_composition_button.clicked.connect(lambda: self.open_advanced(composition=True))
        self.tool_row.addWidget(self.word_composition_button)
        keywords.addWidget(self.query, 1)
        keywords.addWidget(self.search_button)
        self.search_row.addLayout(keywords, 1)
        bar = QHBoxLayout()
        self.search_row.addLayout(bar)
        work.addLayout(self.search_row)
        self.clear_button = QPushButton("清空条件")
        self.clear_button.setObjectName("QuietButton")
        self.clear_button.clicked.connect(self.clear_filters)
        bar.addWidget(self.clear_button)
        self.stop_button = QPushButton("停止筛选")
        self.stop_button.setObjectName("QuietButton")
        self.stop_button.clicked.connect(self._stop_search)
        self.stop_button.hide()
        bar.addWidget(self.stop_button)
        self.previous = QPushButton("上一页")
        self.next = QPushButton("下一页")
        self.previous.setObjectName("QuietButton")
        self.next.setObjectName("QuietButton")
        self.previous.clicked.connect(lambda: self.turn_page(-1))
        self.next.clicked.connect(lambda: self.turn_page(1))
        bar.addWidget(self.previous)
        bar.addWidget(self.next)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("PageScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().actionTriggered.connect(self._cancel_reading_restore)
        self.scroll.verticalScrollBar().sliderPressed.connect(self._cancel_reading_restore)
        self.list_body = QWidget()
        self.list_body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # Task instructions, selected tags and source-specific counts can all
        # wrap to many lines. Keep them with the results, outside the fixed bar.
        self.content = QVBoxLayout(self.list_body)
        self.content.setContentsMargins(0, 0, 4, 0)
        self.content.setSpacing(8)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.chip_body = QWidget()
        self.chips = _Flow(self.chip_body)
        self.content.addWidget(self.chip_body)
        self.result_summary = text_label("正在连接本地目录…")
        self.content.addWidget(self.result_summary)
        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(12)
        self.content.addLayout(self.list_layout, 1)
        self.scroll.setWidget(self.list_body)
        work.addWidget(self.scroll, 1)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([250, 850])
        root.addWidget(self.splitter, 1)
        self.footer = QFrame()
        self.footer.setObjectName("ExplorerBasketFooter")
        footer = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.footer)
        self.footer_layout = footer
        footer.setContentsMargins(16, 10, 16, 10)
        self.basket_label = text_label("当前未选题")
        footer.addWidget(self.basket_label, 1)
        self.retry_basket = QPushButton("重读题篮")
        self.retry_basket.setObjectName("QuietButton")
        self.retry_basket.clicked.connect(self._retry_basket)
        self.retry_basket.hide()
        self.preview_button = QPushButton("预览试卷排版")
        self.preview_button.clicked.connect(self._preview_basket)
        footer.addWidget(self.basket_button)
        footer.addWidget(self.retry_basket)
        footer.addWidget(self.preview_button)
        root.addWidget(self.footer)
        self.scope.currentIndexChanged.connect(self.scope_changed)
        self.tree.itemChanged.connect(self.facet_changed)
        self.tree.itemClicked.connect(self.curriculum_clicked)
        self.refresh_basket()
        self._sync_source_controls()

    def minimumSizeHint(self):
        return QSize(0, 0)

    def _show_filters(self, checked):
        opened = self._narrow and checked
        self.filter_toggle.setText("查看结果" if opened else "来源与筛选")
        self.side_scroll.setVisible(not self._narrow or opened)
        self.results.setVisible(not opened)
        self.footer.setVisible(not opened)
        if opened:
            self.side_scroll.verticalScrollBar().setValue(0)
            self.scope.setFocus()

    def _choose_sources(self):
        if self._narrow:
            self.filter_toggle.setChecked(True)
        self.side_scroll.verticalScrollBar().setValue(0)
        self.scope.setFocus()

    def _fit_practice_context(self):
        # The window inserts this bar only after approving an exam handoff.
        # Keep its original widgets and signal connections, including return.
        context = getattr(self, "exam_context", None)
        if context is None or self.content.indexOf(context) >= 0:
            return
        self.layout().removeWidget(context)
        row = context.layout()
        row.setContentsMargins(0, 0, 0, 0)
        self.exam_context_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.setDirection(QBoxLayout.Direction.TopToBottom if self._mobile
                         else QBoxLayout.Direction.LeftToRight)
        self.content.insertWidget(0, context)
        context.show()

    def _set_loading(self, loading):
        self._loading = loading
        if not loading:
            self._search_task = None
        self.stop_button.setVisible(loading)
        self.previous.setVisible(not loading)
        self.next.setVisible(not loading)

    def _reset_results(self, *, loading=False):
        """Retire the old request before cancellation can deliver any callbacks."""
        self._epoch += 1
        self._search_timer.stop()
        self._cancel_reading_restore()
        self._cancel_search_task()
        self.close_reader()
        self._clear_cards()
        self._unified_version = None
        self._last_request = None
        self._next_cursor = None
        self._set_loading(loading)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)

    def _stop_search(self):
        if self._loading and self._search_task:
            task = self._search_task
            # Invalidate before cancel(), which may emit synchronously.
            self._cancelled_task(task)
            self.tasks.cancel(task)

    def showEvent(self, event):
        self._check_maintenance_epoch()
        self.refresh_basket()
        super().showEvent(event)
        if getattr(self, "_handoff_navigation_pending", False):
            return
        if not self._started:
            self._started = True
            self.load_curriculum()
            self.search()
        elif self._needs_reload:
            self._needs_reload = False
            self.reload()

    def invalidate_catalogs(self):
        """Imports invalidate snapshots, including a cancelled cold reader."""
        refresh = self.isVisible() and self._started
        position = (self._reading_position() if refresh and self.cards
                    and self._last_request == self._reading_context() else None)
        self._catalogs.clear()
        self._sessions.clear()
        self._base_facets = {}
        invalidate = getattr(self.facade, "invalidate_unified_question_search", None)
        if callable(invalidate):
            invalidate()
        if refresh:
            self.reload(reading_position=position)
        else:
            self._reset_results()
            self._needs_reload = True

    def _current_maintenance_epoch(self):
        reader = getattr(self.facade, "desktop_cache_epoch", None)
        return reader("word") if callable(reader) else None

    def _check_maintenance_epoch(self):
        if self._word_maintenance_epoch != self._current_maintenance_epoch():
            self.invalidate_cache_projection()
            return True
        return False

    def invalidate_cache_projection(self):
        """Drop Word search sessions without changing basket/query/facet IDs."""
        self._word_maintenance_epoch = self._current_maintenance_epoch()
        self._catalogs.pop("word_native", None)
        self._sessions.pop("word_native", None)
        if self.scope.currentData() == "word_native" or (
                self.scope.currentData() == "unified" and set(self.selected_sources()).intersection(PERSONAL_LANES)):
            self._reset_results()
            self._base_facets = {}
            self._needs_reload = True
            self.result_summary.setText("缓存已清理 · 需重新读取；筛选条件与题篮保留")

    def _reading_context(self):
        return (self.scope.currentData(), self.query.text().strip(),
                tuple(sorted((key, tuple(sorted(values))) for key, values in self.filters.items() if values)),
                tuple(sorted(self.curriculum.items())), self._page,
                self.selected_sources() if self.scope.currentData() == "unified" else (),
                self.knowledge_mode.currentData())

    @staticmethod
    def _reading_key(entry):
        # A single-source position is scoped by _reading_context already.
        # Unified results carry a distinct identity for each source.
        return entry.get("entry_id") or entry["key"]

    def _reading_position(self):
        value = self.scroll.verticalScrollBar().value()
        anchor = next((card for card in self.cards if card.geometry().bottom() >= value), None)
        return {"context": self._reading_context(), "value": value,
                "key": self._reading_key(anchor.entry) if anchor is not None else None,
                "offset": value - anchor.geometry().top() if anchor is not None else 0}

    def _restore_reading_position(self, position, epoch, *, layout_ready=False):
        if (self._closed or epoch != self._epoch
                or self._reading_restore != (epoch, position)
                or position["context"] != self._reading_context()):
            return
        if not layout_ready or any(card._height_timer.isActive() for card in self.cards):
            # Card height timers can queue another scroll-area layout. Restore
            # after that turn, and recheck the search token before touching it.
            QTimer.singleShot(0, self, lambda: self._restore_reading_position(
                position, epoch, layout_ready=True))
            return
        self.list_layout.activate()
        if any(card._height_timer.isActive() for card in self.cards):
            QTimer.singleShot(0, self, lambda: self._restore_reading_position(
                position, epoch, layout_ready=True))
            return
        anchor = next((card for card in self.cards if self._reading_key(card.entry) == position["key"]), None)
        value = anchor.geometry().top() + position["offset"] if anchor is not None else position["value"]
        self.scroll.verticalScrollBar().setValue(value)
        self._reading_restore = None

    def _cancel_reading_restore(self, *_):
        self._reading_restore = None
        self._reading_restore_epoch = None
        self._reading_restore_context = None

    def _queue_reading_restore(self):
        pending = self._reading_restore
        if pending is None:
            return
        epoch, position = pending
        if self._active_card is not None and self._reader is None:
            return  # Deferred original-paper and lightweight Word readers change card height.
        QTimer.singleShot(0, self, lambda: self._restore_reading_position(position, epoch))

    def copy_load_metrics(self):
        metrics = dict(self.load_metrics)
        metrics["word_images"] = list(getattr(self._reader, "load_metrics", []))
        QApplication.clipboard().setText(json.dumps(metrics, ensure_ascii=False, indent=2))
        self.diagnostics_button.setToolTip("已复制最近一次加载记录；不含题目、关键词、文件路径或密钥。")

    def _personal_source_links(self):
        row = QWidget()
        layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, row)
        layout.setContentsMargins(0, 0, 0, 0)
        for title, lane in (("已导入 Word", "word_native"), ("已导入图片题", "visual_native")):
            if lane == self.scope.currentData():
                continue
            button = QPushButton(title)
            button.setAccessibleName("切换到" + title)
            button.setToolTip("切换搜索来源，不移动原题或清空题篮。")
            button.setObjectName("QuietButton")
            button.clicked.connect(lambda _checked=False, target=lane: self.scope.setCurrentIndex(self.scope.findData(target)))
            layout.addWidget(button)
        return row

    def _cancelled_task(self, task_id, *_):
        if self._closed:
            return
        identity = self._basket_tasks.pop(task_id, None)
        if identity is not None:
            self._adding.discard(identity)
            self.refresh_basket()
        if task_id == self._search_task and self._loading:
            self._epoch += 1
            self._set_loading(False)
            self.result_summary.setText("已停止筛选，可修改条件后重新搜索。")
        if task_id == self._detail_task and self._active_card is not None and self._reader is None:
            self._detail_failed(self._reader_epoch, self._active_card, "已停止读取，可重新展开题面。")

    def search_from_home(self, query):
        """A desk search is temporary. Do not rewrite saved practice conditions."""
        if self._closed:
            return
        if not self._started:
            self._started = True
            self.load_curriculum()
        self.apply_unified_handoff({"sources": self._default_sources, "query": query})
        self._practice_context = self.practice_context = None
        if hasattr(self, "exam_context"):
            self.exam_context.hide()
        self.search()
        self.query.setFocus()

    def selected_sources(self):
        return tuple(lane for lane in UNIFIED_SOURCES if self.source_checks[lane].isChecked())

    def unified_sources_changed(self, *_):
        if self.scope.currentData() != "unified":
            return
        self._save_search_preferences()
        self._base_facets = {}
        self._schedule_search()
        self._render_tree()

    def _query_changed(self, *_):
        if self.scope.currentData() == "unified":
            self._schedule_search()
            return
        # A single-source query is submitted explicitly. Keep a completed
        # reading position while typing, but never select under a new keyword.
        if self._last_request is None:
            return
        current = self._last_request == self._reading_context()
        if current and (self._loading or not self.cards):
            return
        if not current:
            self._cancel_reading_restore()
            if self._loading or not self.cards:
                self._reset_results()
            elif self._detail_task is not None:
                self.close_reader()
        for card in self.cards:
            card.setEnabled(current)
        self.result_summary.setText(self._last_summary if current else "关键词已修改，请按回车或点击搜索。")

    def _schedule_search(self):
        # A delayed search must not leave the previous request publishable or
        # its reader selectable during the debounce interval.
        self._reset_results()
        if self._started:
            self.result_summary.setText("检索条件已更新，正在等待重新检索…")
            self._search_timer.start()

    def apply_unified_handoff(self, payload):
        """Bind a saved practice task after its navigation has been accepted."""
        if self._closed or not isinstance(payload, dict):
            return False
        sources = payload.get("sources", payload.get("lanes"))
        selected = payload.get("filters", {})
        if (not isinstance(sources, (list, tuple)) or not sources
                or any(lane not in UNIFIED_SOURCES for lane in sources)
                or not isinstance(selected, dict)
                or set(selected) - {"knowledge", "knowledge_mode"}):
            return False
        knowledge = selected.get("knowledge", [])
        mode = selected.get("knowledge_mode", "any")
        if (not isinstance(knowledge, (list, tuple, set))
                or any(not isinstance(value, str) or not value.strip() for value in knowledge)
                or mode not in ("any", "all")):
            return False
        # Validation completes before touching the previous search or task.
        self._search_timer.stop()
        self.filter_toggle.setChecked(False)
        self.facet_query.clear()
        with QSignalBlocker(self.scope):
            self.scope.setCurrentIndex(self.scope.findData("unified"))
        for lane, box in self.source_checks.items():
            with QSignalBlocker(box):
                box.setChecked(lane in sources)
        with QSignalBlocker(self.knowledge_mode):
            self.knowledge_mode.setCurrentIndex(self.knowledge_mode.findData(mode))
        self.filters = {"knowledge": set(knowledge)} if knowledge else {}
        self.curriculum = {}
        with QSignalBlocker(self.query):
            self.query.setText(payload.get("query", "") if isinstance(payload.get("query", ""), str) else "")
        self._practice_context = deepcopy(payload)
        self.practice_context = deepcopy(payload)
        self._base_facets = {}
        self._page, self._cursors = 0, [None]
        self._unified_version = None
        self._sync_source_controls()
        self._render_tree()
        self._render_chips()
        return True

    @staticmethod
    def _entry_identity(entry):
        return entry.get("entry_id") or entry["lane"] + ":" + entry["key"]

    def _unified_current(self, version=None):
        value = self._unified_version if version is None else version
        if value is None:
            return True
        gate = getattr(self.facade, "unified_question_search_is_current", None)
        try:
            return callable(gate) and gate(value)
        except (OSError, ValueError, RuntimeError, TypeError):
            return False

    def _reject_stale_unified(self):
        self._reset_results()
        self._needs_reload = True
        self.result_summary.setText("来源或缓存版本已改变 · 请重新检索；当前条件、复练任务与题篮保留")

    def _save_search_preferences(self):
        lane = self.scope.currentData()
        if self._practice_context is not None:
            return
        try:
            preferences = {"lane": lane, "sources": list(self.selected_sources()),
                           "knowledge_mode": self.knowledge_mode.currentData()}
            store = self.facade.state_store
            save = getattr(store, "save_question_preferences", None)
            if callable(save):
                save(**preferences)
            else:
                store._update(lambda state: state.update(question_explorer=preferences))
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
            self.scope.setToolTip("来源选择未能保存；当前找题仍可继续。")

    def _sync_source_controls(self):
        lane = self.scope.currentData()
        self.advanced_button.setText("题图与标签管理" if lane == "visual_native" else "Word原文与标签管理")
        self.word_composition_button.setVisible(lane == "word_native")
        self.source_box.setVisible(lane == "unified")
        self.advanced_button.setVisible(lane != "unified")

    def scope_changed(self, *_):
        self.facet_query.clear()
        self._save_search_preferences()
        self.filters, self.curriculum, self._base_facets = {}, {}, {}
        self._unified_version = None
        self._page, self._cursors = 0, [None]
        self._sync_source_controls()
        self._render_tree()
        if self._started:
            self.search()

    def open_word_library(self):
        """An explicit receipt action opens all Word questions in this profile."""
        index = self.scope.findData("word_native")
        if index < 0 or self._closed:
            return
        self.filter_toggle.setChecked(False)
        self.query.clear()
        # Reset once even if Word was already selected. Old keyword, chapter
        # and tag filters must not hide the just-imported local material.
        with QSignalBlocker(self.scope):
            self.scope.setCurrentIndex(index)
        self._needs_reload = False
        self.scope_changed()

    def reload(self, *, reading_position=None):
        lane = self.scope.currentData()
        self._catalogs.pop(lane, None)
        self._sessions.pop(lane, None)
        if lane == "unified":
            invalidate = getattr(self.facade, "invalidate_unified_question_search", None)
            if callable(invalidate):
                invalidate(lanes=self.selected_sources())
            self._unified_version = None
            # Composite cursors attest the previous source snapshots. A
            # refreshed catalogue starts at its first page with the same
            # teacher conditions, rather than reusing the retired cursor.
            reading_position = None
        self._base_facets = {}
        self.load_curriculum()
        self.search(reset=reading_position is None, reading_position=reading_position)

    def load_curriculum(self):
        loader = getattr(self.facade, "curriculum_catalog", None)
        if callable(loader) and not self._personal_only:
            self.tasks.submit("读取选题教材菜单", loader,
                              on_success=self.curriculum_loaded, on_failure=lambda _: None)

    def curriculum_loaded(self, value):
        if not self._closed and isinstance(value, dict):
            self._curriculum_catalog = value
            self._render_tree()

    def _cancel_search_task(self):
        task, self._search_task = self._search_task, None
        if task:
            self.tasks.cancel(task)

    def search(self, *_args, reset=True, reading_position=None):
        if self._closed:
            return
        self._fit_practice_context()
        self._check_maintenance_epoch()
        self._needs_reload = False
        if reset:
            self._page, self._cursors = 0, [None]
        self._reset_results(loading=True)
        epoch = self._epoch
        self._last_request = self._reading_context()
        self.scroll.verticalScrollBar().setValue(0)
        self.result_summary.setText("正在筛选本地题目…")
        self._render_chips()
        lane, query, page = self.scope.currentData(), self.query.text().strip(), self._page
        page_size = self.PAGE_SIZE
        maintenance_epoch = self._current_maintenance_epoch()
        selection = {key: sorted(values) for key, values in self.filters.items() if values}
        selector = dict(self.curriculum)
        cursor = self._cursors[page] if lane not in PERSONAL_LANES else None
        sources = self.selected_sources() if lane == "unified" else ()
        if lane == "unified":
            selection["knowledge_mode"] = self.knowledge_mode.currentData()
            self._unified_request = {"lanes": sources, "query": query,
                "filters": deepcopy(selection), "curriculum": deepcopy(selector)}
        session = self._sessions.setdefault(lane, PersonalCatalogSession(lane)) if lane in PERSONAL_LANES else None
        started = perf_counter()
        def run(report, cancelled):
            check_cancelled(cancelled)
            read_started = perf_counter()
            if lane == "unified":
                value = self.facade.search_unified_questions(lanes=sources, query=query,
                    filters=selection, curriculum=selector or None, cursor=cursor,
                    limit=page_size, progress=report, cancelled=cancelled)
                check_cancelled(cancelled)
                value["performance"] = {"catalog_and_query_ms": round((perf_counter() - read_started) * 1000, 2)}
                return value, None
            if lane in PERSONAL_LANES:
                if lane == "word_native":
                    loader = getattr(self.facade, "word_question_listing", None) or self.facade.word_question_catalog
                else:
                    loader = self.facade.personal_visual_questions
                index, metrics = session.get(loader, cancelled=cancelled)
                value = index.search(selection, query, page, page_size, cancelled=cancelled)
                # An import can remove the page the teacher was reading.
                # Resolve the nearest live page on this same indexed snapshot.
                if page and not value["entries"]:
                    last = max(0, (value["total"] - 1) // page_size)
                    value = index.search(selection, query, last, page_size, cancelled=cancelled)
                    value["restored_page"] = last
                value["performance"].update(metrics)
                return value, index.catalog
            kwargs = {"scope": lane, "query": query, "limit": page_size}
            if selection:
                kwargs["filters"] = selection
            if cursor:
                kwargs["cursor"] = cursor
            kwargs.update(selector)
            value = core_results(self.facade.search_themes(**kwargs))
            check_cancelled(cancelled)
            value["performance"] = {"catalog_and_query_ms": round((perf_counter() - read_started) * 1000, 2)}
            return value, None
        def done(result):
            if self._closed or epoch != self._epoch or not self._loading:
                return
            if lane == "word_native" and maintenance_epoch != self._current_maintenance_epoch():
                self.invalidate_cache_projection()
                if self.isVisible():
                    self.search(reset=False)
                return
            value, catalog = result
            if lane == "unified" and (not isinstance(value.get("version_vector"), Mapping)
                    or set(value["version_vector"]) != set(sources)
                    or not self._unified_current(value["version_vector"])):
                self._reject_stale_unified()
                return
            if catalog is not None:
                self._catalogs[lane] = catalog
                if "restored_page" in value:
                    self._page = value["restored_page"]
                    self._cursors = self._cursors[:self._page + 1]
                    self._last_request = self._reading_context()
            display_started = perf_counter()
            self._apply(value)
            if reading_position is not None and reading_position["context"] == self._reading_context():
                self._reading_restore_epoch = epoch
                self._reading_restore_context = reading_position["context"]
                self._reading_restore = (epoch, reading_position)
                self._queue_reading_restore()
            self.load_metrics = {"schema": "question-page-timing-v1", "lane": lane,
                **value.get("performance", {}), "visible_cards": len(self.cards),
                "card_setup_ms": round((perf_counter() - display_started) * 1000, 2),
                "request_to_cards_ms": round((perf_counter() - started) * 1000, 2),
                "scope": "当前目录快照及卡片建立；题图读取另计，不等于全屏绘制或网络计时。"}
        try:
            task = self.tasks.submit_progress("筛选题目", run, on_success=done,
                on_failure=lambda message: self.failed(epoch, message),
                on_progress=lambda value: self._search_progress(epoch, value))
            if self._loading and epoch == self._epoch:
                self._search_task = task
        except RuntimeError:
            self.failed(epoch, "筛选任务未能启动，请稍后重试。")

    def _search_progress(self, epoch, value):
        if self._closed or epoch != self._epoch or not self._loading:
            return
        if isinstance(value, dict) and value.get("message"):
            self.result_summary.setText(str(value["message"]))

    def failed(self, epoch, message):
        if self._closed or epoch != self._epoch or not self._loading:
            return
        self._set_loading(False)
        self.result_summary.setText("本次目录未能读取")
        self.list_layout.addWidget(text_label(str(message) + "\n可重读目录或切换资料来源，原题篮保持不变。", "StatusAttention"))
        retry = QPushButton("重新读取目录")
        retry.clicked.connect(self.reload)
        self.list_layout.addWidget(retry)
        self.list_layout.addWidget(self._personal_source_links())
        self.list_layout.addStretch(1)

    def _empty_results(self, result):
        from .studio_navigation import studio_icon
        panel = CardFrame()
        panel.setObjectName("StartPanel")
        body = QVBoxLayout(panel)
        body.setContentsMargins(14, 14, 14, 14)
        body.setSpacing(10)
        filtered = bool(self.query.text().strip() or any(self.filters.values()) or self.curriculum)
        unified = self.scope.currentData() == "unified"
        pending = result.get("pending_visual_batches", 0)
        can_import = not result.get("incomplete") and (not unified or bool(self.selected_sources()))
        personal_search = self.scope.currentData() in PERSONAL_LANES or (
            unified and set(self.selected_sources()) <= PERSONAL_LANES
        )
        if unified and not self.selected_sources():
            title, detail = "请选择资料来源", "在标签筛选中勾选要一起检索的题库。"
        elif not unified and result.get("incomplete"):
            title, detail = "部分图片批次无法读取", "请到导入历史中核对原件。当前可读的批次中没有匹配题目。"
        elif result.get("incomplete"):
            title, detail = "部分来源还不能检索", "已能读取的来源没有匹配项。请查看下方说明，或切换资料来源。"
        elif filtered:
            title, detail = "未找到匹配题目", "可缩短关键词或清空筛选条件。题目答案不参与匹配。"
        elif pending:
            title = "已保存的图片还需识别"
            detail = "先核对批次和文件，再决定是否预览并发送给视觉模型。已保存的文件无需重复导入。"
        elif self.scope.currentData() == "visual_native":
            title, detail = "从导入资料开始", "可先在本机保存扫描件或图片。确认发送并完成识别后，在这里逐题核对原图。"
        elif self.scope.currentData() in PERSONAL_LANES or unified:
            title, detail = "从导入资料开始", "先预览并保存讲义或试卷。Word 正文可在本机读取，图片题需另行确认识别。"
        else:
            title, detail = "当前来源暂无题目", "可以切换已导入的 Word 或图片题库，也可以重新读取目录。"
        heading = QHBoxLayout()
        icon = text_label("")
        icon.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        icon.setFixedSize(36, 36)
        icon.setPixmap(studio_icon("library", 36, tile="#E2F5F1").pixmap(36, 36))
        heading.addWidget(icon)
        heading.addWidget(text_label(title, "StartTitle"), 1)
        body.addLayout(heading)
        body.addWidget(text_label(detail, "MutedLabel"))
        if unified and not self.selected_sources():
            choose = QPushButton("选择检索来源")
            choose.clicked.connect(self._choose_sources)
            body.addWidget(choose)
        elif result.get("incomplete"):
            retry = QPushButton("重新核对来源")
            retry.clicked.connect(self.reload)
            body.addWidget(retry)
        if filtered:
            clear = QPushButton("清空筛选条件")
            clear.setObjectName("QuietButton")
            clear.clicked.connect(self.clear_filters)
            body.addWidget(clear, 0, Qt.AlignmentFlag.AlignLeft)
        if pending and can_import:
            resume = QPushButton(f"查看待处理批次（{pending}）")
            resume.setAccessibleName("查看已保存的图片识别批次")
            resume.setObjectName("PrimaryAction")
            resume.clicked.connect(self.pending_images_requested.emit)
            body.addWidget(resume, 0, Qt.AlignmentFlag.AlignLeft)
        if can_import and (not filtered or personal_search):
            add = QPushButton("导入资料")
            add.setObjectName("QuietButton" if pending else "PrimaryAction")
            add.setAccessibleName("打开资料导入预览")
            add.clicked.connect(self.import_requested.emit)
            body.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)
        self.list_layout.addWidget(panel)
        if not unified:
            self.list_layout.addWidget(self._personal_source_links())

    def _apply(self, result):
        self._set_loading(False)
        self._unified_version = result.get("version_vector")
        self._entries = result["entries"]
        self._next_cursor = result["next_cursor"]
        for group, spec in result["facets"].items():
            old = self._base_facets.setdefault(group, {"label_zh": spec["label_zh"], "values": []})
            values = {row["value"]: row for row in old["values"]}
            values.update({row["value"]: row for row in spec["values"]})
            old["values"] = list(values.values())
        self._render_tree(result["facets"])
        self._render_chips()
        if self.scope.currentData() == "unified":
            counts = result.get("counts_by_unit", {})
            labels = (("theme", "完整主题"), ("word_question_segment", "Word完整题段"),
                      ("visual_printed_question", "图片印刷题命中（入篮为整主题）"))
            present_units = {"theme" if lane not in PERSONAL_LANES else
                             "word_question_segment" if lane == "word_native" else "visual_printed_question"
                             for lane in self.selected_sources()}
            summary = " / ".join(f"{label} {counts.get(kind) if counts.get(kind) is not None else '未知'}"
                                 for kind, label in labels if kind in present_units)
            if not self.selected_sources():
                summary = "尚未选择资料来源"
            elif result.get("incomplete"):
                summary += " · 部分来源未完成核对"
            self.result_summary.setText(summary + f" · 第{self._page + 1}页")
        else:
            count = f"{result['total']} {result['count_unit']}"
            if result.get("incomplete"):
                count = f"已读取 {count} · 总数待核对" if result["total"] else "总数待核对"
            self.result_summary.setText(f"{self.scope.currentText()} · {count} · 第{self._page + 1}页")
        self._last_summary = self.result_summary.text()
        self.previous.setEnabled(self._page > 0)
        self.next.setEnabled(bool(result["has_more"]))
        for index, entry in enumerate(self._entries, self._page * self.PAGE_SIZE + 1):
            card = QuestionCard(entry, index)
            # Results arrive after show/resize now. Set the compact action layout
            # before insertion, rather than waiting for another parent resize.
            card.actions.setDirection(
                QBoxLayout.Direction.TopToBottom if self.scroll.viewport().width() < 440
                else QBoxLayout.Direction.LeftToRight
            )
            card.open.clicked.connect(lambda _=False, c=card: self.expand(c))
            card.add.clicked.connect(lambda _=False, c=card: self.add(c))
            self.cards.append(card)
            self.list_layout.addWidget(card)
        if not self.cards:
            self._empty_results(result)
        if result["warnings"]:
            self.list_layout.addWidget(text_label("\n".join(result["warnings"]), "MutedLabel"))
        if self.scope.currentData() == "unified":
            source_names = {lane: box.text() for lane, box in self.source_checks.items()}
            for lane, status in result.get("source_status", {}).items():
                state = status.get("status")
                if state != "ok":
                    state_label = {"unavailable": "来源未就绪", "unsupported_filter": "条件不支持",
                                   "unknown_filter": "条件未知"}.get(state, "条件或来源待核对")
                    reason = status.get("message") or ("来源完整性或版本无法核对，总数未知。" if state == "unavailable"
                        else "当前筛选在本来源尚无等价依据，未把它计作零命中。")
                    self.list_layout.addWidget(text_label(source_names.get(lane, lane) + "：" + state_label + " · " + reason, "StatusAttention"))
        self.list_layout.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)
        self.refresh_basket()
        if self.cards and self.scope.currentData() != "unified":
            self.expand(self.cards[0])

    def _clear_cards(self):
        self.cards, self._entries = [], []
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def _render_tree(self, current=None):
        # A page change with the same facets does not need hundreds of new Qt
        # items. Counts and selections remain part of the key, never just lane.
        tree_key = (self.scope.currentData(), self.selected_sources(), id(self._curriculum_catalog),
                    repr(self._base_facets), repr(current),
                    tuple(sorted((k, tuple(sorted(v))) for k, v in self.filters.items())))
        if tree_key == getattr(self, "_last_tree_key", None):
            return
        self._last_tree_key = tree_key
        # Rebuilding result counts must not close the teacher's chapter path or
        # reopen a deliberately collapsed group. Branch labels are stable; leaf
        # count labels are not used as keys. Scope changes start a fresh menu.
        def branches(parent, path=()):
            for index in range(parent.childCount()):
                item = parent.child(index)
                item_path = (*path, item.text(0))
                if item.childCount():
                    yield item_path, item
                    yield from branches(item, item_path)

        lane = self.scope.currentData()
        same_lane = lane == getattr(self, "_tree_lane", None)
        filtering = bool(self.facet_query.text().strip())
        if filtering:
            self._filter_tree("")
        branch_state = {path: item.isExpanded() for path, item in
                        branches(self.tree.invisibleRootItem())} if same_lane else {}
        scroll_position = self.tree.verticalScrollBar().value() if same_lane else 0
        expanded = {path[0] for path, opened in branch_state.items() if len(path) == 1 and opened}
        with QSignalBlocker(self.tree):
            self.tree.clear()
            if self.scope.currentData() in {"master", "supplemental", "unified"}:
                parent = QTreeWidgetItem(self.tree, ["教材章节"])
                parent.setExpanded(True)
                for volume in (self._curriculum_catalog or {}).get("volumes", []):
                    v = {"volume_id": volume["volume_id"]}
                    vi = QTreeWidgetItem(parent, [volume["volume_title"]])
                    vi.setData(0, Qt.ItemDataRole.UserRole, ("curriculum", v))
                    for chapter in volume.get("chapters", []):
                        c = {**v, "chapter_id": chapter["chapter_id"]}
                        ci = QTreeWidgetItem(vi, [chapter["chapter_title"]])
                        ci.setData(0, Qt.ItemDataRole.UserRole, ("curriculum", c))
                        for section in chapter.get("sections", []):
                            si = QTreeWidgetItem(ci, [section.get("section_title") or section.get("display_label_zh", "小节")])
                            si.setData(0, Qt.ItemDataRole.UserRole, ("curriculum", {**c, "section": section["section_key"]}))
                if not parent.childCount():
                    QTreeWidgetItem(parent, ["目录尚未连接"])
            order = ("K", "knowledge", "book", "chapter", "section", "grade", "exam", "item_type", "R", "D", "year", "region", "answer_status", "source", "teaching_use")
            for group in order:
                if lane == "unified" and group not in {"knowledge", "grade", "exam", "teaching_use"}:
                    continue
                spec = self._base_facets.get(group)
                if not spec:
                    continue
                parent = QTreeWidgetItem(self.tree, [spec["label_zh"]])
                parent.setExpanded(parent.text(0) in expanded or group in {"K", "knowledge", "exam"})
                counts = {row["value"]: row.get("atomic_count") for row in (current or {}).get(group, {}).get("values", [])}
                for row in spec["values"]:
                    count = counts.get(row["value"], 0) if current is not None else row.get("atomic_count")
                    count = None if self.scope.currentData() in PERSONAL_LANES or lane == "unified" else count
                    label = row["label_zh"] + (f" ({count})" if count is not None else "")
                    child = QTreeWidgetItem(parent, [label])
                    child.setToolTip(0, row["label_zh"])
                    child.setData(0, Qt.ItemDataRole.UserRole, (group, row["value"]))
                    child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    child.setCheckState(0, Qt.CheckState.Checked if row["value"] in self.filters.get(group, set()) else Qt.CheckState.Unchecked)
            for path, item in branches(self.tree.invisibleRootItem()):
                if path in branch_state:
                    item.setExpanded(branch_state[path])
            self.tree.doItemsLayout()
            self.tree.verticalScrollBar().setValue(scroll_position)
        self._tree_lane = lane
        if filtering:
            self._filter_tree(self.facet_query.text())
        if lane == "unified":
            self.filter_hint.setText("关键词须全部命中。来源不支持某项条件时，会在结果中说明。")
        else:
            self.filter_hint.setText("同类任选，不同类须同时满足。" +
                                     ("括号为匹配小问数。" if lane not in PERSONAL_LANES else "按已存标签筛选。"))

    def _filter_tree(self, text):
        """Locate tags locally without sending a query or changing check states."""
        term = text.strip().casefold()
        root = self.tree.invisibleRootItem()
        expanded_role = Qt.ItemDataRole.UserRole + 1

        def visit(parent, ancestor_matches=False):
            found = False
            for index in range(parent.childCount()):
                item = parent.child(index)
                matches = ancestor_matches or term in item.text(0).casefold()
                if item.childCount():
                    previous = item.data(0, expanded_role)
                    if term and previous is None:
                        item.setData(0, expanded_role, item.isExpanded())
                    matches = visit(item, matches) or matches
                    if term:
                        item.setExpanded(matches)
                    elif previous is not None:
                        item.setExpanded(previous)
                        item.setData(0, expanded_role, None)
                item.setHidden(not matches)
                found |= matches
            return found

        with QSignalBlocker(self.tree):
            found = visit(root)
        self.no_facets.setVisible(bool(term) and not found)

    def facet_changed(self, item, _column):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or data[0] == "curriculum":
            return
        group, value = data
        chosen = self.filters.setdefault(group, set())
        if item.checkState(0) == Qt.CheckState.Checked:
            chosen.add(value)
        else:
            chosen.discard(value)
        self._schedule_search()

    def curriculum_clicked(self, item, _column):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "curriculum":
            self.curriculum = dict(data[1])
            self._curriculum_label = item.text(0)
            self.search()

    def _render_chips(self):
        while self.chips.count():
            item = self.chips.takeAt(0)
            item.widget().hide()
            item.widget().deleteLater()
        for group, selected in self.filters.items():
            names = {row["value"]: row["label_zh"] for row in self._base_facets.get(group, {}).get("values", [])}
            for value in sorted(selected):
                self._chip(names.get(value, value), lambda g=group, v=value: self.remove_filter(g, v))
        if self.curriculum:
            self._chip(getattr(self, "_curriculum_label", "已限定教材章节"), self.clear_curriculum)
        self.chip_body.setVisible(bool(self.chips.count()))
        self.chips.invalidate()

    def _chip(self, title, action):
        button = _FilterChip(title)
        button.clicked.connect(lambda _=False: action())
        self.chips.addWidget(button)

    def remove_filter(self, group, value):
        self.filters[group].discard(value)
        self.search()

    def clear_curriculum(self):
        self.curriculum = {}
        self.search()

    def clear_filters(self):
        self.filters, self.curriculum = {}, {}
        self.facet_query.clear()
        with QSignalBlocker(self.query):
            self.query.clear()
        self.search()

    def turn_page(self, direction):
        if self._loading or self._page + direction < 0:
            return
        if self._last_request != self._reading_context():
            # Cursors and page numbers belong to the last submitted conditions.
            self.search()
            return
        if direction > 0:
            if self.scope.currentData() not in PERSONAL_LANES and not self._next_cursor:
                return
            self._cursors = self._cursors[:self._page + 1] + [self._next_cursor]
        self._page += direction
        self.search(reset=False)

    def close_reader(self):
        self._reader_epoch += 1
        task, self._detail_task = self._detail_task, None
        if task:
            self.tasks.cancel(task)
        if self._reader:
            self._active_card.reader_tabs = None
            self._active_card.reader_layout.removeWidget(self._reader)
            self._reader.close()
            self._reader.deleteLater()
            self._reader = None
        if self._active_card:
            self._active_card.reader_host.hide()
            self._active_card.excerpt.setVisible(bool(self._active_card.excerpt.text()))
            self._active_card.open.setText("展开题面与答案")
            self._active_card.set_note("")
            self._active_card.ready = False
        self._active_card = None

    def _detail_failed(self, epoch, card, message):
        if self._closed or epoch != self._reader_epoch or self._active_card is not card:
            return
        self._reader_epoch += 1
        self._detail_task = self._active_card = None
        card.ready = False
        card.add.setEnabled(False)
        card.open.setText("重新读取题面")
        card.set_note(str(message))
        self._queue_reading_restore()

    def expand(self, card):
        if self._closed or card not in self.cards or not card.isEnabled():
            return
        if self._unified_version is not None and not self._unified_current():
            self._reject_stale_unified()
            return
        if card.entry["lane"] == "word_native" and self._check_maintenance_epoch():
            if self.isVisible():
                self.search(reset=False)
            return
        self._cancel_reading_restore()
        same = card is self._active_card
        self.close_reader()
        if same:
            self.refresh_basket()
            return
        self._active_card = card
        self.refresh_basket()
        epoch = self._reader_epoch
        entry = card.entry
        card.set_note("正在加载完整题面…")
        card.open.setText("停止读取")

        def failed(message):
            self._detail_failed(epoch, card, message)

        def submit(title, operation, ready):
            try:
                task = self.tasks.submit(title, operation, on_success=ready, on_failure=failed)
                if self._reader_epoch == epoch and self._reader is None:
                    self._detail_task = task
            except RuntimeError:
                failed("题面读取任务未能启动，请稍后重试。")

        if entry["lane"] in PERSONAL_LANES:
            def attach_personal(detail_entry):
                if self._closed or epoch != self._reader_epoch or self._active_card is not card:
                    return
                if self._unified_version is not None and not self._unified_current():
                    self._reject_stale_unified()
                    return
                if entry["lane"] == "word_native" and self._check_maintenance_epoch():
                    if self.isVisible():
                        self.search(reset=False)
                    return
                reader = PersonalQuestionReader(detail_entry, self.facade, self.tasks, card.reader_host)
                self.attach_reader(card, reader)
                reader.readiness_changed.connect(lambda ready: self.reader_ready(epoch, card, ready))
                self.reader_ready(epoch, card, reader.ready_to_select)
            if entry["lane"] == "visual_native" and entry.get("entry_id"):
                row = entry["payload"]
                def visual_ready(detail):
                    if (detail.get("key") != row["key"] or detail.get("revision") != row["revision"]
                            or detail.get("batch_id") != row["batch_id"]):
                        failed("题目已变化，请重新检索。")
                        return
                    attach_personal({**entry, "payload": detail})
                submit("读取图片原题与公共材料",
                    lambda: self.facade.personal_visual_question_detail(row["batch_id"], row["key"], row["revision"]),
                    visual_ready)
            elif entry["lane"] == "word_native" and (entry["payload"].get("lightweight") or entry.get("entry_id")):
                row = entry["payload"]
                def word_ready(detail):
                    if detail.get("key") != row["key"] or detail.get("revision") != row["revision"]:
                        failed("题目已变化，请重新检索。")
                        return
                    attach_personal({**entry, "payload": detail})
                submit("读取Word完整题面", lambda: self.facade.word_question_detail(row["key"], row["revision"]),
                       word_ready)
            else:
                attach_personal(entry)
        else:
            def ready(detail):
                if self._closed or epoch != self._reader_epoch or self._active_card is not card:
                    return
                if self._unified_version is not None and not self._unified_current():
                    self._reject_stale_unified()
                    return
                if detail.key != entry["key"] or detail.scope != entry["lane"]:
                    failed("题目已变化，请重新检索。")
                    return
                reader = LibraryDetailDialog(detail, self.tasks, self.facade.library_image, card.reader_host,
                    answer_image_loader=getattr(self.facade, "library_answer_image", None), embedded=True)
                self.attach_reader(card, reader)
                reader.preview_readiness_changed.connect(lambda ok, _message: self.reader_ready(epoch, card, ok))
                reader.preparation_image_requested.connect(self.preparation_image_requested)
                self.reader_ready(epoch, card, reader.preview_readiness[0])
            submit("读取完整题面", lambda: self.facade.library_theme_detail(entry["payload"]), ready)

    def attach_reader(self, card, reader):
        self._detail_task = None
        self._reader = reader
        reader.setMinimumWidth(0)
        reader.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        reader.setFixedHeight(220 if isinstance(reader, PersonalQuestionReader) and not reader.images else 340)
        card.reader_layout.addWidget(reader)
        card.reader_tabs = getattr(reader, "tabs", None)
        card.fit_tabs()
        card.reader_host.show()
        card.excerpt.hide()
        card.open.setText("收起题面")
        reader.show()
        self._queue_reading_restore()

    def reader_ready(self, epoch, card, ready):
        if self._closed or epoch != self._reader_epoch or card is not self._active_card:
            return
        if self._unified_version is not None and not self._unified_current():
            self._reject_stale_unified()
            return
        if card.entry["lane"] == "word_native" and self._check_maintenance_epoch():
            if self.isVisible():
                self.search(reset=False)
            return
        message = "题面与公共材料已加载。" if ready else "题面仍在加载或有原图缺口，可到原文与标签入口核对。"
        position = (self._reading_position() if self._reading_restore is None
                    and self._reading_restore_epoch == self._epoch
                    and self._reading_restore_context == self._reading_context()
                    and card.note.text() != message else None)
        card.ready = ready
        card.set_note(message)
        self.refresh_basket()
        if position is not None:
            self._reading_restore = (self._epoch, position)
            self._queue_reading_restore()

    def add(self, card):
        if card not in self.cards or not card.add.isEnabled():
            return
        if self._unified_version is not None and not self._unified_current():
            self._reject_stale_unified()
            return
        if card.entry["lane"] == "word_native" and self._check_maintenance_epoch():
            if self.isVisible():
                self.search(reset=False)
            return
        identity = self._entry_identity(card.entry)
        if not card.ready or card is not self._active_card or identity in self._adding:
            return
        entry = card.entry
        try:
            basket = self.facade.basket()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError):
            self._basket_unavailable()
            return
        if entry_is_selected(entry, basket):
            self.refresh_basket()
            return
        # The window can remember this button before the application regains
        # focus. Disabling it then advances to the reader and scrolls away.
        if self.focusWidget() is card.add:
            card.open.setFocus(Qt.FocusReason.OtherFocusReason)
        card.add.setEnabled(False)
        self._adding.add(identity)
        row = entry["payload"]
        lane = entry["lane"]
        def run():
            if lane == "word_native":
                return self.facade.add_word_questions_to_basket([{"key": row["key"], "revision": row["revision"], "points": 2}])
            if lane == "visual_native":
                return self.facade.add_personal_visual_questions_to_basket([{key: row[key] for key in ("key", "revision", "batch_id")}])
            if entry.get("entry_id"):
                # Reuse the original source reader's identity/snapshot guard
                # in this worker; the GUI gate never streams source bytes.
                self.facade.library_theme_detail(row)
                with publication_guard():
                    return self.facade.add_theme_to_basket(row)
            return self.facade.add_theme_to_basket(row)
        task_id = None
        def release():
            # A cancelled job may still deliver after the same row is retried.
            if task_id and self._basket_tasks.pop(task_id, None) != identity:
                return False
            self._adding.discard(identity)
            return True

        def done(count):
            if release() and not self._closed:
                self.refresh_basket()
                self.basket_changed.emit(count)
        def failed(message):
            if release() and not self._closed:
                self.result_summary.setText(str(message))
                self.refresh_basket()
        try:
            task_id = self.tasks.submit("加入统一选题篮", run, on_success=done, on_failure=failed)
            if task_id and identity in self._adding:
                self._basket_tasks[task_id] = identity
        except RuntimeError:
            failed("选题任务未能启动，请稍后重试。")

    def _basket_unavailable(self):
        self.basket_button.setText("选题篮 · 待核对")
        self.basket_label.setText("题篮暂不能读取，原记录保留。")
        self.preview_button.setEnabled(False)
        if hasattr(self, "retry_basket"):
            self.preview_button.hide()
            self.retry_basket.show()
        for card in self.cards:
            card.add.setText("题篮待核对")
            card.add.setEnabled(False)

    def refresh_basket(self, *_):
        try:
            basket = self.facade.basket()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError):
            self._basket_unavailable()
            return None
        count = len(basket)
        self.basket_button.setText(f"选题篮  {count}")
        self.basket_label.setText(f"已选 {count} 项 · 完整题目/主题" if count else "尚未选题 · 展开题面后加入")
        self.preview_button.setEnabled(bool(count))
        if hasattr(self, "retry_basket"):
            self.retry_basket.hide()
            self.preview_button.show()
        for card in self.cards:
            selected = entry_is_selected(card.entry, basket)
            card.add.setText("已在题篮" if selected else "＋ 加入选题篮")
            card.add.setEnabled(card.ready and not selected and self._entry_identity(card.entry) not in self._adding)
        return count

    def _retry_basket(self):
        count = self.refresh_basket()
        if count is not None:
            self.basket_changed.emit(count)

    def _preview_basket(self):
        if self.refresh_basket():
            self.preview_requested.emit()

    def open_basket(self):
        dialog = ExplorerBasketDialog(self.facade, self.window())
        dialog.resize(dialog.size().boundedTo(self.window().size()))
        dialog.basket_changed.connect(self.refresh_basket)
        dialog.basket_changed.connect(self.basket_changed)
        dialog.preview_requested.connect(self.preview_requested)
        dialog.edit_requested.connect(self.assembly_requested)
        dialog.exec()
        dialog.deleteLater()
        self.refresh_basket()

    def open_advanced(self, *, composition=False):
        lane = self.scope.currentData()
        if composition and lane != "word_native":
            return
        if lane == "visual_native":
            from .personal_visual_question_dialog import PersonalVisualQuestionDialog
            dialog = PersonalVisualQuestionDialog(self.facade, self.tasks, self.window())
        else:
            from .word_question_dialog import WordQuestionDialog
            dialog = WordQuestionDialog(self.facade, self.tasks, self.window(),
                handoff_mode="composition" if composition else "both")
        if dialog.exec() == dialog.DialogCode.Accepted:
            cards = getattr(dialog, "composition_result", None)
            if cards is not None:
                self.word_cards_requested.emit(cards)
            elif dialog.preparation_reference is not None:
                self.word_reference_requested.emit(dialog.preparation_reference)
        dialog.deleteLater()
        count = self.refresh_basket()
        if count is not None:
            self.basket_changed.emit(count)
        if lane in PERSONAL_LANES:
            self.reload()

    def open_handout_materials(self):
        from .handout_material_workspace import HandoutMaterialWorkspace
        if self._closed:
            return
        dialog = self._handout_materials_dialog
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return
        source = self._handout_materials_source
        options = {'initial_source': source, 'resume_source': True} if source is not None else {}
        dialog = HandoutMaterialWorkspace(self.facade, self.tasks, self.window(), **options)
        self._handout_materials_dialog = dialog
        def finished(result):
            if self._handout_materials_dialog is dialog:
                self._handout_materials_dialog = None
                if not self._closed:
                    source = getattr(dialog, 'continuation_source', lambda: None)()
                    self._handout_materials_source = source
                    if result == dialog.DialogCode.Accepted and dialog.request is not None:
                        self.handout_materials_requested.emit(dialog.request)
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()

    def resizeEvent(self, event):
        width = event.size().width()
        narrow, mobile = width < 740, width < 520
        if self._mobile != mobile:
            self._mobile = mobile
            if mobile:
                self.side.insertWidget(self.side.indexOf(self.advanced_button), self.tools)
            else:
                self.heading.insertWidget(self.heading.indexOf(self.view_basket), self.tools)
            self.tools.show()
            self.tool_row.setDirection(QBoxLayout.Direction.TopToBottom if mobile else QBoxLayout.Direction.LeftToRight)
        if narrow != self._narrow:
            self._narrow = narrow
            self.filter_toggle.setChecked(False)
            self.splitter.setOrientation(Qt.Orientation.Vertical if narrow else Qt.Orientation.Horizontal)
            self._show_filters(False)
            if not narrow:
                self.splitter.setSizes([260, max(360, width - 300)])
        self.filter_toggle.setVisible(narrow)
        self.view_basket.setVisible(not narrow)
        self.side_title.setVisible(not narrow)
        self.side_scroll.setMinimumWidth(0 if narrow else 230)
        self.results.setMinimumWidth(0 if narrow else 420)
        self.layout().setContentsMargins(*((8, 6, 8, 6) if mobile else (14, 12, 14, 10)))
        self.layout().setSpacing(6 if mobile else 10)
        self.results.layout().setContentsMargins(0 if narrow else 8, 0, 0, 0)
        self.results.layout().setSpacing(6 if mobile else 10)
        self.search_row.setDirection(QBoxLayout.Direction.TopToBottom if mobile else QBoxLayout.Direction.LeftToRight)
        self.search_button.setText("搜索" if narrow or width < 900 else "搜索题目")
        self.clear_button.setText("清空" if width < 900 else "清空条件")
        self.clear_button.setAccessibleName("清空关键词和筛选条件")
        self.query.setPlaceholderText("题面或知识点" if width < 900 else self.query.toolTip())
        self.word_composition_button.setText("选题加入课件…" if narrow and not mobile else "选完整题加入课件…")
        self.footer_layout.setContentsMargins(*((6, 5, 6, 5) if mobile else (14, 10, 14, 10)))
        self.basket_label.setVisible(not mobile)
        self.preview_button.setText("预览排版" if mobile else "预览试卷排版")
        self.footer_layout.setStretch(1, 1 if mobile else 0)
        if hasattr(self, "exam_context"):
            self.exam_context.layout().setDirection(QBoxLayout.Direction.TopToBottom if mobile
                                                    else QBoxLayout.Direction.LeftToRight)
        super().resizeEvent(event)

    def closeEvent(self, event):
        self._closed = True
        if self._handout_materials_dialog is not None:
            self._handout_materials_dialog.reject()
        self._epoch += 1
        self._search_timer.stop()
        self._cancel_search_task()
        self.close_reader()
        super().closeEvent(event)
