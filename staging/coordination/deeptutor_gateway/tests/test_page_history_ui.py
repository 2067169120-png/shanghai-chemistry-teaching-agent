"""Page history uses native navigation guards and holds no private search data."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from test_desktop_studio_ui import settle
from test_desktop_studio_ui import window as window  # noqa: PLC0414

from integrations.deeptutor_shchem_v1.desktop_workbench.main_window import ALL_ROUTES


def test_browser_keys_traverse_without_duplicates_and_a_new_route_discards_forward(window):
    win, app = window
    history = win.history
    assert not history.back.isEnabled() and not history.forward.isEnabled()
    win.navigate("preparation")
    win.preparation_page.topic.setText("仅保留在备课表单")
    win.navigate("templates")
    win.navigate("templates")
    assert "备课" in history.back.accessibleName()
    QTest.keyClick(win, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert win.stack.currentWidget() is win.preparation_page
    assert win.preparation_page.topic.text() == "仅保留在备课表单"
    assert "教学模板" in history.forward.toolTip()
    QTest.keyClick(win, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    assert win.stack.currentWidget() is win.template_page
    history.back.click()
    win.navigate("classroom")
    assert not history.forward.isEnabled()
    assert history._entries == ["home", "preparation", "classroom"]
    assert history.go(1) is False
    settle(app)


def test_refused_or_unknown_navigation_never_moves_history(window, monkeypatch):
    win, _ = window
    win.navigate("paper")
    history = win.history
    assert not win.navigate("not-a-route")
    attempts = iter([False, True])
    with monkeypatch.context() as patch:
        patch.setattr(win.paper_page, "prepare_leave", lambda: next(attempts))
        history.back.click()
        assert win.stack.currentWidget() is win.paper_page
        assert history.back.isEnabled() and not history.forward.isEnabled()
        history.back.click()
        assert win.stack.currentWidget() is win.home_page
        assert history.forward.isEnabled() and not history.back.isEnabled()
    history.forward.click()
    assert win.stack.currentWidget() is win.paper_page


def test_all_nine_routes_by_number_and_capped_history(window):
    win, app = window
    win.activateWindow()
    win.command_button.setFocus()
    settle(app)
    for index, route in enumerate(ALL_ROUTES, start=1):
        QTest.keyClick(win, Qt.Key(Qt.Key.Key_0 + index), Qt.KeyboardModifier.ControlModifier)
        assert win.stack.currentWidget() is win.pages[route]
        assert f"Ctrl+{index}" in win.nav_group.button(index - 1).toolTip()
    for i in range(47):
        win.navigate("templates" if i % 2 else "preparation")
    assert len(win.history._entries) == win.history.LIMIT
    assert set(win.history._entries) == {"templates", "preparation"}


def test_timer_can_be_seen_and_reopened_while_teaching_without_bypassing_paper_guard(window, monkeypatch):
    win, app = window
    win.resize(360, 560)
    win.navigate("classroom")
    timer = win.classroom_page.timer_panel
    now = [400.0]
    timer.clock.clock = lambda: now[0]
    timer.reset(10800)
    timer.start.click()
    win.classroom_page.tabs.setCurrentIndex(1)
    win.navigate("paper")
    settle(app)
    assert win.timer_link.isVisible() and "180:00" in win.timer_link.text()
    timer.start.click()
    settle(app)
    assert "暂停" in win.timer_link.text()
    assert win.timer_link.width() >= win.timer_link.minimumSizeHint().width()
    assert not win.timer_link.geometry().intersects(win.environment_button.geometry())
    with monkeypatch.context() as patch:
        patch.setattr(win.paper_page, "prepare_leave", lambda: False)
        win.timer_link.click()
        assert win.stack.currentWidget() is win.paper_page
        assert win.classroom_page.tabs.currentIndex() == 1
    win.timer_link.click()
    assert win.stack.currentWidget() is win.classroom_page
    assert win.classroom_page.tabs.currentIndex() == 0 and not win.timer_link.isVisible()
    assert timer.paused
    timer.start.click()
    win.navigate("preparation")
    now[0] += 10801
    timer.tick()
    assert win.timer_link.text() == "时间到" and win.timer_link.isVisible()
    assert win.timer_link.property("expired")
    timer.restore_duration()
    assert not win.timer_link.isVisible()


@pytest.mark.parametrize("width", [360, 489, 490, 720, 849, 850, 980, 1440])
def test_history_does_not_displace_toolbar_actions(window, width):
    win, app = window
    win.resize(width, 560)
    win.navigate("classroom")
    settle(app)
    assert win.width() == width
    widgets = [win.history.back, win.history.forward, win.top_title,
               win.command_button, win.help_button, win.import_button]
    right = -1
    for action in widgets:
        if action.isHidden():
            continue
        assert action.parentWidget().rect().contains(action.geometry()), action
        assert action.geometry().left() > right
        assert action.width() >= action.minimumSizeHint().width(), action
        right = action.geometry().right()
    assert not win.command_button.isHidden() and not win.import_button.isHidden()
