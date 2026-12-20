"""Native Word layout shared by the desktop chemistry paper exporters.

All measurements are in print units. Only generated styles and *copies* of
selected paragraphs are formatted. Embedded objects remain attached to the
source runs, including math, character positions, and original answer blanks.
"""

from __future__ import annotations

from copy import deepcopy
import re
import unicodedata

from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph

# Windows LibreOffice may silently substitute the UI font for the English
# family aliases STZhongsong and KaiTi. Use their installed Chinese names.
BODY = "华文中宋"
MATERIAL = "楷体"
HEADING = "SimHei"
LATIN = "Times New Roman"
BODY_SIZE = 11
HANGING_PT = 21
BODY_LINE_PT = 17
_BLACK = RGBColor(0, 0, 0)
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_LABEL = re.compile(r"^([1-9]\d{0,2}\.) ")
_THEME = re.compile(r"^[一二三四五六七八九十百]{1,4}、[^。！？；\r\n]{1,38}$")
_OPTION = re.compile(r"^([A-D])[.．、]\s*(?=\S)")
_INLINE_OPTION = re.compile(r"(?:\t+|[ \u3000]{2,})(?=[B-D][.．、]\s*\S)")
_BLANK = re.compile(r"(?<=[\u3400-\u9fff])(?=_{4,}(?!_)|＿{3,}(?!＿))")
_SPECIAL_FONTS = (
    "symbol",
    "wingdings",
    "webdings",
    "math",
    "mt extra",
    "marlett",
    "chem",
    "esstix",
    "euclid",
    "stix",
    "opensymbol",
)
_THEME_KEYS = ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme")


def set_fonts(target, cjk, size_pt, latin=LATIN):
    """A template's theme entries otherwise take precedence over rFonts."""
    target.font.name = latin
    target.font.size = Pt(size_pt)
    fonts = target._element.get_or_add_rPr().get_or_add_rFonts()
    for name in _THEME_KEYS:
        fonts.attrib.pop(qn("w:" + name), None)
    for name in ("ascii", "hAnsi", "cs"):
        fonts.set(qn("w:" + name), latin)
    fonts.set(qn("w:eastAsia"), cjk)
    props = target._element.get_or_add_rPr()
    language = props.find(qn("w:lang"))
    if language is None:
        language = OxmlElement("w:lang")
        props.insert_element_before(language, "w:eastAsianLayout", "w:specVanish", "w:oMath")
    language.set(qn("w:eastAsia"), "zh-CN")


def line_height(fmt, points=BODY_LINE_PT):
    # A minimum, never a fixed line box: fractions and inline figures can grow.
    fmt.line_spacing = Pt(points)
    fmt.line_spacing_rule = WD_LINE_SPACING.AT_LEAST


def prepare_generated_styles(doc, layout):
    """Keep the original Word style names available for editing and navigation."""
    title, heading, body = (layout[key] for key in ("title", "theme_heading", "body"))
    specs = {
        "Title": (title["cjk_font"], title["size_pt"], title["bold"], 0, 4),
        "Subtitle": (title["cjk_font"], 15, False, 0, 3),
        "Heading 1": (heading["cjk_font"], heading["size_pt"], heading["bold"], 9, 5),
        "Heading 2": (body["cjk_font"], body["size_pt"], False, 4, 0),
    }
    for name, (font, size, bold, before, after) in specs.items():
        style = doc.styles[name]
        for key in (name, name + " Char"):
            if key not in doc.styles:
                continue
            target = doc.styles[key]
            for tag in ("w:pBdr", "w:bdr", "w:spacing"):
                for node in list(target.element.iter(qn(tag))):
                    if node.getparent().tag != qn("w:pPr") or tag == "w:pBdr":
                        node.getparent().remove(node)
            set_fonts(target, font, size, body["latin_font"])
            target.font.bold, target.font.italic = bold, False
            target.font.color.rgb = _BLACK
            target.font.underline = False
        fmt = style.paragraph_format
        fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT if name == "Heading 2" else WD_ALIGN_PARAGRAPH.CENTER
        fmt.space_before, fmt.space_after = Pt(before), Pt(after)
        fmt.keep_together = fmt.keep_with_next = True
        line_height(fmt, size * 1.35)


def _short_title(title, max_units):
    """Bound running matter without truncating the title in the paper itself."""
    words = " ".join(title.split())
    units = 0
    for index, char in enumerate(words):
        units += 2 if unicodedata.east_asian_width(char) in ("F", "W") else 1
        if units > max_units:
            return words[:index].rstrip() + "…"
    return words


def _running_paragraph(paragraph, width, *, header):
    paragraph.style = "Normal"  # avoid the default Letter-size Header/Footer tab stops
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt.space_before = fmt.space_after = Pt(0)
    fmt.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
    fmt.keep_with_next = False
    line_height(fmt, 12 if header else 11)
    if header:
        borders = OxmlElement("w:pBdr")
        rule = OxmlElement("w:bottom")
        for attr, value in (("val", "single"), ("sz", "4"), ("space", "2"), ("color", "000000")):
            rule.set(qn("w:" + attr), value)
        borders.append(rule)
        props = paragraph._p.get_or_add_pPr()
        props.insert_element_before(borders, "w:tabs", "w:spacing", "w:ind", "w:jc")


def _folio_run(paragraph, text):
    run = paragraph.add_run(text)
    set_fonts(run, BODY, 9)
    return run


def _field(paragraph, name):
    # A complex field remains editable in Word and gets its rendered value in PDF.
    run = _folio_run(paragraph, "")
    for kind in ("begin", "separate", "end"):
        node = OxmlElement("w:fldChar")
        node.set(qn("w:fldCharType"), kind)
        run._r.append(node)
        if kind == "begin":
            instruction = OxmlElement("w:instrText")
            instruction.set(qn("xml:space"), "preserve")
            instruction.text = f" {name} "
            run._r.append(instruction)
        elif kind == "separate":
            run.add_text("1")


def running_matter(section, title, audience, *, contract_header=None):
    """Use two margin-aligned positions, with a real page/total page counter."""
    width = section.page_width - section.left_margin - section.right_margin
    label = "教师参考答案" if audience == "teacher" else "学生用卷"
    # A legacy blueprint may explicitly require a blank first-page header
    # and its exact paper heading on subsequent pages.
    contract = contract_header is not None
    section.different_first_page_header_footer = contract
    headers, footers = [section.header], [section.footer]
    if contract:
        headers.append(section.first_page_header)
        footers.append(section.first_page_footer)
    for index, header in enumerate(headers):
        header.is_linked_to_previous = False
        paragraph = header.paragraphs[0]
        _running_paragraph(paragraph, width, header=True)
        if contract:
            if index == 0:
                set_fonts(paragraph.add_run(contract_header), MATERIAL, 10)
        else:
            set_fonts(paragraph.add_run("高中化学"), MATERIAL, 10)
            set_fonts(paragraph.add_run("\t" + label), MATERIAL, 10)
    for footer in footers:
        footer.is_linked_to_previous = False
        paragraph = footer.paragraphs[0]
        _running_paragraph(paragraph, width, header=False)
        _folio_run(paragraph, _short_title(title, min(60, int(width / Pt(9)) - 14)) + "\t第 ")
        _field(paragraph, "PAGE")
        _folio_run(paragraph, " 页/共 ")
        _field(paragraph, "NUMPAGES")
        _folio_run(paragraph, " 页")


def _text_run(run):
    if not run.text or any(node.tag not in {qn("w:rPr"), qn("w:t")} for node in run._r):
        return False
    fonts = run._r.find("./" + qn("w:rPr") + "/" + qn("w:rFonts"))
    if fonts is not None and any(
        s in name.casefold() for name in fonts.attrib.values() for s in _SPECIAL_FONTS
    ):
        return False
    # Private-use characters may be chemistry symbols drawn by a source font.
    return not any(unicodedata.category(char) == "Co" for char in run.text)


def _number_gap(paragraph, size):
    """Retain 'N. ' in editable text and align single and double digit stems."""
    runs = (r for r in paragraph.runs if r.text)
    run = next(runs, None)
    if run is None or not _text_run(run):
        return
    match = _LABEL.match(run.text)
    if not match:
        return
    # Only split a single, simple text node. Original OMML, symbols, bookmarks,
    # drawings and fields must not be serialized back as plain strings.
    text_nodes = run._r.findall(qn("w:t"))
    if len(text_nodes) != 1:
        return
    tail = run.text[match.end() :]
    text_nodes[0].text = match[1]
    gap = deepcopy(run._r)
    padding = gap.find(qn("w:t"))
    padding.set(_SPACE, "preserve")
    padding.text = " "
    props = gap.get_or_add_rPr()
    for old in props.findall(qn("w:spacing")):
        props.remove(old)
    spacing = OxmlElement("w:spacing")
    # Times New Roman: each digit is 1/2 em, '.' and the space 1/4 em each.
    extra = max(0, HANGING_PT - size * len(match[1]) / 2)
    spacing.set(qn("w:val"), str(round(extra * 20)))
    props.insert_element_before(spacing, "w:w", "w:kern", "w:position", "w:sz", "w:szCs")
    run._r.addnext(gap)
    if tail:
        rest = deepcopy(run._r)
        node = rest.find(qn("w:t"))
        node.set(_SPACE, "preserve")
        node.text = tail
        gap.addnext(rest)


def question_indent(paragraph, size=BODY_SIZE):
    fmt = paragraph.paragraph_format
    fmt.left_indent = Pt(HANGING_PT)
    fmt.first_line_indent = Pt(-HANGING_PT)
    _number_gap(paragraph, size)


def keep_answer_blanks(paragraph):
    """Keep the preceding Chinese character with an inline answer line.

    A word joiner has zero advance. A literal underscore stays editable,
    including an isolated line in a separate run. Never change formula nodes.
    """
    last = ""
    for run in paragraph.runs:
        if not _text_run(run):
            last = ""
            continue
        for node in run._r.findall(qn("w:t")):
            text = node.text or ""
            if "____" in text or "＿＿＿" in text:
                node.text = _BLANK.sub("\u2060", last + text)[len(last) :]
            if text:
                last = text[-1]


def is_theme_heading(text):
    return bool(_THEME.fullmatch(text) and not re.search(r"答案|解析|详解|选择题$|\ufffc", text))


def native_paragraphs(document, block, *, material=False, numbered=False, answer=False):
    """Harmonize ordinary text, keeping original style links and native objects."""
    table = block.tag == qn("w:tbl")
    for p in block.iter(qn("w:p")):
        paragraph = Paragraph(p, document._body)
        props = p.get_or_add_pPr()
        if props.find(qn("w:framePr")) is not None:
            continue
        text = paragraph.text
        if not text.strip():
            # Diagrams are still real inline drawings. Do not force an exact line height.
            if not table and p.xpath(".//w:drawing") and not p.xpath(".//wp:anchor"):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                paragraph.paragraph_format.line_spacing = 1.0
                paragraph.paragraph_format.space_before = Pt(5)
                paragraph.paragraph_format.space_after = Pt(4)
            continue
        if (
            material
            and not table
            and is_theme_heading(text.strip())
            and not p.xpath(".//w:drawing|.//w:pict")
        ):
            fmt = paragraph.paragraph_format
            fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fmt.first_line_indent = fmt.left_indent = fmt.right_indent = Pt(0)
            fmt.space_before, fmt.space_after = Pt(10), Pt(5)
            fmt.keep_with_next = True
            line_height(fmt, 19)
            for run in paragraph.runs:
                if _text_run(run):
                    set_fonts(run, HEADING, 14)
                    run.font.bold = False
            continue
        fmt = paragraph.paragraph_format
        line_height(fmt, 16 if table else BODY_LINE_PT)
        fmt.space_before, fmt.space_after = Pt(0), Pt(0 if table else 1)
        if not table and not p.xpath(".//wp:anchor"):
            if numbered and p is block:
                question_indent(paragraph)
                fmt.space_before = Pt(3)
                fmt.keep_together = True
            elif (
                material
                and not p.xpath("./w:pPr/w:numPr")
                and paragraph.alignment in (None, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.JUSTIFY)
            ):
                fmt.first_line_indent = Pt(2 * BODY_SIZE)
                fmt.keep_with_next = len(text) <= 220
            elif not answer and _OPTION.match(text) and not p.xpath("./w:pPr/w:numPr"):
                fmt.left_indent = Pt(HANGING_PT)
                fmt.first_line_indent = Pt(0)
        for run in paragraph.runs:
            if _text_run(run):
                set_fonts(run, MATERIAL if material and not table else BODY, BODY_SIZE)
        if not table and not answer:
            keep_answer_blanks(paragraph)


def bind_context(blocks):
    """Keep a small material table with its associated figure or first stem."""
    if not blocks or len(blocks) > 5:
        return
    # Large charts should not force the whole opening off the first page.
    height = sum(
        int(node.get("cy", "0"))
        for block in blocks
        for node in block.xpath(".//wp:extent")
        if node.get("cy", "").isdigit()
    )
    if height > Pt(220) or sum(len(n.text or "") for b in blocks for n in b.iter(qn("w:t"))) > 360:
        return
    for block in blocks:
        if block.tag == qn("w:tbl") and len(block.findall(qn("w:tr"))) > 6:
            continue
        for p in block.iter(qn("w:p")):
            if not p.xpath(".//w:br[@w:type='page']"):
                p.get_or_add_pPr().get_or_add_keepNext().val = True


def keep_short_answer_with_stem(document, start):
    """A brief teacher note belongs on the page with its question, if it fits."""
    blocks = list(document.element.body)[start:-1]
    if (
        not blocks
        or len(blocks) > 10
        or any(
            b.tag != qn("w:p")
            or b.xpath(".//w:drawing|.//w:pict|.//w:object|.//w:br|./w:pPr/w:pageBreakBefore")
            for b in blocks
        )
        or sum(len(p.text or "") for p in blocks) > 340
    ):
        return
    for p in blocks[:-1]:
        p.get_or_add_pPr().get_or_add_keepNext().val = True


def _choice_columns(options, width_pt):
    """Conservative advance estimate leaves a gutter on both Office engines."""

    def width(text):
        return (
            sum(
                1 if unicodedata.east_asian_width(ch) in "AFW" else 0.94 if ch in "MWmw" else 0.65
                for ch in text
            )
            * BODY_SIZE
        )

    longest = max(width(s) for s in options) + 1.5 * BODY_SIZE
    if longest <= width_pt / len(options):
        return len(options)
    return 2 if len(options) == 4 and longest <= width_pt / 2 else 1


def _choice_layout(paragraph, width, columns):
    fmt = paragraph.paragraph_format
    fmt.first_line_indent = Pt(0)
    fmt.left_indent = Pt(HANGING_PT)
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt.tab_stops.clear_all()
    for position in range(1, columns):
        fmt.tab_stops.add_tab_stop(Pt(HANGING_PT + width * position / columns))
    fmt.space_before = fmt.space_after = Pt(0)
    line_height(fmt)


def _choice_text(block):
    # Never make an original diagram, automatic list, equation or page break
    # disappear in order to fit options on one line.
    if block.tag != qn("w:p") or block.xpath("./w:pPr/w:numPr|./w:pPr/w:pageBreakBefore|./w:pPr/w:framePr"):
        return ""
    if any(child.tag not in (qn("w:r"), qn("w:pPr")) for child in block):
        return ""
    if any(
        child.tag not in (qn("w:rPr"), qn("w:t"), qn("w:tab"))
        for run in block.findall(qn("w:r"))
        for child in run
    ):
        return ""
    text = block.text or ""
    return text if _OPTION.match(text) else ""


def arrange_options(doc, blocks):
    """Lay out complete sets only. Preserve run properties and A→D reading order."""
    section = doc.sections[0]
    width = (section.page_width - section.left_margin - section.right_margin) / Pt(1) - HANGING_PT
    for start, block in enumerate(blocks):
        first = _choice_text(block)
        if not first or first[0] != "A" or block.getparent() is None:
            continue
        parts = _INLINE_OPTION.split(first)
        if len(parts) > 1:
            p = Paragraph(block, doc._body)
            if (
                len(p.runs) != 1
                or "".join(s[0] for s in parts) not in ("ABC", "ABCD")
                or any(not _OPTION.match(s) for s in parts)
            ):
                continue
            columns = _choice_columns(parts, width)
            # A single ordinary run can use Word line and tab stops. A
            # multi-run line may contain superscripts and stays untouched.
            run = p.runs[0]
            run.text = "\n".join("\t".join(parts[i : i + columns]) for i in range(0, len(parts), columns))
            set_fonts(run, BODY, BODY_SIZE)
            _choice_layout(p, width, columns)
            continue
        options = [first]
        for other in blocks[start + 1 : start + 4]:
            text = _choice_text(other)
            if not text or text[0] != "ABCD"[len(options)] or "\t" in text or _INLINE_OPTION.search(text):
                break
            options.append(text)
        if len(options) not in (3, 4) or "\t" in first:
            continue
        after = start + len(options)
        if (
            after < len(blocks)
            and blocks[after].tag == qn("w:p")
            and re.match(r"^[DE][.．、]", blocks[after].text or "")
        ):
            continue
        columns = _choice_columns(options, width)
        if columns == 1:
            continue
        for i in range(start, start + len(options), columns):
            row = Paragraph(blocks[i], doc._body)
            _choice_layout(row, width, columns)
            for other in blocks[i + 1 : i + columns]:
                row.add_run().add_tab()
                for run in other.findall(qn("w:r")):
                    row._p.append(run)
                row.paragraph_format.keep_with_next = Paragraph(
                    other, doc._body
                ).paragraph_format.keep_with_next
                other.getparent().remove(other)
