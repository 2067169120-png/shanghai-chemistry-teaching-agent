"""Guard editor autosave across independent windows and cancelled closes."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from PySide6.QtWidgets import QMessageBox
from test_desktop_preparation_drafts import _payload
from test_desktop_studio_ui import settle
from test_desktop_studio_ui import window as window  # noqa: PLC0414 – re-export the shared pytest fixture

from integrations.deeptutor_shchem_v1.desktop_editor_recovery import (
    PreparationRecoveryConflict,
    PreparationRecoveryError,
    PreparationRecoveryStore,
)


@pytest.mark.parametrize("initial", [False, True])
def test_only_the_window_that_saw_the_current_bytes_can_save(tmp_path, initial):
    a, b = PreparationRecoveryStore(tmp_path), PreparationRecoveryStore(tmp_path)
    if initial:
        a.save(_payload(topic="共同起点"), dirty=False, sequence=1)
    assert a.load() == b.load()
    latest = a.save(_payload(topic="窗口甲"), dirty=True, sequence=2)
    before = a.path.read_bytes()
    with pytest.raises(PreparationRecoveryConflict):
        b.save(_payload(topic="窗口乙"), dirty=True, sequence=40)
    assert a.path.read_bytes() == before
    assert list(a.root.iterdir()) == [a.path]
    assert b.load() == latest
    saved = b.save(_payload(topic="重新打开后更新"), dirty=True, sequence=41)
    assert a.load() == saved


def test_concurrent_saves_keep_one_complete_record(tmp_path):
    barrier = Barrier(2)

    def save(topic):
        store = PreparationRecoveryStore(tmp_path)
        assert store.load() is None
        barrier.wait(timeout=10)
        try:
            return store.save(_payload(topic=topic), dirty=True, sequence=1)
        except PreparationRecoveryError:
            # Non-blocking lock contention or a stale revision after lock release.
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ["第一个编辑器", "第二个编辑器"]))
    assert results.count(None) == 1
    store = PreparationRecoveryStore(tmp_path)
    assert store.load() == next(value for value in results if value)
    assert list(store.root.iterdir()) == [store.path]


@pytest.mark.parametrize("change", ["duplicate", "deleted", "newer"])
def test_changed_or_invalid_copy_is_never_replaced_by_a_delayed_worker(tmp_path, change):
    store = PreparationRecoveryStore(tmp_path)
    store.save(_payload(), dirty=False, sequence=1)
    if change == "deleted":
        store.path.unlink()
    else:
        before = store.path.read_bytes()
        if change == "duplicate":
            modified = before.replace(b'"topic":', b'"topic":"x","topic":', 1)
            store.path.write_bytes(modified)
            with pytest.raises(PreparationRecoveryError):
                store.load()
        else:
            modified = before.replace(b'"dirty":false', b'"dirty":true')
            store.path.write_bytes(modified)
    with pytest.raises(PreparationRecoveryConflict):
        store.save(_payload(topic="过期队列"), dirty=True, sequence=2)
    if change == "deleted":
        assert not store.path.exists()
    else:
        assert store.path.read_bytes() == modified


def test_refusing_textbook_close_keeps_autosave_running(window, monkeypatch):
    win, app = window
    page = win.preparation_page
    recovery = page.recovery
    page.topic.setText("准备关闭")
    with monkeypatch.context() as patch:
        patch.setattr(win.textbook_page, "prepare_close", lambda: False)
        assert not win.close()
    assert win.stack.currentWidget() is win.textbook_page
    assert not recovery._closed and recovery.timer.isActive()
    assert recovery.store.load()["payload"]["topic"] == "准备关闭"
    page.topic.setText("取消后再编辑")
    recovery.timer.timeout.emit()
    settle(app, lambda: not recovery._inflight)
    assert recovery.store.load()["payload"]["topic"] == "取消后再编辑"
    assert win.close()
    assert not recovery.timer.isActive() and recovery._closed


def test_conflict_stops_repeated_writes_and_close_returns_to_editor(window, monkeypatch):
    win, app = window
    page = win.preparation_page
    recovery = page.recovery
    other = PreparationRecoveryStore(win.facade.paths.state_root)
    other.load()
    other.save(_payload(topic="另一窗口的恢复副本"), dirty=True, sequence=1)
    before = other.path.read_bytes()
    page.topic.setText("仍在编辑")
    messages = []

    def warn(_parent, _title, text, _choices, default):
        messages.append(text)
        assert default == QMessageBox.StandardButton.Cancel
        return default

    with monkeypatch.context() as patch:
        patch.setattr(QMessageBox, "warning", warn)
        # Always arrange teardown, including when an assertion fails.
        try:
            recovery.tick()
            settle(app, lambda: not recovery._inflight)
            assert recovery._conflict and "保存草稿" in recovery.status.text()
            sequence = recovery._sequence
            recovery.tick()
            assert recovery._sequence == sequence
            assert not win.close()
            assert len(messages) == 1 and "别处更改" in messages[0]
            assert win.stack.currentWidget() is page and page.topic.text() == "仍在编辑"
            assert recovery.timer.isActive()
            patch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
            recovery.new_blank()
            assert page.topic.text() == "仍在编辑"
            assert other.path.read_bytes() == before
        finally:
            patch.setattr(QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Discard)
            win.close()
    assert other.path.read_bytes() == before
