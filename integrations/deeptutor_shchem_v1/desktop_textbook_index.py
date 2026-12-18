"""Offline reference index for the October textbook batch.

This catalogue never asserts that an original has been installed. The native
library, personal notes and curriculum authority remain independent of it.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .json_codec import canonical_digest, strict_json_loads
from .reader_cancellation import check_read_cancelled

RESOURCE_DIR = Path("knowledge/textbook/20261016-uploaded")
BOOK_IDS = frozenset({"bx1", "bx2", "xb1", "xb2", "xb3"})
LIMIT = 1024 * 1024


class IndexUnavailable(ValueError):
    def __init__(self, message="五册索引不完整或版本不一致，请重新检查软件资源。"):
        self.message_zh = message
        self.code = "textbook_index_unavailable"
        super().__init__(message)


def _read_resource(directory, name):
    path = directory / name
    with path.open("rb") as source:
        raw = source.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise IndexUnavailable()
    return strict_json_loads(raw)


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise IndexUnavailable()
    return value


def _normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _positive(number):
    if type(number) is not int or number < 1:
        raise IndexUnavailable()
    return number


@dataclass(frozen=True)
class Book:
    id: str
    title: str
    path: str
    sha256: str
    size: int
    pages: int
    offset: int

    @classmethod
    def parse(cls, row):
        path = PurePosixPath(_text(row["path"]))
        if (path.as_posix() != row["path"] or path.parts[:2] != ("sh-chem-db", "01_官方考纲教材")
                or any(part in row["path"] for part in ("..", "\\", ":"))
                or path.suffix.lower() != ".pdf" or row["id"] not in BOOK_IDS
                or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
                or _positive(row["bytes"]) > 256 * 1024 * 1024
                or _positive(row["pdf_pages"]) > 3000):
            raise IndexUnavailable()
        return cls(row["id"], _text(row["title"]), row["path"], row["sha256"],
                   row["bytes"], row["pdf_pages"], _positive(row["printed_page_offset"]))


@dataclass(frozen=True)
class Reference:
    id: str
    book: Book
    title: str
    section: str
    keywords: tuple[str, ...]
    first: int
    last: int
    box: tuple[float, ...] | None

    @property
    def kind(self):
        return "节选" if self.box else "章节"

    @property
    def location(self):
        def span(offset):
            return str(self.first - offset) if self.first == self.last else f"{self.first-offset}–{self.last-offset}"
        return f"印刷 {span(self.book.offset)} 页  ·  PDF {span(0)} 页"

    @property
    def search_text(self):
        return _normalize(" ".join((self.id, self.book.title, self.title, self.section, *self.keywords)))

    @classmethod
    def parse(cls, row, book, *, excerpt):
        if excerpt:
            start = end = _positive(row["pdf_page"])
            printed = _positive(row["printed_page"])
            box = tuple(row["bbox_normalized"])
            if (row["source_sha256"] != book.sha256 or len(box) != 4
                    or not all(type(v) in (int, float) and math.isfinite(v) for v in box)
                    or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
                raise IndexUnavailable()
            section, keywords = "", ()
        else:
            start, end = _positive(row["pdf_start"]), _positive(row["pdf_end"])
            printed = _positive(row["printed_start"])
            if (end != _positive(row["printed_end"]) + book.offset or not isinstance(row["keywords"], list)):
                raise IndexUnavailable()
            section = _text(row["section"])
            keywords = tuple(_text(term) for term in row["keywords"])
            box = None
        if not (start == printed + book.offset and start <= end <= book.pages):
            raise IndexUnavailable()
        return cls(_text(row["id"]), book, _text(row["title"]), section, keywords, start, end, box)


class TextbookIndex:
    def __init__(self, workspace):
        self.workspace = Path(workspace)
        directory = self.workspace / RESOURCE_DIR
        try:
            manifest = _read_resource(directory, "manifest.json")
            sections = _read_resource(directory, "sections.json")
            excerpts = _read_resource(directory, "excerpts.json")
            if (manifest["schema_version"] != 1 or manifest["batch"] != "20261016"
                    or len(manifest["books"]) != 5 or len(sections) != 60 or len(excerpts) != 18):
                raise IndexUnavailable()
            self.books = {book.id: book for book in map(Book.parse, manifest["books"])}
            if (self.books.keys() != BOOK_IDS or len({b.sha256 for b in self.books.values()}) != 5
                    or len({b.path.casefold() for b in self.books.values()}) != 5):
                raise IndexUnavailable()
            self.entries = {}
            for rows, excerpt in ((sections, False), (excerpts, True)):
                for row in rows:
                    entry = Reference.parse(row, self.books[row["book_id"]], excerpt=excerpt)
                    if entry.id in self.entries:
                        raise IndexUnavailable()
                    self.entries[entry.id] = entry
            self._search = tuple((item, item.search_text) for item in self.entries.values())
            self.revision = canonical_digest([manifest, sections, excerpts])
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            raise IndexUnavailable() from error

    def find(self, query="", book_id=None, kind=None):
        words = _normalize(query).split()
        return [entry for entry, text in self._search
                if (not book_id or entry.book.id == book_id)
                and (not kind or entry.kind == kind)
                and all(word in text for word in words)]

    def read(self, identity, revision, *, selected_file=None, personal=None):
        """Open only upon request and return the very bytes whose version was checked."""
        from .desktop_textbook_workspace import _read_pdf

        if revision != self.revision or identity not in self.entries:
            raise IndexUnavailable("索引条目已变化，请刷新后重新选择。")
        entry = self.entries[identity]
        book = entry.book
        check_read_cancelled()
        if selected_file is not None:
            path = Path(selected_file)
        elif personal is not None and any(b["source_sha256"] == book.sha256 for b in personal.books()):
            path = personal.root / (book.sha256 + ".pdf")
        else:
            path = self.workspace / book.path
        try:
            if path.stat().st_size != book.size:
                raise IndexUnavailable("PDF 版本不匹配，请选择索引对应的原书。")
            data, pages = _read_pdf(path)
        except IndexUnavailable:
            raise
        except (ValueError, OSError) as error:
            raise IndexUnavailable("尚未找到可用的对应原书，可选择本地 PDF 核对。") from error
        if pages != book.pages or hashlib.sha256(data).hexdigest() != book.sha256:
            raise IndexUnavailable("PDF 版本不匹配，请选择索引对应的原书。")
        check_read_cancelled()
        return {
            "pdf_bytes": data, "pdf_pages": list(range(entry.first, entry.last + 1)),
            "printed_pages": list(range(entry.first - book.offset, entry.last - book.offset + 1)),
            "entry_origin": "textbook_reference_index", "reading_mode": "section",
            "index_id": identity, "revision": revision, "volume_title": book.title,
            "section_number": entry.section or "节选", "section_title": entry.title,
            "source_name": path.name, "source_sha256": book.sha256, "bbox_normalized": entry.box,
        }


def shelf_search_text(snapshot):
    """Group existing, verified bookshelf rows once per refresh, not per keystroke."""
    texts = {row["section_key"]: [row["title"], row["chapter_title"]] for row in snapshot["sections"]}
    for row in snapshot.get("supplements", []):
        texts[row["supplement_node_key"]] = [row["title"], row.get("chapter_title") or "", "补充栏目"]
    for group, fields in (("concepts", ("title", "statement")), ("assets", ("label", "description")),
                          ("reading_notes", ("title", "summary", "classroom_check"))):
        for row in snapshot.get(group, []):
            key = row.get("section_key") or row.get("resolved_supplement_node_key")
            if key in texts:
                texts[key].extend(row.get(field) or "" for field in fields)
    return {key: " ".join(parts).casefold() for key, parts in texts.items()}
