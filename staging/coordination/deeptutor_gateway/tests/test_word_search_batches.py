"""SQLite search must be source-bound, interruptible and sublinear in queries."""

from contextlib import contextmanager
from math import ceil

import pytest

from integrations.deeptutor_shchem_v1 import desktop_word_catalog_index as catalog
from integrations.deeptutor_shchem_v1.reader_cancellation import ReadCancelled, read_cancel_scope


class ObservedIndex(catalog.WordCatalogIndex):
    selects = 0

    def observe(self, statement):
        if statement.startswith("SELECT"):
            self.selects += 1

    @contextmanager
    def _connect(self, *, readonly):
        with super()._connect(readonly=readonly) as db:
            if readonly:
                db.set_trace_callback(self.observe)
            yield db


@pytest.fixture
def listing(tmp_path):
    index = ObservedIndex(tmp_path)
    preview = {
        "blocks": [],
        "source_sha256": "b" * 64,
        "source_name": "合成.docx",
        "extraction_revision": "1",
        "revision": "2",
    }
    binding = catalog.source_binding(preview)
    n = catalog.SEARCH_BATCH_SIZE * 2 + 3
    rows = [
        {
            "key": str(i),
            "revision": f"r{i}",
            "search_projection": catalog.search_projection("CuSO4" if i % 2 == 0 else "ZnSO4"),
        }
        for i in range(n)
    ]
    assert index.save_ranges(preview, "sample", rows)
    return index, {r["key"]: (binding, r["revision"]) for r in rows}


def test_bounded_reads_and_current_memory_replaces_saved_ranges(listing):
    index, bindings = listing
    memory = {
        "0": catalog.search_projection("different"),
        "1": catalog.search_projection("CuSO4"),
        "orphan": catalog.search_projection("CuSO4"),
    }
    hits = index.search_many(bindings, "cUsO4", memory=memory)
    assert hits == {"1"} | {str(i) for i in range(2, len(bindings), 2)}
    assert index.selects == ceil((len(bindings) - 2) / catalog.SEARCH_BATCH_SIZE)
    index.selects = 0
    assert index.search_many({"0": bindings["0"]}, "different", memory=memory) == {"0"}
    assert index.selects == 0


def test_unusable_row_does_not_hide_later_results_and_stale_versions_are_ignored(listing):
    index, bindings = listing
    binding, revision = bindings["0"]
    with index._connect(readonly=False) as db:
        db.execute(
            "UPDATE searches SET payload=? WHERE identity=?",
            ("{bad", index.search_identity(binding, "0", revision)),
        )
        db.commit()
    bindings["2"] = binding, "changed"
    hits = index.search_many(bindings, "cuso4")
    assert hits == {str(i) for i in range(4, len(bindings), 2)}


def test_cancelled_batch_does_not_publish_matches_and_reader_can_retry(listing):
    index, bindings = listing
    provider = catalog.WordListingSearchProvider(index, bindings)
    with pytest.raises(ReadCancelled), read_cancel_scope(lambda: index.selects > 0):
        provider.matches("0", "r0", "CuSO4")
    assert not provider._queries
    assert provider.matches("0", "r0", "CuSO4")
    assert not provider.matches("0", "changed", "CuSO4")


def test_recently_reused_queries_survive_eviction(listing):
    index, bindings = listing
    provider = catalog.WordListingSearchProvider(index, bindings)
    for query in ["Cu", "Zn", "s", "o", "CU", "4"]:
        provider.matches("0", "r0", query)
    assert list(provider._queries) == ["s", "o", "cu", "4"]
