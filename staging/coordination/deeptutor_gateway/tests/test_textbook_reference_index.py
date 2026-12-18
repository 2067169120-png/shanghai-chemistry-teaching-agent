"""The portable catalogue lists references, never grants access to other PDFs."""
import hashlib
import json
from pathlib import Path
from shutil import copyfile

import pytest
from pypdf import PdfWriter

from integrations.deeptutor_shchem_v1.desktop_textbook_index import (
    IndexUnavailable, RESOURCE_DIR, TextbookIndex, shelf_search_text,
)

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def local_index(tmp_path):
    directory = tmp_path / RESOURCE_DIR
    directory.mkdir(parents=True)
    for name in ("manifest.json", "sections.json", "excerpts.json"):
        copyfile(ROOT / RESOURCE_DIR / name, directory / name)
    return directory


def test_browse_does_not_require_pdf_access_or_teacher_state(local_index):
    idx = TextbookIndex(local_index.parents[2])
    assert len(idx.find()) == 78
    assert len(idx.find(kind="章节")) == 60 and len(idx.find(kind="节选")) == 18
    assert [e.id for e in idx.find("溶度积 化学反应原理")] == ["xb1-3.4", "q37-ksp"]
    assert [e.id for e in idx.find("ＸＢ１ 溶度积", kind="章节")] == ["xb1-3.4"]
    assert idx.find("溶度积", "bx2") == []
    assert idx.entries["q37-ksp"].location == "印刷 75 页  ·  PDF 82 页"
    with pytest.raises(IndexUnavailable, match="原书"):
        idx.read("q37-ksp", idx.revision)
    assert not (idx.workspace / "sh-chem-db").exists()


@pytest.mark.parametrize("name,change", [
    ("manifest", lambda x: x["books"][0].update(path="../outside.pdf")),
    ("manifest", lambda x: x["books"][0].update(bytes=True)),
    ("manifest", lambda x: x["books"].pop()),
    ("sections", lambda x: x[1].update(id=x[0]["id"])),
    ("sections", lambda x: x[0].update(pdf_end=2999)),
    ("sections", lambda x: x[0].update(printed_start=2)),
    ("excerpts", lambda x: x[0].update(source_sha256="0" * 64)),
    ("excerpts", lambda x: x[0].update(bbox_normalized=[0, 0, 0, 1])),
])
def test_inconsistent_index_is_never_used(local_index, name, change):
    file = local_index / (name + ".json")
    value = json.loads(file.read_bytes())
    change(value)
    file.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(IndexUnavailable):
        TextbookIndex(local_index.parents[2])


@pytest.fixture
def bound_example(local_index, tmp_path):
    pdf = tmp_path / "synthetic.pdf"
    writer = PdfWriter()
    for _ in range(130):
        writer.add_blank_page(width=150, height=250)
    writer.write(pdf)
    data = pdf.read_bytes()
    manifest = local_index / "manifest.json"
    value = json.loads(manifest.read_bytes())
    book = next(b for b in value["books"] if b["id"] == "xb1")
    book.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
    manifest.write_text(json.dumps(value), encoding="utf-8")
    clips = local_index / "excerpts.json"
    rows = json.loads(clips.read_bytes())
    for row in rows:
        if row["book_id"] == book["id"]:
            row["source_sha256"] = book["sha256"]
    clips.write_text(json.dumps(rows), encoding="utf-8")
    return TextbookIndex(tmp_path), pdf


def test_selected_pdf_is_read_only_and_bound_by_content_and_revision(bound_example):
    idx, pdf = bound_example
    result = idx.read("xb1-3.4", idx.revision, selected_file=pdf)
    assert result["pdf_bytes"] == pdf.read_bytes()
    assert result["pdf_pages"] == list(range(82, 88))
    assert result["printed_pages"] == list(range(75, 81))
    assert idx.read("q37-ksp", idx.revision, selected_file=pdf)["bbox_normalized"] is not None
    with pytest.raises(IndexUnavailable, match="索引"):
        idx.read("q37-ksp", "stale", selected_file=pdf)
    # Change one byte without changing the page count, file size or PDF header.
    pdf.write_bytes(pdf.read_bytes().replace(b"/Producer", b"/ProducEr", 1))
    assert hashlib.sha256(pdf.read_bytes()).hexdigest() != result["source_sha256"]
    with pytest.raises(IndexUnavailable, match="版本"):
        idx.read("q37-ksp", idx.revision, selected_file=pdf)


def test_grouped_search_text_never_leaks_between_sections():
    snapshot = {
        "sections": [{"section_key": key, "title": "title", "chapter_title": "chapter"} for key in ("a", "b")],
        "supplements": [{"supplement_node_key": "supp", "title": "appendix"}],
        "assets": [{"section_key": None, "resolved_supplement_node_key": "supp", "label": "supplement image"}],
        "reading_notes": [{"section_key": "a", "summary": "reading hint", "classroom_check": "test A"}],
        "concepts": [{"section_key": "b", "statement": "NaOH"}],
    }
    text = shelf_search_text(snapshot)
    assert "naoh" in text["b"] and "naoh" not in text["a"]
    assert "reading hint" in text["a"] and "reading hint" not in text["b"]
    assert "image" in text["supp"] and "image" not in text["a"]
