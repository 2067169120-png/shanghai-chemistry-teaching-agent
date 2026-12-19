"""Session-only page navigation. Never store searches, records or editor data."""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QToolButton

from .studio_navigation import studio_icon


class PageHistory:
    """Track completed stack changes and reuse the normal leave checks on replay."""

    LIMIT = 40

    def __init__(self, window, titles):
        self._window = window
        self._titles = titles
        self._routes = {widget: route for route, widget in window.pages.items()}
        self._entries = [self._routes[window.stack.currentWidget()]]
        self._index = 0
        self._target = None
        self.back = self._button("back", -1)
        self.forward = self._button("forward", 1)
        self._refresh()
        window.stack.currentChanged.connect(self._changed)

    def _button(self, icon, step):
        button = QToolButton(self._window)
        button.setObjectName("PageHistory")
        button.setIcon(studio_icon(icon))
        button.setIconSize(QSize(18, 18))
        button.setFixedSize(30, 32)
        button.clicked.connect(lambda: self.go(step))
        return button

    def _refresh(self):
        for button, step, title, key in (
            (self.back, -1, "后退", "Alt+←"), (self.forward, 1, "前进", "Alt+→"),
        ):
            index = self._index + step
            enabled = 0 <= index < len(self._entries)
            button.setEnabled(enabled)
            label = title + "到" + self._titles[self._entries[index]] if enabled else title
            button.setAccessibleName(label)
            button.setToolTip(f"{label}（{key}）")

    def _changed(self, _index):
        route = self._routes.get(self._window.stack.currentWidget())
        if route is None or route == self._entries[self._index]:
            return
        if self._target is not None and route == self._entries[self._target]:
            self._index = self._target
        else:
            del self._entries[self._index + 1:]
            self._entries.append(route)
            self._entries = self._entries[-self.LIMIT:]
            self._index = len(self._entries) - 1
        self._target = None
        self._refresh()

    def go(self, step):
        target = self._index + step
        if self._target is not None or not 0 <= target < len(self._entries):
            return False
        self._target = target
        try:
            # Only currentChanged moves the cursor. A rejected title save
            # leaves the same target available for a second attempt.
            return self._window.navigate(self._entries[target])
        finally:
            self._target = None
