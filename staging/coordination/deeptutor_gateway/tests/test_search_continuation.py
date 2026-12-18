"""Source identity, cross-branch section filters, and interrupted native pages."""

from dataclasses import replace

import pytest
from test_unified_question_search import FakeFacade

from integrations.deeptutor_shchem_v1.desktop_unified_question_search import (
    UnifiedQuestionSearch,
    UnifiedQuestionSearchError,
)
from integrations.deeptutor_shchem_v1.desktop_word_question_filters import section_filter_id
from integrations.deeptutor_shchem_v1.reader_cancellation import ReadCancelled


def populated():
    facade = FakeFacade()
    for n in range(53):
        facade.add_formal("master", f"key-{n}", text="两个 关键词")
    return facade


def test_cancelled_native_page_can_retry_same_cursor_without_losing_or_repeating_cards():
    facade = populated()
    search = UnifiedQuestionSearch(facade)
    original = facade.search_themes
    once = True

    def interrupt(**kwargs):
        nonlocal once
        if kwargs["cursor"] and once:
            once = False
            raise ReadCancelled()
        return original(**kwargs)

    facade.search_themes = interrupt
    first = search.search(lanes=["master"], limit=50)
    with pytest.raises(ReadCancelled):
        search.search(lanes=["master"], limit=50, cursor=first["next_cursor"])
    tail = search.search(lanes=["master"], limit=50, cursor=first["next_cursor"])
    assert [e["key"] for e in tail["entries"]] == ["key-50", "key-51", "key-52"]
    assert tail["total"] == 53 and not tail["has_more"]


@pytest.mark.parametrize("changed", [{"data_snapshot_id": "other"}, {"scope": "wave1"}])
def test_later_keyword_must_match_scope_and_snapshot_even_on_tail_pages(changed):
    facade = populated()
    original = facade.search_themes

    def drift(**kwargs):
        result = original(**kwargs)
        if kwargs["cursor"] and kwargs["query"] == "关键词":
            return replace(result, cards=tuple(replace(c, **changed) for c in result.cards))
        return result

    facade.search_themes = drift
    with pytest.raises(UnifiedQuestionSearchError):
        UnifiedQuestionSearch(facade).search(lanes=["master"], query="两个 关键词")


def test_returned_version_information_cannot_mutate_saved_search():
    search = UnifiedQuestionSearch(populated())
    first = search.search(lanes=["master"], limit=2)
    vector = first["version_vector"]["master"]
    vector["snapshot"]["variants"].clear()
    vector["epochs"].clear()
    vector["source_snapshot"].clear()
    second = search.search(lanes=["master"], limit=2, cursor=first["next_cursor"])
    assert second["entries"][0]["key"] == "key-2"
    assert second["version_vector"]["master"]["snapshot"]["variants"]


@pytest.mark.parametrize("volume", ["V1", "V2"])
def test_global_book_and_local_section_share_one_verified_mapping(volume):
    facade = FakeFacade()
    row = facade.add_word("both", section="S1")
    row["attributes"]["curriculum_candidates"].append(
        {
            "section_key": "S2",
            "volume_id": "V2",
            "chapter_id": "C1",
            "status": "auto_suggested",
        }
    )
    result = UnifiedQuestionSearch(facade).search(
        lanes=["word_native"],
        curriculum={"volume_id": volume},
        lane_filters={"word_native": {"section": [section_filter_id("V2", "C1", "S2")]}},
    )
    assert result["total"] == (1 if volume == "V2" else 0)
