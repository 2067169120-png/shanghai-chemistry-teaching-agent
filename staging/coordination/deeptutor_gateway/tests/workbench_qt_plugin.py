"""Opt into production Qt setup before constructing any workbench windows.

Set QT_QPA_PLATFORM in the calling environment. When pytest drives Qt without
app.exec(), queued deleteLater events need a real cleanup point between tests.
"""

import pytest


@pytest.fixture(scope="session", autouse=True)
def workbench_application():
    from integrations.deeptutor_shchem_v1.desktop_workbench.app import (
        create_application,
    )

    return create_application(["workbench-regression"])


@pytest.fixture(autouse=True)
def drain_deferred_deletes(workbench_application):
    from PySide6.QtCore import QEvent

    yield
    workbench_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
