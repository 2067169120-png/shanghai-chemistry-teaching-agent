"""Normalize preview records without changing the source question hierarchy."""

from __future__ import annotations

import math
from typing import Any, Mapping

from .paper_composer import difficulty_label, response_label


def _number_or_none(value: Any) -> int | float | None:
    if isinstance(value, Mapping):
        value = next((value[k] for k in ("value", "score", "minutes") if value.get(k) is not None), None)
    if type(value) is int or type(value) is float and math.isfinite(value):
        return value
    return None


def _first_number(*values):
    for value in values:
        number = _number_or_none(value)
        if number is not None:
            return number
    return 0


def _printed_questions(printed, theme_number):
    """Keep each source parent and derive the compact list in the same pass."""
    groups, flat = [], []
    if not isinstance(printed, list):
        return groups, flat
    for number, item in enumerate(printed, 1):
        if not isinstance(item, Mapping):
            continue
        units = []
        raw = item.get("atomic_rows")
        if isinstance(raw, list):
            for atomic in raw:
                if isinstance(atomic, Mapping):
                    unit = _normalize_preview_row(atomic, len(flat) + 1, theme_number=theme_number)
                    units.append(unit)
                    flat.append(unit)
        groups.append({
            **item,
            "display_number": item.get("display_number") or f"第{number}问",
            "title": item.get("title") or item.get("preview_text") or "题目",
            "atomic_rows": units,
        })
    return groups, flat


def normalize_preview_projection(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Adapt the formal blueprint preview DTO to the Qt paper renderer.

    The service-side blueprint keeps the required ``theme_groups →
    printed_questions → atomic_rows`` hierarchy, while the first native draft
    used a friendlier ``themes → questions`` shape.  The adapter accepts both
    without flattening away the printed/atomic relationship; the flattened
    list is only a convenience for the compact row renderer.
    """

    if not isinstance(value, Mapping):
        return {}
    result = dict(value)
    cover = value.get("cover") if isinstance(value.get("cover"), Mapping) else {}
    info = value.get("exam_information") if isinstance(value.get("exam_information"), Mapping) else {}
    stats = value.get("stats") if isinstance(value.get("stats"), Mapping) else {}
    if not result.get("title"):
        result["title"] = cover.get("title_zh") or "整卷预览"
    if not result.get("mode_label"):
        result["mode_label"] = "模拟考试" if value.get("mode") == "mock_exam" else "平时练习"
    result["show_question_scores"] = (
        value.get("show_question_scores")
        if type(value.get("show_question_scores")) is bool
        else False
    )
    result["stats"] = {
        "theme_count": _first_number(stats.get("theme_count"), info.get("theme_count")),
        "question_count": _first_number(stats.get("question_count"), info.get("atomic_count")),
        "total_score": _first_number(stats.get("total_score"), info.get("total_score")),
        "total_time_minutes": _first_number(stats.get("total_time_minutes"), info.get("estimated_duration_minutes"),
                                             info.get("scheduled_duration_minutes")),
    }

    def finish(themes):
        result["themes"] = themes
        if stats.get("theme_count") is None and info.get("theme_count") is None:
            result["stats"]["theme_count"] = len(themes)
        if stats.get("question_count") is None and info.get("atomic_count") is None:
            result["stats"]["question_count"] = sum(len(theme["questions"]) for theme in themes)
        return result

    raw_themes = value.get("themes")
    if isinstance(raw_themes, list):
        return finish([
            _normalize_theme_dict(item, index)
            for index, item in enumerate(raw_themes, start=1)
            if isinstance(item, Mapping)
        ])
    raw_groups = value.get("theme_groups")
    if not isinstance(raw_groups, list):
        return result
    themes: list[dict[str, Any]] = []
    for index, group in enumerate(raw_groups, start=1):
        if not isinstance(group, Mapping):
            continue
        theme_info = group.get("theme") if isinstance(group.get("theme"), Mapping) else {}
        textbook = group.get("textbook")
        textbook_label = (
            textbook.get("display_zh") or textbook.get("section_zh") or textbook.get("label_zh")
            if isinstance(textbook, Mapping)
            else group.get("textbook_section_zh")
        )
        source_value = group.get("source")
        if isinstance(source_value, Mapping):
            source_value = source_value.get("display_zh") or source_value.get("label_zh") or "来源待确认"
        difficulty_value = group.get("difficulty")
        if isinstance(difficulty_value, Mapping):
            difficulty_value = difficulty_value.get("display_zh") or difficulty_value.get("label_zh") or "难度待确认"
        printed_rows, flat_rows = _printed_questions(group.get("printed_questions"), index)
        compact = group.get("compact_rows")
        # ``compact_rows`` is often a convenience projection of the same
        # atomic rows.  Prefer the explicit printed→atomic hierarchy and only
        # use compact rows when no printed rows were provided.
        if not printed_rows and isinstance(compact, list):
            for row_value in compact:
                if isinstance(row_value, Mapping):
                    row = _normalize_preview_row(
                        row_value,
                        len(flat_rows) + 1,
                        theme_number=index,
                    )
                    flat_rows.append(row)
        shared = group.get("shared_materials")
        if not isinstance(shared, list):
            shared = []
        themes.append(
            {
                "display_number": group.get("display_number") or f"第{index}题",
                "title": _display_value(
                    group.get("title_zh") or group.get("title") or theme_info.get("title"),
                    "display_zh",
                    "label_zh",
                    fallback="未命名大题",
                ),
                "source": _display_value(
                    group.get("source_zh") or source_value,
                    "display_zh",
                    "label_zh",
                    fallback="来源待确认",
                ),
                "chapter": _display_value(
                    textbook_label or group.get("chapter"),
                    "display_zh",
                    "section_zh",
                    "label_zh",
                    fallback="教材章节待确认",
                ),
                "score": _number_or_none(group.get("score", group.get("total_score"))),
                "time_minutes": _number_or_none(
                    group.get("time_minutes", group.get("estimated_time_minutes"))
                ),
                "difficulty": difficulty_value or "难度待确认",
                "question_count": group.get("question_count") or len(flat_rows),
                "shared_materials": [
                    {
                        **dict(item),
                        "text": _display_value(
                            item,
                            "text",
                            "display_zh",
                            "summary_zh",
                            "summary",
                            fallback="共享材料图片待展开。",
                        ),
                    }
                    for item in shared
                    if isinstance(item, Mapping)
                ],
                "printed_questions": printed_rows,
                "questions": flat_rows,
            }
        )
    return finish(themes)


def _normalize_preview_row(
    value: Mapping[str, Any],
    index: int,
    *,
    theme_number: int | None = None,
) -> dict[str, Any]:
    source_number = value.get("source_display_number", value.get("display_number"))
    original_label = value.get("display_number") or source_number
    answer_space = value.get("answer_space")
    if isinstance(answer_space, Mapping):
        lines = answer_space.get("lines", 0)
    else:
        lines = answer_space if isinstance(answer_space, int) else None
    if type(lines) is not int or lines < 0:
        lines = None
    eligibility = value.get("answer_eligibility")
    if isinstance(eligibility, Mapping):
        answer_label = (
            eligibility.get("display_zh")
            or eligibility.get("label_zh")
            or eligibility.get("status_zh")
            or ("参考答案可用" if eligibility.get("eligible") is True else "参考答案待教师核对")
        )
    else:
        answer_label = str(eligibility or value.get("answer_label") or "参考答案待教师核对")
    section = value.get("textbook_section")
    if isinstance(section, Mapping):
        section = (
            section.get("display_zh")
            or section.get("section_zh")
            or section.get("label_zh")
        )
    score = _number_or_none(value.get("score"))
    raw_difficulty = value.get("difficulty")
    difficulty = _display_value(
        raw_difficulty,
        "display_zh",
        "label_zh",
        "value_zh",
        "code",
        "value",
        fallback="难度待确认",
    )
    difficulty = difficulty_label(difficulty)
    raw_response = value.get("response_type")
    response = _display_value(
        raw_response,
        "display_zh",
        "label_zh",
        "value_zh",
        "code",
        "value",
        fallback=_display_value(
            value.get("response_requirement_zh"), fallback="题型待确认"
        ),
    )
    response = response_label(response)
    if isinstance(original_label, str) and original_label.strip():
        display_number = original_label.strip()
    else:
        display_number = f"第{index}问"
    if theme_number is not None and "题·" not in display_number:
        display_number = f"第{theme_number}题·{display_number}"
    raw_answer = value.get("answer") or value.get("answer_text")
    answer_text = _display_value(
        raw_answer,
        "display_zh",
        "text_zh",
        "value_zh",
        "reference_answer",
        fallback="暂无参考答案",
    )
    return {
        **dict(value),
        "source_display_number": source_number,
        "display_number": display_number,
        "response_type": response,
        "score": score,
        "section": section or value.get("section") or "教材章节待确认",
        "difficulty": difficulty,
        "answer_space": lines,
        "stem": value.get("preview_text_zh") or value.get("preview_text") or value.get("stem") or value.get("response_requirement_zh") or "题目图片待展开。",
        "answer_label": answer_label,
        "answer": answer_text,
    }


def _display_value(value: Any, *keys: str, fallback: str = "") -> str:
    if isinstance(value, Mapping):
        for key in keys:
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return fallback
    if isinstance(value, str) and value.strip():
        return value.strip()
    return fallback


def _normalize_theme_dict(value: Mapping[str, Any], index: int) -> dict[str, Any]:
    theme = dict(value)
    source = _display_value(value.get("source"), "display_zh", "label_zh", fallback="来源待确认")
    textbook = _display_value(value.get("textbook"), "display_zh", "section_zh", "label_zh", fallback="教材章节待确认")
    difficulty = _display_value(value.get("difficulty"), "display_zh", "label_zh", fallback="难度待确认")
    rows = value.get("questions") if isinstance(value.get("questions"), list) else []
    normalized_rows = [
        _normalize_preview_row(row, row_index, theme_number=index)
        for row_index, row in enumerate(rows, start=1)
        if isinstance(row, Mapping)
    ]
    printed_rows, flattened = _printed_questions(value.get("printed_questions"), index)
    if not normalized_rows:
        normalized_rows = flattened
    theme.update(
        {
            "display_number": value.get("display_number") or f"第{index}题",
            "title": _display_value(value.get("title"), "display_zh", "label_zh", fallback="未命名大题"),
            "source": source,
            "chapter": _display_value(value.get("chapter"), fallback=textbook),
            "difficulty": difficulty,
            "score": _number_or_none(value.get("score")),
            "time_minutes": _number_or_none(value.get("time_minutes")),
            "questions": normalized_rows,
            "question_count": value.get("question_count") or len(normalized_rows),
            "printed_questions": printed_rows,
            "shared_materials": [
                {
                    **dict(item),
                    "text": _display_value(item, "text", "display_zh", "summary_zh", fallback="共享材料图片待展开。"),
                }
                for item in (value.get("shared_materials") or [])
                if isinstance(item, Mapping)
            ],
        }
    )
    return theme
