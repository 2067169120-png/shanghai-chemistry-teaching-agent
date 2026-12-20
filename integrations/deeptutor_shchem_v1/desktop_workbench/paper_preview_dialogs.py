"""Read-only student and teacher previews and page-by-page review."""

from __future__ import annotations

import hashlib
from typing import Any, Mapping

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..desktop_facade import PaperPreview
from .components import CardFrame, page_scroll
from .paper_composer import MixedPaperPageReviewModel
from .paper_projection import _display_value, normalize_preview_projection
from .paper_widgets import _label, _metric, _quiet_button
from .preview_navigation import (
    PageNavigator,
    PixmapCache,
    checked_page_pixmap,
    scaled_page,
)


class PaperPreviewDialog(QDialog):
    """Frozen full-paper preview with an explicit teacher confirmation step."""

    preview_confirmed = Signal()

    def __init__(
        self,
        preview: PaperPreview | Mapping[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.preview = preview
        self.confirmed = False
        self.setObjectName("PaperPreviewDialog")
        self.setWindowTitle("整卷预览")
        self.resize(860, 720)
        self.setMinimumSize(340, 480)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(9)
        data = self._projection(preview)
        self._data = data
        title = _label(str(data.get("title") or data.get("title_zh") or "整卷预览"), "PageTitle")
        root.addWidget(title)
        self.meta = _label("", "MutedLabel")
        root.addWidget(self.meta)
        exam_info = data.get("exam_information")
        pagination = data.get("pagination")
        if isinstance(exam_info, Mapping) or isinstance(pagination, Mapping):
            info_lines: list[str] = []
            if isinstance(exam_info, Mapping):
                info_lines.append(
                    "考试设置："
                    + _metric(exam_info.get("scheduled_duration_minutes"), " 分钟")
                    + " · 编号按大题内连续重排"
                )
                scoring = exam_info.get("scoring_rules")
                if isinstance(scoring, Mapping):
                    rule = _display_value(
                        scoring,
                        "selection_rule_zh",
                        "partial_credit_rule_zh",
                        "other_rule_zh",
                        fallback="评分规则按当前模板",
                    )
                    if rule:
                        info_lines.append(f"评分说明：{rule}")
            if isinstance(pagination, Mapping):
                info_lines.append(
                    "分页状态："
                    + str(pagination.get("message_zh") or "物理页码待渲染后确认")
                )
            root.addWidget(_label("\n".join(info_lines), "MutedLabel"))
        switches = QHBoxLayout()
        switches.addWidget(_label("预览版本", "MutedLabel"))
        self.student_button = QRadioButton("学生版")
        self.teacher_button = QRadioButton("教师版（含参考答案状态）")
        self.student_button.setChecked(True)
        self.edition_group = QButtonGroup(self)
        self.edition_group.addButton(self.student_button)
        self.edition_group.addButton(self.teacher_button)
        switches.addWidget(self.student_button)
        switches.addWidget(self.teacher_button)
        switches.addStretch(1)
        root.addLayout(switches)
        self.paper_scroll = QScrollArea()
        self.paper_scroll.setWidgetResizable(True)
        self.paper_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.paper_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.paper_body = QWidget()
        self.paper_layout = QVBoxLayout(self.paper_body)
        self.paper_layout.setContentsMargins(4, 4, 4, 12)
        self.paper_layout.setSpacing(10)
        self.paper_scroll.setWidget(self.paper_body)
        root.addWidget(self.paper_scroll, 1)
        self._render_edition()
        self.teacher_button.toggled.connect(lambda _checked: self._render_edition())

        self.blocker_label = _label("", "MutedLabel")
        self.blocker_label.setObjectName("PreviewStatus")
        root.addWidget(self.blocker_label)
        buttons = QDialogButtonBox()
        self.back_button = buttons.addButton("返回编辑", QDialogButtonBox.ButtonRole.RejectRole)
        self.confirm_button = buttons.addButton("确认本次预览", QDialogButtonBox.ButtonRole.AcceptRole)
        self.back_button.clicked.connect(self.reject)
        self.confirm_button.clicked.connect(self._confirm)
        root.addWidget(buttons)
        blockers = self._blockers(preview)
        if blockers:
            self.blocker_label.setText("预览提示：" + "；".join(blockers))
        else:
            self.blocker_label.setText("当前预览已固定；确认后才可以导出。")
        structural_blockers = [
            item
            for item in blockers
            if any(token in item for token in ("题篮为空", "无法", "无效", "缺少可导出"))
        ]
        if data.get("status") in {"infeasible", "blocked", "invalid"}:
            structural_blockers.append("当前预览状态未通过组卷检查。")
        conflicts = data.get("conflicts")
        if isinstance(conflicts, list) and conflicts:
            structural_blockers.append("题目关联或来源还有未解决的冲突。")
        self._structural_blockers = structural_blockers
        self.confirm_button.setEnabled(not structural_blockers and bool(data.get("themes")))

    @staticmethod
    def _projection(preview: PaperPreview | Mapping[str, Any]) -> dict[str, Any]:
        if isinstance(preview, PaperPreview):
            value = getattr(preview, "preview_model", None)
            if isinstance(value, Mapping) and value:
                return normalize_preview_projection(value)
            themes = [
                {
                    "display_number": f"第{index}题",
                    "title": title,
                    "source": "来源待确认",
                    "chapter": "教材章节待确认",
                    "score": None,
                    "time_minutes": None,
                    "difficulty": "难度待确认",
                    "question_count": 0,
                    "shared_materials": [],
                    "questions": [],
                }
                for index, title in enumerate(preview.theme_titles, start=1)
            ]
            return {
                "title": preview.title_zh,
                "mode_label": preview.mode_zh,
                "theme_count": preview.theme_count,
                "show_question_scores": False,
                "themes": themes,
                "stats": {"theme_count": preview.theme_count},
            }
        return normalize_preview_projection(preview)

    @staticmethod
    def _blockers(preview: PaperPreview | Mapping[str, Any]) -> list[str]:
        if isinstance(preview, PaperPreview):
            return [str(item) for item in preview.blockers]
        value = preview.get("blockers") if isinstance(preview, Mapping) else []
        return [str(item) for item in value] if isinstance(value, list) else []

    def _render_edition(self) -> None:
        while self.paper_layout.count():
            item = self.paper_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        themes = self._data.get("themes")
        if not isinstance(themes, list):
            themes = []
        teacher = self.teacher_button.isChecked()
        show_scores = teacher or self._data.get("show_question_scores") is True
        stats = self._data.get("stats") if isinstance(self._data.get("stats"), Mapping) else {}
        mode = str(self._data.get("mode_label") or self._data.get("mode_zh") or "组卷")
        score_suffix = (
            f" · {_metric(stats.get('total_score'), ' 分')}"
            if show_scores
            else ""
        )
        self.meta.setText(
            f"{mode} · {_metric(stats.get('theme_count', self._data.get('theme_count')), ' 道大题')} · "
            f"{_metric(stats.get('question_count'), ' 个小问')}"
            f"{score_suffix} · 预计 {_metric(stats.get('total_time_minutes'), ' 分钟')}"
        )
        for index, raw in enumerate(themes, start=1):
            if not isinstance(raw, Mapping):
                continue
            card = CardFrame()
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 12, 14, 12)
            title = str(raw.get("display_number") or f"第{index}题") + "　" + str(raw.get("title") or "未命名大题")
            layout.addWidget(_label(title, "CardTitle"))
            layout.addWidget(
                _label(
                    f"来源：{raw.get('source', '来源待确认')} · 教材章节：{raw.get('chapter', '教材章节待确认')}\n"
                    + (
                        f"总分：{_metric(raw.get('score'), ' 分')} · "
                        if show_scores
                        else ""
                    )
                    + f"用时：{_metric(raw.get('time_minutes'), ' 分钟')} · "
                    f"难度：{raw.get('difficulty', '难度待确认')} · 小问：{_metric(raw.get('question_count'), ' 个')}"
                )
            )
            materials = raw.get("shared_materials")
            if isinstance(materials, list) and materials:
                rendered_material = False
                for material_index, material in enumerate(materials, start=1):
                    if not isinstance(material, Mapping):
                        continue
                    # A formal blueprint may mark a cross-theme material as a
                    # reuse.  It is acknowledged once without copying the
                    # source text into every theme.
                    if material.get("render") is False:
                        text = str(material.get("display_zh") or "共享材料已在前一道大题显示。")
                    else:
                        text = str(
                            material.get("text")
                            or material.get("display_zh")
                            or material.get("summary")
                            or "共享材料图片待展开。"
                        )
                    if not rendered_material:
                        layout.addWidget(_label("共享材料（本大题仅出现一次）", "CardTitle"))
                        rendered_material = True
                    layout.addWidget(_label(f"材料{material_index}：{text}"))
            # Formal blueprints retain printed-question groups.  Use those in
            # the full preview when present, falling back to compact rows for
            # the native draft projection.
            printed_questions = raw.get("printed_questions")
            questions = raw.get("questions")
            if isinstance(printed_questions, list) and printed_questions:
                grouped_rows: list[Mapping[str, Any]] = []
                for printed_item in printed_questions:
                    if not isinstance(printed_item, Mapping):
                        continue
                    label = printed_item.get("display_number") or "题目"
                    layout.addWidget(_label(f"{label}　{printed_item.get('title', '')}", "MutedLabel"))
                    atomic_rows = printed_item.get("atomic_rows")
                    if isinstance(atomic_rows, list):
                        grouped_rows.extend(
                            row for row in atomic_rows if isinstance(row, Mapping)
                        )
                questions = grouped_rows
            if isinstance(questions, list):
                for question in questions:
                    if not isinstance(question, Mapping):
                        continue
                    row = QFrame()
                    row.setObjectName("PreviewQuestionRow")
                    row_layout = QVBoxLayout(row)
                    row_layout.setContentsMargins(8, 7, 8, 7)
                    row_layout.addWidget(
                        _label(
                            f"{question.get('display_number', '第?问')}　{question.get('response_type', '题型待确认')}　"
                            + (
                                f"{_metric(question.get('score'), ' 分')} · "
                                if show_scores
                                else ""
                            )
                            + f"{question.get('section', '教材章节待确认')} · "
                            f"{question.get('difficulty', '难度待确认')}",
                            "QuestionMeta",
                        )
                    )
                    row_layout.addWidget(_label(f"题目：{question.get('stem', '题目内容待展开。')}"))
                    row_layout.addWidget(
                        _label(
                            f"答题空间：{_metric(question.get('answer_space'), ' 行')}"
                            + (
                                f" · 参考答案：{question.get('answer', '暂无参考答案')}"
                                if teacher
                                else ""
                            )
                        )
                    )
                    if teacher:
                        row_layout.addWidget(
                            _label(
                                f"参考答案状态：{question.get('answer_label', '参考答案待教师核对')}"
                            )
                        )
                    layout.addWidget(row)
            self.paper_layout.addWidget(card)
        self.paper_layout.addStretch(1)

    def _confirm(self) -> None:
        if not self.confirm_button.isEnabled():
            return
        self.blocker_label.setText("正在保存本次预览确认…")
        self.confirm_button.setEnabled(False)
        # The owner performs the exact-hash approval.  Keeping the dialog open
        # until that call succeeds prevents a stale preview from looking
        # confirmed when the local snapshot has changed in the meantime.
        self.preview_confirmed.emit()

    def mark_confirmed(self) -> None:
        self.confirmed = True
        self.accept()

    def mark_confirmation_failed(self, message: str) -> None:
        self.confirmed = False
        self.blocker_label.setText(message)
        self.confirm_button.setEnabled(not getattr(self, "_structural_blockers", []))


class MixedPaperPreviewDialog(QDialog):
    """Actual frozen text and raster pictures; viewing is not chemical approval."""

    preview_confirmed = Signal()

    def __init__(self, data, tasks, image_loader, parent=None):
        super().__init__(parent)
        self._closed = False
        self._tasks = tasks
        self._jobs = []
        self._images = {}
        self._pixmaps = {}
        self._pending = set()
        self._failed = False
        self._teacher_viewed = False
        self.confirmed = False
        self.resize(900, 800)
        self.setMinimumSize(360, 520)
        self.setWindowTitle("完整图文预览")
        root = QVBoxLayout(self)
        root.addWidget(_label(str(data.get("title") or "本次选题预览"), "CardTitle"))
        self.notice = _label(
            "题面、共同材料与答案按当前来源显示。表格为可读文字，不是原表分页排版还原；查看两版后再确认，这不是化学正确性或成品排版审校。",
            "MutedLabel",
        )
        root.addWidget(self.notice)
        blockers = data.get("blockers", [])
        if blockers:
            self._failed = True
            root.addWidget(
                _label(
                    "待处理：\n" + "\n".join(str(value) for value in blockers),
                    "StatusAttention",
                )
            )
        notices = data.get("notices", [])
        if isinstance(notices, list) and notices:
            root.addWidget(
                _label("\n".join(str(value) for value in notices), "MutedLabel")
            )
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(0)
        root.addWidget(self.tabs, 1)
        sections = data.get("sections", [])
        if not isinstance(sections, list) or not sections:
            self._failed = True
            sections = []
        for teacher, title in (
            (False, "学生版 · 题面与共同材料"),
            (True, "教师版 · 答案与分值"),
        ):
            body = QWidget()
            layout = QVBoxLayout(body)
            for number, section in enumerate(sections, 1):
                if not isinstance(section, Mapping):
                    self._failed = True
                    continue
                card = CardFrame()
                content = QVBoxLayout(card)
                content.addWidget(
                    _label(
                        f"{number}　{section.get('title_zh', '完整题目')}", "CardTitle"
                    )
                )
                content.addWidget(
                    _label(str(section.get("source_zh", "来源待核对")), "MutedLabel")
                )
                if teacher or data.get("show_question_scores") is True:
                    content.addWidget(
                        _label(
                            f"本次练习分值：{section.get('points') if section.get('points') is not None else '见逐题评分'}"
                        )
                    )
                blocks = section.get("teacher_blocks" if teacher else "student_blocks")
                if not isinstance(blocks, list) or not blocks:
                    self._failed = True
                    content.addWidget(
                        _label("完整内容缺失，请返回核对来源。", "StatusAttention")
                    )
                    blocks = []
                for block in blocks:
                    if not isinstance(block, Mapping):
                        self._failed = True
                    elif block.get("kind") == "text" and isinstance(
                        block.get("text"), str
                    ):
                        content.addWidget(_label(block["text"]))
                    elif block.get("kind") == "image" and isinstance(
                        block.get("image_id"), str
                    ):
                        image_id = block["image_id"]
                        content.addWidget(
                            _label(
                                str(block.get("caption_zh") or "来源原图"), "MutedLabel"
                            )
                        )
                        label = _label("正在读取原图…", "MutedLabel")
                        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                        content.addWidget(label)
                        self._images.setdefault(image_id, []).append(label)
                    else:
                        self._failed = True
                        content.addWidget(
                            _label(
                                "此来源对象不能完整显示，请核对原始文件。",
                                "StatusAttention",
                            )
                        )
                layout.addWidget(card)
            layout.addStretch(1)
            self.tabs.addTab(page_scroll(body), title)
        self.status = _label("正在准备完整预览…", "MutedLabel")
        root.addWidget(self.status)
        buttons = QHBoxLayout()
        self.back_button = _quiet_button("返回")
        self.back_button.clicked.connect(self.reject)
        self.confirm_button = QPushButton("确认已查看本次题面与答案")
        self.confirm_button.setEnabled(False)
        self.confirm_button.clicked.connect(self._confirm)
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.confirm_button)
        root.addLayout(buttons)
        self.tabs.currentChanged.connect(self._edition_changed)
        self._pending = set(self._images)
        for image_id in tuple(self._pending):
            try:
                task_id = tasks.submit(
                    "读取本次预览原图",
                    lambda key=image_id: image_loader(key),
                    on_success=lambda value, key=image_id: self._image_ready(
                        key, value
                    ),
                    on_failure=lambda message, key=image_id: self._image_failed(
                        key, message
                    ),
                )
                if task_id:
                    self._jobs.append(task_id)
            except Exception:
                self._image_failed(image_id, "原图读取未启动。")
        self._update_confirmation()

    def _image_ready(self, key, value):
        if self._closed:
            return
        raw = (
            value.get("data", value.get("bytes"))
            if isinstance(value, Mapping)
            else None
        )
        mime = (
            value.get("content_type", value.get("mime_type"))
            if isinstance(value, Mapping)
            else None
        )
        pixmap = QPixmap()
        if (
            not isinstance(raw, bytes)
            or mime
            not in {
                "image/png",
                "image/jpeg",
                "image/webp",
                "image/gif",
                "image/bmp",
                "image/tiff",
            }
            or (
                value.get("sha256") is not None
                and value["sha256"] != hashlib.sha256(raw).hexdigest()
            )
            or not pixmap.loadFromData(raw)
            or pixmap.isNull()
        ):
            self._image_failed(key, "此原图格式暂不可显示（包括未转换的 WMF/EMF）。")
            return
        self._pixmaps[key] = pixmap
        self._pending.discard(key)
        self._fit_images()
        self._update_confirmation()

    def _image_failed(self, key, _message):
        if self._closed:
            return
        self._failed = True
        self._pending.discard(key)
        for label in self._images.get(key, []):
            label.setText(
                "原图未能完整显示，请核对原文件后重试；本次不能确认图文预览。"
            )
        self._update_confirmation()

    def _fit_images(self):
        for key, pixmap in self._pixmaps.items():
            for label in self._images[key]:
                width = max(
                    40, min(label.width() or self.width() - 70, self.width() - 70)
                )
                scaled = pixmap.scaledToWidth(
                    width, Qt.TransformationMode.SmoothTransformation
                )
                label.setPixmap(scaled)
                label.setFixedHeight(scaled.height())

    def _edition_changed(self, index):
        if index == 1:
            self._teacher_viewed = True
        self._fit_images()
        self._update_confirmation()

    def _update_confirmation(self):
        ready = not self._failed and not self._pending and self._teacher_viewed
        self.confirm_button.setEnabled(ready)
        self.status.setText(
            "原图或内容不完整，请返回核对；未确认。"
            if self._failed
            else "正在读取原图，完成后才可确认。"
            if self._pending
            else "请切换到教师版，核对答案与本次分值。"
            if not self._teacher_viewed
            else "两版内容已显示。确认仅针对本次图文预览，不改变来源审核状态。"
        )

    def _confirm(self):
        if self.confirm_button.isEnabled():
            self.confirm_button.setEnabled(False)
            self.preview_confirmed.emit()

    def mark_confirmed(self):
        self.confirmed = True
        self.status.setText("已确认本次预览；返回后可继续下一步。")

    def mark_confirmation_failed(self, message):
        self._update_confirmation()
        self.status.setText(str(message))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_images()

    def reject(self):
        self._closed = True
        cancel = getattr(self._tasks, "cancel", None)
        if callable(cancel):
            for task_id in self._jobs:
                cancel(task_id)
        super().reject()


class MixedPaperPaginationDialog(QDialog):
    """Actual document pages, loaded on selection and explicitly reviewed one by one."""

    preview_confirmed = Signal()

    def __init__(self, data, tasks, image_loader, parent=None):
        super().__init__(parent)
        self._closed = False
        self._tasks, self._image_loader = tasks, image_loader
        self._jobs, self._pending, self._pixmaps = [], set(), PixmapCache()
        self._failures = set()
        self._navigation_explicit = False
        self._displayed_key = self._current_bitmap = None
        self._pages = {"student": 1, "teacher": 1}
        self._labels, self._scrolls = {}, {}
        if hasattr(tasks, "task_cancelled"):
            tasks.task_cancelled.connect(self._read_cancelled)
        self.confirmed = False
        self.review = None
        self.resize(900, 850)
        self.setMinimumSize(360, 520)
        self.setWindowTitle("真实分页预览 · 逐页核对")
        root = QVBoxLayout(self)
        root.addWidget(_label(str(data.get("title") or "本次试卷"), "CardTitle"))
        root.addWidget(_label("逐页核对两版真实页图。翻页不算核对；确认不代表化学审核。", "MutedLabel"))
        try:
            self.review = MixedPaperPageReviewModel(data.get("pagination"))
            if data.get("blockers"):
                self.review.failed = True
        except (ValueError, TypeError, KeyError) as exc:
            root.addWidget(_label(str(exc), "StatusAttention"))
        if data.get("blockers"):
            root.addWidget(_label("待处理：\n" + "\n".join(str(x) for x in data["blockers"]), "StatusAttention"))
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(0)
        teacher_title = "答案与解析" if data.get("answer_sheet") else "教师版（含答案）"
        for audience, title in (("student", "学生版"), ("teacher", teacher_title)):
            body = QWidget()
            layout = QVBoxLayout(body)
            label = _label("请选择本版页面。", "MutedLabel")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addStretch(1)
            scroll = page_scroll(body)
            self.tabs.addTab(scroll, title)
            self._labels[audience], self._scrolls[audience] = label, scroll
        root.addWidget(self.tabs, 1)
        self.navigator = PageNavigator()
        self.navigator.set_pages([
            ((audience, number), f"{'教师' if audience == 'teacher' else '学生'} {number} 页")
            for audience in ("student", "teacher")
            for number in range(1, len(self.review.pages[audience]) + 1)
        ] if self.review else [])
        self.navigator.page_selected.connect(self._navigate)
        root.addWidget(self.navigator)
        navigation = QHBoxLayout()
        self.navigation_toggle = _quiet_button("页码导航")
        self.navigation_toggle.setCheckable(True)
        self.navigation_toggle.setChecked(True)
        self.navigation_toggle.setAccessibleName("展开或收起页面缩略导航")
        self.navigation_toggle.clicked.connect(self._toggle_navigation)
        self.unreviewed_button = _quiet_button("下一待核")
        self.failure_button = _quiet_button("读图失败")
        self.unreviewed_button.setAccessibleName("跳到下一待核对页")
        self.failure_button.setAccessibleName("定位读取失败的页面")
        self.unreviewed_button.clicked.connect(self._next_unreviewed)
        self.failure_button.clicked.connect(self._locate_failure)
        navigation.addWidget(self.navigation_toggle)
        navigation.addWidget(self.unreviewed_button)
        navigation.addWidget(self.failure_button)
        root.addLayout(navigation)
        controls = QHBoxLayout()
        self.previous_button, self.next_button = _quiet_button("上一页"), _quiet_button("下一页")
        self.previous_button.setAccessibleName("上一页")
        self.next_button.setAccessibleName("下一页")
        self.page_selector = QSpinBox()
        self.page_selector.setAccessibleName("当前版本页码")
        self.page_selector.setMinimumWidth(0)
        self.zoom = QComboBox()
        self.zoom.setAccessibleName("页图缩放")
        self.zoom.addItem("适合宽度", 0)
        for value in (25, 50, 75, 100, 150):
            self.zoom.addItem(f"{value}%", value)
        for widget in (self.previous_button, self.page_selector, self.next_button, self.zoom):
            controls.addWidget(widget)
        controls.setStretch(1, 1)
        controls.setStretch(3, 1)
        self.zoom.setMinimumWidth(self.zoom.fontMetrics().horizontalAdvance("适合宽度") + 38)
        root.addLayout(controls)
        self.review_page_button = QPushButton("已核对当前页")
        self.review_page_button.setAccessibleName("明确标记当前页已核对")
        root.addWidget(self.review_page_button)
        self.status = _label("正在准备分页…", "MutedLabel")
        root.addWidget(self.status)
        buttons = QHBoxLayout()
        self.back_button = _quiet_button("返回")
        self.confirm_button = QPushButton("确认两版全部页面已核对")
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.confirm_button)
        root.addLayout(buttons)
        self.tabs.currentChanged.connect(self._edition_changed)
        self.page_selector.valueChanged.connect(self._page_changed)
        self.previous_button.clicked.connect(lambda: self.page_selector.setValue(self.page_selector.value() - 1))
        self.next_button.clicked.connect(lambda: self.page_selector.setValue(self.page_selector.value() + 1))
        self.zoom.currentIndexChanged.connect(self._fit_page)
        self.review_page_button.clicked.connect(self._review_current)
        self.back_button.clicked.connect(self.reject)
        self.confirm_button.clicked.connect(self._confirm)
        self._edition_changed()

    def _current(self):
        audience = "teacher" if self.tabs.currentIndex() == 1 else "student"
        return audience, self._pages[audience]

    def _toggle_navigation(self, checked):
        self._navigation_explicit = True
        self.navigator.setVisible(checked)

    def _edition_changed(self, *_args):
        audience, number = self._current()
        count = len(self.review.pages[audience]) if self.review else 1
        self.page_selector.blockSignals(True)
        self.page_selector.setRange(1, count)
        self.page_selector.setSuffix(f" / {count} 页")
        self.page_selector.setMinimumWidth(self.page_selector.fontMetrics().horizontalAdvance(f"{count} / {count} 页") + 30)
        self.page_selector.setValue(number)
        self.page_selector.blockSignals(False)
        self._show_current()

    def _page_changed(self, number):
        audience, _ = self._current()
        self._pages[audience] = number
        self._show_current()

    def _navigate(self, key):
        if self._closed or not self.review or key not in self.navigator._items:
            return
        audience, number = key
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(1 if audience == "teacher" else 0)
        self.tabs.blockSignals(False)
        self._pages[audience] = number
        self._edition_changed()

    def _next_unreviewed(self):
        if not self.review:
            return
        keys = list(self.navigator._items)
        offset = keys.index(self._current()) + 1
        for key in keys[offset:] + keys[:offset]:
            if key not in self.review.reviewed:
                self._navigate(key)
                break

    def _locate_failure(self):
        keys = list(self.navigator._items)
        offset = keys.index(self._current()) + 1 if keys else 0
        for key in keys[offset:] + keys[:offset]:
            if key in self._failures:
                self._navigate(key)
                break

    def _read_cancelled(self, task_id, *_args):
        if not self._closed and task_id in self._jobs and self._pending:
            self._page_failed(next(iter(self._pending)))

    def _show_current(self):
        if self._closed:
            return
        current = self._current()
        if not self.review:
            self._update_confirmation()
            return
        audience, number = current
        self.navigator.select_page(current)
        label = self._labels[audience]
        for page_label in self._labels.values():
            page_label.clear()
        label.setMinimumSize(0, 0)
        label.setMaximumSize(16777215, 16777215)
        self._scrolls[audience].verticalScrollBar().setValue(0)
        bitmap = self._pixmaps.get(current)
        if bitmap is None and self._displayed_key == current:
            bitmap = self._current_bitmap
        self._displayed_key = self._current_bitmap = None
        if current in self._failures:
            label.setText("本页读取失败，请返回重新生成预览。其他页面仍可查看。")
        elif bitmap is not None:
            self._displayed_key, self._current_bitmap = current, bitmap
            self._fit_page()
        else:
            label.setText("正在读取本页实际图像…")
            # At most one read is active. Rapid jumps replace the next target,
            # rather than starting a worker for every intermediate page.
            if not self._pending:
                page = self.review.page(*current)
                self._pending.add(current)
                self.navigator.set_status(current, "读取中")
                try:
                    task_id = self._tasks.submit(
                        "读取实际分页图",
                        lambda key=page["image_id"]: self._image_loader(key),
                        on_success=lambda value, key=current: self._page_ready(key, value),
                        on_failure=lambda _message, key=current: self._page_failed(key),
                    )
                    if task_id and current in self._pending:
                        self._jobs.append(task_id)
                except Exception:
                    self._page_failed(current)
        if self._displayed_key is None:
            self._fit_page()
        self._update_confirmation()

    def _page_ready(self, key, value):
        if self._closed or not self.review:
            return
        page = self.review.page(*key)
        try:
            bitmap = checked_page_pixmap(value, page)
        except (ValueError, TypeError, KeyError):
            self._page_failed(key)
            return
        if not self.review.mark_loaded(*key, page["sha256"], bitmap.width(), bitmap.height()):
            self._page_failed(key)
            return
        self._pending.discard(key)
        self._jobs.clear()
        self._pixmaps.put(key, bitmap)
        self.navigator.set_thumbnail(key, bitmap)
        self.navigator.set_status(key, "已核对" if key in self.review.reviewed else "待核对")
        if key == self._current():
            self._displayed_key, self._current_bitmap = key, bitmap
        self._show_current()

    def _page_failed(self, key):
        if self._closed or not self.review:
            return
        self._pending.discard(key)
        self._jobs.clear()
        self._failures.add(key)
        self.review.failed = True
        self.navigator.set_status(key, "读取失败")
        self._show_current()

    def _fit_page(self, *_args):
        key = self._current()
        pixmap = self._current_bitmap
        scroll, label = self._scrolls[key[0]], self._labels[key[0]]
        if pixmap is None or key != self._displayed_key:
            if label.text():
                width = max(40, scroll.viewport().width() - 28)
                height = label.fontMetrics().boundingRect(
                    QRect(0, 0, width, 10000), Qt.TextFlag.TextWordWrap, label.text()
                ).height()
                label.setFixedSize(width, max(30, height + 8))
            return
        zoom = self.zoom.currentData()
        width = max(40, scroll.viewport().width() - 28) if not zoom else max(1, round(pixmap.width() * zoom / 100))
        image = scaled_page(pixmap, width, self.devicePixelRatioF())
        label.setPixmap(image)
        label.setFixedSize(image.deviceIndependentSize().toSize())
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if zoom else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def _review_current(self):
        if (self.review and self.isVisible() and self._displayed_key == self._current()
                and self.review.mark_reviewed(*self._current())):
            self.navigator.set_status(self._current(), "已核对")
        self._update_confirmation()

    def _update_confirmation(self):
        current = self._current()
        review = self.review
        navigable = review is not None and not self._closed
        enabled = navigable and not review.failed
        self.page_selector.setEnabled(navigable)
        self.navigator.setEnabled(navigable)
        self.unreviewed_button.setEnabled(navigable and len(review.reviewed) < review.total_pages)
        self.failure_button.setEnabled(navigable and bool(self._failures))
        self.zoom.setEnabled(navigable and self._displayed_key == current)
        self.previous_button.setEnabled(navigable and current[1] > 1)
        self.next_button.setEnabled(navigable and current[1] < len(review.pages[current[0]]))
        self.review_page_button.setEnabled(enabled and self._displayed_key == current and current not in review.reviewed)
        self.confirm_button.setEnabled(enabled and review.can_confirm and not self._pending and not self.confirmed)
        self.review_page_button.setText("本页已核对" if review and current in review.reviewed else "已核对当前页")
        failed_labels = [f"{'教师' if a == 'teacher' else '学生'}第{n}页" for a, n in sorted(self._failures)]
        failed_text = "、".join(failed_labels[:3])
        if len(failed_labels) > 3:
            failed_text += f"等{len(failed_labels)}页（见页码导航）"
        self.status.setText(
            ("分页或图片不完整，本次不能确认。" +
             ("读取失败：" + failed_text if self._failures else "")) if not enabled
            else f"已明确核对 {len(review.reviewed)} / {review.total_pages} 页。"
            + ("两版全部页面已核对，可确认本次预览。" if review.can_confirm else "请逐页查看后点击“已核对当前页”。")
        )

    def _confirm(self):
        if self.confirm_button.isEnabled() and self.review and self.review.can_confirm:
            self.confirm_button.setEnabled(False)
            self.preview_confirmed.emit()

    def mark_confirmed(self):
        if self._closed:
            return
        self.confirmed = True
        self.confirm_button.setEnabled(False)
        self.status.setText("已确认本次两版全部分页；返回后可导出。")

    def mark_confirmation_failed(self, message):
        if self._closed:
            return
        self._update_confirmation()
        self.status.setText(str(message))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "zoom"):
            narrow = self.width() < 600
            self.previous_button.setText("‹" if narrow else "上一页")
            self.next_button.setText("›" if narrow else "下一页")
            self.previous_button.setFixedWidth(34 if narrow else 84)
            self.next_button.setFixedWidth(34 if narrow else 84)
            if not self._navigation_explicit:
                self.navigator.setVisible(not narrow)
                self.navigation_toggle.setChecked(not narrow)
            self._fit_page()

    def reject(self):
        if self._closed:
            return
        self._closed = True
        cancel = getattr(self._tasks, "cancel", None)
        if callable(cancel):
            for task_id in self._jobs:
                cancel(task_id)
        self._jobs.clear()
        self._pending.clear()
        self._pixmaps.clear()
        self._displayed_key = self._current_bitmap = None
        self.navigator.clear_pages()
        for label in self._labels.values():
            label.clear()
        super().reject()
        self.deleteLater()

    def closeEvent(self, event):
        self.reject()
        event.accept()
