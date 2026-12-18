"""Check that repeated preferences and interrupted edits leave drafts untouched."""

import json

import pytest

from integrations.deeptutor_shchem_v1.desktop_state import (
    BasketConflictError, DesktopStateError, DesktopStateStore, STATE_SCHEMA,
)


@pytest.mark.parametrize("fragment", [
    '"drafts":{"lesson":{"title":"first","title":"last"}}',
    '"drafts":{},"drafts":{"lesson":{}}',
    '"drafts":{"lesson":{"score":1e500}}',
    '"drafts":{"lesson":{"score":NaN}}',
])
def test_ambiguous_state_never_rewritten_by_preference_save(tmp_path, fragment):
    store = DesktopStateStore(tmp_path)
    raw = ('{"schema_version":"' + STATE_SCHEMA + '",' + fragment + '}').encode()
    store.path.write_bytes(raw)
    with pytest.raises(DesktopStateError):
        store.save_window_state(geometry="a", layout="b")
    assert store.path.read_bytes() == raw


def test_readers_own_their_nested_state_and_unchanged_preferences_do_not_write(tmp_path, monkeypatch):
    store = DesktopStateStore(tmp_path)
    store.save_draft("lesson", {"body": [{"text": "原稿"}]})
    store.save_window_state(geometry="a", layout="b")
    store.save_studio_favorites(["b", "a"])
    first = store.snapshot()
    first["drafts"]["lesson"]["body"].clear()
    first["studio"]["favorites"].clear()
    monkeypatch.setattr(store, "_write_unlocked", lambda *a, **k: pytest.fail("unexpected disk write"))
    store.save_window_state(geometry="a", layout="b")
    store.save_studio_favorites(["a", "b", "b"])
    assert store.snapshot()["drafts"]["lesson"]["body"] == [{"text": "原稿"}]
    assert store.snapshot()["studio"]["favorites"] == ["a", "b"]


def test_preference_save_preserves_extension_fields_and_revisions(tmp_path):
    store = DesktopStateStore(tmp_path)
    store.save_draft("lesson", {"body": []})
    state = store.snapshot()
    state["window"] = {"tab": "textbook"}
    state["studio"] = {"view": "lesson"}
    store.path.write_text(json.dumps(state), encoding="utf-8")
    store.save_window_state(geometry="a", layout="b")
    store.save_studio_favorites(["x"])
    after = store.snapshot()
    assert after["window"]["tab"] == "textbook"
    assert after["studio"]["view"] == "lesson"
    assert after["draft_revisions"] == state["draft_revisions"]


def test_preference_save_detects_external_replacement_before_publish(tmp_path, monkeypatch):
    store = DesktopStateStore(tmp_path)
    store.save_draft("lesson", {"title": "before"})
    external = store.snapshot()
    external["drafts"]["lesson"]["title"] = "other"
    data = json.dumps(external).encode()
    original = store._write_unlocked

    def replace_first(*args, **kwargs):
        store.path.write_bytes(data)
        original(*args, **kwargs)

    monkeypatch.setattr(store, "_write_unlocked", replace_first)
    with pytest.raises(BasketConflictError):
        store.save_window_state(geometry="a", layout="b")
    assert store.path.read_bytes() == data
    assert not list(tmp_path.glob(".desktop-state-*.tmp"))


def test_encoding_failure_leaves_original_recoverable(tmp_path):
    store = DesktopStateStore(tmp_path)
    store.save_draft("lesson", {"title": "before"})
    raw = store.path.read_bytes()
    with pytest.raises(DesktopStateError):
        store.save_draft("lesson", {"title": float("inf")})
    assert store.path.read_bytes() == raw
