"""Open an exam task in the library without losing the teacher's own search."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ..desktop_unified_question_search import LANES


@contextmanager
def pending_library_navigation(page):
    """Skip first-show search until navigation and the incoming search are accepted."""
    missing = object()
    pending = getattr(page, "_handoff_navigation_pending", missing)
    loading = page._loading
    page._handoff_navigation_pending = True
    page._loading = True
    try:
        yield
    finally:
        page._loading = loading
        if pending is missing:
            del page._handoff_navigation_pending
        else:
            page._handoff_navigation_pending = pending


def _request(request):
    if not isinstance(request, Mapping) or any(
        not isinstance(request.get(key), str) or not request[key].strip()
        for key in ("exam_id", "task_id", "label")
    ):
        return None
    try:
        payload = deepcopy(dict(request))
    except (TypeError, ValueError, RuntimeError):
        return None
    if "sources" not in payload and "lanes" not in payload and payload.get("lane"):
        term = payload.get("knowledge")
        if not isinstance(term, str) or not term.strip():
            return None
        payload["sources"] = [payload["lane"]]
        payload["filters"] = {"knowledge": [term], "knowledge_mode": "any"}
    sources = payload.get("sources", payload.get("lanes"))
    selected = payload.get("filters", {})
    if (
        not isinstance(sources, (list, tuple)) or not sources
        or any(not isinstance(lane, str) or lane not in LANES for lane in sources)
        or not isinstance(selected, dict) or set(selected) - {"knowledge", "knowledge_mode"}
        or not isinstance(payload.get("knowledge_mapping", {}), Mapping)
    ):
        return None
    knowledge = selected.get("knowledge", [])
    if (
        not isinstance(knowledge, (list, tuple, set))
        or any(not isinstance(value, str) or not value.strip() for value in knowledge)
        or selected.get("knowledge_mode", "any") not in ("any", "all")
    ):
        return None
    return payload


@dataclass
class _Search:
    lane: str
    query: str
    sources: tuple[str, ...]
    mode: str
    filters: dict
    curriculum: dict
    facet_query: str
    expanded: bool

    @classmethod
    def capture(cls, page):
        return cls(
            page.scope.currentData(), page.query.text(), page.selected_sources(),
            page.knowledge_mode.currentData(), deepcopy(page.filters), deepcopy(page.curriculum),
            page.facet_query.text(), page.filter_toggle.isChecked(),
        )

    def restore(self, page):
        # Only restore inputs. Requery page one against the current catalogues,
        # never reuse cursors, result widgets or a reader from a previous search.
        with QSignalBlocker(page.scope), QSignalBlocker(page.knowledge_mode):
            page.scope.setCurrentIndex(page.scope.findData(self.lane))
            page.knowledge_mode.setCurrentIndex(page.knowledge_mode.findData(self.mode))
        with QSignalBlocker(page.query), QSignalBlocker(page.facet_query):
            page.query.setText(self.query)
            page.facet_query.setText(self.facet_query)
        for lane, check in page.source_checks.items():
            with QSignalBlocker(check):
                check.setChecked(lane in self.sources)
        page.filters, page.curriculum = self.filters, self.curriculum
        page._base_facets = {}
        page._sync_source_controls()
        page.filter_toggle.setChecked(self.expanded)
        page._render_tree()
        page.search()


def clear_practice(page, *, restore=False):
    """Release every task reference even if another entry point starts a search."""
    if not hasattr(page, "exam_context"):
        return
    original = page._before_practice
    page._before_practice = None
    page._practice_context = page.practice_context = page.exam_context_request = None
    page.exam_context.hide()
    page.exam_context_label.clear()
    if restore and original is not None and not page._closed:
        original.restore(page)
        page.query.setFocus()


def _attach_bar(window, page):
    def go_back():
        request = page.exam_context_request
        if request is not None:
            window.open_exam_dialog(identity=request["exam_id"], task_id=request["task_id"])

    page.exam_context = QWidget()
    box = QHBoxLayout(page.exam_context)
    page.exam_context_label = QLabel()
    page.exam_context_label.setTextFormat(Qt.TextFormat.PlainText)
    page.exam_context_label.setWordWrap(True)
    page.exam_context_back = QPushButton("返回复练任务")
    page.exam_context_back.clicked.connect(go_back)
    page.exam_context_end = QPushButton("结束选题")
    page.exam_context_end.setToolTip("恢复复练前的检索条件，已入篮的题目保留")
    page.exam_context_end.clicked.connect(lambda: clear_practice(page, restore=True))
    box.addWidget(page.exam_context_label, 1)
    box.addWidget(page.exam_context_back)
    box.addWidget(page.exam_context_end)
    page.layout().insertWidget(1, page.exam_context)


def open_exam_practice(window, request):
    payload = _request(request)
    if payload is None:
        return False
    version = payload.get("knowledge_mapping", {}).get("version_vector")
    if version is not None:
        gate = getattr(window.facade, "unified_question_search_is_current", None)
        try:
            current = callable(gate) and gate(version)
        except (OSError, ValueError, RuntimeError, TypeError):
            current = False
        if not current:
            window.statusBar().showMessage("题库目录已变化，请返回复练任务重新核对知识条件。", 7000)
            return False
    if not window._prepare_paper_navigation("library"):
        return False
    page = window.library_page
    apply = getattr(page, "apply_unified_handoff", None)
    if getattr(page, "_closed", False) or (not callable(apply) and not payload.get("lane")):
        return False
    with pending_library_navigation(page):
        if not window.navigate("library"):
            return False
    if callable(apply):
        previous = getattr(page, "_before_practice", None) or _Search.capture(page)
        if not apply(payload):
            return False
        page._before_practice = previous
    else:
        # Legacy embedded single-source pickers have no unified controls.
        page._before_practice = None
        with QSignalBlocker(page.scope):
            page.scope.setCurrentIndex(page.scope.findData(payload["lane"]))
        page._base_facets = {}
        page.advanced_button.setText("Word原文与标签管理" if payload["lane"] == "word_native" else "题图与标签管理")
        page.filters = {"knowledge": {payload["knowledge"]}}
        page.curriculum = {}
        page.query.clear()
    if not hasattr(page, "exam_context"):
        _attach_bar(window, page)
    page.exam_context_request = deepcopy(payload)
    page.exam_context_label.setText(f"考试复练 · {payload['label']}。核对题面后入篮，再返回任务关联题目。")
    page.exam_context.show()
    if hasattr(page, "_started") and not page._started:
        page._started = True
        page.load_curriculum()
    page.search()
    return True
