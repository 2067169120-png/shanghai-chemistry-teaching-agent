"""First-install search and saved papers over isolated, synthetic archives."""

import json

import pytest
from test_personal_visual_questions import BATCH_ID, imported_visual_batch as imported_visual_batch

from integrations.deeptutor_shchem_v1.desktop_explorer_index import PersonalSearchIndex
from integrations.deeptutor_shchem_v1.desktop_facade import DesktopFacadeError, build_default_facade
from integrations.deeptutor_shchem_v1.desktop_library_progress import collect_library_progress
from integrations.deeptutor_shchem_v1.desktop_paths import DesktopPaths
from integrations.deeptutor_shchem_v1.desktop_state import DraftConflictError

PERSONAL = ("word_native", "visual_native")
TAXONOMY = "sh-chem-db/kb/knowledge_taxonomy.json"
DIRECTORY = ("sh-chem-db/kb/classification/supplemental_wechat_textbook_tagging_v1_2026-08-27/"
             "textbook_directory_nodes.json")


@pytest.fixture
def empty(tmp_path):
    source = tmp_path / "source"
    (source / "integrations/deeptutor_shchem_v1").mkdir(parents=True)
    facade = build_default_facade(DesktopPaths.from_workspace(source, state_root=tmp_path / "state"))
    try:
        yield facade
    finally:
        facade.shutdown()


def test_empty_personal_library_is_a_known_zero_without_catalog_or_repair_warnings(empty):
    before = empty.state_store.snapshot()
    for catalog in (empty.word_question_listing(), empty.word_question_catalog(), empty.personal_visual_questions()):
        assert catalog["items"] == [] and catalog["warnings"] == []
    report = collect_library_progress(empty)
    assert not report["errors"] and report["visual"]["printed_questions"] == 0
    assert not report["word"]["warnings"] and not report["visual"]["warnings"]
    result = empty.search_unified_questions(lanes=PERSONAL)
    assert not result["incomplete"] and not result["partial"] and not result["warnings"]
    assert result["total"] == 0 and not result["entries"] and not result["has_more"]
    assert {lane: s["status"] for lane, s in result["source_status"].items()} == dict.fromkeys(PERSONAL, "ok")
    assert empty.unified_question_search_is_current(result["version_vector"])
    filtered = empty.search_unified_questions(lanes=PERSONAL, curriculum={"volume_id": "V1"})
    assert filtered["total"] is None and filtered["incomplete"]
    assert all(s["status"] == "unsupported_filter" for s in filtered["source_status"].values())
    assert empty.state_store.snapshot() == before
    assert not (empty.paths.workspace_root / "sh-chem-db").exists()


def test_local_image_waiting_for_confirmation_invalidates_empty_snapshot_but_is_not_a_hit(empty, tmp_path):
    from PIL import Image

    before = empty.search_unified_questions(lanes=PERSONAL)
    picture = tmp_path / "合成图片.png"
    Image.new("RGB", (330, 180), "white").save(picture)
    receipt = empty.save_visual_import_batch(question_files=(picture,), source_type="试卷与答案")
    assert receipt.status == "pending" and receipt.visual_queue_count == 1
    assert not empty.unified_question_search_is_current(before["version_vector"])
    state = empty.state_store.snapshot()
    result = empty.search_unified_questions(lanes=PERSONAL)
    assert result["total"] == 0 and not result["incomplete"] and result["pending_visual_batches"] == 1
    assert empty.search_unified_questions(lanes=["word_native"])["pending_visual_batches"] == 0
    assert empty.personal_visual_questions()["pending_visual_batches"] == 1
    assert empty.state_store.snapshot() == state


@pytest.mark.parametrize("path, text", [
    (TAXONOMY, "{"),
    (TAXONOMY, '{"dimensions":{"knowledge_points":[{"id":"K01"}]}}'),
    (DIRECTORY, '{"nodes":[{"node_key":"SEC"}]}'),
    (DIRECTORY, '{"nodes":["invalid"]}'),
    (DIRECTORY, '{"nodes":[],"nodes":[]}'),
])
def test_broken_installed_catalog_is_not_reported_as_empty_and_recovers_on_refresh(empty, path, text):
    original = empty.search_unified_questions(lanes=PERSONAL)
    where = empty.paths.workspace_root / path
    where.parent.mkdir(parents=True)
    where.write_text(text, encoding="utf-8")
    assert not empty.unified_question_search_is_current(original["version_vector"])
    with pytest.raises(DesktopFacadeError, match="分类或教材目录"):
        empty.personal_visual_questions()
    partial = empty.search_unified_questions(lanes=PERSONAL)
    assert partial["total"] is None and partial["partial"]
    assert partial["source_status"]["visual_native"]["status"] == "unavailable"
    assert partial["source_status"]["word_native"]["status"] == "ok"
    assert any("教材筛选不可用" in warning for warning in partial["warnings"])
    assert where.read_text(encoding="utf-8") == text
    where.write_text('{"nodes":[]}' if path == DIRECTORY else '{"dimensions":{"knowledge_points":[]}}',
                     encoding="utf-8")
    recovered = empty.search_unified_questions(lanes=PERSONAL)
    assert not recovered["incomplete"] and recovered["total"] == 0 and not recovered["warnings"]


@pytest.fixture
def images_without_catalog(imported_visual_batch):
    context = imported_visual_batch
    for path in (TAXONOMY, DIRECTORY):
        (context["paths"].workspace_root / path).unlink()
    return context


def test_imported_images_allow_reading_basic_tags_and_complete_theme_without_install(images_without_catalog):
    context = images_without_catalog
    facade = context["facade"]
    requests = len(context["provider"].requests)
    initial = facade.state_store.snapshot()
    catalog = facade.personal_visual_questions()
    assert len(catalog["items"]) == 2 and not catalog["unavailable_batches"]
    assert len(catalog["warnings"]) == 2
    result = facade.search_unified_questions(lanes=["visual_native"])
    assert result["total"] == 2 and not result["incomplete"]
    row = catalog["items"][0]
    locator = (BATCH_ID, row["key"], row["revision"])
    assert facade.personal_visual_question_detail(*locator)["question_text"] == row["question_text"]
    options = facade.personal_visual_question_attribute_options(*locator)
    assert len(options["catalog"]["knowledge_points"]) == 19 and options["catalog"]["nodes"] == []
    assert "K01" in options["warning"] and "未映射" in options["warning"]
    assert not options["attributes"]["teacher_confirmed"] and not row["teacher_reviewed"]
    assert row["curriculum_paths"] == [] and options["attributes"]["curriculum_candidates"] == []
    assert facade.state_store.snapshot() == initial
    edited = facade.personal_visual_question_save_attributes(
        *locator, {"teacher_note": "待核对个人题图"},
        expected_attribute_revision=options["attributes"]["revision"],
    )
    assert edited["detail"]["revision"] == row["revision"]
    assert edited["attributes"]["teacher_note"] == "待核对个人题图"
    assert not edited["attributes"]["teacher_confirmed"]
    assert facade.add_personal_visual_questions_to_basket([row]) == 1
    library = facade.independent_paper_library()
    paper = library.create()
    facade.state_store.clear_basket()
    reopened = library.open(paper.paper_id)
    assert len(reopened.basket()) == 1 and len(reopened.basket()[0]["visual_selections"]) == 2
    assert not facade.basket() and len(context["provider"].requests) == requests
    assert not any((facade.paths.workspace_root / name).exists() for name in (TAXONOMY, DIRECTORY))
    # Even when K IDs match, a newly installed local authority changes provenance.
    (facade.paths.workspace_root / TAXONOMY).write_text(json.dumps(
        {"dimensions": {"knowledge_points": options["catalog"]["knowledge_points"]}}
    ), encoding="utf-8")
    frozen = facade.state_store.path.read_bytes()
    with pytest.raises(DraftConflictError):
        library.open(paper.paper_id)
    assert facade.state_store.path.read_bytes() == frozen


def test_unreadable_visual_batch_is_incomplete_in_both_search_modes(images_without_catalog):
    context = images_without_catalog
    facade = context["facade"]
    path = context["service"].root / "batches" / (BATCH_ID + ".json")
    path.write_bytes(b"{")
    catalog = facade.personal_visual_questions()
    assert catalog["unavailable_batches"] == 1 and not catalog["items"] and catalog["warnings"]
    result = facade.search_unified_questions(lanes=["visual_native"])
    assert result["partial"] and result["total"] is None
    direct = PersonalSearchIndex(catalog, "visual_native").search({}, "")
    assert direct["incomplete"] and direct["warnings"] and not direct["entries"]
