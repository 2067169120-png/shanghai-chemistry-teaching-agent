"""The default classroom papers should print like an A4 chemistry exam."""

from copy import deepcopy
from io import BytesIO

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt

from test_word_question_export import item, picture
from integrations.deeptutor_shchem_v1.desktop_mixed_paper_export import build_mixed_paper_docx
from integrations.deeptutor_shchem_v1.desktop_word_question_export import export_word_questions
from integrations.deeptutor_shchem_v1.desktop_handout_practice import _new_document as handout
from integrations.deeptutor_shchem_v1.paper_format_presets import default_shanghai_theme_preset
from integrations.deeptutor_shchem_v1.paper_typesetting import keep_answer_blanks


def papers(source, question, *, context=(), answer=(), title="高三化学专题练习"):
    selected = item(source, question, context=context, answer=answer)
    sections = [{"kind": "word_question", "question": selected}]
    frozen = deepcopy(sections)
    result = build_mixed_paper_docx(title, sections, subtitle="物质的变化", duration_minutes=55)
    assert frozen == sections
    return tuple(Document(BytesIO(result[key + "_bytes"])) for key in ("student", "teacher"))


def check_paper(doc, teacher):
    (section,) = doc.sections
    assert (section.page_width.mm, section.page_height.mm) == pytest.approx((210, 297), abs=0.04)
    assert (section.left_margin.mm, section.right_margin.mm) == pytest.approx((19.05, 19.05), abs=0.02)
    assert not section.different_first_page_header_footer
    header, footer = section.header.paragraphs[0], section.footer.paragraphs[0]
    assert header.text == "高中化学\t" + ("教师参考答案" if teacher else "学生用卷")
    assert header._p.xpath("./w:pPr/w:pBdr/w:bottom/@w:val") == ["single"]
    assert header._p.xpath("./w:r/w:rPr/w:rFonts/@w:eastAsia") == ["楷体", "楷体"]
    for p in (header, footer):
        assert p._p.xpath("./w:pPr/w:tabs/w:tab/@w:val") == ["right"]
        assert int(p._p.xpath("./w:pPr/w:tabs/w:tab/@w:pos")[0]) == pytest.approx(
            section.page_width.twips - section.left_margin.twips - section.right_margin.twips, abs=1
        )
    assert [node.text.strip() for node in footer._p.iter(qn("w:instrText"))] == ["PAGE", "NUMPAGES"]
    assert footer.text.endswith("\t第 1 页/共 1 页")
    for name, east, size in (
        ("Normal", "华文中宋", 11),
        ("Title", "SimHei", 18),
        ("ShChemMaterial", "楷体", 11),
        ("ShChemThemeHeading", "SimHei", 14),
    ):
        style = doc.styles[name]
        assert style.font.name == "Times New Roman" and style.font.size.pt == size
        assert style.element.xpath("./w:rPr/w:rFonts/@w:eastAsia") == [east]
        assert not style.element.xpath("./w:rPr/w:rFonts/@w:asciiTheme|./w:rPr/w:rFonts/@w:eastAsiaTheme")
    assert doc.styles["Title"].paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert doc.styles["ShChemThemeHeading"].paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER


def test_three_native_entry_points_share_the_same_reusable_page_and_type_styles():
    source = Document()
    source.add_paragraph("3. 测试题干。")
    source.add_paragraph("【答案】仅供教师核对。")
    word = export_word_questions("高三化学", [item(source, [1], [2])])
    for teacher, doc in enumerate(papers(source, [1], answer=[2])):
        check_paper(doc, teacher)
        check_paper(Document(BytesIO(word["teacher_bytes" if teacher else "student_bytes"])), teacher)
        check_paper(handout("高三化学", bool(teacher)), teacher)
        text = "\n".join(p.text for p in doc.paragraphs)
        assert ("仅供教师核对" in text) == bool(teacher)
        assert ("本次分值" in text) == bool(teacher)
        assert "55 分钟" in text and "姓名：" not in text and "班级：" not in text
        assert doc.paragraphs[1].style.name == "Subtitle"
    assert default_shanghai_theme_preset()["page_layout"]["body"]["cjk_font"] == "华文中宋"


def test_material_heading_number_and_formula_keep_their_distinct_roles():
    doc = Document()
    doc.add_paragraph("一、物质的组成")
    doc.add_paragraph("按图中条件回答下列问题。")
    p = doc.add_paragraph("17. 该离子的化学式为________。")
    p.add_run("SO")
    p.add_run("4").font.subscript = True
    p.add_run("2−").font.superscript = True
    p._p.append(parse_xml(f"<m:oMath {nsdecls('m')}><m:r><m:t>n/V</m:t></m:r></m:oMath>"))
    doc.add_paragraph("【答案】17. 仅教师可见")
    before = doc.element.xml
    student, teacher = papers(doc, [3], context=[1, 2], answer=[4])
    assert before == doc.element.xml
    for dst in (student, teacher):
        heading = next(p for p in dst.paragraphs if p.text.startswith("一、"))
        assert heading.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert heading.runs[0].font.size == Pt(14)
        material = next(p for p in dst.paragraphs if "图中条件" in p.text)
        assert material._p.xpath(".//w:rFonts/@w:eastAsia") == ["楷体"]
        assert material.paragraph_format.first_line_indent.pt == 22
        stem = next(p for p in dst.paragraphs if p.text.startswith("1. "))
        fmt = stem.paragraph_format
        assert fmt.left_indent == Pt(21) and fmt.first_line_indent == Pt(-21)
        assert fmt.line_spacing_rule == WD_LINE_SPACING.AT_LEAST and fmt.line_spacing == Pt(17)
        assert stem._p.xpath(".//w:vertAlign/@w:val") == ["subscript", "superscript"]
        assert stem._p.xpath(".//m:oMath/m:r/m:t/text()") == ["n/V"]
        assert "________" in stem.text and "\u2060" in stem.text
        assert all(r.font.name == "Times New Roman" for r in stem.runs)
    assert "仅教师可见" not in student.element.xml and "仅教师可见" in teacher.element.xml


@pytest.mark.parametrize("length, rows", [(2, 1), (14, 2), (28, 4)])
def test_complete_options_fit_four_two_or_one_column_without_dropping_runs(length, rows):
    doc = Document()
    doc.add_paragraph("27. 选择正确的说明。")
    for letter in "ABCD":
        p = doc.add_paragraph(f"{letter}. " + "甲" * length)
        p.add_run("2").font.subscript = True
    for output in papers(doc, [1, 2, 3, 4, 5]):
        choices = [p for p in output.paragraphs if p.text and p.text[0] in "ABCD"]
        assert len(choices) == rows
        assert [chunk.split(".")[0] for p in choices for chunk in p.text.split("\t")] == list("ABCD")
        assert sum(len(p._p.xpath(".//w:vertAlign")) for p in choices) == 4
        assert all(p.paragraph_format.left_indent == Pt(21) for p in choices)
        assert sum(p.text.count("\t") for p in choices) == 4 - rows


def test_tabbed_input_and_complex_options_leave_images_breaks_and_local_text_alone():
    doc = Document()
    doc.add_paragraph("7. 选择。")
    doc.add_paragraph("A. 甲    B. 乙    C. 丙    D. 丁")
    doc.add_paragraph("A. 甲")
    doc.add_paragraph("B. 乙")
    doc.add_paragraph("C. 丙")
    doc.add_paragraph("D. 丁").add_run().add_break()
    picture(doc, "red")
    out, _ = papers(doc, list(range(1, 8)))
    assert any(p.text == "A. 甲\tB. 乙\tC. 丙\tD. 丁" for p in out.paragraphs)
    assert any(p.text == "A. 甲" for p in out.paragraphs)
    assert len(out.element.xpath(".//w:br")) == len(out.inline_shapes) == 1


def test_long_name_has_one_running_line_and_no_injected_footer_fields():
    doc = Document()
    doc.add_paragraph("1. 合成题干。")
    title = "学期末化学练习" * 20
    for paper in papers(doc, [1], title=title):
        footer = paper.sections[0].footer.paragraphs[0]
        assert "…\t第 " in footer.text and len(footer.text) < 55
        assert paper.paragraphs[0].text == title


def test_layout_marker_is_idempotent_and_never_changes_an_isolated_answer_text():
    doc = Document()
    p = doc.add_paragraph("理由是")
    p.add_run("__________。")
    keep_answer_blanks(p)
    before = p._p.xml
    keep_answer_blanks(p)
    assert p._p.xml == before
    assert p.text.replace("\u2060", "") == "理由是__________。"
    assert p.text.count("\u2060") == 1
