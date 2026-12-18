"""Ordered source cursors and complete-theme intersections for unified search."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass

from .desktop_explorer_index import check_cancelled
from .desktop_search_query import UnifiedQuestionSearchError
from .json_codec import canonical_digest as _digest
from .reader_cancellation import read_cancel_scope


def _card_projection(card):
    return (
        asdict(card)
        if is_dataclass(card)
        else {
            k: getattr(card, k, None)
            for k in (
                "key",
                "scope",
                "source_identity_sha256",
                "data_snapshot_id",
                "title_zh",
                "preview_zh",
                "atomic_total",
                "atomic_matched",
            )
        }
    )


def _formal_marker(result):
    cards = list(result.cards)
    snapshots = sorted({getattr(card, "data_snapshot_id", "") for card in cards})
    return {
        "snapshot_kind": "source_snapshot" if snapshots and all(snapshots) else "result_projection",
        "data_snapshot_ids": snapshots,
        "projection_sha256": _digest(
            {
                "total": result.total_themes,
                "cards": [_card_projection(c) for c in cards],
                "facets": getattr(result, "facets", {}),
                "has_more": result.has_more,
                "next_cursor": getattr(result, "next_cursor", None),
            }
        ),
    }


class _VariantReader:
    """Commit a native cursor only after the complete page has been validated."""

    def __init__(self, search, lane, variant, curriculum):
        self.search = search
        self.lane = lane
        self.query, self.filters = variant
        self.curriculum = curriculum
        self.cursor = None
        self.visited = set()
        self.marker = None
        self.has_more = True

    def read(self, cursor, cancelled):
        check_cancelled(cancelled)
        with read_cancel_scope(cancelled, check_boundaries=False):
            result = self.search(
                scope=self.lane,
                query=self.query,
                limit=50,
                filters=self.filters,
                curriculum=self.curriculum,
                cursor=cursor,
            )
        check_cancelled(cancelled)
        if getattr(result, "scope", self.lane) != self.lane or any(
            getattr(card, "scope", self.lane) != self.lane for card in result.cards
        ):
            raise UnifiedQuestionSearchError("来源返回的主题身份不一致。")
        return result

    def advance(self, cancelled):
        cursor = self.cursor
        result = self.read(cursor, cancelled)
        next_cursor = getattr(result, "next_cursor", None)
        if result.has_more and (not next_cursor or next_cursor == cursor or next_cursor in self.visited):
            raise UnifiedQuestionSearchError("来源分页没有继续前进。")
        if self.marker is None:
            self.marker = _formal_marker(result)
        else:
            expected = self.marker["data_snapshot_ids"]
            observed = sorted({getattr(card, "data_snapshot_id", "") for card in result.cards})
            if expected and observed and expected != observed:
                raise UnifiedQuestionSearchError("来源分页版本已改变，请重新检索。")
        if cursor is not None:
            self.visited.add(cursor)
        self.cursor, self.has_more = next_cursor, result.has_more
        return result

    def validate(self, cancelled):
        if _formal_marker(self.read(None, cancelled)) != self.marker:
            raise UnifiedQuestionSearchError()


class FormalStream:
    """Read single-term results lazily. Intersect complete keys across multiple terms."""

    def __init__(self, search, lane, variants, curriculum, cancelled):
        self.readers = [_VariantReader(search, lane, variant, curriculum) for variant in variants]
        self.primary = self.readers[0]
        self.rows, self.seen, self.warnings = [], set(), []
        first = self.primary.advance(cancelled)
        self.facets = getattr(first, "facets", {})
        pending = getattr(first, "pending_atomic_parts", 0)
        if pending:
            self.warnings.append(f"另有{pending}个小问待补主题归属，未计入完整主题。")
        self._append(first.cards)
        self.total = first.total_themes if self.primary.has_more else len(self.rows)
        if len(self.readers) > 1:
            self._intersect(cancelled)
        self.snapshot = {
            "snapshot_kind": self.primary.marker["snapshot_kind"],
            "variants": [reader.marker for reader in self.readers],
        }

    def _append(self, cards):
        for card in cards:
            if card.key not in self.seen:
                self.rows.append(card)
                self.seen.add(card.key)

    def _intersect(self, cancelled):
        while self.primary.has_more:
            self._append(self.primary.advance(cancelled).cards)
        surviving = set(self.seen)
        for reader in self.readers[1:]:
            keys = set()
            while reader.has_more:
                page = reader.advance(cancelled)
                keys.update(card.key for card in page.cards if card.key in surviving)
            expected = self.primary.marker["data_snapshot_ids"]
            observed = reader.marker["data_snapshot_ids"]
            if expected and observed and expected != observed:
                raise UnifiedQuestionSearchError("来源分页版本已改变，请重新检索。")
            surviving.intersection_update(keys)
        self.rows = [card for card in self.rows if card.key in surviving]
        self.seen, self.total = surviving, len(self.rows)

    def row(self, position, cancelled):
        while position >= len(self.rows) and self.primary.has_more:
            self._append(self.primary.advance(cancelled).cards)
            if not self.primary.has_more:
                self.total = len(self.rows)
        return self.rows[position] if position < len(self.rows) else None

    def validate(self, cancelled):
        for reader in self.readers:
            reader.validate(cancelled)


class PersonalStream:
    def __init__(self, rows, facets, warnings, snapshot, incomplete=False):
        self.rows, self.facets, self.warnings, self.snapshot = rows, facets, warnings, snapshot
        self.total = len(rows)
        self.incomplete = incomplete

    def row(self, position, cancelled):
        check_cancelled(cancelled)
        return self.rows[position] if position < len(self.rows) else None
