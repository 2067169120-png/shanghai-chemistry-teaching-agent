"""Repeatable local measurements. No teacher files or application profile required."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from integrations.deeptutor_shchem_v1.desktop_state import DesktopStateStore
from integrations.deeptutor_shchem_v1.desktop_word_catalog_index import (
    WordCatalogIndex,
    WordListingSearchProvider,
    search_projection,
    source_binding,
)


class MeasuredIndex(WordCatalogIndex):
    selects = 0

    def _count(self, sql):
        if sql.startswith("SELECT"):
            self.selects += 1

    @contextmanager
    def _connect(self, *, readonly):
        with super()._connect(readonly=readonly) as connection:
            if readonly:
                connection.set_trace_callback(self._count)
            yield connection


def measure(action, repeats):
    samples = []
    for _ in range(repeats):
        start = perf_counter()
        action()
        samples.append(round((perf_counter() - start) * 1000, 2))
    return {"median_ms": median(samples), "samples_ms": samples}


def benchmark(root, size, repeats):
    index = MeasuredIndex(root / "index")
    bindings = {}
    for start in range(0, size, 40):
        batch = str(start // 40)
        digest = hashlib.sha256(batch.encode()).hexdigest()
        source = source_binding(
            {
                "source_name": batch + ".docx",
                "source_sha256": digest,
                "revision": digest,
                "extraction_revision": "synthetic",
                "blocks": [],
            }
        )
        rows = []
        for i in range(start, min(start + 40, size)):
            key = f"sample-{i}"
            bindings[key] = (source, str(i))
            text = f"练习 {i} " + ("溶度积" if i % 5 == 0 else "平衡常数")
            rows.append({"key": key, "revision": str(i), "search_projection": search_projection(text)})
        if not index.save_ranges({"_binding": source}, batch, rows):
            raise RuntimeError("Could not create the temporary question index")

    def query():
        # A fresh handle on every measurement avoids timing the result cache.
        provider = WordListingSearchProvider(index, bindings)
        count = sum(provider.matches(k, rev, "溶度积") for k, (_, rev) in bindings.items())
        if count != (size + 4) // 5:
            raise AssertionError("Unexpected search result")

    query()
    index.selects = 0
    search = measure(query, repeats)
    search["selects_per_query"] = index.selects / repeats

    state = DesktopStateStore(root / "profile")
    state.save_draft("lesson", {"nodes": [{"index": i, "text": "合成素材" * 20} for i in range(size)]})
    state.save_window_state(geometry="sample", layout="default")
    return {
        "rows": size,
        "search": search,
        "snapshot": measure(state.snapshot, repeats),
        "unchanged_window": measure(
            lambda: state.save_window_state(geometry="sample", layout="default"), repeats
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=3580)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.rows < 1 or args.repeats < 1:
        parser.error("rows and repeats must be positive")
    with TemporaryDirectory(prefix="shchem-benchmark-") as directory:
        print(json.dumps(benchmark(Path(directory), args.rows, args.repeats), indent=2))


if __name__ == "__main__":
    main()
