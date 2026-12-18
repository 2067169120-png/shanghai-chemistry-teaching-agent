"""Validated request and filter translation shared by the five search sources."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

from .desktop_word_question_filters import (
    FILTER_GROUPS,
    _chosen,
    _directory,
    chapter_filter_id,
    section_filter_id,
)

LANES = ("master", "wave1", "supplemental", "word_native", "visual_native")
FORMAL_LANES = LANES[:3]
PERSONAL_LANES = LANES[3:]
COMMON_AXES = {"source", "knowledge", "knowledge_mode", "grade", "exam", "teaching_use"}
FORMAL_AXES = {"K", "A", "C", "R", "RP", "D", "item_type", "answer_status", "source_tier", "year", "region"}
UNITS = {
    **dict.fromkeys(FORMAL_LANES, "theme"),
    "word_native": "word_question_segment",
    "visual_native": "visual_printed_question",
}
BODY_FIELDS = {
    "question_blocks",
    "context_blocks",
    "answer_blocks",
    "assets",
    "search_provider",
    "search_projection",
    "question_text",
    "shared_text",
    "answer_text",
    "question_html",
    "answer_html",
    "shared_html",
}
LABELS = {
    "master": "正式主题主库",
    "wave1": "扩展主题库",
    "supplemental": "补充主题库",
    "word_native": "Word原题",
    "visual_native": "图片印刷题",
}


class UnifiedQuestionSearchError(ValueError):
    def __init__(self, message="检索条件或分页已失效，请重新检索。"):
        self.message_zh = message
        self.code = "unified_question_search_invalid"
        super().__init__(message)


class UnsupportedFilter(Exception):
    pass


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _selection(value, axes):
    if value is None:
        return {}
    if not isinstance(value, Mapping) or set(value) - axes:
        raise UnifiedQuestionSearchError("筛选字段无法识别。")
    result = {}
    for key, raw in value.items():
        if key == "knowledge_mode":
            if raw not in ("any", "all"):
                raise UnifiedQuestionSearchError("知识点匹配方式无法识别。")
            result[key] = raw
            continue
        chosen = _chosen(raw)
        if chosen is None:
            raise UnifiedQuestionSearchError("筛选值无法识别。")
        if chosen:
            result[key] = sorted(chosen)
    return result


def select_lanes(value):
    if value is None:
        return LANES
    if not isinstance(value, (list, tuple, set, frozenset)) or any(lane not in LANES for lane in value):
        raise UnifiedQuestionSearchError("资料来源无法识别。")
    return tuple(lane for lane in LANES if lane in value)


def _curriculum(value):
    if value is None or value == {}:
        return None
    fields = {"volume_id", "chapter_id", "section", "mapping_status"}
    if (
        not isinstance(value, Mapping)
        or set(value) - fields
        or any(not isinstance(v, str) or not v.strip() for v in value.values())
    ):
        raise UnifiedQuestionSearchError("教材筛选无法识别。")
    result = dict(value)
    if ("chapter_id" in result and "volume_id" not in result) or (
        "section" in result and not {"volume_id", "chapter_id"}.issubset(result)
    ):
        raise UnifiedQuestionSearchError("教材章、节须同时指定所属册、章。")
    return result


def build_request(lanes, query, filters, lane_filters, curriculum, limit):
    if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 100:
        raise UnifiedQuestionSearchError("检索文字或每页条数无法识别。")
    selected = select_lanes(lanes)
    common = _selection(filters, COMMON_AXES)
    if common.get("source"):
        if any(lane not in LANES for lane in common["source"]):
            raise UnifiedQuestionSearchError("统一来源筛选无法识别。")
        selected = tuple(lane for lane in selected if lane in common["source"])
    if lane_filters is None:
        lane_filters = {}
    if not isinstance(lane_filters, Mapping) or set(lane_filters) - set(LANES):
        raise UnifiedQuestionSearchError("来源专属筛选无法识别。")
    local = {
        lane: _selection(
            v,
            FORMAL_AXES | {"knowledge", "knowledge_mode"}
            if lane in FORMAL_LANES
            else set(FILTER_GROUPS) | {"knowledge_mode", "teaching_use"},
        )
        for lane, v in lane_filters.items()
    }
    return {
        "lanes": selected,
        "query": _normalize(query),
        "filters": common,
        "lane_filters": local,
        "curriculum": _curriculum(curriculum),
        "limit": limit,
    }


def formal_variants(common, local, terms):
    check_knowledge_support("master", (common, local))
    if any(common.get(axis) for axis in ("grade", "exam", "teaching_use")):
        raise UnsupportedFilter("本来源尚无当前年级、原考试类型或教学用途筛选。")
    native = {k: v for k, v in local.items() if k in FORMAL_AXES and k != "K"}
    groups = []
    for selection, field in ((common, "knowledge"), (local, "K"), (local, "knowledge")):
        values = selection.get(field, [])
        if values:
            mode = selection.get("knowledge_mode", "any")
            groups.extend([[v] for v in values] if mode == "all" else [values])
    variants = []
    for term in terms or [""]:
        for group in groups or [None]:
            values = {**native, **({"K": group} if group else {})}
            variant = (term, values)
            if variant not in variants:
                variants.append(variant)
    return variants


def check_knowledge_support(lane, selections):
    if lane == "visual_native":
        return
    for selection in selections:
        for field in ("knowledge", "K"):
            if any(
                value != "unknown" and not re.fullmatch(r"K(?:0[1-9]|1[0-9])", value)
                for value in selection.get(field, [])
            ):
                raise UnsupportedFilter("本来源尚无该自定义知识标签的等价筛选。")


def personal_curriculum(selector, catalog):
    if not selector:
        return {}
    if selector.get("mapping_status"):
        raise UnsupportedFilter("个人原题的教材状态与正式库状态尚无等价筛选。")
    nodes = _directory(catalog.get("attribute_catalog"))
    if not nodes:
        raise UnsupportedFilter("本来源的教材目录无法核对。")
    volume, chapter, section = (selector.get(k) for k in ("volume_id", "chapter_id", "section"))
    result = {"book": [volume]} if volume else {}
    if chapter:
        result["chapter"] = [chapter_filter_id(volume, chapter)]
    if section:
        candidates = [
            n
            for n in nodes.values()
            if section in (n["node_key"], n.get("section_key"), n.get("section_number"))
        ]
        matching = [n for n in candidates if n["volume_id"] == volume and n["chapter_id"] == chapter]
        if candidates and not matching:
            raise UnifiedQuestionSearchError("教材节与指定册、章不一致。")
        result["section"] = [section_filter_id(volume, chapter, n["node_key"]) for n in matching]
        if not matching:
            result["section"] = [section_filter_id(volume, chapter, section)]
    return result


def personal_selections(common, local, curriculum):
    """Require book, chapter and section to refer to one path on the same question."""
    shared = {k: v for k, v in common.items() if k != "source"}
    combined = dict(local)
    for axis, values in curriculum.items():
        if axis in combined:
            values = sorted(set(values).intersection(combined[axis]))
            if not values:
                return None
        combined[axis] = values
    return [selection for selection in (shared, combined) if selection]
