"""SQLite search must be source-bound, interruptible and sublinear in queries."""

import json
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


def test_negative_prefilter_never_confers_a_match_or_decodes_definite_misses(listing, monkeypatch):
    index, bindings = listing
    decoded = []
    original = index._decode

    def count(row):
        decoded.append(row[0])
        return original(row)

    monkeypatch.setattr(index, "_decode", count)
    assert index.search_many(bindings, "不存在") == set()
    assert not decoded
    # Every term is present but in the wrong order. The normal ordered
    # comparison must still run, even when the cheap prefilter passes.
    assert index.search_many(bindings, "4OSuC") == set()
    assert len(decoded) == (len(bindings) + 1) // 2


def test_old_json_escaping_remains_searchable_but_wrong_checksum_is_rejected(listing):
    index, bindings = listing
    binding, revision = bindings["0"]
    identity = index.search_identity(binding, "0", revision)
    with index._connect(readonly=False) as db:
        raw = db.execute("SELECT payload FROM searches WHERE identity=?", (identity,)).fetchone()[0]
        token = catalog._char_token("c")
        escaped = json.dumps(json.loads(raw), ensure_ascii=True, indent=2)
        escaped = escaped.replace(token, "\\u%04x" % ord(token[0]) + token[1:])
        assert json.dumps(token) not in escaped and json.loads(escaped) == json.loads(raw)
        db.execute("UPDATE searches SET payload=? WHERE identity=?", (escaped, identity))
        db.commit()
    assert index.search_many({"0": bindings["0"]}, "CuSO4") == {"0"}
    with index._connect(readonly=False) as db:
        db.execute("UPDATE searches SET revision='damaged' WHERE identity=?", (identity,))
        db.commit()
    assert index.search_many({"0": bindings["0"]}, "CuSO4") == set()


def test_adjacent_sources_never_share_an_identity_by_name_or_bytes_alone(tmp_path):
    index = ObservedIndex(tmp_path)
    bindings = {}
    for key, name, digest in (("1", "甲", "a"), ("2", "甲", "b"), ("3", "乙", "b")):
        preview = {"source_sha256": digest * 64, "source_name": name + ".docx", "revision": "1",
                   "extraction_revision": "1", "blocks": []}
        rows = [{"key": key, "revision": "same", "search_projection": catalog.search_projection("反应速率")}]
        assert index.save_ranges(preview, "common", rows)
        bindings[key] = (catalog.source_binding(preview), "same")
    assert index.search_many(bindings, "速率") == {"1", "2", "3"}
    bindings["2"] = bindings["1"]
    assert index.search_many(bindings, "速率") == {"1", "3"}
