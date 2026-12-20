"""Independent, printable answer keys for native chemistry papers.

Only read the caller's verified answer selection. Keep math and images as native
Word objects. Split explanations on explicit source markers, never on guessed
punctuation, chemical notation or answer length.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from copy import deepcopy
from io import BytesIO

from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Emu, Pt, RGBColor

from .desktop_paper_numbering import paragraph_text
from .paper_typesetting import BODY, BODY_SIZE, line_height, set_fonts

# Measured from the A4 answer sample. The first two columns are 26 and 34 pt.
NUMBER = 26
TEXT = 60
PANEL_INSET = 21
FILL = "FFF3E4"
BORDER = "EFB879"
ANALYSIS_INK = RGBColor(61, 58, 54)
_MARKER = re.compile(
    r"[【\[]\s*(参考答案|答案|解析|详解|解答|分析|解题过程|解题思路|思路点拨)\s*[】\]]"
    r"|(?:^|(?<=[\s。；;]))(参考答案|答案|解析|详解|解答|解题过程|解题思路)\s*[:：]"
    r"|(?:^|(?<=\n))[ \t　]*(参考答案|答案|解析|详解)(?=[ \t　]+|$)"
)
_NO_ANSWER = "原资料未单列答案。"
_NO_SELECTION = "当前选定范围未识别到本题答案，请核对原教案与题答边界；这不表示原文没有答案。"
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _pr(name, **attrs):
    element = OxmlElement("w:" + name)
    for key, value in attrs.items():
        element.set(qn("w:" + key), str(value))
    return element


def _simple_parts(block):
    """Expose ordinary characters with boundaries for opaque siblings.

    OMML, pictures and other embedded nodes each occupy one indivisible slot.
    Do not slice hyperlinks, revision markup, fields or nested tables.
    """
    for child in block:
        if child.tag == qn("w:pPr"):
            continue
        if child.tag != qn("w:r"):
            yield child, None, "\ufffc"
            continue
        for node in child:
            if node.tag == qn("w:rPr"):
                continue
            text = (
                (node.text or "")
                if node.tag == qn("w:t")
                else {
                    qn("w:tab"): "\t",
                    qn("w:br"): "\n",
                    qn("w:cr"): "\n",
                }.get(node.tag, "\ufffc")
            )
            yield child, node, text


def _extract(block, start, stop):
    """Copy a range without ever converting an object or a script to text."""
    p = OxmlElement("w:p")
    if block.pPr is not None:
        p.append(deepcopy(block.pPr))
    before, offset, run = None, 0, None
    for parent, child, text in _simple_parts(block):
        lo, hi = offset, offset + len(text)
        offset = hi
        if hi <= start or lo >= stop:
            continue
        if child is None:
            p.append(deepcopy(parent))
            continue
        if before is not parent:
            before = parent
            run = OxmlElement("w:r")
            if parent.rPr is not None:
                run.append(deepcopy(parent.rPr))
            p.append(run)
        clone = deepcopy(child)
        if child.tag == qn("w:t"):
            clone.text = text[max(0, start - lo) : stop - lo]
            clone.set(_SPACE, "preserve")
        run.append(clone)
    return p


def _split(block, active):
    if block.tag != qn("w:p"):
        return [(active, block)], active
    text = "".join(part for _, _, part in _simple_parts(block))
    matches = list(_MARKER.finditer(text))
    if not matches:
        return ([(active, block)] if text.strip() or block.xpath(".//w:br[@w:type='page']") else []), active
    parts, offset = [], 0
    for match in matches:
        if text[offset : match.start()].strip():
            stop = match.start()
            while stop > offset and text[stop - 1] in " \t　\n":
                stop -= 1
            parts.append((active, _extract(block, offset, stop)))
        marker = match[1] or match[2] or match[3]
        active = "answer" if marker in ("参考答案", "答案") else "analysis"
        offset = match.end()
        while offset < len(text) and text[offset] in " \t　:：\n":
            offset += 1
    if text[offset:].strip():
        parts.append((active, _extract(block, offset, len(text))))
    return parts, active


def _blocks_from(document, start):
    rows = list(document.element.body)[start:-1]
    for block in rows:
        document.element.body.remove(block)
    return rows


def _remove_prefix(p, n):
    total = sum(len(text) for _, _, text in _simple_parts(p))
    return _extract(p, n, total)


def _source_parts(blocks, plan):
    """Match only explicit, uniquely mapped numbers of a selected question."""
    groups, current = [], []
    active, label = "answer", None
    valid = set(plan.mapping.values()) if plan else set()
    for raw in blocks:
        parts, active = _split(raw, active)
        for kind, block in parts:
            if block.tag == qn("w:p") and kind == "answer":
                text = paragraph_text(block)
                match = re.match(r"^\s*([1-9]\d{0,2})[.．、](?!\d)\s*", text)
                part = (
                    re.match(r"^\s*[（(]\s*(\d{1,2})\s*[）)]\s*", text)
                    if plan and plan.theme_parts
                    else None
                )
                if part and str(int(part[1])) in plan.mapping:
                    number = plan.mapping[str(int(part[1]))]
                elif match and int(match[1]) in valid and (not current or plan.count > 1):
                    number = int(match[1])
                else:
                    number = None
                if number is not None and (part or match).end() == len(text) and not part:
                    # A bare numerical answer followed by punctuation, e.g.
                    # “答案：1.”, must not be mistaken for an empty label.
                    number = None
                if number is not None:
                    if label is not None and label != number and current:
                        groups.append((label, current))
                        current = []
                    label = number
                    block = _remove_prefix(block, (part or match).end())
                    if not paragraph_text(block).strip():
                        continue
            current.append((kind, block))
    if current:
        groups.append((label, current))
    return groups


def _available(document):
    section = document.sections[0]
    return int(section.page_width - section.left_margin - section.right_margin)


def _format_label(p, text, *, muted=False):
    run = p.add_run(text)
    set_fonts(run, BODY, BODY_SIZE)
    run.bold = True
    if muted:
        run.font.color.rgb = ANALYSIS_INK
    return run


def _set_width(table, widths):
    table.autofit = False
    grid = table._tbl.tblGrid.gridCol_lst
    for col, width in zip(grid, widths, strict=True):
        col.w = Emu(width)
    prop = table._tbl.tblPr.find(qn("w:tblW"))
    prop.set(qn("w:type"), "dxa")
    prop.set(qn("w:w"), str(Emu(sum(widths)).twips))
    for row in table.rows:
        for cell, width in zip(row.cells, widths, strict=True):
            cell.width = Emu(width)


def _fit_objects(block, width):
    """Scale over-wide inline figures uniformly; never crop or resample."""
    for inline in block.xpath(".//wp:inline"):
        extent = inline.find(qn("wp:extent"))
        if extent is None:
            continue
        x, y = int(extent.get("cx", 0)), int(extent.get("cy", 0))
        if x < 1 or y < 1:
            continue
        scale = min(1, width / x, Pt(610) / y)
        if scale >= 1:
            continue
        for node in [extent, *inline.xpath(".//a:xfrm/a:ext")]:
            node.set("cx", str(round(x * scale)))
            node.set("cy", str(round(y * scale)))


def _answer_label(p, number):
    p.paragraph_format.tab_stops.add_tab_stop(Pt(NUMBER))
    p.paragraph_format.tab_stops.add_tab_stop(Pt(TEXT))
    run = p.add_run(str(number) + ".\t")
    set_fonts(run, BODY, BODY_SIZE)
    _format_label(p, "答案")
    p.add_run().add_tab()


def _style_body(p, *, muted=False):
    fmt = p.paragraph_format
    fmt.space_before = fmt.space_after = Pt(0)
    fmt.keep_with_next = False
    fmt.keep_together = len(p.text) <= 230
    fmt.widow_control = True
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    line_height(fmt, 17.5)
    for run in p.runs:
        if muted and run.font.color.rgb is None:
            run.font.color.rgb = ANALYSIS_INK


def _move_content(p, source):
    for child in list(source):
        if child.tag != qn("w:pPr"):
            p._p.append(child)


def _analysis_panel(doc, blocks):
    """Use a native two-cell row, allowing long explanations to paginate."""
    # A 5 pt inset puts both labels on the same axis as the answer above.
    table = doc.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    width = _available(doc) - Pt(PANEL_INSET)
    label_width = Pt(TEXT - PANEL_INSET - 5)
    _set_width(table, (label_width, width - label_width))
    props = table._tbl.tblPr
    indent = _pr("tblInd", w=Pt(PANEL_INSET + 5).twips, type="dxa")
    props.insert_element_before(indent, "w:tblBorders", "w:shd", "w:tblLayout", "w:tblLook")
    borders = _pr("tblBorders")
    for name in ("top", "left", "bottom", "right"):
        borders.append(_pr(name, val="single", sz=4, color=BORDER))
    for name in ("insideH", "insideV"):
        borders.append(_pr(name, val="nil"))
    props.insert_element_before(borders, "w:tblLayout", "w:tblLook")
    for cell in table.rows[0].cells:
        pr = cell._tc.get_or_add_tcPr()
        pr.append(_pr("shd", val="clear", fill=FILL))
        margins = _pr("tcMar")
        for side, twips in (("top", 18), ("bottom", 18), ("left", 100), ("right", 100)):
            margins.append(_pr(side, w=twips, type="dxa"))
        pr.append(margins)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
    left, right = table.rows[0].cells
    # Align single-line labels with the centre of a fraction, but keep a long
    # explanation's label beside the first line.
    if len(blocks) == 1 and blocks[0].xpath(".//m:f") and len(blocks[0].text or "") < 36:
        left.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    p = left.paragraphs[0]
    _style_body(p)
    _format_label(p, "解析", muted=True)
    last = None
    for i, block in enumerate(blocks):
        p = right.paragraphs[0] if not i else right.add_paragraph()
        _fit_objects(block, width - label_width - Pt(11))
        _move_content(p, block)
        _style_body(p, muted=True)
        last = p
    if len(blocks) <= 4 and sum(len(p.text) for p in right.paragraphs) <= 300:
        height = sum(
            int(n.get("cy", "0")) for n in right._tc.xpath(".//wp:extent") if n.get("cy", "").isdigit()
        )
        if height < Pt(240):
            table.rows[0]._tr.get_or_add_trPr().append(_pr("cantSplit"))
    return last


class AnswerBooklet:
    """Print answers in the new order; group provenance separately at the end."""

    def __init__(self, doc, *, summary=""):
        self.doc = doc
        self.sources = OrderedDict()
        self.word_marks = OrderedDict()
        self.summary = summary

    def heading(self, caption):
        if not caption:
            return
        self.doc.add_paragraph(caption, "ShChemThemeHeading")

    def note(self, source, text):
        self.sources.setdefault(source, []).append(text)

    def finish(self):
        if not self.sources and not self.summary and not self.word_marks:
            return
        name = self.doc.add_paragraph(
            "分值与来源" if self.word_marks or self.summary else "来源说明", "ShChemQuiet"
        )
        name.paragraph_format.space_before = Pt(12)
        name.paragraph_format.keep_with_next = True
        name.runs[0].bold = True
        if self.summary:
            name.add_run("　" + self.summary)
        for source, entries in self.word_marks.items():
            self.doc.add_paragraph("来源：" + source, "ShChemQuiet").paragraph_format.keep_with_next = True
            for start in range(0, len(entries), 5):
                self.doc.add_paragraph("　".join(entries[start : start + 5]), "ShChemQuiet")
        for source, items in self.sources.items():
            info = self.doc.add_paragraph(style="ShChemQuiet")
            info.add_run((source + "　" if source else "") + "，".join(dict.fromkeys(items)))

    def entry(self, number, parts):
        # Preserve the order of answer / explanation / continued answer groups.
        if not parts or parts[0][0] != "answer":
            p = self.doc.add_paragraph(_NO_ANSWER if parts else _NO_SELECTION)
            p._p.getparent().remove(p._p)
            parts = [("answer", p._p), *parts]
        first = True
        index = 0
        previous = None
        while index < len(parts):
            kind, block = parts[index]
            if kind == "analysis" and block.tag == qn("w:p"):
                group = []
                while (
                    index < len(parts)
                    and parts[index][0] == "analysis"
                    and parts[index][1].tag == qn("w:p")
                ):
                    group.append(parts[index][1])
                    index += 1
                if previous is not None:
                    previous.paragraph_format.keep_with_next = True
                    previous.paragraph_format.space_after = Pt(3)
                previous = _analysis_panel(self.doc, group)
                continue
            if block.tag == qn("w:tbl"):
                if first or kind == "analysis":
                    p = self.doc.add_paragraph()
                    if first:
                        _answer_label(p, number)
                    else:
                        _format_label(p, "解析", muted=True)
                    p.paragraph_format.keep_with_next = True
                elif previous is not None and len(previous.text) < 80:
                    previous.paragraph_format.keep_with_next = True
                self.doc.element.body.insert(-1, block)
                first, previous = False, None
                index += 1
                continue
            p = self.doc.add_paragraph()
            if first:
                _answer_label(p, number)
            _fit_objects(block, _available(self.doc) - Pt(TEXT + 2))
            # A generated entry owns only the opening indent. Continuation
            # paragraphs may carry explicit tabs or a source automatic list.
            if not first and block.pPr is not None:
                for name in ("numPr", "tabs", "pageBreakBefore"):
                    child = block.pPr.find(qn("w:" + name))
                    if child is not None:
                        p._p.get_or_add_pPr().append(deepcopy(child))
            _move_content(p, block)
            _style_body(p)
            fmt = p.paragraph_format
            fmt.left_indent = Pt(TEXT)
            fmt.first_line_indent = Pt(-TEXT if first else 0)
            fmt.space_before = Pt(4 if first else 0)
            if previous is not None and not previous._p.xpath(".//w:drawing") and len(previous.text) < 80:
                previous.paragraph_format.keep_with_next = True
            first, previous = False, p
            index += 1

    def _paragraph(self, text):
        p = self.doc.add_paragraph()
        from .paper_export_renderer import _add_answer_text

        _add_answer_text(p, text)
        self.doc.element.body.remove(p._p)
        return p._p

    def imported(self, index, start):
        """Use verified handout answer blocks without re-reading source files."""
        parts, active = [], "answer"
        for block in _blocks_from(self.doc, start):
            selected, active = _split(block, active)
            parts.extend(selected)
        self.entry(index, parts)

    def word(self, writer, item, plan, refs, *, name=None, direct=False):
        if name:
            self.heading(name)
        start = len(self.doc.element.body) - 1
        writer.append(item.source, item.answer, numbering=plan, answer=True, references=refs)
        blocks = _blocks_from(self.doc, start)
        groups = _source_parts(blocks, plan)
        label = str(plan.first) if plan.count == 1 else f"{plan.first}–{plan.first + plan.count - 1}"
        if plan.count > 1 and [n for n, _ in groups] == list(range(plan.first, plan.first + plan.count)):
            for n, parts in groups:
                self.entry(n, parts)
        elif plan.count == 1 and len(groups) <= 1:
            self.entry(label, groups[0][1] if groups else [])
        else:
            # One shared solution for a range cannot safely be divided into
            # unrelated individual answers. Preserve every source label in it.
            parts, active = [], "answer"
            for block in blocks:
                selected, active = _split(block, active)
                parts.extend(selected)
            self.entry(label, parts)
        original = "、".join(plan.mapping)
        points = f"练习 {label}  {item.points:g} 分" if direct else f"第{label}题 {item.points:g} 分"
        if original:
            points += f"（原 {original}）"
        self.word_marks.setdefault(item.source_name, []).append(points)

    def visual(self, item, assets, ordinal, first, show_scores=False):
        from .desktop_personal_visual_theme_writer import build_theme_blocks, _image_widths
        from .paper_format_presets import _chinese_number

        self.heading(f"{_chinese_number(ordinal)}、{item['title_zh']}")
        blocks = build_theme_blocks(item, assets, "teacher", show_scores=show_scores, start_number=first)
        descriptors = {d["asset_id"]: d for d in item["content"]["images"]}
        widths = _image_widths(descriptors, _available(self.doc) - Pt(TEXT + 2), Pt(595))
        questions = item["content"]["theme"]["printed_questions"]
        entries = [[] for _ in questions]
        for block in blocks:
            group = block["group_id"]
            if group.startswith("score:"):
                n = first + int(group.split(":")[1])
                self.note(item["source_zh"], f"第{n}题 {block['text']}")
            elif group == "theme:notes":
                self.note("", block["text"])
            elif group.startswith("answer:") and block.get("style") != "heading":
                index = int(group.split(":")[1])
                if block["kind"] == "image":
                    p = self.doc.add_paragraph()
                    image = block["asset_id"]
                    p.add_run().add_picture(BytesIO(assets[image]), width=Emu(widths[image]))
                    self.doc.element.body.remove(p._p)
                    entries[index].append(("answer", p._p))
                else:
                    role = "analysis" if block["style"] == "analysis" else "answer"
                    entries[index].append((role, self._paragraph(block["text"])))
        for index, parts in enumerate(entries):
            self.entry(first + index, parts)

    def core(self, visible, heading, asset_root):
        from .paper_export_renderer import (
            _add_asset_block,
            _compact_teacher_explanation,
            _teacher_explanation_label,
            _teacher_source_signature,
            _teacher_scoring_label,
            answer_diagram_png,
        )

        self.heading(heading)
        for section in visible["theme_sections"]:
            for shared in section["shared_materials"]:
                if shared.get("source_label_zh"):
                    self.note("共同材料", shared["source_label_zh"])
            for question in section["printed_questions"]:
                number = question["question_number"]
                parts = []
                for i, atomic in enumerate(question["atomic_parts"]):
                    notes = atomic["teacher_notes"]
                    ref = notes["source_reference_answer"]
                    supplement = notes.get("supplemental_answer") or {}
                    text = supplement.get("text_zh") or ref.get("text_zh")
                    label = atomic.get("part_label_zh") or ""
                    if not label and len(question["atomic_parts"]) > 1:
                        label = f"（{i + 1}）"
                    figures = ref.get("content_blocks") or []
                    if label or text or not figures:
                        parts.append(
                            (
                                "answer",
                                self._paragraph(
                                    label + (text or ("" if figures else "暂无已对齐的参考答案。"))
                                ),
                            )
                        )
                    for block in figures:
                        start = len(self.doc.element.body) - 1
                        _add_asset_block(
                            self.doc,
                            block,
                            asset_root=asset_root,
                            max_width_mm=Emu(_available(self.doc) - Pt(TEXT + 2)).mm,
                        )
                        parts.extend(("answer", el) for el in _blocks_from(self.doc, start))
                    if supplement.get("diagram_key"):
                        p = self.doc.add_paragraph()
                        wide = supplement["diagram_key"] == "ferrate_single_electron_bridge"
                        width = _available(self.doc) - Pt(TEXT + 2) if wide else Pt(160)
                        shape = p.add_run().add_picture(
                            BytesIO(answer_diagram_png(supplement["diagram_key"])), width=Emu(width)
                        )
                        shape._inline.docPr.set("descr", supplement["text_zh"])
                        self.doc.element.body.remove(p._p)
                        parts.append(("answer", p._p))
                    explanation = _compact_teacher_explanation(notes.get("explanation_zh"))
                    if explanation:
                        parts.append(("analysis", self._paragraph(explanation)))
                    if notes.get("pitfalls_zh"):
                        parts.append(
                            ("analysis", self._paragraph("易错点：" + "；".join(notes["pitfalls_zh"])))
                        )
                    source = "　".join(dict.fromkeys(filter(None, _teacher_source_signature(notes))))
                    origin = notes["answer_label_zh"]
                    if explanation:
                        origin += "、" + _teacher_explanation_label(notes["explanation_label"])
                    mark = _teacher_scoring_label(question, i, source_number=None)
                    self.note(source, f"{mark} {origin}")
                self.entry(number, parts)


def word_headings(prepared):
    """Identify adjacent source chapters, without inventing a topic from a filename."""
    from .paper_typesetting import is_theme_heading

    previous = None
    result = []
    for kind, item, _ in prepared:
        if kind != "word_question":
            previous = None
            result.append((None, False))
            continue
        indices = item.context + (item.question[:1] if item.theme_parts else ())
        selected = [
            paragraph_text(item.source.blocks[i - 1]).strip()
            for i in indices
            if item.source.blocks[i - 1].tag == qn("w:p")
        ]
        title = next((s for s in selected if is_theme_heading(s)), None)
        embedded = bool(title)
        if not title and is_theme_heading(item.chapter):
            title = item.chapter
        key = (item.source.digest, title)
        result.append((title if embedded or key != previous else None, embedded))
        previous = key
    return result
