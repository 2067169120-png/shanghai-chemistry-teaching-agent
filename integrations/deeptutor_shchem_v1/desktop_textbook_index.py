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


def normalize_search_text(value):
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
    version_label: str = "待核验"

    @property
    def short_title(self):
        return self.title.split(" · ", 1)[0]

    def verified_pdf(self, path):
        from .desktop_textbook_workspace import _read_pdf

        if path.stat().st_size != self.size:
            raise IndexUnavailable("PDF 版本不匹配，请选择索引对应的原书。")
        data, pages = _read_pdf(path)
        if len(data) != self.size or pages != self.pages or hashlib.sha256(data).hexdigest() != self.sha256:
            raise IndexUnavailable("PDF 版本不匹配，请选择索引对应的原书。")
        return data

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
                   row["bytes"], row["pdf_pages"], _positive(row["printed_page_offset"]),
                   _text(row.get("version_label", "待核验")))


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
        return normalize_search_text(" ".join((self.id, self.book.id, self.book.title, self.title, self.section, *self.keywords)))

    def pdf_page(self, page, numbering):
        """Map only pages covered by this reference, never front matter or gaps."""
        if type(page) is not int or page < 1 or numbering not in ("printed", "pdf"):
            return None
        target = page + self.book.offset if numbering == "printed" else page
        return target if self.first <= target <= self.last else None

    def matches_source(self, source):
        """Bind the reader's page and preview to the row the teacher selected."""
        pages, printed = source.get("pdf_pages"), source.get("printed_pages")
        return (source.get("index_id") == self.id
                and source.get("source_sha256") == self.book.sha256
                and source.get("volume_title") == self.book.title
                and source.get("section_number") == (self.section or "节选")
                and source.get("section_title") == self.title
                and isinstance(source.get("pdf_bytes"), bytes) and len(source["pdf_bytes"]) == self.book.size
                and pages == list(range(self.first, self.last + 1))
                and printed == list(range(self.first - self.book.offset, self.last - self.book.offset + 1))
                and all(type(p) is int for p in pages + printed)
                and source.get("bbox_normalized") == self.box)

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
            if row["id"] != f"{book.id}-{section}":
                raise IndexUnavailable()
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
            if (_positive(manifest["schema_version"]) != 1 or manifest["batch"] != "20261016"
                    or len(manifest["books"]) != 5 or len(sections) != 60 or len(excerpts) != 18):
                raise IndexUnavailable()
            self.batch = manifest["batch"]
            self.books = {book.id: book for book in map(Book.parse, manifest["books"])}
            if (self.books.keys() != BOOK_IDS or len({b.sha256 for b in self.books.values()}) != 5
                    or len({b.path.casefold() for b in self.books.values()}) != 5):
                raise IndexUnavailable()
            self.entries = {}
            covered = {key: set() for key in self.books}
            for rows, excerpt in ((sections, False), (excerpts, True)):
                for row in rows:
                    entry = Reference.parse(row, self.books[row["book_id"]], excerpt=excerpt)
                    if entry.id in self.entries:
                        raise IndexUnavailable()
                    if not excerpt:
                        pages = covered[entry.book.id]
                        span = range(entry.first, entry.last + 1)
                        if not pages.isdisjoint(span):
                            raise IndexUnavailable()
                        pages.update(span)
                    self.entries[entry.id] = entry
            if not all(covered.values()):
                raise IndexUnavailable()
            self._search = tuple((item, item.search_text) for item in self.entries.values())
            self.revision = canonical_digest([manifest, sections, excerpts])
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            raise IndexUnavailable() from error

    def find(self, query="", book_id=None, kind=None, *, page=None, numbering="printed"):
        words = normalize_search_text(query).split()
        return [entry for entry, text in self._search
                if (not book_id or entry.book.id == book_id)
                and (not kind or entry.kind == kind)
                and (page is None or entry.pdf_page(page, numbering) is not None)
                and all(word in text for word in words)]

    def availability(self, local_books=()):
        """Cheap hints for the catalogue. Only read() can verify an original."""
        from .model_provider_settings import _assert_components_not_reparse

        registered = {row.get("source_sha256") for row in local_books}
        result = {}
        for book in self.books.values():
            if book.sha256 in registered:
                result[book.id] = "个人书架有记录"
                continue
            path = self.workspace / book.path
            try:
                _assert_components_not_reparse(path)
                result[book.id] = "工作区有原件" if path.stat().st_size == book.size else "文件大小不符"
            except FileNotFoundError:
                result[book.id] = "原书未安装"
            except (ValueError, OSError):
                result[book.id] = "原书暂不可读"
        return result

    def read(self, identity, revision, *, selected_file=None, personal=None):
        """Open only upon request and return the very bytes whose version was checked."""
        if revision != self.revision or identity not in self.entries:
            raise IndexUnavailable("索引条目已变化，请刷新后重新选择。")
        entry = self.entries[identity]
        book = entry.book
        check_read_cancelled()
        if selected_file is not None:
            # Choosing a file explicitly must never open a different copy.
            candidates = [Path(selected_file)]
        else:
            candidates = [self.workspace / book.path]
            if personal is not None:
                try:
                    if any(b["source_sha256"] == book.sha256 for b in personal.books()):
                        candidates.insert(0, personal.root / (book.sha256 + ".pdf"))
                except (ValueError, OSError):
                    # An unreadable personal catalogue is not authority over the workspace original.
                    pass
        unavailable = IndexUnavailable("尚未找到可用的对应原书，可选择本地 PDF 核对。")
        for path in candidates:
            check_read_cancelled()
            try:
                data = book.verified_pdf(path)
                break
            except IndexUnavailable as error:
                unavailable = error
            except (ValueError, OSError):
                continue
        else:
            raise unavailable
        # The cached catalogue or even the resources read at the start of a
        # large PDF operation may already have been replaced.
        check_read_cancelled()
        if TextbookIndex(self.workspace).revision != revision:
            raise IndexUnavailable("索引版本已变化，请刷新后重新选择。")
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
    return {key: normalize_search_text(" ".join(parts)) for key, parts in texts.items()}
