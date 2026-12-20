"""Round trips for answer-only print, including rich answers and old clients."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Inches, Pt

from test_personal_visual_theme_writer import SyntheticTheme
from test_word_question_export import item, picture
from integrations.deeptutor_shchem_v1.desktop_mixed_paper_export import build_mixed_paper_docx
from integrations.deeptutor_shchem_v1.desktop_word_question_export import (
    WordQuestionExportError,
    export_word_questions,
)
from integrations.deeptutor_shchem_v1.paper_export_renderer import build_synthetic_demo_bundle


def mixed(*rows, answer_sheet=True):
    selected = [{"kind": "word_question", "question": row} for row in rows]
    return build_mixed_paper_docx("合成测试", selected, answer_sheet=answer_sheet)


def open_docs(result):
    return [Document(BytesIO(result[k + "_bytes"])) for k in ("student", "teacher")]


def contents(doc):
    return "".join(doc.element.xpath(".//w:t/text()"))


def media(raw):
    with ZipFile(BytesIO(raw)) as package:
        return {
            sha256(package.read(k)).hexdigest() for k in package.namelist() if k.startswith("word/media/")
        }


@pytest.mark.parametrize("direct", [True, False])
def test_source_bound_answer_and_analysis_have_two_columns_and_no_question_repeat(direct):
    doc = Document()
    doc.add_paragraph("一、物质的组成")
    doc.add_paragraph("合成共同材料。")
    doc.add_paragraph("【例27】原问题____。")
    p = doc.add_paragraph("【答")
    p.add_run("案】27. C【解")
    p.add_run("析】依据图中 SO")
    p.add_run("4").font.subscript = True
    p.add_run("2−").font.superscript = True
    p._p.append(parse_xml(f"<m:oMath {nsdecls('m')}><m:r><m:t>n/V</m:t></m:r></m:oMath>"))
    doc.add_paragraph("第二行说明。")
    picture(doc, "blue")
    selected = item(doc, [3], [4, 5, 6], [1, 2])
    before = deepcopy(selected)
    result = export_word_questions("合成", [selected], answer_sheet=True) if direct else mixed(selected)
    student, teacher = open_docs(result)
    assert selected == before
    assert [p.text for p in teacher.paragraphs][:3] == [
        "合成" if direct else "合成测试",
        "答案与解析",
        "一、物质的组成",
    ]
    assert "原问题" in contents(student) and "原问题" not in contents(teacher)
    assert "合成共同材料" not in contents(teacher)
    assert "第二行" not in contents(student) and "分值与来源" not in contents(student)
    assert not media(result["student_bytes"]) and len(media(result["teacher_bytes"])) == 1
    answer = teacher.paragraphs[3]
    assert answer.text == "1.\t答案\tC"
    assert answer.runs[1].bold and answer.paragraph_format.left_indent == Pt(60)
    assert answer.paragraph_format.keep_with_next
    (table,) = teacher.tables
    assert table.cell(0, 0).text == "解析" and table.cell(0, 0).paragraphs[0].runs[0].bold
    assert table._tbl.xpath(".//w:shd/@w:fill") == ["FFF3E4", "FFF3E4"]
    assert table._tbl.xpath(".//w:tblBorders/w:insideV/@w:val") == ["nil"]
    assert table._tbl.xpath(".//m:oMath/m:r/m:t/text()") == ["n/V"]
    assert table._tbl.xpath(".//w:vertAlign/@w:val") == ["subscript", "superscript"]
    assert "第二行说明" in table.cell(0, 1).text
    assert table._tbl.xpath(".//w:drawing")
    assert "分值与来源" in contents(teacher) and "演示讲义.docx" in contents(teacher)


def test_reorder_renumbers_only_bound_labels_preserves_decimal_answers_and_references():
    doc = Document()
    for text in (
        "【例27】甲题。",
        "答案：27. 1.25 mol",
        "解析：依据原始条件。",
        "【例38】乙题。",
        "【答案】38. B【解析】见第27题。",
    ):
        doc.add_paragraph(text)
    a = item(doc, [1], [2, 3])
    b = dict(a, key="b", question_blocks=[{"index": 4}], answer_blocks=[{"index": 5}])
    result = mixed(b, a)
    student, teacher = open_docs(result)
    lines = [p.text for p in teacher.paragraphs if "\t答案\t" in p.text]
    assert lines == ["1.\t答案\tB", "2.\t答案\t1.25 mol"]
    assert "第2题" in teacher.tables[0].cell(0, 1).text
    assert "第27题" not in contents(teacher)
    assert "乙题" in contents(student) and "乙题" not in contents(teacher)
    _, old_style = open_docs(mixed(b, a, answer_sheet=False))
    assert "乙题" in contents(old_style) and "依据原始条件" in contents(old_style)


@pytest.mark.parametrize(
    "value,wanted,count",
    [
        (None, "当前选定范围未识别到本题答案", 0),
        ("【答案】C", "C", 0),
        ("【解析】仅有解析", "原资料未单列答案", 1),
        ("【答案】3.14。其余文字属于答案。", "3.14。其余文字属于答案。", 0),
        ("1.0 × 10⁻⁴", "1.0 × 10⁻⁴", 0),
    ],
)
def test_do_not_guess_a_missing_answer_or_split_on_punctuation(value, wanted, count):
    doc = Document()
    doc.add_paragraph("1. 可见题干")
    if value:
        doc.add_paragraph(value)
    student, teacher = open_docs(mixed(item(doc, [1], [2] if value else [])))
    assert wanted in contents(teacher) and wanted not in contents(student)
    assert len(teacher.tables) == count
    if value and count:
        assert "仅有解析" in teacher.tables[0].cell(0, 1).text


def test_native_table_and_oversize_answer_figure_stay_editable_and_inside_the_page():
    doc = Document()
    doc.add_paragraph("1. 试题正文")
    doc.add_paragraph("【答案】")
    table = doc.add_table(1, 2)
    table.cell(0, 0).text = "答项甲"
    table.cell(0, 1).text = "答项乙"
    picture(doc, "red")
    doc.inline_shapes[0].width = Inches(9)
    doc.inline_shapes[0].height = Inches(2)
    doc.add_paragraph("【详解】按表中数据计算。")
    student, teacher = open_docs(mixed(item(doc, [1], [2, 3, 4, 5])))
    assert len(teacher.tables) == 2 and teacher.tables[0].cell(0, 1).text == "答项乙"
    assert teacher.tables[1].cell(0, 0).text == "解析"
    (image,) = teacher.inline_shapes
    assert image.width / image.height == pytest.approx(4.5, abs=0.01)
    assert image.width < Inches(6) and not student.inline_shapes


def test_visual_answer_media_reaches_only_the_answer_sheet():
    f = SyntheticTheme()
    stem = f.image((100, 100, 500, 190))
    answer = f.image((100, 100, 600, 240), role="answer")
    f.question([stem], [f.atomic(answer_refs=[answer])])
    other = f.question()
    other["atomic_parts"][0]["answer"]["analysis"] = "单独的图片题解析"
    f.item["content"]["source_scores"] = [{"max_score": 2}, {"max_score": 2}]
    visual, assets = f.freeze()
    result = build_mixed_paper_docx(
        "合成", [{"kind": "personal_visual_theme", "item": visual, "assets": assets}], answer_sheet=True
    )
    student, teacher = open_docs(result)
    assert media(result["teacher_bytes"]) == {sha256(assets[answer]).hexdigest()}
    assert media(result["student_bytes"]) == {sha256(assets[stem]).hexdigest()}
    assert "单独的图片题解析" in teacher.tables[0].cell(0, 1).text
    assert "单独的图片题解析" not in contents(student)
    assert "来源参考分值" in contents(teacher) and "非官方" in contents(teacher)
    assert "一、合成布局测试" in contents(student) and "一、合成布局测试" in contents(teacher)


def test_structured_teacher_notes_are_projected_without_changing_the_blueprint():
    bundle = build_synthetic_demo_bundle()
    before = deepcopy(bundle)
    student, teacher = open_docs(
        build_mixed_paper_docx("主题测试", [{"kind": "core_plan", "bundle": bundle}], answer_sheet=True)
    )
    assert bundle == before
    assert "某学习小组" in contents(student) and "某学习小组" not in contents(teacher)
    assert "易错点" in contents(teacher) and "易错点" not in contents(student)
    assert "非官方" in contents(teacher)
    assert len([p for p in teacher.paragraphs if "\t答案\t" in p.text]) == 3
    assert any(t.cell(0, 0).text == "解析" for t in teacher.tables)


def test_answer_mode_is_a_boolean():
    doc = Document()
    doc.add_paragraph("77. 试题")
    with pytest.raises(WordQuestionExportError):
        mixed(item(doc, [1]), answer_sheet="yes")


def test_scored_theme_and_following_question_share_numbers_in_both_audiences():
    source = Document()
    for text in (
        "一、离子反应（4分）",
        "已知实验现象如下。",
        "（1）第一小题",
        "补充条件",
        "（2）第二小题",
        "【答案】（1）甲",
        "（2）乙",
        "【例8】下一题",
        "【答案】8. 丙",
    ):
        source.add_paragraph(text)
    whole = item(source, [1, 2, 3, 4, 5], [6, 7], key="theme")
    whole.update(selection_unit="theme_big_question", printed_subpart_starts=[3, 5])
    following = dict(
        whole,
        key="next",
        question_blocks=[{"index": 8}],
        answer_blocks=[{"index": 9}],
        selection_unit="single",
        printed_subpart_starts=[],
    )
    student, teacher = open_docs(mixed(whole, following))
    for output in (student, teacher):
        assert contents(output).count("一、离子反应（4分）") == 1
    assert "1. 一、" not in contents(student)
    assert all(text in contents(student) for text in ("1. 第一小题", "2. 第二小题", "3. 下一题"))
    assert [p.text for p in teacher.paragraphs if "\t答案\t" in p.text] == [
        "1.\t答案\t甲",
        "2.\t答案\t乙",
        "3.\t答案\t丙",
    ]
    assert "已知实验现象" not in contents(teacher)


def test_plain_chapter_is_not_inferred_from_a_filename_and_group_does_not_duplicate():
    source = Document()
    for text in ("一、原子结构", "1. 甲题", "【答案】甲", "2. 乙题", "【答案】乙"):
        source.add_paragraph(text)
    a = item(source, [2], [3])
    a.update(chapter="一、原子结构")
    b = dict(a, key="b", question_blocks=[{"index": 4}], answer_blocks=[{"index": 5}])
    for output in open_docs(mixed(a, b)):
        assert contents(output).count("一、原子结构") == 1
    b.update(chapter="一、答案与解析", source_name="主题标题不应从文件名推断.docx")
    student, _ = open_docs(mixed(b))
    assert "答案" not in contents(student) and "文件名" not in contents(student)


def test_long_explanation_can_flow_and_additional_material_cannot_escape_to_student():
    source = Document()
    source.add_paragraph("第9题 测试内容")
    source.add_paragraph("【答案】A")
    source.add_paragraph("【解析】" + "长过程只供教师核对。" * 150)
    student, key = open_docs(mixed(item(source, [1], [2, 3])))
    assert not key.tables[0]._tbl.xpath(".//w:cantSplit")
    assert contents(key).count("长过程只供教师核对。") == 150
    assert "长过程" not in contents(student)


def test_untrusted_chapter_metadata_cannot_supply_student_content():
    doc = Document()
    doc.add_paragraph("1. 选出的题目")
    selection = item(doc, [1])
    selection["chapter"] = "二、未核实的来源说明"
    for paper in open_docs(mixed(selection)):
        assert "未核实" not in contents(paper)


def test_pasted_tabbed_key_rewrites_the_source_number_and_preserves_step_numbers():
    doc = Document()
    for text in ("【例27】题干", "答案\t27. C", "1. 第一步", "2. 第二步", "解析　依据原文。"):
        doc.add_paragraph(text)
    _, key = open_docs(mixed(item(doc, [1], [2, 3, 4, 5])))
    assert "1.\t答案\tC" in [p.text for p in key.paragraphs]
    assert "1. 第一步" in contents(key) and "2. 第二步" in contents(key)
    assert key.tables[0].cell(0, 1).text == "依据原文。"


def test_punctuated_numerical_answer_is_not_rewritten_to_its_new_question_number():
    doc = Document()
    doc.add_paragraph("27. 求数值")
    doc.add_paragraph("【答案】27.")
    _, teacher = open_docs(mixed(item(doc, [1], [2])))
    assert "1.\t答案\t27." in [p.text for p in teacher.paragraphs]


def test_answer_label_detection_stops_at_math_instead_of_erasing_a_numeric_value():
    doc = Document()
    doc.add_paragraph("27. 题干")
    p = doc.add_paragraph("【答案】")
    p._p.append(parse_xml(f'<m:oMath {nsdecls("m")}><m:r><m:t>n</m:t></m:r></m:oMath>'))
    p.add_run("27. C")
    _, key = open_docs(mixed(item(doc, [1], [2])))
    assert "27. C" in contents(key) and key.element.xpath(".//m:oMath/m:r/m:t/text()") == ["n"]


@pytest.mark.parametrize("label", ["解析　", "解析\t", "解析：", "[详解]", "【解析】"])
def test_explicit_labels_split_only_the_answer_blocks_even_when_pasted_from_print(label):
    from test_word_question_index import preview
    from integrations.deeptutor_shchem_v1.desktop_word_question_index import index_word_questions

    parts = ["【例23】选择气体。答案 ______", "答案　C", label + "比较气体体积。"]
    selected, = index_word_questions(preview(*parts))
    assert len(selected["question_blocks"]) == 1 and len(selected["answer_blocks"]) == 2
    doc = Document()
    for value in parts:
        doc.add_paragraph(value)
    student, teacher = open_docs(mixed(item(doc, [1], [2, 3])))
    assert "比较气体体积" not in contents(student)
    assert "1.\t答案\tC" in [p.text for p in teacher.paragraphs]
    assert teacher.tables[0].cell(0, 1).text == "比较气体体积。"
    with pytest.raises(WordQuestionExportError, match="答案标记"):
        mixed(item(doc, [1, 3], [2]))
