"""A preview must keep every printed parent, atomic unit, and explicit zero."""

from copy import deepcopy

import pytest

from integrations.deeptutor_shchem_v1.desktop_workbench.assembly_page import (
    normalize_preview_projection,
)


def printed_theme():
    return {
        "title": "练习",
        "score": {"value": 0},
        "printed_questions": [
            {"key": "a", "display_number": "第一问", "atomic_rows": [
                {"atomic_key": "a1", "score": {"value": 0, "score": 5}, "answer_space": 0},
                {"atomic_key": "a2", "score": 3.5}]},
            {"key": "b", "atomic_rows": [{"atomic_key": "b1", "score": {"score": 2}}]},
            {"key": "c", "atomic_rows": [{"atomic_key": "c1", "display_number": "（四）"}]},
        ],
    }


@pytest.mark.parametrize("schema", ["themes", "theme_groups"])
def test_all_printed_units_count_once_and_parent_identities_remain(schema):
    source = {schema: [printed_theme()]}
    before = deepcopy(source)
    preview = normalize_preview_projection(source)
    assert source == before
    theme = preview["themes"][0]
    assert [p["key"] for p in theme["printed_questions"]] == ["a", "b", "c"]
    assert [r["atomic_key"] for r in theme["questions"]] == ["a1", "a2", "b1", "c1"]
    assert [r["score"] for r in theme["questions"]] == [0, 3.5, 2, None]
    assert theme["score"] == 0 and theme["questions"][0]["answer_space"] == 0
    assert theme["questions"][2]["display_number"] == "第1题·第3问"
    assert theme["questions"][3]["display_number"] == "第1题·（四）"
    assert preview["stats"]["theme_count"] == 1
    assert preview["stats"]["question_count"] == theme["question_count"] == 4
    repeated = normalize_preview_projection(preview)
    assert repeated["themes"][0]["questions"] == theme["questions"]


def test_explicit_compact_rows_do_not_duplicate_printed_units_and_source_zero_wins():
    theme = printed_theme()
    theme["questions"] = [{"atomic_key": "compact"}]
    result = normalize_preview_projection({
        "themes": [theme], "stats": {"total_score": 0, "total_time_minutes": 0},
        "exam_information": {"total_score": 100, "scheduled_duration_minutes": 60},
    })
    assert result["stats"]["total_score"] == result["stats"]["total_time_minutes"] == 0
    assert len(result["themes"][0]["questions"]) == 1
    assert len(result["themes"][0]["printed_questions"]) == 3


@pytest.mark.parametrize("invalid", [True, False, float("inf"), float("nan")])
def test_invalid_scores_and_boolean_answer_lines_are_not_projected_as_numbers(invalid):
    source = {"themes": [{"questions": [{"score": invalid, "answer_space": True}]}]}
    row = normalize_preview_projection(source)["themes"][0]["questions"][0]
    assert row["score"] is None and row["answer_space"] is None
